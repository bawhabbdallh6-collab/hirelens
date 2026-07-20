"""Recovery / concurrency tests (scenarios 5,6,7,8,9,18,19,20)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                  # noqa: E402
from control_plane import ProvisioningState as S   # noqa: E402
from supabase_management import FailureSpec        # noqa: E402


class RecoveryTests(unittest.TestCase):
    def test_05_create_project_fails_then_retry_succeeds(self):
        failures = {"create_project": FailureSpec("CREATE_FAILED", retryable=True, times=1)}
        db, reg, q, client, prov = H.build(failures=failures)
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        first = prov.run_job(job.id)
        self.assertEqual(first["status"], S.FAILED_RETRYABLE.value)
        self.assertNotIn("create_project", reg.completed_steps(job.id))
        # resume: the injected failure budget is spent, so it now completes
        prov.run_job(job.id)
        self.assertEqual(reg.get_job(job.id).current_state,
                         S.WAITING_FOR_EMAIL_CONNECTION.value)
        reg.close(); q.close()

    def test_06_migration_four_fails_then_resumes(self):
        # index 3 == the 4th migration
        failures = {"apply_migrations": FailureSpec(
            "MIGRATION_FAILED", retryable=True, times=1, migration_index=3)}
        db, reg, q, client, prov = H.build(failures=failures)
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        prov.run_job(job.id)
        self.assertNotIn("apply_migrations", reg.completed_steps(job.id))
        # 3 migrations already applied inside the client — resume continues them
        prov.run_job(job.id)
        self.assertIn("apply_migrations", reg.completed_steps(job.id))
        step = reg.get_step(job.id, "apply_migrations")
        self.assertEqual(step.safe_metadata["migrations_applied"], 7)
        reg.close(); q.close()

    def test_07_worker_restart_after_creating_admin(self):
        db = H.temp_db()
        _, reg1, q1, _c1, prov1 = H.build(db)
        job = prov1.enqueue(H.make_request(), payment_confirmed=True)
        # Run to the waiting pause, then a *fresh* worker process on the same DB
        # resumes and must not duplicate the admin (or anything else).
        prov1.run_job(job.id)
        admin_invites_before = [i for i in reg1.list_invitations(job.customer_id)
                                if i.role == "admin"]
        reg1.close(); q1.close()
        # New worker process on the same DB resumes; must not duplicate anything.
        _, reg2, q2, _c2, prov2 = H.build(db)
        prov2.run_job(job.id)
        admin_invites_after = [i for i in reg2.list_invitations(job.customer_id)
                               if i.role == "admin"]
        self.assertEqual(len(admin_invites_before), 1)
        self.assertEqual(len(admin_invites_after), 1)
        reg2.close(); q2.close()

    def test_08_09_no_duplicate_admin_or_user_invites_on_rerun(self):
        db, reg, q, client, prov = H.build()
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        prov.run_job(job.id)
        prov.run_job(job.id)  # re-run
        prov.run_job(job.id)  # re-run again
        invites = reg.list_invitations(job.customer_id)
        emails = [i.email for i in invites]
        self.assertEqual(len(emails), len(set(emails)))       # no duplicates
        self.assertEqual(sum(1 for i in invites if i.role == "admin"), 1)
        reg.close(); q.close()

    def test_18_safe_cleanup_only_deletes_incomplete(self):
        db, reg, q, client, prov = H.build()
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        prov.run_job(job.id)
        # incomplete (not active) → cleanup allowed
        self.assertEqual(prov.safe_cleanup(job.id)["status"], "deleted")
        # now activate a fresh one and confirm cleanup refuses
        job2 = prov.enqueue(
            H.make_request(payment_reference="PAY-ACT"), payment_confirmed=True)
        prov.run_job(job2.id)
        prov.confirm_email_connection(job2.id)
        client.mark_activated(
            reg.get_tenant_project(job2.customer_id).external_project_ref)
        self.assertEqual(prov.safe_cleanup(job2.id)["status"], "refused")
        reg.close(); q.close()

    def test_19_job_locking_prevents_double_claim(self):
        db = H.temp_db()
        _, reg, q0, _c, prov = H.build(db)
        prov.enqueue(H.make_request(), payment_confirmed=True)
        reg.close(); q0.close()
        # Two independent queue connections (simulating two workers).
        import provisioning_queue
        worker_a = provisioning_queue.ProvisioningQueue(db)
        worker_b = provisioning_queue.ProvisioningQueue(db)
        claim_a = worker_a.claim_next("worker-A")
        claim_b = worker_b.claim_next("worker-B")
        self.assertIsNotNone(claim_a)
        self.assertIsNone(claim_b)  # the only job is already locked by A
        worker_a.close(); worker_b.close()

    def test_20_dead_letter_after_max_attempts(self):
        db = H.temp_db()
        _, reg, q, _c, prov = H.build(db, max_attempts=3)
        job = prov.enqueue(H.make_request(), payment_confirmed=True)
        # Force attempts to the cap, then a claim must dead-letter to manual_review.
        reg.update_job(job.id, attempts=3)
        import provisioning_queue
        queue = provisioning_queue.ProvisioningQueue(db, max_attempts=3)
        claimed = queue.claim_next("worker-X")
        self.assertIsNone(claimed)
        self.assertEqual(reg.get_job(job.id).current_state, S.MANUAL_REVIEW.value)
        queue.close(); reg.close(); q.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
