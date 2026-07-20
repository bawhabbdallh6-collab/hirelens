"""Offline tests for the simplified local checkout and profile completion.

Pure/in-memory only: no Streamlit runtime, Supabase, Moyasar, Google, or AI.
UI contracts are checked statically so importing a Streamlit page is not
required for this suite.
"""
from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import local_demo  # noqa: E402


def _checkout_values(**overrides) -> dict:
    values = {
        "legal_name_ar": "شركة تجريبية",
        "owner_full_name": "مسؤول الحساب",
        "owner_email": "owner@demo.example",
        "owner_mobile_e164": "+966500000000",
        "commercial_registration_number": "1010000000",
        "accept_legal_documents": True,
        "authorized_signer_confirmed": True,
    }
    values.update(overrides)
    return values


def _started_state() -> dict:
    state: dict = {}
    local_demo.start_demo_checkout(
        state, plan_code="starter", checkout_values=_checkout_values())
    return state


class DemoCatalogueTests(unittest.TestCase):
    def test_01_catalogue_is_local_and_complete(self):
        plans = local_demo.demo_plans()
        by_code = {plan["code"]: plan for plan in plans}
        self.assertEqual(set(by_code), {"starter", "business", "enterprise"})
        self.assertEqual(by_code["starter"]["price_halalas"], 120000)
        self.assertEqual(by_code["business"]["price_halalas"], 250000)
        self.assertIsNone(by_code["enterprise"]["price_halalas"])

    def test_02_enterprise_is_never_payable(self):
        by_code = {plan["code"]: plan for plan in local_demo.demo_plans()}
        self.assertFalse(local_demo.plan_is_payable(by_code["enterprise"]))
        self.assertTrue(local_demo.plan_is_payable(by_code["starter"]))
        self.assertTrue(local_demo.plan_is_payable(by_code["business"]))
        with self.assertRaisesRegex(RuntimeError, "DEMO_PLAN_NOT_PAYABLE"):
            local_demo.start_demo_checkout(
                {}, plan_code="enterprise", checkout_values=_checkout_values())

    def test_03_price_and_currency_come_from_internal_catalogue(self):
        journey = local_demo.start_demo_checkout(
            {}, plan_code="business", checkout_values=_checkout_values())
        self.assertEqual(journey["price_halalas"], 250000)
        self.assertEqual(journey["currency"], "SAR")

    def test_04_amount_currency_and_organization_are_rejected(self):
        for forbidden in ("amount", "amount_halalas", "currency", "organization_id"):
            with self.subTest(forbidden=forbidden):
                with self.assertRaisesRegex(
                        RuntimeError, "DEMO_CHECKOUT_FIELD_FORBIDDEN"):
                    local_demo.start_demo_checkout(
                        {}, plan_code="starter",
                        checkout_values=_checkout_values(**{forbidden: "attacker"}))

    def test_05_module_has_no_backend_or_network_import(self):
        tree = ast.parse((ROOT / "src" / "local_demo.py").read_text(
            encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in ("httpx", "requests", "supabase", "moyasar_client",
                          "billing", "onboarding", "urllib", "streamlit"):
            self.assertNotIn(forbidden, imported)


class SimplifiedCheckoutTests(unittest.TestCase):
    def test_06_checkout_accepts_only_short_form_fields(self):
        expected = {
            "legal_name_ar", "owner_full_name", "owner_email",
            "owner_mobile_e164", "commercial_registration_number",
            "accept_legal_documents", "authorized_signer_confirmed",
            "vat_number", "billing_email", "promo_code",
        }
        self.assertEqual(local_demo.DEMO_CHECKOUT_FIELDS, expected)

    def test_07_deferred_fields_are_rejected_before_payment(self):
        for field in local_demo.DEMO_DEFERRED_PROFILE_FIELDS:
            with self.subTest(field=field):
                with self.assertRaisesRegex(
                        RuntimeError, "DEMO_CHECKOUT_FIELD_FORBIDDEN"):
                    local_demo.start_demo_checkout(
                        {}, plan_code="starter",
                        checkout_values=_checkout_values(**{field: "deferred"}))

    def test_08_password_gmail_and_cr_upload_are_rejected_at_checkout(self):
        for field in ("password", "integration_provider", "integration_email",
                      "inbox_label", "historical_import_days", "cr_document"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(
                        RuntimeError, "DEMO_CHECKOUT_FIELD_FORBIDDEN"):
                    local_demo.start_demo_checkout(
                        {}, plan_code="starter",
                        checkout_values=_checkout_values(**{field: "forbidden"}))

    def test_09_billing_email_defaults_to_owner_email(self):
        journey = local_demo.start_demo_checkout(
            {}, plan_code="starter", checkout_values=_checkout_values())
        self.assertEqual(
            journey["checkout"]["billing_email"],
            journey["checkout"]["owner_email"])

    def test_10_explicit_billing_email_is_normalized(self):
        journey = local_demo.start_demo_checkout(
            {}, plan_code="starter",
            checkout_values=_checkout_values(
                billing_email="  BILLING@DEMO.EXAMPLE  "))
        self.assertEqual(
            journey["checkout"]["billing_email"], "billing@demo.example")

    def test_11_checkout_reference_and_status_proof_stay_in_passed_state(self):
        state = _started_state()
        journey = state[local_demo.DEMO_JOURNEY_STATE_KEY]
        self.assertTrue(journey["reference"].startswith("DEMO-"))
        self.assertTrue(journey["status_token"].startswith("DEMO-STATUS-"))
        self.assertIsNone(local_demo.demo_journey({}))

    def test_12_promo_code_never_changes_catalogue_price(self):
        journey = local_demo.start_demo_checkout(
            {}, plan_code="starter",
            checkout_values=_checkout_values(promo_code="FREE-FOREVER"))
        self.assertEqual(journey["price_halalas"], 120000)

    def test_12b_invalid_or_unaccepted_checkout_is_rejected(self):
        for override in (
            {"owner_email": "invalid"},
            {"owner_mobile_e164": "0500000000"},
            {"commercial_registration_number": "12"},
            {"accept_legal_documents": False},
            {"authorized_signer_confirmed": False},
        ):
            with self.subTest(override=tuple(override)):
                with self.assertRaisesRegex(RuntimeError,
                                            "DEMO_CHECKOUT_INVALID"):
                    local_demo.start_demo_checkout(
                        {}, plan_code="starter",
                        checkout_values=_checkout_values(**override))


class SimulatedPostPaymentJourneyTests(unittest.TestCase):
    def test_13_payment_requires_started_checkout(self):
        with self.assertRaisesRegex(RuntimeError, "DEMO_JOURNEY_NOT_STARTED"):
            local_demo.simulate_successful_payment({})

    def test_14_payment_simulates_account_and_invite_once_idempotently(self):
        state = _started_state()
        first = local_demo.simulate_successful_payment(state)
        reference = first["reference"]
        second = local_demo.simulate_successful_payment(state)
        self.assertIs(first, second)
        self.assertEqual(second["reference"], reference)
        self.assertTrue(second["paid"])
        self.assertTrue(second["account_created"])
        self.assertTrue(second["activation_invite_sent"])
        self.assertEqual(second["stage"], "account_created")

    def test_15_gmail_cannot_be_connected_before_account_creation(self):
        with self.assertRaisesRegex(RuntimeError, "DEMO_ACCOUNT_NOT_READY"):
            local_demo.simulate_gmail_connection(_started_state())

    def test_16_gmail_email_comes_from_oauth_simulation_not_checkout(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        journey = local_demo.simulate_gmail_connection(
            state, oauth_provider_email="CAREERS@GOOGLE.EXAMPLE")
        self.assertEqual(
            journey["gmail_provider_email"], "careers@google.example")
        self.assertNotIn("integration_email", journey["checkout"])

    def test_17_gmail_simulation_is_idempotent(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        first = local_demo.simulate_gmail_connection(
            state, oauth_provider_email="first@google.example")
        second = local_demo.simulate_gmail_connection(
            state, oauth_provider_email="second@google.example")
        self.assertIs(first, second)
        self.assertEqual(second["gmail_provider_email"], "first@google.example")

    def test_18_profile_completion_is_optional_and_local(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        journey = local_demo.complete_demo_company_profile(
            state, values={"legal_name_en": "Demo Company", "city": "Riyadh"})
        self.assertEqual(journey["profile_status"], "completed")
        self.assertEqual(journey["company_profile"]["city"], "Riyadh")

    def test_19_profile_may_be_skipped_without_disabling_account(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        journey = local_demo.skip_demo_company_profile(state)
        self.assertEqual(journey["profile_status"], "skipped")
        self.assertTrue(journey["account_created"])

    def test_20_demo_document_stores_metadata_never_bytes(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        journey = local_demo.complete_demo_company_profile(
            state, values={}, document_metadata={
                "extension": "pdf", "sha256": "a" * 64,
                "size_bytes": 42, "data": b"private document",
                "file_name": "company.pdf",
            })
        self.assertEqual(set(journey["cr_document"]), {
            "extension", "sha256", "size_bytes"})
        self.assertNotIn("data", journey["cr_document"])

    def test_21_unknown_profile_field_is_rejected(self):
        state = _started_state()
        local_demo.simulate_successful_payment(state)
        with self.assertRaisesRegex(RuntimeError, "DEMO_PROFILE_FIELD_FORBIDDEN"):
            local_demo.complete_demo_company_profile(
                state, values={"role": "owner"})

    def test_22_progress_matches_the_new_journey(self):
        state = _started_state()
        before = local_demo.demo_progress(local_demo.demo_journey(state))
        self.assertTrue(before[0]["done"])
        self.assertTrue(before[1]["current"])
        local_demo.simulate_successful_payment(state)
        after_payment = local_demo.demo_progress(local_demo.demo_journey(state))
        self.assertTrue(all(row["done"] for row in after_payment[:3]))
        self.assertTrue(after_payment[3]["current"])
        local_demo.simulate_gmail_connection(state)
        after_gmail = local_demo.demo_progress(local_demo.demo_journey(state))
        self.assertTrue(after_gmail[4]["current"])
        local_demo.skip_demo_company_profile(state)
        self.assertTrue(all(
            row["done"] for row in local_demo.demo_progress(
                local_demo.demo_journey(state))))


class ProductionGuardTests(unittest.TestCase):
    def test_23_production_with_demo_enabled_raises(self):
        for raw in ("true", "1", "yes", "on", True):
            with self.assertRaises(RuntimeError):
                local_demo.resolve_demo_mode("production", raw)

    def test_24_production_with_demo_disabled_is_fine(self):
        self.assertFalse(local_demo.resolve_demo_mode("production", "false"))
        self.assertFalse(local_demo.resolve_demo_mode("production", ""))
        self.assertTrue(local_demo.resolve_demo_mode("development", "true"))

    def test_25_config_and_env_example_expose_guarded_flag(self):
        config_text = (ROOT / "src" / "config.py").read_text(encoding="utf-8")
        env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("LOCAL_CUSTOMER_DEMO_MODE", config_text)
        self.assertIn('APP_ENV == "production"', config_text)
        self.assertIn("LOCAL_CUSTOMER_DEMO_MODE=", env_example)


class CompanyProfilePageContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = (ROOT / "dashboard" / "complete_company_profile.py").read_text(
            encoding="utf-8")

    def test_26_page_contains_all_deferred_fields(self):
        for field in local_demo.DEMO_DEFERRED_PROFILE_FIELDS:
            self.assertIn(f'"{field}"', self.page)

    def test_27_default_write_is_authenticated_rpc(self):
        self.assertIn("hirelens_complete_company_profile", self.page)
        self.assertIn('"p_organization_id"', self.page)
        self.assertIn('"p_profile"', self.page)
        self.assertIn("user_client.rpc", self.page)
        self.assertNotIn("SUPABASE_SERVICE_KEY", self.page)
        self.assertIn('status not in {"completed", "updated"}', self.page)
        self.assertIn("COMPANY_PROFILE_SAVE_FAILED", self.page)

    def test_28_upload_is_local_validation_plus_injected_callback(self):
        self.assertIn("validate_cr_document", self.page)
        self.assertIn("upload_callback", self.page)
        for extension in ('"pdf"', '"jpg"', '"jpeg"', '"png"'):
            self.assertIn(extension, self.page)

    def test_29_ai_is_suggestion_only_and_failure_non_blocking(self):
        self.assertIn("safe_ai_suggestions", self.page)
        self.assertIn("ليست تحققًا حكوميًا", self.page)
        self.assertIn("الحساب المدفوع لن يتأثر", self.page)
        self.assertIn("except Exception", self.page)

    def test_30_page_has_no_password_or_gmail_collection(self):
        self.assertNotIn("st.password", self.page)
        self.assertNotIn("integration_email", self.page)
        self.assertNotIn("start_google_oauth", self.page)


if __name__ == "__main__":
    unittest.main(verbosity=1)
