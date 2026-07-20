"""Payment / idempotency tests (scenarios 2, 3, 4)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                  # noqa: E402
import tenant_provisioner                          # noqa: E402


class PaymentIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.db, self.reg, self.q, self.client, self.prov = H.build()

    def tearDown(self):
        self.reg.close(); self.q.close()

    def test_02_unconfirmed_payment_rejected(self):
        request = H.make_request()
        with self.assertRaises(tenant_provisioner.PaymentNotConfirmedError):
            self.prov.enqueue(request, payment_confirmed=False)
        # nothing was created
        self.assertIsNone(
            self.reg.get_job_by_idempotency(f"provision:{request.payment_reference}"))

    def test_03_duplicate_webhook_ten_times_one_tenant(self):
        request = H.make_request(payment_reference="PAY-DUP-1")
        jobs = [self.prov.enqueue(request, payment_confirmed=True)
                for _ in range(10)]
        self.assertEqual(len({job.id for job in jobs}), 1)
        self.assertEqual(len({job.customer_id for job in jobs}), 1)
        # exactly one customer row exists for this payment reference
        subscription = self.reg.get_subscription_by_payment("PAY-DUP-1")
        self.assertEqual(
            self.reg.get_customer(subscription.customer_id).id, jobs[0].customer_id)

    def test_04_same_idempotency_key_ten_times_one_job(self):
        request = H.make_request(payment_reference="PAY-DUP-2")
        # even across fresh provisioner instances on the same DB
        job_ids = set()
        for _ in range(10):
            _, reg, q, _c, prov = H.build(self.db)
            job_ids.add(prov.enqueue(request, payment_confirmed=True).id)
            reg.close(); q.close()
        self.assertEqual(len(job_ids), 1)

    def test_05_invalid_request_rejected_before_creation(self):
        bad = H.make_request(admin_email="not-an-email",
                             payment_reference="PAY-BAD")
        with self.assertRaises(tenant_provisioner.ProvisioningValidationError):
            self.prov.enqueue(bad, payment_confirmed=True)
        self.assertIsNone(self.reg.get_job_by_idempotency("provision:PAY-BAD"))

    def test_06_different_payments_are_isolated(self):
        job_a = self.prov.enqueue(
            H.make_request(payment_reference="PAY-A"), payment_confirmed=True)
        job_b = self.prov.enqueue(
            H.make_request(payment_reference="PAY-B"), payment_confirmed=True)
        self.assertNotEqual(job_a.id, job_b.id)
        self.assertNotEqual(job_a.customer_id, job_b.customer_id)


if __name__ == "__main__":
    unittest.main(verbosity=1)
