"""Self-service onboarding domain logic (pure, offline-testable).

Security invariants implemented here and enforced again server-side:
- Prices never come from the client; only ``plan_code`` travels upward.
- Verification/OAuth tokens are generated with ``secrets`` and only their
  SHA-256 hash is ever stored; consumption is single-use and time-limited.
- ``safe_payload`` builders reject anything that looks like a token, password,
  card number, or secret before it can reach the audit/outbox tables.
- Public status is fetched through an Edge Function and requires both the
  public reference and a separate hashed-at-rest status proof.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit


# ============================================================
# نسخ الوثائق القانونية (تُحدَّث مع كل مراجعة قانونية)
# ============================================================
TERMS_VERSION = "2026-07"
PRIVACY_VERSION = "2026-07"
DPA_VERSION = "2026-07"

SUPPORT_EMAIL = "support@hirelens.sa"

COMPANY_SIZES = ("1-10", "11-50", "51-200", "201-500", "500+")
INDUSTRIES = (
    "التقنية", "التجزئة", "الصناعة", "المقاولات", "الرعاية الصحية",
    "التعليم", "الخدمات المالية", "الخدمات اللوجستية", "الضيافة", "أخرى",
)
# المخطط يحجز microsoft365 للتوسّع، لكن رحلة OAuth المنفذة حاليًا هي Gmail فقط؛
# عدم عرضه يمنع إكمال سبع خطوات ثم رفض الطلب خادميًا.
INTEGRATION_PROVIDERS = ("gmail",)

# أقل صلاحية تحقق السحب الحالي وإدارة CV labels معًا. لا نطلب compose/send؛
# gmail.readonly وحدها لا تكفي لأن GmailClient يضع labels نهائية على الرسائل.
GMAIL_MINIMAL_SCOPES = ("https://www.googleapis.com/auth/gmail.modify",)
GMAIL_OPTIONAL_LABEL_SCOPES: tuple[str, ...] = ()

EMAIL_TOKEN_TTL_MINUTES = 60
OAUTH_STATE_TTL_MINUTES = 10

MAX_CR_DOCUMENT_BYTES = 10 * 1024 * 1024
CR_DOCUMENT_TYPES = {
    "pdf": b"%PDF-",
    "png": b"\x89PNG\r\n\x1a\n",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
}
CR_DOCUMENT_MIME_TYPES = {
    "pdf": frozenset({"application/pdf"}),
    "png": frozenset({"image/png"}),
    "jpg": frozenset({"image/jpeg", "image/jpg"}),
    "jpeg": frozenset({"image/jpeg", "image/jpg"}),
}

# ============================================================
# آلة الحالات — الانتقالات المسموحة فقط (حتمية وقابلة للتدقيق)
# ============================================================
ONBOARDING_STATUSES = frozenset({
    # ``checkout_ready`` is the only state used by the simplified pre-payment
    # journey.  The email-verification states remain readable for historical
    # requests created before migration 009.
    "checkout_ready", "email_verification_pending", "email_verified",
    "invoice_created", "reconciliation_required", "paid", "provisioning",
    "account_created", "waiting_integration", "active", "failed",
    "expired", "canceled",
})

STATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "checkout_ready": frozenset({
        "invoice_created", "reconciliation_required", "expired", "canceled",
    }),
    "email_verification_pending": frozenset({"email_verified", "expired", "canceled"}),
    "email_verified": frozenset({"invoice_created", "expired", "canceled"}),
    "invoice_created": frozenset({"paid", "reconciliation_required", "expired", "canceled"}),
    "reconciliation_required": frozenset({"invoice_created", "expired", "canceled"}),
    "paid": frozenset({"provisioning", "failed"}),
    "provisioning": frozenset({"account_created", "failed"}),
    "account_created": frozenset({"waiting_integration", "failed"}),
    "waiting_integration": frozenset({"active", "failed"}),
    "active": frozenset(),
    "failed": frozenset({"provisioning"}),   # إعادة محاولة يدوية موثقة فقط
    "expired": frozenset(),
    "canceled": frozenset(),
}

PROGRESS_STEPS_AR = (
    ("paid", "الدفع مؤكد"),
    ("provisioning", "يتم تجهيز مساحة العمل"),
    ("account_created", "تم إنشاء الحساب"),
    ("waiting_integration", "في انتظار ربط البريد"),
    ("active", "الحساب نشط"),
)


class OnboardingError(RuntimeError):
    """Safe failure: machine error code only (generic message shown publicly)."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def can_transition(current: str, target: str) -> bool:
    return target in STATE_TRANSITIONS.get(str(current or ""), frozenset())


