"""Control-plane domain models for automated tenant provisioning (Phase 1).

This is the *control plane*: the platform-owned metadata that decides and tracks
how a customer's isolated *tenant data plane* (a dedicated Supabase project) is
created. Nothing here ever holds a plaintext secret — no passwords, access or
refresh tokens, service keys, OAuth client secrets, or PATs. Only opaque
*references* (project refs, invitation ids, vault secret ids) are stored.

Everything in Phase 1 is a **local dry-run simulation**. No Supabase Management
API is contacted; see ``supabase_management.py``.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


# ============================================================
# Enums / state vocabulary
# ============================================================
class ProvisioningState(str, Enum):
    PENDING_PAYMENT = "pending_payment"
    PAYMENT_CONFIRMED = "payment_confirmed"
    QUEUED = "queued"
    VALIDATING_REQUEST = "validating_request"
    CREATING_PROJECT = "creating_project"
    WAITING_FOR_PROJECT = "waiting_for_project"
    APPLYING_MIGRATIONS = "applying_migrations"
    CONFIGURING_STORAGE = "configuring_storage"
    CONFIGURING_SECURITY = "configuring_security"
    DEPLOYING_FUNCTIONS = "deploying_functions"
    CREATING_ADMIN = "creating_admin"
    SENDING_USER_INVITES = "sending_user_invites"
    WAITING_FOR_EMAIL_CONNECTION = "waiting_for_email_connection"
    ACTIVE = "active"
    FAILED_RETRYABLE = "failed_retryable"
    MANUAL_REVIEW = "manual_review"
    SUSPENDED = "suspended"
    CANCELLED = "cancelled"


class ComponentStatus(str, Enum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    HEALTHY = "healthy"
    ERROR = "error"


class IntegrationConnectionState(str, Enum):
    NOT_STARTED = "not_started"
    AUTHORIZATION_PENDING = "authorization_pending"
    CONNECTED = "connected"
    TOKEN_EXPIRED = "token_expired"
    REVOKED = "revoked"
    ERROR = "error"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class InvitationStatus(str, Enum):
    PENDING = "pending"
    SENT = "sent"
    ACCEPTED = "accepted"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CustomerStatus(str, Enum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CANCELLED = "cancelled"


VALID_ROLES = ("owner", "admin", "recruiter", "viewer")


# ============================================================
# Secret hygiene — enforced by tests and serialization
# ============================================================
# Any field name matching one of these must never carry a plaintext value in a
# control-plane model, an audit event, a log line, or a serialized response.
FORBIDDEN_SECRET_SUBSTRINGS = (
    "password", "passwd", "secret", "token", "access_key", "api_key",
    "private_key", "client_secret", "service_role", "service_key", "pat",
    "authorization", "bearer", "credential",
)
# Allowlisted *reference* names that legitimately contain a forbidden substring
# but hold only an opaque id/reference (never the secret material itself).
_REFERENCE_ALLOWLIST = (
    "vault_secret_id", "secret_reference", "invitation_id", "payment_reference",
)


def field_name_is_secret(name: str) -> bool:
    lowered = str(name).lower()
    if lowered in _REFERENCE_ALLOWLIST:
        return False
    return any(marker in lowered for marker in FORBIDDEN_SECRET_SUBSTRINGS)


def assert_no_secret_fields(value: Any, *, path: str = "") -> None:
    """Raise if any mapping key looks like a secret carrier. Used in tests."""
    if isinstance(value, dict):
        for key, item in value.items():
            if field_name_is_secret(str(key)):
                raise AssertionError(
                    f"secret-shaped field '{path}{key}' present in control-plane data")
            assert_no_secret_fields(item, path=f"{path}{key}.")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_no_secret_fields(item, path=f"{path}{index}.")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


# ============================================================
# Data models
# ============================================================
@dataclass
class Customer:
    id: str
    legal_name: str
    commercial_name: str
    cr_number: str          # sensitive PII — never logged raw (masked in safe views)
    country: str
    admin_name: str
    admin_email: str
    billing_email: str
    status: str = CustomerStatus.PENDING.value
    created_at: datetime = field(default_factory=now_utc)

    def safe_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["created_at"] = _iso(self.created_at)
        data["cr_number"] = mask_cr_number(self.cr_number)
        return data


@dataclass
class Subscription:
    id: str
    customer_id: str
    plan_code: str
    status: str
    seat_limit: int
    cv_limit: int
    payment_reference: str
    starts_at: datetime | None = None
    expires_at: datetime | None = None

    def safe_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["starts_at"] = _iso(self.starts_at)
        data["expires_at"] = _iso(self.expires_at)
        return data


@dataclass
class TenantProject:
    id: str
    customer_id: str
    external_project_ref: str
    external_project_name: str
    region: str
    status: str = ComponentStatus.PENDING.value
    database_status: str = ComponentStatus.PENDING.value
    auth_status: str = ComponentStatus.PENDING.value
    storage_status: str = ComponentStatus.PENDING.value
    functions_status: str = ComponentStatus.PENDING.value
    created_at: datetime = field(default_factory=now_utc)
    activated_at: datetime | None = None

    def safe_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["created_at"] = _iso(self.created_at)
        data["activated_at"] = _iso(self.activated_at)
        return data


@dataclass
class ProvisioningJob:
    id: str
    customer_id: str
    subscription_id: str
    idempotency_key: str
    current_state: str = ProvisioningState.QUEUED.value
    attempts: int = 0
    last_error_code: str | None = None
    last_error_message: str | None = None
    locked_at: datetime | None = None
    locked_by: str | None = None
    next_retry_at: datetime | None = None
    created_at: datetime = field(default_factory=now_utc)
    updated_at: datetime = field(default_factory=now_utc)
    completed_at: datetime | None = None

    def safe_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("locked_at", "next_retry_at", "created_at", "updated_at",
                    "completed_at"):
            data[key] = _iso(getattr(self, key))
        return data


@dataclass
class ProvisioningStep:
    id: str
    job_id: str
    step_name: str
    status: str = StepStatus.PENDING.value
    attempts: int = 0
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    safe_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SeatInvitation:
    id: str
    tenant_id: str
    email: str
    role: str
    status: str = InvitationStatus.PENDING.value
    invited_at: datetime | None = None
    accepted_at: datetime | None = None


@dataclass
class AuditEvent:
    id: str
    customer_id: str | None
    tenant_id: str | None
    actor_type: str          # system | platform | customer | provider
    event_type: str
    severity: str            # info | warning | error | security
    correlation_id: str
    safe_metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=now_utc)


# ============================================================
# Inbound request (paid checkout → provisioning)
# ============================================================
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(value: Any) -> str:
    return str(value or "").strip().lower()


def valid_email(value: Any) -> bool:
    email = normalize_email(value)
    return bool(6 <= len(email) <= 254 and _EMAIL_RE.fullmatch(email))


def mask_cr_number(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) <= 4:
        return "***"
    return f"***{digits[-4:]}"


@dataclass
class ProvisionTenantRequest:
    company_legal_name: str
    company_display_name: str
    cr_number: str
    country: str
    region: str
    admin_name: str
    admin_email: str
    billing_email: str
    plan_code: str
    payment_reference: str
    requested_user_emails: list[str] = field(default_factory=list)
    accepted_terms: bool = False
    accepted_privacy_policy: bool = False
    request_ip_hash: str | None = None      # hash only, never a raw IP
    user_agent_hash: str | None = None

    def validate(self) -> dict[str, Any]:
        """Return {'ok': bool, 'errors': [codes]}. Never raises on bad input."""
        errors: list[str] = []
        if self.accepted_terms is not True:
            errors.append("TERMS_NOT_ACCEPTED")
        if self.accepted_privacy_policy is not True:
            errors.append("PRIVACY_NOT_ACCEPTED")
        if not valid_email(self.admin_email):
            errors.append("ADMIN_EMAIL_INVALID")
        if not valid_email(self.billing_email):
            errors.append("BILLING_EMAIL_INVALID")
        if not str(self.payment_reference or "").strip():
            errors.append("PAYMENT_REFERENCE_REQUIRED")
        if not (2 <= len(str(self.company_legal_name or "").strip()) <= 200):
            errors.append("LEGAL_NAME_INVALID")
        if not (2 <= len(str(self.plan_code or "").strip()) <= 40):
            errors.append("PLAN_CODE_INVALID")
        for email in self.requested_user_emails:
            if not valid_email(email):
                errors.append("USER_EMAIL_INVALID")
                break
        return {"ok": not errors, "errors": errors}

    def invite_emails(self) -> list[str]:
        """Admin always counts and is first; de-duplicate (trim+lowercase)."""
        seen: set[str] = set()
        ordered: list[str] = []
        for candidate in [self.admin_email, *self.requested_user_emails]:
            email = normalize_email(candidate)
            if email and email not in seen:
                seen.add(email)
                ordered.append(email)
        return ordered

    def safe_dict(self) -> dict[str, Any]:
        """Serialization that never exposes raw CR/IP; hashes only."""
        return {
            "company_legal_name": self.company_legal_name,
            "company_display_name": self.company_display_name,
            "cr_number": mask_cr_number(self.cr_number),
            "country": self.country,
            "region": self.region,
            "admin_name": self.admin_name,
            "admin_email": self.admin_email,
            "billing_email": self.billing_email,
            "plan_code": self.plan_code,
            "payment_reference": self.payment_reference,
            "requested_user_emails": [normalize_email(e) for e in self.requested_user_emails],
            "accepted_terms": self.accepted_terms,
            "accepted_privacy_policy": self.accepted_privacy_policy,
            "request_ip_hash": self.request_ip_hash,
            "user_agent_hash": self.user_agent_hash,
        }


__all__ = [
    "ProvisioningState", "ComponentStatus", "IntegrationConnectionState",
    "StepStatus", "InvitationStatus", "CustomerStatus", "VALID_ROLES",
    "FORBIDDEN_SECRET_SUBSTRINGS", "field_name_is_secret",
    "assert_no_secret_fields", "now_utc",
    "Customer", "Subscription", "TenantProject", "ProvisioningJob",
    "ProvisioningStep", "SeatInvitation", "AuditEvent",
    "ProvisionTenantRequest", "normalize_email", "valid_email",
    "mask_cr_number",
]
