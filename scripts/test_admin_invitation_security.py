"""Admin-invitation security tests (scenario 15 + password-never-delivered)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                  # noqa: E402
import control_plane as cp                         # noqa: E402
import tenant_secrets                              # noqa: E402


class AdminInvitationSecurityTests(unittest.TestCase):
    def setUp(self):
        self.db, self.reg, self.q, self.client, self.prov = H.build()

    def tearDown(self):
        self.reg.close(); self.q.close()

    def test_01_invitation_has_no_password_or_token(self):
        invitation = self.client.create_admin_invitation(
            "dryrun-ref", "admin@test.com")
        # No password field anywhere.
        tenant_secrets.assert_no_password_in(invitation)
        # The activation URL must NOT embed a real token.
        url = invitation["safe_activation_url"]
        self.assertIn("invitation_id=", url)
        self.assertNotIn("token=", url)
        self.assertNotIn("password", url.lower())

    def test_02_full_run_leaves_no_password_in_audit(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        self.prov.confirm_email_connection(job.id)
        events = self.reg.audit_events(job.customer_id)
        blob = json.dumps(events, ensure_ascii=False).lower()
        for marker in ("password", "temporary_password", "token", "secret",
                       "bearer", "gocspx-", "sbp_"):
            self.assertNotIn(marker, blob, marker)

    def test_03_audit_metadata_has_no_secret_shaped_fields(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        for event in self.reg.audit_events(job.customer_id):
            cp.assert_no_secret_fields(event["safe_metadata"])

    def test_04_step_metadata_stores_only_reference_ids(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        step = self.reg.get_step(job.id, "create_admin")
        self.assertIsNotNone(step.safe_metadata.get("admin_invitation_id"))
        cp.assert_no_secret_fields(step.safe_metadata)
        # invitation id is a short opaque ref, never a JWT/secret shape
        self.assertFalse(tenant_secrets.looks_like_secret_material(
            step.safe_metadata["admin_invitation_id"]))

    def test_05_secret_reference_rejects_real_material(self):
        # A vault reference must be an id, never secret material.
        with self.assertRaises(ValueError):
            tenant_secrets.SecretReference(
                vault_secret_id="sbp_" + "a" * 20)
        ok = tenant_secrets.SecretReference(
            vault_secret_id="11111111-1111-1111-1111-111111111111")
        self.assertIn("vault_secret_id", ok.safe_dict())


if __name__ == "__main__":
    unittest.main(verbosity=1)
