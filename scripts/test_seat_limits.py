"""Seat-limit tests (scenarios 10, 11)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_harness as H                  # noqa: E402
import seat_enforcement                            # noqa: E402
import tenant_provisioner                          # noqa: E402


class SeatEnforcementUnitTests(unittest.TestCase):
    def test_01_admin_counts_and_is_first(self):
        invites = seat_enforcement.build_invite_list(
            "Admin@Test.com", ["hr@test.com"], seat_limit=5)
        self.assertEqual(invites[0], "admin@test.com")
        self.assertEqual(invites, ["admin@test.com", "hr@test.com"])

    def test_02_case_and_whitespace_dedup(self):
        invites = seat_enforcement.build_invite_list(
            "admin@test.com",
            [" HR1@Test.com ", "hr1@test.com", "HR1@TEST.COM", "hr2@test.com"],
            seat_limit=5)
        self.assertEqual(invites, ["admin@test.com", "hr1@test.com", "hr2@test.com"])

    def test_03_over_limit_rejected(self):
        with self.assertRaises(seat_enforcement.SeatLimitError) as ctx:
            seat_enforcement.build_invite_list(
                "admin@test.com",
                ["a@x.com", "b@x.com"], seat_limit=2)  # admin+2 = 3 > 2
        self.assertEqual(ctx.exception.code, "SEAT_LIMIT_EXCEEDED")

    def test_04_no_fabricated_users(self):
        # Only the provided emails are invited; seats are not padded.
        invites = seat_enforcement.build_invite_list(
            "admin@test.com", [], seat_limit=5)
        self.assertEqual(invites, ["admin@test.com"])

    def test_05_plan_limits_and_enterprise_override(self):
        self.assertEqual(seat_enforcement.plan_limits("starter")["seat_limit"], 2)
        self.assertEqual(seat_enforcement.plan_limits("business")["seat_limit"], 5)
        override = seat_enforcement.plan_limits(
            "enterprise", seat_limit=50, cv_limit=50000)
        self.assertEqual(override["seat_limit"], 50)
        self.assertEqual(override["cv_limit"], 50000)


class SeatEnforcementIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.db, self.reg, self.q, self.client, self.prov = H.build()

    def tearDown(self):
        self.reg.close(); self.q.close()

    def test_10_enqueue_over_seat_limit_rejected(self):
        request = H.make_request(
            plan_code="starter",  # seat_limit=2
            requested_user_emails=["a@x.com", "b@x.com", "c@x.com"])
        with self.assertRaises(seat_enforcement.SeatLimitError):
            self.prov.enqueue(request, payment_confirmed=True)

    def test_11_duplicate_email_different_case_collapses(self):
        request = H.make_request(
            plan_code="business",
            requested_user_emails=["HR@Test.com", "hr@test.com", " hr@test.com "])
        job = self.prov.enqueue(request, payment_confirmed=True)
        emails = [i.email for i in self.reg.list_invitations(job.customer_id)]
        self.assertEqual(sorted(emails), ["admin@test.com", "hr@test.com"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
