"""Deterministic provisioning state machine.

Only explicitly-allowed transitions are permitted; anything else raises
:class:`IllegalTransitionError`. Any operational state may drop to
``failed_retryable`` (transient error) or ``manual_review`` (fatal error).
``failed_retryable`` may resume back to any operational state (the last safe
step). This module is pure — no I/O, no time, no persistence.
"""
from __future__ import annotations

from control_plane import ProvisioningState as S


class IllegalTransitionError(RuntimeError):
    """A state transition that the machine forbids."""

    def __init__(self, current: str, target: str):
        self.current = str(current)
        self.target = str(target)
        super().__init__(f"ILLEGAL_TRANSITION:{self.current}->{self.target}")


# The ordered "happy path" of operational states the worker drives through.
HAPPY_PATH: tuple[S, ...] = (
    S.VALIDATING_REQUEST,
    S.CREATING_PROJECT,
    S.WAITING_FOR_PROJECT,
    S.APPLYING_MIGRATIONS,
    S.CONFIGURING_STORAGE,
    S.CONFIGURING_SECURITY,
    S.DEPLOYING_FUNCTIONS,
    S.CREATING_ADMIN,
    S.SENDING_USER_INVITES,
)

# States a worker actively executes (eligible to fail → retryable/manual_review,
# and eligible as a resume target from failed_retryable).
OPERATIONAL_STATES: frozenset[S] = frozenset(HAPPY_PATH) | {
    S.WAITING_FOR_EMAIL_CONNECTION,
}

# Terminal states — no outgoing transitions except explicit admin actions below.
TERMINAL_STATES: frozenset[S] = frozenset({S.ACTIVE, S.CANCELLED})


def _build_transitions() -> dict[S, frozenset[S]]:
    transitions: dict[S, set[S]] = {state: set() for state in S}

    # Pre-flight
    transitions[S.PENDING_PAYMENT] |= {S.PAYMENT_CONFIRMED, S.CANCELLED}
    transitions[S.PAYMENT_CONFIRMED] |= {S.QUEUED, S.CANCELLED}
    transitions[S.QUEUED] |= {S.VALIDATING_REQUEST, S.CANCELLED, S.FAILED_RETRYABLE}

    # Linear happy path
    ordered = list(HAPPY_PATH)
    for current, nxt in zip(ordered, ordered[1:]):
        transitions[current].add(nxt)
    transitions[S.SENDING_USER_INVITES].add(S.WAITING_FOR_EMAIL_CONNECTION)
    transitions[S.WAITING_FOR_EMAIL_CONNECTION].add(S.ACTIVE)

    # Every operational state can drop to failure paths.
    for state in OPERATIONAL_STATES:
        transitions[state] |= {S.FAILED_RETRYABLE, S.MANUAL_REVIEW, S.CANCELLED}

    # failed_retryable resumes to the last safe operational state, or escalates.
    transitions[S.FAILED_RETRYABLE] |= set(OPERATIONAL_STATES) | {
        S.MANUAL_REVIEW, S.CANCELLED,
    }

    # manual_review is a human gate: re-queue after fix, or cancel.
    transitions[S.MANUAL_REVIEW] |= {S.QUEUED, S.CANCELLED,
                                     *OPERATIONAL_STATES}

    # Lifecycle after active.
    transitions[S.ACTIVE] |= {S.SUSPENDED, S.CANCELLED}
    transitions[S.SUSPENDED] |= {S.ACTIVE, S.CANCELLED}

    return {state: frozenset(targets) for state, targets in transitions.items()}


ALLOWED_TRANSITIONS: dict[S, frozenset[S]] = _build_transitions()


def _coerce(value) -> S:
    if isinstance(value, S):
        return value
    return S(str(value))


def can_transition(current, target) -> bool:
    try:
        return _coerce(target) in ALLOWED_TRANSITIONS[_coerce(current)]
    except (ValueError, KeyError):
        return False


def assert_transition(current, target) -> S:
    """Return the validated target state or raise :class:`IllegalTransitionError`."""
    try:
        current_state = _coerce(current)
        target_state = _coerce(target)
    except ValueError:
        raise IllegalTransitionError(current, target) from None
    if target_state not in ALLOWED_TRANSITIONS[current_state]:
        raise IllegalTransitionError(current_state.value, target_state.value)
    return target_state


def is_terminal(state) -> bool:
    try:
        return _coerce(state) in TERMINAL_STATES
    except ValueError:
        return False


def resume_target(completed_states: list) -> S:
    """Given the operational states already completed, return the next one.

    Used after ``failed_retryable`` to resume from the last safe step without
    repeating completed work.
    """
    done = {_coerce(s) for s in completed_states if _coerce(s) in HAPPY_PATH}
    for state in HAPPY_PATH:
        if state not in done:
            return state
    return S.WAITING_FOR_EMAIL_CONNECTION


__all__ = [
    "IllegalTransitionError", "HAPPY_PATH", "OPERATIONAL_STATES",
    "TERMINAL_STATES", "ALLOWED_TRANSITIONS", "can_transition",
    "assert_transition", "is_terminal", "resume_target",
]
