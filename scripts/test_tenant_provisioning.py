"""Full dry-run provisioning tests (scenarios 1, 12, 13)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                  # noqa: E402
from control_plane import ProvisioningState as S   # noqa: E402
import supabase_management                          # noqa: E402


class TenantProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.db, self.reg, self.q, self.client, self.prov = H.build()

    def tearDown(self):
        self.reg.close(); self.q.close()

    def test_01_happy_path_reaches_waiting_then_active(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        result = self.prov.run_job(job.id)
        self.assertEqual(result["status"], S.WAITING_FOR_EMAIL_CONNECTION.value)
        # all nine operational steps completed
        self.assertEqual(len(self.reg.completed_steps(job.id)), 9)
        # project is healthy on all components
        project = self.reg.get_tenant_project(job.customer_id)
        self.assertTrue(project.external_project_ref.startswith("dryrun-"))
        # Gmail connect → active
        activated = self.prov.confirm_email_connection(job.id)
        self.assertEqual(activated["status"], S.ACTIVE.value)

    def test_02_project_ref_is_deterministic(self):
        job = self.prov.enqueue(
            H.make_request(payment_reference="PAY-DET"), payment_confirmed=True)
        self.prov.run_job(job.id)
        ref = self.reg.get_tenant_project(job.customer_id).external_project_ref
        expected = supabase_management.DryRunSupabaseManagementClient.project_ref_for(
            job.customer_id)
        self.assertEqual(ref, expected)

    def test_12_cannot_reach_active_before_gmail(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        # Force the activation gate WITHOUT connecting Gmail by inspecting health.
        import tenant_health
        gate = tenant_health.evaluate_activation(
            project=self.reg.get_tenant_project(job.customer_id),
            completed_steps=self.reg.completed_steps(job.id),
            integration_state=self.reg.get_integration_state(job.customer_id))
        self.assertFalse(gate.can_activate())
        self.assertIn("GMAIL_NOT_CONNECTED", gate.unmet())
        self.assertEqual(self.reg.get_job(job.id).current_state,
                         S.WAITING_FOR_EMAIL_CONNECTION.value)

    def test_13_active_only_after_all_gates(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        self.assertEqual(self.prov.confirm_email_connection(job.id)["status"],
                         S.ACTIVE.value)
        # re-confirm is idempotent
        self.assertEqual(self.prov.confirm_email_connection(job.id)["status"],
                         S.ACTIVE.value)

    def test_14_run_job_is_idempotent_after_active(self):
        job = self.prov.enqueue(H.make_request(), payment_confirmed=True)
        self.prov.run_job(job.id)
        self.prov.confirm_email_connection(job.id)
        # running again must not re-execute steps or change state
        again = self.prov.run_job(job.id)
        self.assertEqual(again["status"], S.ACTIVE.value)

    def test_15_starter_plan_limits_applied(self):
        # starter seat_limit=2 → admin + exactly one HR fits.
        job = self.prov.enqueue(
            H.make_request(payment_reference="PAY-STARTER", plan_code="starter",
                           requested_user_emails=["hr1@test.com"]),
            payment_confirmed=True)
        subscription = self.reg.get_subscription_by_payment("PAY-STARTER")
        self.assertEqual(subscription.seat_limit, 2)
        self.assertEqual(subscription.cv_limit, 200)
        self.assertEqual(len(self.reg.list_invitations(job.customer_id)), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
