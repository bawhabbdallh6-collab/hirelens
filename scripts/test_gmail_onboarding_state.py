"""Gmail onboarding state tests (scenarios 12, 13 + integration lifecycle)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                          # noqa: E402
from control_plane import (ProvisioningState as S,        # noqa: E402
                           IntegrationConnectionState as I)
import tenant_health                                       # noqa: E402


class GmailOnboardingStateTests(unittest.TestCase):
    def setUp(self):
        self.db, self.reg, self.q, self.client, self.prov = H.build()

    def tearDown(self):
        self.reg.close(); self.q.close()

    def test_01_pauses_at_waiting_for_email_connection(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        self.assertEqual(self.reg.get_job(job.id).current_state,
                         S.WAITING_FOR_EMAIL_CONNECTION.value)
        self.assertEqual(self.reg.get_integration_state(job.customer_id),
                         I.AUTHORIZATION_PENDING.value)

    def test_02_confirm_gmail_moves_to_active(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        self.assertEqual(self.prov.confirm_email_connection(job.id)["status"],
                         S.ACTIVE.value)
        self.assertEqual(self.reg.get_integration_state(job.customer_id),
                         I.CONNECTED.value)

    def test_03_activation_gate_is_conjunctive(self):
        # Missing any single signal must block activation (fail closed).
        base = dict(project_healthy=True, migrations_applied=True,
                    security_configured=True, admin_invitation_created=True,
                    gmail_connected=True)
        self.assertTrue(tenant_health.ActivationGate(**base).can_activate())
        for key in base:
            broken = dict(base)
            broken[key] = False
            self.assertFalse(tenant_health.ActivationGate(**broken).can_activate(),
                             f"{key}=False must block activation")

    def test_04_confirm_before_ready_is_rejected(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        # Job still QUEUED (run_job not called) → confirm must not activate.
        result = self.prov.confirm_email_connection(job.id)
        self.assertEqual(result["status"], "not_ready")
        self.assertNotEqual(self.reg.get_job(job.id).current_state, S.ACTIVE.value)


if __name__ == "__main__":
    unittest.main(verbosity=1)
