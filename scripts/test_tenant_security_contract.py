"""Security-contract tests (scenarios 16, 17 + real-disabled + migration RLS)."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

ROOT = Path(__file__).resolve().parent.parent

import provisioning_harness as H                  # noqa: E402
import supabase_management as mgmt                 # noqa: E402
import tenant_secrets                              # noqa: E402


class RealClientDisabledTests(unittest.TestCase):
    def test_17_real_client_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ENABLE_REAL_TENANT_PROVISIONING", None)
            with self.assertRaises(mgmt.RealProvisioningDisabledError):
                mgmt.RealSupabaseManagementClient()
            self.assertFalse(mgmt.real_provisioning_enabled())

    def test_02_real_client_even_when_enabled_is_not_implemented(self):
        with patch.dict(os.environ, {"ENABLE_REAL_TENANT_PROVISIONING": "true"}):
            client = mgmt.RealSupabaseManagementClient()
            with self.assertRaises(NotImplementedError):
                client.create_project("c", "n", "r")

    def test_03_default_factory_is_dry_run(self):
        client = mgmt.build_management_client()
        self.assertIsInstance(client, mgmt.DryRunSupabaseManagementClient)


class SecretHygieneTests(unittest.TestCase):
    def test_16_management_events_contain_no_secrets(self):
        db, reg, q, client, prov = H.build()
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        prov.run_job(job.id)
        prov.confirm_email_connection(job.id)
        blob = "\n".join(client.events).lower()
        for marker in ("password", "token", "secret", "bearer", "sbp_",
                       "gocspx-", "authorization"):
            self.assertNotIn(marker, blob, marker)
        reg.close(); q.close()

    def test_04_redact_mapping_scrubs_secret_shapes(self):
        dirty = {
            "access_token": "eyJabc.def.ghi",
            "note": "sbp_" + "a" * 20,
            "nested": {"client_secret": "GOCSPX-abcdefghij"},
            "safe": "ok-value",
        }
        cleaned = tenant_secrets.redact_mapping(dirty)
        self.assertEqual(cleaned["access_token"], "[REDACTED]")
        self.assertEqual(cleaned["note"], "[REDACTED]")
        self.assertEqual(cleaned["nested"]["client_secret"], "[REDACTED]")
        self.assertEqual(cleaned["safe"], "ok-value")

    def test_05_looks_like_secret_material_detection(self):
        realistic_jwt = "eyJ" + "a" * 20 + "." + "b" * 12 + "." + "c" * 12
        self.assertTrue(tenant_secrets.looks_like_secret_material(realistic_jwt))
        self.assertTrue(tenant_secrets.looks_like_secret_material("sbp_" + "x" * 20))
        self.assertTrue(tenant_secrets.looks_like_secret_material("GOCSPX-abcdefghij"))
        # UUID / hex digest are safe references, not material
        self.assertFalse(tenant_secrets.looks_like_secret_material(
            "11111111-1111-1111-1111-111111111111"))
        self.assertFalse(tenant_secrets.looks_like_secret_material("careers@x.com"))


class MigrationSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = "\n".join(
            (ROOT / "migrations" / name).read_text(encoding="utf-8").lower()
            for name in (
                "010_create_control_plane.sql", "011_create_provisioning_jobs.sql",
                "012_create_tenant_registry.sql", "013_create_seat_limits.sql",
                "014_create_audit_events.sql", "015_security_baseline.sql",
                "016_performance_indexes.sql"))

    def test_06_rls_enabled_on_control_plane_tables(self):
        for table in ("cp_customers", "cp_subscriptions", "cp_provisioning_jobs",
                      "cp_provisioning_steps", "cp_tenant_projects",
                      "cp_seat_invitations", "cp_audit_events"):
            self.assertIn(
                f"alter table public.{table} enable row level security", self.sql,
                table)

    def test_07_explicit_policies_and_no_using_true(self):
        self.assertIn("create policy", self.sql)
        # No permissive USING (true) for end users anywhere.
        self.assertNotIn("using (true)", self.sql)
        # explicit deny for browser-facing roles
        self.assertIn("to anon, authenticated", self.sql)

    def test_08_idempotency_and_seat_unique_constraints(self):
        self.assertIn("unique (payment_reference)", self.sql)
        self.assertIn("unique (idempotency_key)", self.sql)
        self.assertIn("unique (tenant_id, email)", self.sql)
        self.assertIn("unique (job_id, step_name)", self.sql)

    def test_09_foreign_key_indexes_present(self):
        for index in ("ix_cp_jobs_customer_fk", "ix_cp_steps_job_fk",
                      "ix_cp_seat_tenant_fk", "ix_cp_audit_customer_fk"):
            self.assertIn(index, self.sql, index)

    def test_10_security_definer_functions_have_empty_search_path(self):
        definer = self.sql.count("security definer")
        empty_path = self.sql.count("set search_path = ''")
        self.assertGreaterEqual(definer, 1)
        self.assertGreaterEqual(empty_path, definer)

    def test_11_audit_metadata_secret_guard_defined(self):
        self.assertIn("cp_is_safe_metadata", self.sql)
        self.assertIn("(token|secret|password", self.sql)

    def test_12_no_real_secrets_in_migrations(self):
        import re
        # Real secret VALUES (prefix + material), not the audit guard's regex
        # patterns (e.g. bare ``gocspx-`` / ``sbp_[`` inside cp_is_safe_metadata).
        for pattern in (r"sk_live_[a-z0-9]{8}", r"sk_test_[a-z0-9]{8}",
                        r"gocspx-[a-z0-9]{6}", r"sbp_[a-z0-9]{16}",
                        r"-----begin (?:rsa |ec )?private key"):
            self.assertIsNone(re.search(pattern, self.sql), pattern)


if __name__ == "__main__":
    unittest.main(verbosity=1)
