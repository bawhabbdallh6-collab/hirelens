"""Deterministic provisioning state helpers (no network and no credentials).

The deployed worker is an Edge Function.  This module mirrors its invariants so
they can be unit-tested offline and reused by an alternative trusted worker.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any


MAX_PROVISIONING_ATTEMPTS = 5
LOCK_TTL_MINUTES = 5
PROVISIONING_STEPS = (
    "organization", "profile", "owner_user", "membership",
    "subscription", "plan_limits", "settings", "storage_prefix",
    "integration_stub", "welcome_email", "internal_email",
    "waiting_integration",
)
_ERROR_CODE = re.compile(r"^[A-Z0-9_]{2,64}$")


class ProvisioningError(RuntimeError):
    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


@dataclass(frozen=True)
class ProvisioningState:
    status: str = "queued"
    current_step: str = "organization"
    attempts: int = 0
    locked_at: datetime | None = None
    locked_by: str | None = None
    next_retry_at: datetime | None = None
    last_error_code: str | None = None


def deterministic_organization_slug(onboarding_id: str) -> str:
    """Stable 120-bit slug; retries resolve to the same organization."""
    value = str(onboarding_id or "").strip().lower()
    try:
        value = str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ProvisioningError("ONBOARDING_ID_INVALID")
    digest = hashlib.sha256(value.encode("ascii")).hexdigest()[:30]
    return f"customer-{digest}"


def invoice_is_trusted_for_onboarding(onboarding: dict, invoice: dict,
                                      plan: dict) -> bool:
    """The callback may only provision from one internally bound paid invoice."""
    try:
        onboarding_id = str(uuid.UUID(str(onboarding.get("id"))))
        payment_invoice_id = str(uuid.UUID(str(onboarding.get("payment_invoice_id"))))
        invoice_id = str(uuid.UUID(str(invoice.get("id"))))
        invoice_onboarding_id = str(uuid.UUID(str(invoice.get("onboarding_id"))))
        onboarding_plan_id = str(uuid.UUID(str(onboarding.get("plan_id"))))
        plan_id = str(uuid.UUID(str(plan.get("id"))))
        return (
            str(onboarding.get("status")) in {"invoice_created", "paid"}
            and str(invoice.get("status")) == "paid"
            and payment_invoice_id == invoice_id
            and invoice_onboarding_id == onboarding_id
            and onboarding_plan_id == plan_id
            and int(invoice.get("amount_halalas")) == int(plan.get("price_halalas"))
            and str(invoice.get("currency")) == str(plan.get("currency")) == "SAR"
        )
    except (TypeError, ValueError, AttributeError):
        return False


def acquire_lock(state: ProvisioningState, worker_id: str, *,
                 now: datetime | None = None) -> ProvisioningState:
    now_value = now or datetime.now(timezone.utc)
    worker = str(worker_id or "").strip()
    if not 8 <= len(worker) <= 120:
        raise ProvisioningError("WORKER_ID_INVALID")
    if state.status not in {"queued", "processing", "failed"}:
        raise ProvisioningError("PROVISIONING_JOB_NOT_CLAIMABLE")
    if state.next_retry_at and state.next_retry_at > now_value:
        raise ProvisioningError("PROVISIONING_RETRY_NOT_DUE")
    if (state.locked_at and state.locked_by and state.locked_by != worker
            and state.locked_at + timedelta(minutes=LOCK_TTL_MINUTES) > now_value):
        raise ProvisioningError("PROVISIONING_JOB_LOCKED")
    if state.attempts >= MAX_PROVISIONING_ATTEMPTS:
        raise ProvisioningError("PROVISIONING_ATTEMPTS_EXHAUSTED")
    return replace(state, status="processing", attempts=state.attempts + 1,
                   locked_at=now_value, locked_by=worker,
                   next_retry_at=None, last_error_code=None)


def complete_step(state: ProvisioningState, step: str) -> ProvisioningState:
    if state.status != "processing" or step != state.current_step:
        raise ProvisioningError("PROVISIONING_STEP_OUT_OF_ORDER")
    try:
        index = PROVISIONING_STEPS.index(step)
    except ValueError:
        raise ProvisioningError("PROVISIONING_STEP_INVALID") from None
    if index == len(PROVISIONING_STEPS) - 1:
        return replace(state, status="waiting_integration",
                       locked_at=None, locked_by=None,
                       last_error_code=None)
    return replace(state, current_step=PROVISIONING_STEPS[index + 1])


def fail_attempt(state: ProvisioningState, error_code: str, *,
                 now: datetime | None = None) -> ProvisioningState:
    code = str(error_code or "")
    if not _ERROR_CODE.fullmatch(code):
        code = "PROVISIONING_STEP_FAILED"
    now_value = now or datetime.now(timezone.utc)
    exhausted = state.attempts >= MAX_PROVISIONING_ATTEMPTS
    delay_minutes = min(60, 2 ** max(0, state.attempts - 1))
    return replace(
        state, status="failed" if exhausted else "queued",
        locked_at=None, locked_by=None, last_error_code=code,
        next_retry_at=None if exhausted else now_value + timedelta(minutes=delay_minutes),
    )


def integration_completed(state: ProvisioningState) -> ProvisioningState:
    if state.status != "waiting_integration":
        raise ProvisioningError("INTEGRATION_STATE_INVALID")
    return replace(state, status="completed", current_step="done",
                   locked_at=None, locked_by=None, last_error_code=None)


def mailbox_sync_allowed(subscription_status: Any,
                         integration_status: Any) -> bool:
    """Suspended/unpaid tenants never enter Gmail synchronization."""
    return (str(subscription_status or "").strip().lower() == "active"
            and str(integration_status or "").strip().lower() == "connected")


def owner_invite_payload(email: str, redirect_url: str) -> dict[str, str]:
    """Supabase Admin invite contract — intentionally has no password field."""
    address = str(email or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        raise ProvisioningError("OWNER_EMAIL_INVALID")
    redirect = str(redirect_url or "").strip()
    if not redirect.startswith("https://"):
        raise ProvisioningError("INVITE_REDIRECT_INVALID")
    return {"email": address, "redirect_to": redirect}


__all__ = [
    "MAX_PROVISIONING_ATTEMPTS", "LOCK_TTL_MINUTES", "PROVISIONING_STEPS",
    "ProvisioningError", "ProvisioningState",
    "deterministic_organization_slug", "invoice_is_trusted_for_onboarding",
    "acquire_lock", "complete_step", "fail_attempt", "integration_completed",
    "mailbox_sync_allowed", "owner_invite_payload",
]
