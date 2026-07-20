"""Seat-limit enforcement for tenant invitations (pure logic).

Rules:
- The admin always counts as one seat and is always first in the invite list.
- Emails are compared after ``trim`` + ``lowercase``; duplicates collapse.
- No invitation may exceed the plan's ``seat_limit``.
- Never fabricate users to fill seats — only the emails actually provided are
  invited; the admin can invite the remainder later, within the limit.
"""
from __future__ import annotations

import control_plane as cp


# Base plan limits (aligned with billing plans). Enterprise is configurable.
PLAN_LIMITS: dict[str, dict[str, int]] = {
    "starter": {"seat_limit": 2, "cv_limit": 200},
    "business": {"seat_limit": 5, "cv_limit": 1000},
    "enterprise": {"seat_limit": 25, "cv_limit": 100000},  # configurable defaults
}


class SeatLimitError(RuntimeError):
    def __init__(self, code: str = "SEAT_LIMIT_EXCEEDED"):
        super().__init__(code)
        self.code = code


def plan_limits(plan_code: str, *, seat_limit: int | None = None,
                cv_limit: int | None = None) -> dict[str, int]:
    """Return {'seat_limit','cv_limit'} for a plan, with enterprise overrides."""
    base = dict(PLAN_LIMITS.get(str(plan_code or "").strip().lower(),
                                PLAN_LIMITS["starter"]))
    if str(plan_code or "").strip().lower() == "enterprise":
        if seat_limit is not None:
            base["seat_limit"] = int(seat_limit)
        if cv_limit is not None:
            base["cv_limit"] = int(cv_limit)
    return base


def dedupe_emails(emails) -> list[str]:
    """Normalize (trim+lowercase) and de-duplicate, preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for candidate in emails or []:
        email = cp.normalize_email(candidate)
        if email and email not in seen:
            seen.add(email)
            result.append(email)
    return result


def build_invite_list(admin_email: str, requested_emails, seat_limit: int
                      ) -> list[str]:
    """Return the ordered unique invite list (admin first) or raise.

    The admin occupies a seat. The total (admin + distinct requested) must not
    exceed ``seat_limit``. No padding, no fabricated addresses.
    """
    admin = cp.normalize_email(admin_email)
    if not cp.valid_email(admin):
        raise SeatLimitError("ADMIN_EMAIL_INVALID")
    ordered = dedupe_emails([admin, *(requested_emails or [])])
    for email in ordered:
        if not cp.valid_email(email):
            raise SeatLimitError("INVITE_EMAIL_INVALID")
    if len(ordered) > int(seat_limit):
        raise SeatLimitError("SEAT_LIMIT_EXCEEDED")
    return ordered


def remaining_seats(seat_limit: int, used: int) -> int:
    return max(0, int(seat_limit) - int(used))


def can_add_seat(seat_limit: int, current_used: int) -> bool:
    return int(current_used) < int(seat_limit)


__all__ = [
    "PLAN_LIMITS", "SeatLimitError", "plan_limits", "dedupe_emails",
    "build_invite_list", "remaining_seats", "can_add_seat",
]
