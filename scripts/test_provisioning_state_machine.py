"""State-machine transition tests (scenario 14 + resume logic)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import provisioning_state_machine as sm          # noqa: E402
from control_plane import ProvisioningState as S  # noqa: E402


class StateMachineTests(unittest.TestCase):
    def test_01_happy_path_transitions_allowed(self):
        chain = [S.PENDING_PAYMENT, S.PAYMENT_CONFIRMED, S.QUEUED,
                 *sm.HAPPY_PATH, S.WAITING_FOR_EMAIL_CONNECTION, S.ACTIVE]
        for current, nxt in zip(chain, chain[1:]):
            self.assertTrue(sm.can_transition(current, nxt),
                            f"{current}->{nxt} should be allowed")

    def test_02_illegal_transition_raises(self):
        with self.assertRaises(sm.IllegalTransitionError):
            sm.assert_transition(S.QUEUED, S.ACTIVE)          # skips the pipeline
        with self.assertRaises(sm.IllegalTransitionError):
            sm.assert_transition(S.ACTIVE, S.CREATING_PROJECT)
        with self.assertRaises(sm.IllegalTransitionError):
            sm.assert_transition(S.CANCELLED, S.QUEUED)

    def test_03_any_operational_state_can_fail_retryable(self):
        for state in sm.OPERATIONAL_STATES:
            self.assertTrue(sm.can_transition(state, S.FAILED_RETRYABLE))
            self.assertTrue(sm.can_transition(state, S.MANUAL_REVIEW))

    def test_04_failed_retryable_resumes_to_operational(self):
        for state in sm.OPERATIONAL_STATES:
            self.assertTrue(sm.can_transition(S.FAILED_RETRYABLE, state))
        # ...but never straight to active.
        self.assertFalse(sm.can_transition(S.FAILED_RETRYABLE, S.ACTIVE))

    def test_05_manual_review_is_reachable_and_recoverable(self):
        self.assertTrue(sm.can_transition(S.MANUAL_REVIEW, S.QUEUED))
        self.assertTrue(sm.can_transition(S.MANUAL_REVIEW, S.CANCELLED))

    def test_06_terminal_states(self):
        self.assertTrue(sm.is_terminal(S.ACTIVE))
        self.assertTrue(sm.is_terminal(S.CANCELLED))
        self.assertFalse(sm.is_terminal(S.WAITING_FOR_EMAIL_CONNECTION))

    def test_07_resume_target_picks_next_incomplete(self):
        done = [S.VALIDATING_REQUEST, S.CREATING_PROJECT, S.WAITING_FOR_PROJECT]
        self.assertEqual(sm.resume_target(done), S.APPLYING_MIGRATIONS)
        self.assertEqual(sm.resume_target([]), S.VALIDATING_REQUEST)
        self.assertEqual(sm.resume_target(list(sm.HAPPY_PATH)),
                         S.WAITING_FOR_EMAIL_CONNECTION)

    def test_08_active_lifecycle(self):
        self.assertTrue(sm.can_transition(S.ACTIVE, S.SUSPENDED))
        self.assertTrue(sm.can_transition(S.SUSPENDED, S.ACTIVE))
        self.assertFalse(sm.can_transition(S.ACTIVE, S.QUEUED))


if __name__ == "__main__":
    unittest.main(verbosity=1)
