"""Offline onboarding security/regression tests.

No test creates a Supabase/Moyasar/Google client, reads ``.env``, sends email,
or invokes an Edge Function. TypeScript/SQL checks inspect local source only.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import integration_secrets  # noqa: E402
import onboarding  # noqa: E402
import onboarding_ai  # noqa: E402
import provisioning  # noqa: E402


NOW = datetime(2026, 7, 16, 12, 0, tzinfo=timezone.utc)
UUID_A = "11111111-1111-4111-8111-111111111111"
UUID_B = "22222222-2222-4222-8222-222222222222"
UUID_C = "33333333-3333-4333-8333-333333333333"


class _Response:
    status_code = 200

    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class _Transport:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"ok": True}

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return _Response(self.result)


class OnboardingValidationTests(unittest.TestCase):
    def _valid_form(self):
        return {
            "legal_name_ar": "شركة الاختبار الآمنة",
            "legal_name_en": "Safe Test Company",
            "commercial_registration_number": "1010123456",
            "vat_number": "310123456789003",
            "industry": "التقنية", "company_size": "11-50",
            "city": "الرياض", "billing_address": "طريق الملك فهد، الرياض",
            "website": "https://example.sa", "expected_monthly_cv_volume": 250,
            "owner_full_name": "مسؤول الحساب", "owner_job_title": "مدير الموارد البشرية",
            "owner_email": "OWNER@EXAMPLE.SA", "owner_mobile_e164": "0551234567",
            "billing_email": "billing@example.sa", "backup_email": "",
            "integration_provider": "gmail", "integration_email": "cv@example.sa",
            "inbox_label": "CV", "historical_import_days": 30,
            "terms_accepted": True, "privacy_accepted": True,
            "dpa_accepted": True, "authorized_signer_confirmed": True,
        }

    def test_01_form_normalizes_email_and_mobile(self):
        result = onboarding.validate_onboarding_form(self._valid_form(), now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["cleaned"]["owner_email"], "owner@example.sa")
        self.assertEqual(result["cleaned"]["owner_mobile_e164"], "+966551234567")

    def test_02_missing_legal_acceptance_is_rejected(self):
        form = self._valid_form()
        form["dpa_accepted"] = False
        result = onboarding.validate_onboarding_form(form, now=NOW)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"]["dpa_accepted"], "ACCEPTANCE_REQUIRED")

    def test_03_cr_validator_does_not_claim_government_verification(self):
        self.assertEqual(onboarding.validate_cr_number("10-1012-3456"), "1010123456")
        self.assertEqual(onboarding.validate_cr_number("abc"), "")

    def test_04_vat_validator_rejects_short_value(self):
        self.assertEqual(onboarding.validate_vat_number("123"), "")

    def test_04b_unimplemented_microsoft_oauth_is_not_advertised(self):
        form = self._valid_form()
        form["integration_provider"] = "microsoft365"
        result = onboarding.validate_onboarding_form(form, now=NOW)
        self.assertFalse(result["ok"])
        self.assertIn("integration_provider", result["errors"])

    def test_05_pdf_document_accepts_matching_extension_mime_magic(self):
        result = onboarding.validate_cr_document(
            "record.pdf", b"%PDF-1.7\nbody", "application/pdf")
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["sha256"]), 64)

    def test_06_document_mime_mismatch_is_rejected(self):
        result = onboarding.validate_cr_document(
            "record.pdf", b"%PDF-1.7\nbody", "image/png")
        self.assertEqual(result["error_code"], "CR_DOCUMENT_MIME_NOT_ALLOWED")

    def test_07_document_magic_mismatch_is_rejected(self):
        result = onboarding.validate_cr_document(
            "record.png", b"not-a-png", "image/png")
        self.assertEqual(result["error_code"], "CR_DOCUMENT_CONTENT_MISMATCH")

    def test_08_unsupported_document_is_rejected(self):
        result = onboarding.validate_cr_document("record.docx", b"PK")
        self.assertEqual(result["error_code"], "CR_DOCUMENT_TYPE_NOT_ALLOWED")

    def test_09_storage_path_uses_trusted_organization(self):
        path = onboarding.cr_document_org_path(UUID_A, UUID_B, "pdf")
        self.assertTrue(onboarding.storage_path_belongs_to(path, organization_id=UUID_A))
        self.assertFalse(onboarding.storage_path_belongs_to(path, organization_id=UUID_B))

    def test_10_safe_payload_rejects_secret_key(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({"refresh_token": "x"})

    def test_11_safe_payload_rejects_nested_secret_key(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({"nested": {"password": "x"}})

    def test_12_safe_payload_rejects_card_shaped_value(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({"note": "4111 1111 1111 1111"})

    def test_13_notification_dedupe_is_deterministic(self):
        left = onboarding.notification_dedupe_key(
            "welcome", onboarding_id=UUID_A, recipient_email="a@example.sa")
        right = onboarding.notification_dedupe_key(
            "welcome", onboarding_id=UUID_A, recipient_email="A@EXAMPLE.SA")
        self.assertEqual(left, right)
        self.assertNotIn("example.sa", left)

    def test_13b_safe_payload_rejects_secret_query_parameters(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({
                "status_url": "https://client.example/status?status_token=raw-proof",
            })

    def test_13c_nested_lists_cannot_hide_secret_keys(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({
                "items": [[{"refresh_token": "not-allowed"}]],
            })

    def test_13d_raw_provider_payload_key_is_rejected(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.sanitize_safe_payload({
                "provider_response": {"result": "opaque"},
            })


class TokenAndPublicClientTests(unittest.TestCase):
    def test_14_email_token_is_single_use(self):
        raw, digest = onboarding.new_one_time_token()
        record = {"token_hash": digest, "expires_at": NOW + timedelta(minutes=5),
                  "used_at": None}
        self.assertTrue(onboarding.consume_one_time_token(record, raw, now=NOW)["ok"])
        record["used_at"] = NOW.isoformat()
        self.assertEqual(onboarding.consume_one_time_token(record, raw, now=NOW)["status"],
                         "used")

    def test_15_expired_email_token_is_rejected(self):
        raw, digest = onboarding.new_one_time_token()
        record = {"token_hash": digest, "expires_at": NOW - timedelta(seconds=1),
                  "used_at": None}
        self.assertEqual(onboarding.consume_one_time_token(record, raw, now=NOW)["status"],
                         "expired")

    def test_16_oauth_email_mismatch_requires_confirmation(self):
        result = onboarding.evaluate_oauth_email("cv@example.sa", "other@example.sa")
        self.assertEqual(result, "mismatch_needs_confirmation")

    def test_17_status_lookup_requires_second_proof(self):
        self.assertIsNone(onboarding.fetch_public_status(object(), "x" * 32, ""))

    def test_17b_progress_never_marks_in_progress_milestone_done(self):
        provisioning_steps = onboarding.progress_tracker("provisioning")
        self.assertTrue(provisioning_steps[0]["done"])
        self.assertTrue(provisioning_steps[1]["current"])
        self.assertFalse(provisioning_steps[1]["done"])
        waiting_steps = onboarding.progress_tracker("waiting_integration")
        self.assertTrue(waiting_steps[3]["current"])
        self.assertFalse(waiting_steps[4]["current"])

    def test_18_plan_request_never_sends_client_amount(self):
        transport = _Transport({"public_reference": "r" * 32,
                                "status_token": "s" * 48})
        client = onboarding.OnboardingPublicClient(
            functions_base_url="https://example.supabase.co/functions/v1",
            anon_key="sb_publishable_test", transport=transport)
        client.create_onboarding(plan_code="starter", form={"x": 1},
                                 idempotency_key="i" * 43)
        payload = transport.calls[0]["json"]
        self.assertEqual(transport.calls[0]["headers"]["Idempotency-Key"],
                         "i" * 43)
        self.assertEqual(payload["plan_code"], "starter")
        self.assertNotIn("amount", json.dumps(payload).lower())
        self.assertNotIn("currency", payload)

    def test_19_publishable_key_is_not_used_as_bearer(self):
        transport = _Transport({"plans": []})
        client = onboarding.OnboardingPublicClient(
            functions_base_url="https://example.supabase.co/functions/v1",
            anon_key="sb_publishable_test", transport=transport)
        client.list_plans()
        self.assertNotIn("Authorization", transport.calls[0]["headers"])

    def test_20_user_jwt_is_used_only_for_authenticated_oauth_start(self):
        transport = _Transport({"authorization_url": "https://accounts.google.com/o/oauth2/v2/auth"})
        client = onboarding.OnboardingPublicClient(
            functions_base_url="https://example.supabase.co/functions/v1",
            anon_key="sb_publishable_test", transport=transport)
        client.start_google_oauth(access_token="a" * 40,
                                  integration_id=UUID_B)
        self.assertEqual(transport.calls[0]["headers"]["Authorization"],
                         "Bearer " + "a" * 40)
        self.assertNotIn("organization_id", transport.calls[0]["json"])

    def test_20b_invoice_request_has_stable_idempotency_header(self):
        transport = _Transport({"status": "in_progress"})
        client = onboarding.OnboardingPublicClient(
            functions_base_url="https://example.supabase.co/functions/v1",
            anon_key="sb_publishable_test", transport=transport)
        client.create_invoice(
            public_reference="r" * 32, status_token="s" * 43,
            idempotency_key="invoice-retry-key-123456")
        self.assertEqual(
            transport.calls[0]["headers"]["Idempotency-Key"],
            "invoice-retry-key-123456")

    def test_21_client_repr_does_not_expose_key(self):
        marker = "sb_publishable_marker_value"
        client = onboarding.OnboardingPublicClient(
            functions_base_url="https://example.supabase.co/functions/v1",
            anon_key=marker, transport=_Transport())
        self.assertNotIn(marker, repr(client))


class ProvisioningTests(unittest.TestCase):
    def test_22_duplicate_slug_is_deterministic(self):
        self.assertEqual(provisioning.deterministic_organization_slug(UUID_A),
                         provisioning.deterministic_organization_slug(UUID_A))
        self.assertNotEqual(provisioning.deterministic_organization_slug(UUID_A),
                            provisioning.deterministic_organization_slug(UUID_B))

    def test_23_unpaid_invoice_cannot_provision(self):
        onboarding_row = {"id": UUID_A, "status": "invoice_created",
                          "payment_invoice_id": UUID_B, "plan_id": UUID_C}
        invoice = {"id": UUID_B, "onboarding_id": UUID_A, "status": "initiated",
                   "amount_halalas": 100, "currency": "SAR"}
        plan = {"id": UUID_C, "price_halalas": 100, "currency": "SAR"}
        self.assertFalse(provisioning.invoice_is_trusted_for_onboarding(
            onboarding_row, invoice, plan))

    def test_24_amount_mismatch_cannot_provision(self):
        onboarding_row = {"id": UUID_A, "status": "paid",
                          "payment_invoice_id": UUID_B, "plan_id": UUID_C}
        invoice = {"id": UUID_B, "onboarding_id": UUID_A, "status": "paid",
                   "amount_halalas": 99, "currency": "SAR"}
        plan = {"id": UUID_C, "price_halalas": 100, "currency": "SAR"}
        self.assertFalse(provisioning.invoice_is_trusted_for_onboarding(
            onboarding_row, invoice, plan))

    def test_24b_missing_invoice_identifiers_cannot_provision(self):
        onboarding_row = {"status": "paid", "plan_id": UUID_C}
        invoice = {"status": "paid", "amount_halalas": 100, "currency": "SAR"}
        plan = {"id": UUID_C, "price_halalas": 100, "currency": "SAR"}
        self.assertFalse(provisioning.invoice_is_trusted_for_onboarding(
            onboarding_row, invoice, plan))

    def test_25_lock_rejects_parallel_worker(self):
        state = provisioning.ProvisioningState(
            locked_at=NOW, locked_by="worker-one", status="processing")
        with self.assertRaises(provisioning.ProvisioningError):
            provisioning.acquire_lock(state, "worker-two", now=NOW)

    def test_26_retry_is_bounded(self):
        state = provisioning.ProvisioningState(
            status="processing", attempts=provisioning.MAX_PROVISIONING_ATTEMPTS)
        failed = provisioning.fail_attempt(state, "OWNER_INVITE_FAILED", now=NOW)
        self.assertEqual(failed.status, "failed")
        self.assertIsNone(failed.next_retry_at)

    def test_27_failed_retry_resumes_same_step(self):
        state = provisioning.ProvisioningState(
            status="processing", current_step="membership", attempts=1)
        retry = provisioning.fail_attempt(state, "TEMPORARY_FAILURE", now=NOW)
        self.assertEqual(retry.current_step, "membership")
        self.assertEqual(retry.status, "queued")

    def test_28_steps_must_complete_in_order(self):
        state = provisioning.ProvisioningState(
            status="processing", current_step="profile")
        with self.assertRaises(provisioning.ProvisioningError):
            provisioning.complete_step(state, "membership")

    def test_29_suspended_subscription_blocks_mail_sync(self):
        self.assertFalse(provisioning.mailbox_sync_allowed("suspended", "connected"))
        self.assertTrue(provisioning.mailbox_sync_allowed("active", "connected"))

    def test_30_owner_invite_contains_no_password(self):
        payload = provisioning.owner_invite_payload(
            "owner@example.sa", "https://app.hirelens.sa/setup")
        self.assertNotIn("password", payload)


class AIAndSecretBoundaryTests(unittest.TestCase):
    def test_31_ai_failure_returns_warning_and_does_not_raise(self):
        class Broken:
            def analyze_document(self, *_args, **_kwargs):
                raise RuntimeError("provider raw failure")

        result = onboarding_ai.review_document_optional(
            Broken(), b"%PDF-test", mime_type="application/pdf",
            provided_fields={})
        self.assertEqual(result.provider_status, "warning")
        self.assertIn("AI_PROVIDER_UNAVAILABLE", result.warnings)

    def test_32_ai_cannot_suggest_privileged_fields(self):
        class Fake:
            def analyze_document(self, *_args, **_kwargs):
                return {"confidence": 0.9, "suggestions": {
                    "industry": "التقنية", "organization_id": UUID_A,
                    "subscription_status": "active"}}

        result = onboarding_ai.review_document_optional(
            Fake(), b"doc", mime_type="application/pdf", provided_fields={})
        self.assertEqual(result.suggestions, {"industry": "التقنية"})

    def test_33_ai_forbidden_capabilities_are_explicit(self):
        self.assertIn("use_service_role", onboarding_ai.FORBIDDEN_AI_CAPABILITIES)
        self.assertIn("activate_subscription", onboarding_ai.FORBIDDEN_AI_CAPABILITIES)

    def test_34_secret_material_repr_is_redacted(self):
        marker = "refresh-marker-value-that-is-long-enough"
        material = integration_secrets.OAuthSecretMaterial(
            marker, "https://oauth2.googleapis.com/token")
        self.assertNotIn(marker, repr(material))

    def test_35_vault_reference_is_tenant_scoped(self):
        name = integration_secrets.vault_secret_name(UUID_A, UUID_B)
        self.assertIn(UUID_A, name)
        self.assertIn(UUID_B, name)

    def test_35b_vault_read_rejects_cross_tenant_reference(self):
        class Adapter:
            def read_secret(self, _secret_id):
                return {
                    "name": integration_secrets.vault_secret_name(UUID_B, UUID_A),
                    "decrypted_secret": json.dumps({
                        "refresh_token": "r" * 32,
                        "token_uri": "https://oauth2.googleapis.com/token",
                    }),
                }

        store = integration_secrets.VaultSecretStore(Adapter())
        with self.assertRaises(integration_secrets.IntegrationSecretError) as raised:
            store.get_oauth_secret(
                organization_id=UUID_A, integration_id=UUID_B,
                vault_secret_id="33333333-3333-4333-8333-333333333333")
        self.assertEqual(raised.exception.error_code, "VAULT_SCOPE_MISMATCH")

    def test_35c_vault_write_name_is_tenant_scoped_and_versioned(self):
        class Adapter:
            name = ""

            def create_secret(self, _value, name):
                self.name = name
                return {"id": "33333333-3333-4333-8333-333333333333"}

        adapter = Adapter()
        store = integration_secrets.VaultSecretStore(adapter)
        store.put_oauth_secret(
            organization_id=UUID_A, integration_id=UUID_B,
            material=integration_secrets.OAuthSecretMaterial(
                "r" * 32, "https://oauth2.googleapis.com/token"))
        self.assertTrue(adapter.name.startswith(
            integration_secrets.vault_secret_name(UUID_A, UUID_B) + "/"))


class StaticSecurityArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql_007 = (ROOT / "migrations" / "007_add_self_service_onboarding.sql").read_text(
            encoding="utf-8").lower()
        cls.sql_008 = (ROOT / "migrations" / "008_add_worker_automation.sql").read_text(
            encoding="utf-8").lower()
        cls.sql_009 = (ROOT / "migrations" / "009_simplify_customer_checkout.sql").read_text(
            encoding="utf-8").lower()
        cls.sql = "\n".join((cls.sql_007, cls.sql_008, cls.sql_009))
        cls.edge_files = list((ROOT / "supabase" / "functions").rglob("*.ts"))
        cls.edge = "\n".join(path.read_text(encoding="utf-8") for path in cls.edge_files)
        cls.edge_lower = cls.edge.lower()

    def test_36_all_required_tables_exist(self):
        for table in ("customer_onboarding", "organization_profiles",
                      "provisioning_jobs", "onboarding_events", "notification_outbox",
                      "integration_sync_jobs"):
            self.assertIn(f"create table if not exists public.{table}", self.sql)

    def test_37_invoice_is_bound_uniquely_to_onboarding(self):
        self.assertIn("onboarding_id", self.sql)
        self.assertIn("billing_invoices", self.sql)
        self.assertIn("unique", self.sql)

    def test_38_prepare_rpc_accepts_only_onboarding_id(self):
        match = re.search(
            r"hirelens_prepare_customer_provisioning\s*\((.*?)\)\s*returns",
            self.sql, flags=re.DOTALL)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1).strip(), "p_onboarding_id uuid")

    def test_39_prepare_rpc_checks_paid_internal_invoice(self):
        self.assertIn("paid_invoice_proof_invalid", self.sql)
        self.assertIn("price_halalas", self.sql)

    def test_40_public_status_requires_hash_proof_and_is_not_granted_directly(self):
        self.assertIn("status_token_hash", self.sql)
        self.assertNotRegex(
            self.sql,
            r"grant\s+execute\s+on\s+function\s+"
            r"public\.hirelens_onboarding_public_status\([^;]*\)\s+"
            r"to\s+(?:anon|authenticated)\b")
        self.assertIn("case when o.email_verified_at is not null then", self.sql)
        self.assertIn("commercial_registration_masked", self.sql)
        self.assertNotIn("'owner_mobile_e164', o.owner_mobile_e164", self.sql)
        self.assertNotIn("'billing_address', o.billing_address", self.sql)

    def test_41_safe_json_is_enforced_in_database(self):
        self.assertIn("forbidden", self.sql)
        self.assertIn("safe_payload", self.sql)

    def test_42_integration_client_writes_are_revoked(self):
        self.assertRegex(
            self.sql,
            r"revoke\s+all\s+on\s+table\s+public\.organization_integrations\s+"
            r"from\s+authenticated")
        self.assertIn("hirelens_my_gmail_integrations", self.sql)
        self.assertIn("public.hirelens_has_aal2()", self.sql)
        self.assertIn("array['owner','admin']", self.sql)
        metadata_function = re.search(
            r"hirelens_my_gmail_integrations\s*\(.*?\)\s*returns table\s*\((.*?)\)\s*language",
            self.sql, flags=re.DOTALL)
        self.assertIsNotNone(metadata_function)
        self.assertNotIn("vault_secret_id", metadata_function.group(1))
        self.assertNotRegex(
            self.sql,
            r"grant\s+select[^;]*on\s+public\.organization_integrations\s+to\s+authenticated")

    def test_43_oauth_state_is_single_use_and_tenant_bound(self):
        self.assertIn("oauth_states", self.sql)
        self.assertIn("used_at", self.sql)
        self.assertIn("organization_id", self.sql)

    def test_44_notification_outbox_has_unique_dedupe(self):
        self.assertIn("dedupe", self.sql)
        self.assertIn("notification_outbox", self.sql)

    def test_45_edge_function_entries_are_complete(self):
        required = {
            "onboarding-create", "onboarding-verify-email",
            "onboarding-create-invoice", "onboarding-status", "onboarding-plans",
            "moyasar-callback", "provision-customer", "google-oauth-start",
            "google-oauth-callback", "google-oauth-confirm",
            "company-profile-cr-upload", "notification-worker",
            "integration-sync-worker", "onboarding-dispatcher",
        }
        found = {path.parent.name for path in self.edge_files if path.name == "index.ts"}
        self.assertTrue(required <= found, required - found)

    def test_46_callback_prepares_but_does_not_provision_inline(self):
        callback = (ROOT / "supabase" / "functions" / "moyasar-callback" /
                    "index.ts").read_text(encoding="utf-8").lower()
        contracts = (ROOT / "supabase" / "functions" / "_shared" /
                     "contracts.ts").read_text(encoding="utf-8").lower()
        self.assertIn("rpc.prepareprovisioning", callback)
        self.assertIn(
            'prepareprovisioning: "hirelens_prepare_customer_provisioning"',
            contracts)
        self.assertNotIn("inviteuserbyemail", callback)

    def test_47_redirect_page_never_activates_account(self):
        page = (ROOT / "dashboard" / "onboarding_status.py").read_text(
            encoding="utf-8").lower()
        self.assertNotIn("activate_subscription", page)
        self.assertNotIn("service_role", page)

    def test_48_public_create_has_rate_limit_and_turnstile_hook(self):
        source = (ROOT / "supabase" / "functions" / "onboarding-create" /
                  "index.ts").read_text(encoding="utf-8").lower()
        self.assertIn("rate", source)
        self.assertIn("turnstile", source)

    def test_49_google_scope_is_minimal_for_existing_label_workflow(self):
        self.assertIn("https://www.googleapis.com/auth/gmail.modify", self.edge)
        self.assertNotIn("https://mail.google.com/", self.edge)
        self.assertNotIn("https://www.googleapis.com/auth/gmail.compose", self.edge)
        self.assertNotIn("https://www.googleapis.com/auth/gmail.send", self.edge)

    def test_50_no_edge_function_logs_raw_values(self):
        self.assertNotIn("console.log(", self.edge_lower)
        self.assertNotIn("console.debug(", self.edge_lower)
        console_calls = re.findall(
            r"console\.(?:error|warn)\((.*?)\);", self.edge,
            flags=re.DOTALL)
        self.assertEqual(len(console_calls), 1, console_calls)
        safe_call = console_calls[0].lower()
        self.assertIn("request_id", safe_call)
        self.assertIn("error_code", safe_call)
        for forbidden in ("request.", "response.", "body", "payload", "token"):
            self.assertNotIn(forbidden, safe_call)

    def test_51_public_integration_table_has_no_plain_token_columns(self):
        segment_start = self.sql.index("organization_integrations")
        segment = self.sql[segment_start:segment_start + 7000]
        self.assertNotIn("add column if not exists access_token", segment)
        self.assertNotIn("add column if not exists refresh_token", segment)

    def test_52_edge_functions_fail_closed_on_missing_configuration(self):
        self.assertIn("requireenv", self.edge_lower)

    def test_53_enterprise_never_creates_self_service_invoice(self):
        create_source = (ROOT / "supabase" / "functions" /
                         "onboarding-create" / "index.ts").read_text(
                             encoding="utf-8").lower()
        self.assertIn("enterprise_contact_sales", create_source)
        self.assertIn("selected_plan.price_halalas is null", self.sql)

    def test_54_sensitive_operations_write_audit_events(self):
        self.assertIn("onboarding_events", self.sql)
        for event in ("email", "invoice", "provision", "oauth"):
            self.assertIn(event, self.edge_lower + self.sql)

    def test_55_migrations_001_to_008_are_not_modified_by_009(self):
        protected = [f"migrations/00{number}_" for number in range(1, 9)]
        result = subprocess.run(
            ["git", "status", "--porcelain", "--", "migrations"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30,
            check=False)
        self.assertEqual(result.returncode, 0, "git status failed")
        changed = [line for line in result.stdout.splitlines()
                   if any(prefix in line.replace("\\", "/")
                          for prefix in protected)]
        self.assertEqual(changed, [], changed)

    def test_56_cr_document_is_deferred_until_authenticated_profile(self):
        create_source = (ROOT / "supabase" / "functions" /
                         "onboarding-create" / "index.ts").read_text(
                             encoding="utf-8").lower()
        upload_source = (ROOT / "supabase" / "functions" /
                         "company-profile-cr-upload" / "index.ts").read_text(
                             encoding="utf-8").lower()
        self.assertNotIn("validatedocument", create_source)
        self.assertIn('"document"', create_source)
        self.assertIn("prepay_document_not_allowed", self.sql_009)
        self.assertIn("validatedocument", upload_source)
        self.assertIn("requireaal2user", upload_source)
        self.assertIn("hirelens_attach_organization_cr_document", self.sql_009)

    def test_57_legal_versions_and_times_are_server_owned(self):
        create_source = (ROOT / "supabase" / "functions" /
                         "onboarding-create" / "index.ts").read_text(
                             encoding="utf-8")
        for name in ("ONBOARDING_TERMS_VERSION", "ONBOARDING_PRIVACY_VERSION",
                     "ONBOARDING_DPA_VERSION"):
            self.assertIn(name, create_source)
        self.assertNotIn("acceptedAt", create_source)
        for field in ("terms_version_seen", "privacy_version_seen",
                      "dpa_version_seen"):
            self.assertIn(field, create_source)
        for version in ("terms_version", "privacy_version", "dpa_version"):
            self.assertIn(f"p_form ->> '{version}', now()", self.sql_009)
        plans_source = (ROOT / "supabase" / "functions" /
                        "onboarding-plans" / "index.ts").read_text(
                            encoding="utf-8")
        self.assertIn("legal_documents", plans_source)

    def test_58_payment_callback_never_passes_paid_before_full_verification(self):
        callback = (ROOT / "supabase" / "functions" / "moyasar-callback" /
                    "index.ts").read_text(encoding="utf-8")
        self.assertIn('p_provider_status: verified ? "paid" : "unverified"',
                      callback)

    def test_59_background_workers_use_dedicated_secret(self):
        auth_source = (ROOT / "supabase" / "functions" / "_shared" /
                       "auth.ts").read_text(encoding="utf-8")
        config_source = (ROOT / "supabase" / "config.toml").read_text(
            encoding="utf-8")
        self.assertIn('requireEnv("ONBOARDING_WORKER_SECRET")', auth_source)
        self.assertNotIn('requireEnv("SUPABASE_SERVICE_ROLE_KEY")', auth_source)
        for name in ("provision-customer", "notification-worker"):
            segment = config_source.split(f"[functions.{name}]", 1)[1]
            self.assertIn("verify_jwt = false", segment.split("[functions.", 1)[0])

    def test_60_private_document_bucket_contract_is_exact(self):
        marker = "hirelens-onboarding-private"
        self.assertIn(marker, self.sql)
        config_source = (ROOT / "supabase" / "functions" / "_shared" /
                         "config.ts").read_text(encoding="utf-8")
        self.assertIn(marker, config_source)

    def test_61_initial_sync_is_a_durable_tenant_scoped_job(self):
        self.assertIn("create table if not exists public.integration_sync_jobs", self.sql)
        self.assertIn("integration_sync_jobs_org_integration_fkey", self.sql)
        self.assertIn("hirelens_claim_integration_sync_job", self.sql)
        self.assertIn("on conflict (integration_id, job_type) do nothing", self.sql)

    def test_62_provisioning_step_and_retry_contracts_match_python(self):
        self.assertIn("owner_user", provisioning.PROVISIONING_STEPS)
        self.assertNotIn("owner_invite", provisioning.PROVISIONING_STEPS)
        self.assertEqual(provisioning.MAX_PROVISIONING_ATTEMPTS, 5)
        self.assertIn("attempts >= 5", self.sql)
        # The logical worker step remains ``owner_user``. Migration 009 adds a
        # durable external-call guard around the Auth invite without changing
        # the resumable step list.
        self.assertIn("hirelens_reserve_owner_invite", self.sql_009)
        self.assertIn("hirelens_complete_owner_invite", self.sql_009)
        self.assertIn("owner_invite_outcome_unknown", self.sql_009)

    def test_63_vault_payload_and_name_are_tenant_scoped(self):
        self.assertIn("'refresh_token', p_refresh_token", self.sql)
        self.assertIn("'token_uri', 'https://oauth2.googleapis.com/token'", self.sql)
        self.assertIn("'hirelens/oauth/' || integration.organization_id::text", self.sql)

    def test_64_outbox_payload_is_lease_bound_and_pii_is_transient(self):
        self.assertIn("hirelens_notification_delivery_payload", self.sql)
        self.assertIn("p_lease_token_hash", self.sql)
        self.assertIn("safe_template_data, dedupe_key", self.sql)
        self.assertIn("'{}'::jsonb", self.sql)

    def test_65_oauth_query_result_cannot_fake_connected_ui(self):
        page = (ROOT / "dashboard" / "connect_email_page.py").read_text(
            encoding="utf-8")
        self.assertIn('outcome == "connected" and status in {"confirmation_required", "preferences_required"}', page)
        self.assertIn('if status == "confirmation_required"', page)
        self.assertIn('if status in {"preferences_required", "connected"}', page)
        self.assertIn("hirelens_update_gmail_sync_preferences", page)
        self.assertIn("account_confirmed_at", self.sql_009)
        self.assertIn("gmail_preferences_confirmed_at", self.sql_009)

    def test_66_moyasar_hosted_url_is_allowlisted(self):
        source = (ROOT / "supabase" / "functions" /
                  "onboarding-create-invoice" / "index.ts").read_text(
                      encoding="utf-8").lower()
        self.assertIn("moyasar.com", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