def assert_transition(current: str, target: str) -> None:
    if not can_transition(current, target):
        raise OnboardingError("ONBOARDING_TRANSITION_INVALID")


def progress_tracker(status: str) -> list[dict]:
    """Deterministic progress list for the status page — never fakes success."""
    completed_through = {
        "checkout_ready": -1,
        "email_verification_pending": -1,
        "email_verified": -1,
        "invoice_created": -1,
        "reconciliation_required": -1,
        "paid": 0,
        "provisioning": 0,
        "account_created": 2,
        "waiting_integration": 2,
        "active": 4,
    }.get(status, -1)
    current_index = {
        "checkout_ready": 0,
        "email_verified": 0,
        "invoice_created": 0,
        "reconciliation_required": 0,
        "paid": 1,
        "provisioning": 1,
        "account_created": 3,
        "waiting_integration": 3,
    }.get(status)
    result = []
    for index, (key, label) in enumerate(PROGRESS_STEPS_AR):
        result.append({
            "key": key,
            "label_ar": label,
            "done": 0 <= completed_through and index <= completed_through,
            "current": index == current_index,
        })
    return result


# ============================================================
# مرجع عام + رموز أحادية الاستخدام (Hash فقط في القاعدة)
# ============================================================
def new_public_reference() -> str:
    return secrets.token_urlsafe(24)[:32]


def new_idempotency_key() -> str:
    """High-entropy client retry key; it never authorizes another operation."""
    return secrets.token_urlsafe(32)


