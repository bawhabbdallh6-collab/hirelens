"""Offline contracts for the one-page Checkout introduced by migration 009.

The suite imports only pure domain modules and reads source files.  It never
starts Streamlit, performs HTTP, applies SQL, or talks to Supabase/Moyasar/Google.
"""
from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import local_demo  # noqa: E402
import onboarding  # noqa: E402
import onboarding_ai  # noqa: E402


PUBLIC_PAGE = ROOT / "dashboard" / "public_onboarding.py"
STATUS_PAGE = ROOT / "dashboard" / "onboarding_status.py"
CONNECT_PAGE = ROOT / "dashboard" / "connect_email_page.py"
CREATE_EDGE = ROOT / "supabase" / "functions" / "onboarding-create" / "index.ts"
CALLBACK_EDGE = ROOT / "supabase" / "functions" / "moyasar-callback" / "index.ts"
PROVISION_EDGE = ROOT / "supabase" / "functions" / "provision-customer" / "index.ts"
OAUTH_CALLBACK = ROOT / "supabase" / "functions" / "google-oauth-callback" / "index.ts"
SQL_009 = ROOT / "migrations" / "009_simplify_customer_checkout.sql"


def _valid_checkout(**overrides) -> dict:
    values = {
        "legal_name_ar": "شركة تجريبية",
        "owner_full_name": "مسؤول الحساب",
        "owner_email": "owner@example.sa",
        "owner_mobile_e164": "+966500000000",
        "commercial_registration_number": "1010000000",
        "accept_legal_documents": True,
        "authorized_signer_confirmed": True,
        "terms_version_seen": "2026.1",
        "privacy_version_seen": "2026.1",
        "dpa_version_seen": "2026.1",
    }
    values.update(overrides)
    return values


class SimplifiedCheckoutContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.public_page = PUBLIC_PAGE.read_text(encoding="utf-8")
        cls.status_page = STATUS_PAGE.read_text(encoding="utf-8")
        cls.connect_page = CONNECT_PAGE.read_text(encoding="utf-8")
        cls.create_edge = CREATE_EDGE.read_text(encoding="utf-8")
        cls.callback_edge = CALLBACK_EDGE.read_text(encoding="utf-8")
        cls.provision_edge = PROVISION_EDGE.read_text(encoding="utf-8")
        cls.oauth_callback = OAUTH_CALLBACK.read_text(encoding="utf-8")
        cls.sql_009 = SQL_009.read_text(encoding="utf-8").lower()

    def test_01_checkout_has_exactly_five_primary_data_fields(self):
        self.assertEqual(onboarding.CHECKOUT_PRIMARY_FIELDS, (
            "legal_name_ar", "owner_full_name", "owner_email",
            "owner_mobile_e164", "commercial_registration_number",
        ))
        for field in onboarding.CHECKOUT_PRIMARY_FIELDS:
            self.assertIn(f'"{field}"', self.public_page)

    def test_02_deferred_fields_have_no_checkout_widgets(self):
        for field in onboarding.CHECKOUT_DEFERRED_FIELDS:
            self.assertNotIn(f'"checkout_{field}"', self.public_page)
        self.assertNotIn("st.file_uploader", self.public_page)

    def test_03_enterprise_has_no_automatic_payment(self):
        self.assertIn("if not local_demo.plan_is_payable(plan):", self.public_page)
        enterprise = next(
            plan for plan in local_demo.demo_plans()
            if plan["code"] == "enterprise")
        self.assertFalse(local_demo.plan_is_payable(enterprise))

    def test_04_price_and_currency_are_server_catalogue_owned(self):
        self.assertIn("from public.billing_plans", self.sql_009)
        self.assertIn("selected_plan.price_halalas", self.sql_009)
        self.assertIn("selected_plan.currency", self.sql_009)
        self.assertNotIn('"amount":', self.create_edge)
        self.assertNotIn('"currency":', self.create_edge)

    def test_05_client_amount_currency_and_organization_are_rejected(self):
        for field in ("amount", "amount_halalas", "currency", "organization_id"):
            result = onboarding.validate_checkout_form(
                _valid_checkout(**{field: "untrusted"}))
            self.assertFalse(result["ok"], field)
            self.assertEqual(result["errors"][field],
                             "CLIENT_TRUST_FIELD_FORBIDDEN")

    def test_06_billing_email_falls_back_to_owner_email_on_server(self):
        result = onboarding.validate_checkout_form(_valid_checkout())
        self.assertTrue(result["ok"])
        self.assertIsNone(result["cleaned"]["billing_email"])
        self.assertIn("normalized_billing_email :=", self.sql_009)
        self.assertIn("normalized_owner_email", self.sql_009)

    def test_07_validation_error_preserves_other_widget_values(self):
        self.assertIn("clear_on_submit=False", self.public_page)
        for prefix in ("checkout_legal_name_ar", "checkout_owner_full_name",
                       "checkout_owner_email", "checkout_owner_mobile_e164",
                       "checkout_cr_number"):
            self.assertIn(prefix, self.public_page)
        result = onboarding.validate_checkout_form(
            _valid_checkout(owner_email="invalid"))
        self.assertEqual(result["cleaned"]["legal_name_ar"], "شركة تجريبية")
        self.assertIn("owner_email", result["errors"])

    def test_08_no_password_is_collected_before_payment(self):
        lowered = self.public_page.lower()
        self.assertNotIn("password", lowered)
        self.assertNotIn("type=\"password\"", lowered)

    def test_09_no_google_oauth_is_started_before_payment(self):
        lowered = self.public_page.lower()
        self.assertNotIn("start_google_oauth", lowered)
        self.assertNotIn("google-oauth-start", lowered)

    def test_10_no_cr_document_upload_exists_before_payment(self):
        self.assertNotIn("st.file_uploader", self.public_page)
        self.assertNotIn("validate_cr_document", self.public_page)
        self.assertIn("prepay_document_not_allowed", self.sql_009)

    def test_11_only_verified_payment_prepares_provisioning(self):
        self.assertIn("RPC.prepareProvisioning", self.callback_edge)
        self.assertIn('p_provider_status: verified ? "paid" : "unverified"',
                      self.callback_edge)
        self.assertIn("paid_invoice_proof_invalid", (
            ROOT / "migrations" / "007_add_self_service_onboarding.sql"
        ).read_text(encoding="utf-8").lower() + self.sql_009)

    def test_12_redirect_or_status_page_cannot_create_an_account(self):
        forbidden = ("inviteUserByEmail", "createUser", "activate_subscription",
                     "service_role", "materialize_customer_account")
        for value in forbidden:
            self.assertNotIn(value.lower(), self.status_page.lower())
        self.assertNotIn("onboarding_hosted_payment_url", self.status_page)
        self.assertNotIn("onboarding_hosted_payment_url", self.public_page)
        self.assertIn("onboarding_invoice_url_", self.status_page)
        self.assertIn("onboarding_invoice_url_", self.public_page)
        self.assertIn('st.session_state["show_login"] = True', self.status_page)

    def test_13_account_resources_are_idempotent(self):
        self.assertIn("hirelens_materialize_customer_account", self.sql_009)
        self.assertIn("on conflict", self.sql_009)
        self.assertIn("organization_id", self.sql_009)
        self.assertIn("hirelens_reserve_owner_invite", self.sql_009)

    def test_14_invite_and_notifications_are_exactly_once_or_reconciled(self):
        self.assertIn("RPC.reserveOwnerInvite", self.provision_edge)
        self.assertIn("RPC.completeOwnerInvite", self.provision_edge)
        self.assertIn("RPC.markOwnerInviteReconciliation",
                      self.provision_edge)
        self.assertIn("notification_outbox", self.sql_009)
        self.assertIn("reconciliation_required", self.sql_009)

    def test_15_gmail_identity_comes_from_google_not_checkout(self):
        self.assertNotIn("integration_email", self.public_page)
        self.assertIn("authorizedEmail", self.oauth_callback)
        self.assertIn("p_provider_email: authorizedEmail", self.oauth_callback)
        self.assertIn("provider_email", self.connect_page)
        self.assertIn("hirelens_prepare_gmail_integration", self.connect_page)
        self.assertIn("hirelens_my_gmail_integrations", self.connect_page)

    def test_16_ai_failure_is_non_blocking(self):
        class BrokenAdapter:
            def analyze_document(self, *_args, **_kwargs):
                raise RuntimeError("provider unavailable")

        result = onboarding_ai.review_document_optional(
            BrokenAdapter(), b"%PDF-1.7", mime_type="application/pdf",
            provided_fields={})
        self.assertEqual(result.provider_status, "warning")
        self.assertIn("AI_PROVIDER_UNAVAILABLE", result.warnings)

    def test_17_demo_module_has_no_backend_or_network_dependency(self):
        tree = ast.parse((ROOT / "src" / "local_demo.py").read_text(
            encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        self.assertTrue({"httpx", "requests", "supabase", "streamlit",
                         "onboarding"}.isdisjoint(imports))

    def test_18_production_rejects_demo_mode(self):
        with self.assertRaises(RuntimeError):
            local_demo.resolve_demo_mode("production", "true")

    def test_19_legacy_states_are_compatibility_only(self):
        self.assertIn("checkout_ready", self.sql_009)
        self.assertIn("old rpc signature", self.create_edge.lower())
        self.assertNotIn("verify_email(", self.public_page[:3900])

    def test_20_git_diff_check_is_clean(self):
        result = subprocess.run(
            ["git", "diff", "--check"], cwd=str(ROOT),
            capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_21_paid_provisioning_uses_reserved_entitlement_snapshot(self):
        for column in (
            "billing_interval_snapshot", "cv_limit_snapshot",
            "user_limit_snapshot", "entitlement_snapshot_captured_at",
        ):
            self.assertIn(column, self.sql_009)
        self.assertIn(
            "when reservation.billing_interval_snapshot = 'yearly'",
            self.sql_009)
        self.assertIn(
            "org_id, reservation.cv_limit_snapshot, "
            "reservation.user_limit_snapshot",
            self.sql_009)
        self.assertNotIn(
            "selected_plan.price_halalas <> invoice.amount_halalas",
            self.sql_009)
        self.assertIn("entitlement_snapshot_required", self.sql_009)

    def test_22_new_google_grant_resets_initial_sync_safely(self):
        finalize = self.sql_009.split(
            "create or replace function public."
            "hirelens_finalize_google_integration", 1)[1].split(
                "revoke all on function public."
                "hirelens_finalize_google_integration", 1)[0]
        self.assertLess(
            finalize.index("select * into sync_job"),
            finalize.index("select * into integration"))
        self.assertIn("elsif sync_job.status = 'processing'", finalize)
        self.assertIn("set status = 'queued'", finalize)
        self.assertIn("completed_at = null", finalize)
        self.assertIn("gmail_preferences_confirmed_at = null", finalize)
        self.assertNotIn(
            "on conflict (integration_id, job_type) do nothing", finalize)
        self.assertGreaterEqual(
            self.sql_009.count(
                "integration.token_refreshed_at > sync_job.locked_at"),
            2)
        self.assertGreaterEqual(
            self.sql_009.count("requeued_for_new_grant"), 2)
        self.assertIn("token_refreshed_at = clock_timestamp()", finalize)

    def test_23_existing_invoice_survives_catalogue_deactivation(self):
        reserve = self.sql_009.split(
            "create or replace function public."
            "hirelens_reserve_onboarding_invoice", 1)[1].split(
                "revoke all on function public."
                "hirelens_reserve_onboarding_invoice", 1)[0]
        existing_invoice = reserve.index(
            "if onboarding.payment_invoice_id is not null then")
        finalized_reservation = reserve.index(
            "if reservation.id is not null and reservation.status = "
            "'finalized' then")
        active_catalogue_guard = reserve.index("not selected_plan.is_active")
        self.assertLess(existing_invoice, active_catalogue_guard)
        self.assertLess(finalized_reservation, active_catalogue_guard)
        self.assertIn("where id = onboarding.plan_id;", reserve)

    def test_24_legacy_entitlement_quarantine_has_service_recovery(self):
        function_name = "hirelens_resolve_entitlement_reconciliation"
        self.assertIn(function_name, self.sql_009)
        recovery = self.sql_009.split(
            "create or replace function public." + function_name, 1)[1].split(
                "revoke all on function public." + function_name, 1)[0]
        self.assertIn("reservation.checkout_contract_version <> 7", recovery)
        self.assertIn("payment.status = 'paid'", recovery)
        self.assertIn("payment.amount_halalas = invoice.amount_halalas",
                      recovery)
        self.assertIn("checkout_contract_version = 9", recovery)
        self.assertIn("hirelens_prepare_customer_provisioning", recovery)
        self.assertIn(
            "old.last_error_code = 'entitlement_snapshot_required'",
            self.sql_009)
        grant_tail = self.sql_009.split(
            "grant execute on function public." + function_name, 1)[1]
        self.assertIn("to service_role", grant_tail[:160])
        self.assertNotIn("to authenticated", grant_tail[:160])


if __name__ == "__main__":
    unittest.main(verbosity=2)