def new_one_time_token() -> tuple[str, str]:
    """Return (raw_token, sha256_hex). Only the hash may be persisted."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw: str) -> str:
    return hashlib.sha256(str(raw or "").encode("utf-8")).hexdigest()


def consume_one_time_token(record: dict | None, raw_token: str, *,
                           now: datetime | None = None) -> dict:
    """Pure single-use check for email-verification and OAuth-state records.

    ``record`` holds ``token_hash`` (hex), ``expires_at`` and ``used_at``.
    The caller persists ``used_at`` only when the result is ``ok``.
    """
    now_value = now or datetime.now(timezone.utc)
    if not record or not isinstance(record, dict):
        return {"ok": False, "status": "not_found",
                "error_code": "TOKEN_NOT_FOUND"}
    stored_hash = str(record.get("token_hash") or "")
    if stored_hash.startswith("\\x"):
        stored_hash = stored_hash[2:]
    supplied = hash_token(raw_token)
    if not secrets.compare_digest(supplied, stored_hash.lower()):
        return {"ok": False, "status": "mismatch",
                "error_code": "TOKEN_MISMATCH"}
    if record.get("used_at"):
        return {"ok": False, "status": "used", "error_code": "TOKEN_ALREADY_USED"}
    expires_at = _parse_ts(record.get("expires_at"))
    if expires_at is None or now_value > expires_at:
        return {"ok": False, "status": "expired", "error_code": "TOKEN_EXPIRED"}
    return {"ok": True, "status": "ok"}


def email_token_expiry(now: datetime | None = None) -> str:
    base = now or datetime.now(timezone.utc)
    return (base + timedelta(minutes=EMAIL_TOKEN_TTL_MINUTES)).isoformat()


def oauth_state_expiry(now: datetime | None = None) -> str:
    base = now or datetime.now(timezone.utc)
    return (base + timedelta(minutes=OAUTH_STATE_TTL_MINUTES)).isoformat()


def evaluate_oauth_email(integration_email: str, authorized_email: str) -> str:
    """Gmail mismatch never connects silently — it requires confirmation."""
    left = normalize_email(integration_email)
    right = normalize_email(authorized_email)
    if not left or not right:
        return "invalid"
    return "match" if left == right else "mismatch_needs_confirmation"


# ============================================================
# التحقق من المدخلات (حدود أطوال + تنسيقات + Normalization)
# ============================================================
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_PATTERN = re.compile(r"^https://[a-z0-9.-]+(?::\d+)?(?:/[^\s]*)?$", re.IGNORECASE)


def normalize_email(value: Any) -> str:
    email = str(value or "").strip().lower()
    return email if (6 <= len(email) <= 254 and _EMAIL_PATTERN.fullmatch(email)) else ""


def normalize_mobile_e164(value: Any, *, default_country: str = "SA") -> str:
    """Normalize to E.164; Saudi local formats (05x / 9665x / 05-xxx) supported."""
    digits = re.sub(r"[^\d+]", "", str(value or ""))
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if default_country == "SA":
        if re.fullmatch(r"05[0-9]{8}", digits):
            digits = "+966" + digits[1:]
        elif re.fullmatch(r"9665[0-9]{8}", digits):
            digits = "+" + digits
        elif re.fullmatch(r"5[0-9]{8}", digits):
            digits = "+966" + digits
    return digits if re.fullmatch(r"\+[1-9][0-9]{7,14}", digits) else ""


def validate_cr_number(value: Any) -> str:
    """صيغة السجل التجاري فقط (7–15 رقمًا) — لا يدّعي تحققًا حكوميًا."""
    digits = re.sub(r"\D", "", str(value or ""))
    return digits if re.fullmatch(r"[0-9]{7,15}", digits) else ""


def validate_vat_number(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits if re.fullmatch(r"[0-9]{10,15}", digits) else ""


def _clean_text(value: Any, *, min_length: int, max_length: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if min_length <= len(text) <= max_length else ""


_REQUIRED_ACCEPTANCES = (
    "terms_accepted", "privacy_accepted", "dpa_accepted",
    "authorized_signer_confirmed",
)

# The public Checkout deliberately has five identity/contact inputs.  Legal
# confirmations are controls, not additional company-profile fields.  Keeping
# this allow-list close to validation makes accidental reintroduction of the
# old seven-step fields visible in tests and code review.
CHECKOUT_PRIMARY_FIELDS = (
    "legal_name_ar", "owner_full_name", "owner_email",
    "owner_mobile_e164", "commercial_registration_number",
)
CHECKOUT_OPTIONAL_FIELDS = ("vat_number", "billing_email", "promo_code")
CHECKOUT_DEFERRED_FIELDS = frozenset({
    "legal_name_en", "industry", "company_size", "country_code", "city",
    "billing_address", "website", "expected_monthly_cv_volume",
    "backup_email", "owner_job_title", "integration_provider",
    "integration_email", "inbox_label", "historical_import_days",
    "cr_document", "cr_document_uploaded",
})
_CHECKOUT_ALLOWED_FIELDS = frozenset({
    *CHECKOUT_PRIMARY_FIELDS, *CHECKOUT_OPTIONAL_FIELDS,
    "accept_legal_documents", "authorized_signer_confirmed",
    "terms_version_seen", "privacy_version_seen", "dpa_version_seen",
})
_CHECKOUT_TRUST_FIELDS = frozenset({
    "amount", "amount_halalas", "currency", "price", "plan_id",
    "organization_id", "owner_user_id", "payment_invoice_id", "status",
})


def validate_checkout_form(data: dict) -> dict:
    """Validate the one-page pre-payment form without inventing deferred data.

    ``billing_email`` intentionally remains ``None`` when omitted.  The trusted
    server applies the owner-email fallback while reading the plan and price
    from its own catalogue.  ``promo_code`` is UI-only for now and is never
    included in the cleaned payload.
    """
    source = data if isinstance(data, dict) else {}
    errors: dict[str, str] = {}

    for key in source:
        if key in _CHECKOUT_TRUST_FIELDS:
            errors[key] = "CLIENT_TRUST_FIELD_FORBIDDEN"
        elif key in CHECKOUT_DEFERRED_FIELDS:
            errors[key] = "DEFERRED_FIELD_FORBIDDEN"
        elif key not in _CHECKOUT_ALLOWED_FIELDS:
            errors[key] = "CHECKOUT_FIELD_FORBIDDEN"

    cleaned: dict[str, Any] = {
        "legal_name_ar": _clean_text(
            source.get("legal_name_ar"), min_length=2, max_length=160),
        "owner_full_name": _clean_text(
            source.get("owner_full_name"), min_length=2, max_length=120),
        "owner_email": normalize_email(source.get("owner_email")),
        "owner_mobile_e164": normalize_mobile_e164(
            source.get("owner_mobile_e164")),
        "commercial_registration_number": validate_cr_number(
            source.get("commercial_registration_number")),
        "vat_number": validate_vat_number(source.get("vat_number")) or None,
        "billing_email": (
            normalize_email(source.get("billing_email"))
            if str(source.get("billing_email") or "").strip() else None
        ),
        "accept_legal_documents":
            source.get("accept_legal_documents") is True,
        "authorized_signer_confirmed":
            source.get("authorized_signer_confirmed") is True,
    }

    for field in CHECKOUT_PRIMARY_FIELDS:
        if not cleaned.get(field):
            errors[field] = f"{field.upper()}_INVALID"
    if str(source.get("vat_number") or "").strip() and not cleaned["vat_number"]:
        errors["vat_number"] = "VAT_NUMBER_INVALID"
    if str(source.get("billing_email") or "").strip() and not cleaned["billing_email"]:
        errors["billing_email"] = "BILLING_EMAIL_INVALID"
    if not cleaned["accept_legal_documents"]:
        errors["accept_legal_documents"] = "ACCEPTANCE_REQUIRED"
    if not cleaned["authorized_signer_confirmed"]:
        errors["authorized_signer_confirmed"] = "ACCEPTANCE_REQUIRED"

    version_pattern = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
    for field in ("terms_version_seen", "privacy_version_seen", "dpa_version_seen"):
        version = str(source.get(field) or "").strip()
        if not version_pattern.fullmatch(version):
            errors[field] = "LEGAL_VERSION_INVALID"
        else:
            cleaned[field] = version

    return {"ok": not errors, "errors": errors, "cleaned": cleaned}


def validate_onboarding_form(data: dict, *, cr_document_required: bool = False,
                             now: datetime | None = None) -> dict:
    """Validate + normalize the full multi-step form. Never raises on user input."""
    source = data if isinstance(data, dict) else {}
    errors: dict[str, str] = {}
    now_value = (now or datetime.now(timezone.utc)).isoformat()

    cleaned: dict[str, Any] = {
        "legal_name_ar": _clean_text(source.get("legal_name_ar"),
                                     min_length=2, max_length=160),
        "legal_name_en": _clean_text(source.get("legal_name_en"),
                                     min_length=2, max_length=160) or None,
        "commercial_registration_number":
            validate_cr_number(source.get("commercial_registration_number")),
        "vat_number": validate_vat_number(source.get("vat_number")) or None,
        "industry": _clean_text(source.get("industry"), min_length=2, max_length=80),
        "company_size": (source.get("company_size")
                         if source.get("company_size") in COMPANY_SIZES else ""),
        "country_code": "SA",
        "city": _clean_text(source.get("city"), min_length=2, max_length=80),
        "billing_address": _clean_text(source.get("billing_address"),
                                       min_length=5, max_length=400),
        "website": None,
        "expected_monthly_cv_volume": 0,
        "owner_full_name": _clean_text(source.get("owner_full_name"),
                                       min_length=2, max_length=120),
        "owner_job_title": _clean_text(source.get("owner_job_title"),
                                       min_length=2, max_length=120),
        "owner_email": normalize_email(source.get("owner_email")),
        "owner_mobile_e164": normalize_mobile_e164(source.get("owner_mobile_e164")),
        "billing_email": normalize_email(source.get("billing_email")),
        "backup_email": normalize_email(source.get("backup_email")) or None,
        "integration_provider": (source.get("integration_provider")
                                 if source.get("integration_provider")
                                 in INTEGRATION_PROVIDERS else ""),
        "integration_email": normalize_email(source.get("integration_email")),
        "inbox_label": _clean_text(source.get("inbox_label"),
                                   min_length=1, max_length=80) or None,
        "historical_import_days": 30,
        "terms_version": TERMS_VERSION,
        "terms_accepted_at": now_value,
        "privacy_version": PRIVACY_VERSION,
        "privacy_accepted_at": now_value,
        "dpa_version": DPA_VERSION,
        "dpa_accepted_at": now_value,
        "authorized_signer_confirmed": source.get("authorized_signer_confirmed") is True,
    }

    website = str(source.get("website") or "").strip()
    if website:
        if _URL_PATTERN.fullmatch(website) and len(website) <= 200:
            cleaned["website"] = website
        else:
            errors["website"] = "WEBSITE_INVALID"

    try:
        volume = int(source.get("expected_monthly_cv_volume"))
    except (TypeError, ValueError):
        volume = 0
    if 1 <= volume <= 100000:
        cleaned["expected_monthly_cv_volume"] = volume
    else:
        errors["expected_monthly_cv_volume"] = "CV_VOLUME_INVALID"

    try:
        import_days = int(source.get("historical_import_days", 30))
    except (TypeError, ValueError):
        import_days = -1
    if 0 <= import_days <= 365:
        cleaned["historical_import_days"] = import_days
    else:
        errors["historical_import_days"] = "IMPORT_DAYS_INVALID"

    required_fields = (
        "legal_name_ar", "commercial_registration_number", "industry",
        "company_size", "city", "billing_address", "owner_full_name",
        "owner_job_title", "owner_email", "owner_mobile_e164",
        "billing_email", "integration_provider", "integration_email",
    )
    for field in required_fields:
        if not cleaned.get(field):
            errors[field] = f"{field.upper()}_INVALID"

    for acceptance in _REQUIRED_ACCEPTANCES:
        if source.get(acceptance) is not True:
            errors[acceptance] = "ACCEPTANCE_REQUIRED"
    if cr_document_required and not source.get("cr_document_uploaded"):
        errors["cr_document"] = "CR_DOCUMENT_REQUIRED"

    return {"ok": not errors, "errors": errors, "cleaned": cleaned}


# ============================================================
# مستند السجل التجاري — نوع وحجم وبصمة (لا يُجعل عامًا أبدًا)
# ============================================================
def validate_cr_document(file_name: str, data: bytes,
                         mime_type: str | None = None) -> dict:
    name = str(file_name or "").lower()
    extension = name.rsplit(".", 1)[-1] if "." in name else ""
    if extension not in CR_DOCUMENT_TYPES:
        return {"ok": False, "error_code": "CR_DOCUMENT_TYPE_NOT_ALLOWED"}
    normalized_mime = str(mime_type or "").strip().lower()
    if normalized_mime and normalized_mime not in CR_DOCUMENT_MIME_TYPES[extension]:
        return {"ok": False, "error_code": "CR_DOCUMENT_MIME_NOT_ALLOWED"}
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return {"ok": False, "error_code": "CR_DOCUMENT_EMPTY"}
    if len(data) > MAX_CR_DOCUMENT_BYTES:
        return {"ok": False, "error_code": "CR_DOCUMENT_TOO_LARGE"}
    magic = CR_DOCUMENT_TYPES[extension]
    if not bytes(data[:len(magic)]) == magic:
        return {"ok": False, "error_code": "CR_DOCUMENT_CONTENT_MISMATCH"}
    return {
        "ok": True,
        "extension": "jpg" if extension == "jpeg" else extension,
        "sha256": hashlib.sha256(bytes(data)).hexdigest(),
        "size_bytes": len(data),
    }


_UUID_PATTERN = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                           r"[0-9a-f]{4}-[0-9a-f]{12}$")


def cr_document_temp_path(onboarding_id: str, file_uuid: str, extension: str) -> str:
    if not (_UUID_PATTERN.fullmatch(str(onboarding_id or "").lower())
            and _UUID_PATTERN.fullmatch(str(file_uuid or "").lower())
            and extension in ("pdf", "jpg", "png")):
        raise OnboardingError("CR_DOCUMENT_PATH_INVALID")
    return f"onboarding/{onboarding_id}/cr/{file_uuid}.{extension}"


def cr_document_org_path(organization_id: str, file_uuid: str, extension: str) -> str:
    if not (_UUID_PATTERN.fullmatch(str(organization_id or "").lower())
            and _UUID_PATTERN.fullmatch(str(file_uuid or "").lower())
            and extension in ("pdf", "jpg", "png")):
        raise OnboardingError("CR_DOCUMENT_PATH_INVALID")
    return f"organizations/{organization_id}/onboarding/cr/{file_uuid}.{extension}"


def storage_path_belongs_to(path: str, *, organization_id: str) -> bool:
    """Storage prefix isolation: the trusted organization_id must lead the path."""
    clean = str(path or "").replace("\\", "/")
    return clean.startswith(f"organizations/{organization_id}/") and ".." not in clean


# ============================================================
# الحمولات الآمنة — ترفض Tokens/Passwords/بطاقات/أسرار قبل أي تخزين
# ============================================================
_FORBIDDEN_KEY_PATTERN = re.compile(
    r"(token|password|secret|authorization|cvv|cvc|card_number|pan|"
    r"api_key|private_key|client_secret|refresh|access_key|raw_payload|"
    r"provider_response|provider_request|provider_body|callback_payload)",
    re.IGNORECASE)
_CARD_NUMBER_PATTERN = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}")
_LONG_OPAQUE_PATTERN = re.compile(r"^[A-Za-z0-9+/_=-]{48,}$")
_SECRET_QUERY_PATTERN = re.compile(
    r"(?:[?&]|%3[fF]|%26)(?:access_?token|refresh_?token|status_?token|"
    r"verification_?token|code|state|secret|password)=",
    re.IGNORECASE,
)
_VERIFIED_IDENTIFIER_PATTERNS = {
    "commercial_registration_number": re.compile(r"^[0-9]{7,15}$"),
    "vat_number": re.compile(r"^[0-9]{10,15}$"),
    "owner_mobile_e164": re.compile(r"^\+[1-9][0-9]{7,14}$"),
}


def sanitize_safe_payload(payload: Any) -> dict:
    """Defense-in-depth sanitizer for an already allow-listed payload.

    Lists are traversed recursively as well as objects.  Treating a nested
    list as a string would otherwise let an object such as
    ``[[{"refresh_token": "..."}]]`` bypass the forbidden-key guard.
    """
    if not isinstance(payload, dict):
        raise OnboardingError("SAFE_PAYLOAD_MUST_BE_OBJECT")
    try:
        serialized = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        raise OnboardingError("SAFE_PAYLOAD_INVALID") from None
    if len(serialized) > 8000:
        raise OnboardingError("SAFE_PAYLOAD_TOO_LARGE")

    def clean(value: Any, *, key_text: str = "", depth: int = 0) -> Any:
        if depth > 6:
            raise OnboardingError("SAFE_PAYLOAD_TOO_DEEP")
        if isinstance(value, dict):
            if len(value) > 50:
                raise OnboardingError("SAFE_PAYLOAD_TOO_LARGE")
            cleaned: dict[str, Any] = {}
            for child_key, child_value in value.items():
                child_key_text = str(child_key)
                if _FORBIDDEN_KEY_PATTERN.search(child_key_text):
                    raise OnboardingError("SAFE_PAYLOAD_FORBIDDEN_KEY")
                cleaned[child_key_text] = clean(
                    child_value, key_text=child_key_text, depth=depth + 1)
            return cleaned
        if isinstance(value, (list, tuple)):
            if len(value) > 50:
                raise OnboardingError("SAFE_PAYLOAD_TOO_LARGE")
            return [clean(item, depth=depth + 1) for item in value]

        text = str(value) if value is not None else ""
        verified_identifier = (
            key_text in _VERIFIED_IDENTIFIER_PATTERNS
            and bool(_VERIFIED_IDENTIFIER_PATTERNS[key_text].fullmatch(text)))
        if (_JWT_PATTERN.search(text)
                or (_CARD_NUMBER_PATTERN.search(text) and not verified_identifier)
                or _SECRET_QUERY_PATTERN.search(text)
                or _LONG_OPAQUE_PATTERN.fullmatch(text.strip())):
            raise OnboardingError("SAFE_PAYLOAD_FORBIDDEN_VALUE")
        return value if value is None or isinstance(
            value, (str, int, float, bool)) else text

    return clean(payload)


def notification_dedupe_key(template_code: str, *, onboarding_id: str | None = None,
                            organization_id: str | None = None,
                            recipient_email: str) -> str:
    """Deterministic outbox key: the same message can never be queued twice."""
    anchor = str(onboarding_id or organization_id or "none")
    recipient = normalize_email(recipient_email)
    if not recipient:
        raise OnboardingError("RECIPIENT_EMAIL_INVALID")
    material = f"{str(template_code or '').strip()}:{anchor}:{recipient}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


# ============================================================
# قوالب البريد (بيانات آمنة فقط — تُبنى في outbox وتُرسل عبر worker)
# ============================================================
def build_internal_notification(onboarding: dict, *, plan: dict,
                                invoice: dict, admin_email: str,
                                paid_at: str, activated_at: str | None,
                                dashboard_url: str) -> dict:
    """Build transient delivery data; never persist it in safe_template_data."""
    subject = (f"[HireLens] اشتراك جديد مدفوع — "
               f"{onboarding.get('legal_name_ar')} — {plan.get('name_ar')}")
    data = sanitize_safe_payload({
        "legal_name_ar": onboarding.get("legal_name_ar"),
        "commercial_registration_number":
            onboarding.get("commercial_registration_number"),
        "vat_number": onboarding.get("vat_number") or "—",
        "plan_name_ar": plan.get("name_ar"),
        "amount_halalas": invoice.get("amount_halalas"),
        "currency": invoice.get("currency"),
        "invoice_id": invoice.get("id"),
        "owner_full_name": onboarding.get("owner_full_name"),
        "owner_email": onboarding.get("owner_email"),
        "owner_mobile_e164": onboarding.get("owner_mobile_e164"),
        "integration_email": onboarding.get("integration_email"),
        "integration_status": onboarding.get("integration_status") or "pending",
        "organization_id": onboarding.get("organization_id"),
        "paid_at": paid_at,
        "activated_at": activated_at or "قيد التجهيز",
        "dashboard_url": dashboard_url,
    })
    return {
        "template_code": "internal_new_paid_subscription",
        "recipient_email": normalize_email(admin_email),
        "subject": subject,
        "delivery_data": data,
    }


def build_customer_welcome(onboarding: dict, *, plan: dict,
                           status_url: str, connect_email_url: str) -> dict:
    """Build transient customer delivery data — never an outbox payload.

    رابط تعيين كلمة المرور يُرسل من GoTrue مباشرة (invite) ولا يُخزن هنا.
    """
    data = sanitize_safe_payload({
        "legal_name_ar": onboarding.get("legal_name_ar"),
        "plan_name_ar": plan.get("name_ar"),
        "status_url": status_url,
        "connect_email_url": connect_email_url,
        "activation_note":
            "ستصلك رسالة منفصلة من نظام الحسابات لتعيين كلمة المرور — "
            "لا نرسل كلمات مرور في أي بريد.",
        "permissions_note":
            "ربط Gmail يتم عبر تفويض Google الرسمي بأقل صلاحية لازمة لقراءة "
            "السير وإدارة وسوم المعالجة، "
            "ولا نطلب كلمة مرور بريدك إطلاقًا ويمكن إلغاء الوصول في أي وقت.",
        "support_email": SUPPORT_EMAIL,
    })
    return {
        "template_code": "customer_payment_confirmed",
        "recipient_email": normalize_email(str(onboarding.get("owner_email"))),
        "subject": "أهلًا بك في HireLens — تم تأكيد الدفع وجارٍ تجهيز حسابك",
        "delivery_data": data,
    }


# ============================================================
# الوصول العام (صفحات Streamlit قبل الدخول) — Edge فقط، لا RPC anon مباشر
# ============================================================
def fetch_public_status(public_client: Any, public_reference: str,
                        status_token: str) -> dict | None:
    """Fetch limited status with two independent proofs through Edge.

    A reference from a query parameter can never authorize this read alone.
    """
    reference = str(public_reference or "").strip()
    proof = str(status_token or "").strip()
    if (not re.fullmatch(r"[A-Za-z0-9_-]{24,64}", reference)
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", proof)):
        return None
    try:
        response = public_client.get_status(
            public_reference=reference, status_token=proof)
    except Exception:
        raise OnboardingError("ONBOARDING_STATUS_UNAVAILABLE") from None
    return response if isinstance(response, dict) else None


class OnboardingPublicClient:
    """HTTPS client for the public onboarding Edge Functions (anon key only)."""

    def __init__(self, *, functions_base_url: str, anon_key: str,
                 transport: Any = None, timeout_seconds: float = 20.0):
        base = str(functions_base_url or "").rstrip("/")
        parsed = urlsplit(base)
        is_local = (parsed.scheme == "http"
                    and parsed.hostname in {"127.0.0.1", "localhost", "::1"})
        if parsed.scheme != "https" and not is_local:
            raise OnboardingError("FUNCTIONS_BASE_URL_INVALID")
        if not str(anon_key or "").strip():
            raise OnboardingError("ANON_KEY_REQUIRED")
        self._base = base
        self._anon_key = str(anon_key).strip()
        self._transport = transport
        self._timeout = float(timeout_seconds)

    def __repr__(self) -> str:
        return f"OnboardingPublicClient(base={self._base!r})"

    def _post(self, function_name: str, payload: dict, *,
              access_token: str | None = None,
              idempotency_key: str | None = None) -> dict:
        url = f"{self._base}/{function_name}"
        headers = {"apikey": self._anon_key, "Content-Type": "application/json"}
        retry_key = str(idempotency_key or "").strip()
        if retry_key:
            if not re.fullmatch(r"[A-Za-z0-9:_-]{16,128}", retry_key):
                raise OnboardingError("IDEMPOTENCY_KEY_INVALID")
            headers["Idempotency-Key"] = retry_key
        # Legacy anon keys are JWTs and may be accepted as Bearer. New
        # publishable keys are deliberately never put in Authorization.
        bearer = str(access_token or "").strip()
        if bearer:
            if not 20 <= len(bearer) <= 8192:
                raise OnboardingError("AUTH_TOKEN_INVALID")
            headers["Authorization"] = f"Bearer {bearer}"
        elif self._anon_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self._anon_key}"
        try:
            if self._transport is not None:
                response = self._transport(method="POST", url=url, json=payload,
                                           headers=headers, timeout=self._timeout)
            else:
                import httpx
                response = httpx.post(url, json=payload, headers=headers,
                                      timeout=self._timeout)
        except Exception:
            raise OnboardingError("ONBOARDING_SERVICE_UNREACHABLE") from None
        status = int(getattr(response, "status_code", 0))
        try:
            data = response.json()
        except Exception:
            data = {}
        if not 200 <= status < 300 or not isinstance(data, dict):
            error_code = (str(data.get("error_code") or "")
                          if isinstance(data, dict) else "")
            if not re.fullmatch(r"[A-Z0-9_]{2,64}", error_code):
                error_code = "ONBOARDING_REQUEST_REJECTED"
            raise OnboardingError(error_code)
        return data

    def list_plans(self) -> dict:
        return self._post("onboarding-plans", {})

    def create_onboarding(self, *, plan_code: str, form: dict,
                          idempotency_key: str,
                          turnstile_token: str | None = None) -> dict:
        # لا يُرسل أي سعر — plan_code فقط، والسعر يُقرأ من billing_plans خادميًا.
        payload = {
            "plan_code": str(plan_code or "").strip().lower(),
            "form": form,
            "turnstile_token": str(turnstile_token or "").strip() or None,
        }
        return self._post("onboarding-create", payload,
                          idempotency_key=idempotency_key)

    def verify_email(self, *, token: str) -> dict:
        return self._post("onboarding-verify-email", {
            "token": str(token or "").strip(),
        })

    def create_invoice(self, *, public_reference: str,
                       status_token: str, idempotency_key: str) -> dict:
        return self._post("onboarding-create-invoice", {
            "public_reference": str(public_reference or "").strip(),
            "status_token": str(status_token or "").strip(),
        }, idempotency_key=idempotency_key)

    def get_status(self, *, public_reference: str, status_token: str) -> dict:
        return self._post("onboarding-status", {
            "public_reference": str(public_reference or "").strip(),
            "status_token": str(status_token or "").strip(),
        })

    def start_google_oauth(self, *, access_token: str,
                           integration_id: str) -> dict:
        return self._post("google-oauth-start", {
            "integration_id": str(integration_id or "").strip(),
        }, access_token=access_token)

    def confirm_google_oauth(self, *, access_token: str,
                             integration_id: str) -> dict:
        return self._post("google-oauth-confirm", {
            "integration_id": str(integration_id or "").strip(),
        }, access_token=access_token)

    def upload_company_profile_document(
            self, *, access_token: str, organization_id: str,
            document: dict) -> dict:
        raw = document.get("data") if isinstance(document, dict) else None
        if not isinstance(raw, (bytes, bytearray)):
            raise OnboardingError("CR_DOCUMENT_INVALID")
        wire_document = {
            "file_name": str(document.get("file_name") or "")[:200],
            "mime_type": str(document.get("mime_type") or "")[:80],
            "content_base64": base64.b64encode(bytes(raw)).decode("ascii"),
            "sha256": str(document.get("sha256") or ""),
        }
        return self._post("company-profile-cr-upload", {
            "organization_id": str(organization_id or "").strip(),
            "document": wire_document,
        }, access_token=access_token)


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


__all__ = [
    "TERMS_VERSION", "PRIVACY_VERSION", "DPA_VERSION", "SUPPORT_EMAIL",
    "COMPANY_SIZES", "INDUSTRIES", "INTEGRATION_PROVIDERS",
    "GMAIL_MINIMAL_SCOPES", "GMAIL_OPTIONAL_LABEL_SCOPES",
    "ONBOARDING_STATUSES", "STATE_TRANSITIONS", "PROGRESS_STEPS_AR",
    "OnboardingError", "can_transition", "assert_transition",
    "progress_tracker", "new_public_reference", "new_idempotency_key",
    "new_one_time_token",
    "hash_token", "consume_one_time_token", "email_token_expiry",
    "oauth_state_expiry", "evaluate_oauth_email", "normalize_email",
    "normalize_mobile_e164", "validate_cr_number", "validate_vat_number",
    "CHECKOUT_PRIMARY_FIELDS", "CHECKOUT_OPTIONAL_FIELDS",
    "CHECKOUT_DEFERRED_FIELDS", "validate_checkout_form",
    "validate_onboarding_form", "validate_cr_document",
    "cr_document_temp_path", "cr_document_org_path", "storage_path_belongs_to",
    "sanitize_safe_payload", "notification_dedupe_key",
    "build_internal_notification", "build_customer_welcome",
    "fetch_public_status", "OnboardingPublicClient",
]
