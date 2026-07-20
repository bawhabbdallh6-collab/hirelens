"""Local customer-journey demo (development preview only).

Pure module: standard library only — no Supabase, no Moyasar, no Google, no
HTTP client imports. Everything it "does" happens inside the mapping the
caller passes (Streamlit ``session_state``); nothing leaves the process.

The mode is forbidden in production: :func:`resolve_demo_mode` raises, and
``config.py`` calls it at startup so a misconfigured production process fails
loudly instead of serving a fake journey.
"""
from __future__ import annotations

import re
import secrets
from typing import Any, Mapping, MutableMapping


DEMO_NOTICE_AR = "هذه معاينة محلية، لم يتم دفع مبلغ أو إنشاء حساب حقيقي."

DEMO_JOURNEY_STATE_KEY = "local_demo_journey"

# الرحلة الجديدة: Checkout مختصر، ثم كل ما بعده محاكاة صريحة.
DEMO_JOURNEY_STEPS = (
    ("checkout", "تم استلام بيانات Checkout المختصرة"),
    ("payment", "الدفع الناجح — محاكاة"),
    ("account_created", "إنشاء الحساب وإرسال رابط التفعيل — محاكاة"),
    ("gmail_connected", "ربط Gmail — محاكاة"),
    ("profile_completion", "استكمال بيانات المنشأة — اختياري"),
)

DEMO_CHECKOUT_FIELDS = frozenset({
    "legal_name_ar", "owner_full_name", "owner_email",
    "owner_mobile_e164", "commercial_registration_number",
    "accept_legal_documents", "authorized_signer_confirmed",
    "vat_number", "billing_email", "promo_code",
})

DEMO_DEFERRED_PROFILE_FIELDS = frozenset({
    "legal_name_en", "industry", "company_size", "country_code", "city",
    "billing_address", "website", "expected_monthly_cv_volume",
    "backup_email",
})

_DEMO_FORBIDDEN_CHECKOUT_FIELDS = frozenset({
    "amount", "amount_halalas", "currency", "organization_id", "password",
    "integration_provider", "integration_email", "inbox_label",
    "historical_import_days", "cr_document", "cr_document_uploaded",
    *DEMO_DEFERRED_PROFILE_FIELDS,
})

_DEMO_LEGAL_DOCUMENTS = {
    "terms": {"version": "demo", "url": "https://hirelens.sa/legal/terms"},
    "privacy": {"version": "demo", "url": "https://hirelens.sa/legal/privacy"},
    "dpa": {"version": "demo", "url": "https://hirelens.sa/legal/dpa"},
}

_TRUTHY = ("1", "true", "yes", "on")


def resolve_demo_mode(app_env: Any, raw_value: Any) -> bool:
    """Boolean parse + hard production ban (raises loudly)."""
    if isinstance(raw_value, bool):
        enabled = raw_value
    else:
        enabled = str(raw_value or "").strip().lower() in _TRUTHY
    environment = str(app_env or "development").strip().lower()
    if enabled and environment == "production":
        raise RuntimeError(
            "LOCAL_CUSTOMER_DEMO_MODE ممنوع في production — عطّل الإعداد في "
            "بيئة التشغيل قبل بدء الخدمة (وضع المعاينة للتطوير فقط).")
    return enabled


def demo_plans() -> list[dict]:
    """الكتالوج المحلي الكامل — نفس شكل صفوف onboarding-plans تمامًا."""
    return [
        {
            "code": "starter",
            "name_ar": "الأساسي",
            "name_en": "Starter",
            "price_halalas": 120000,
            "currency": "SAR",
            "billing_interval": "monthly",
            "cv_limit": 200,
            "user_limit": 2,
            "requires_cr_document": False,
            "payable": True,
            "features_ar": (
                "1,200 ريال شهريًا",
                "حتى 200 سيرة ذاتية",
                "مستخدمان",
                "وظيفتان مفتوحتان",
                "ربط Gmail",
                "تصدير Excel",
                "دعم عبر البريد",
            ),
            "_legal_documents": dict(_DEMO_LEGAL_DOCUMENTS),
        },
        {
            "code": "business",
            "name_ar": "الأعمال",
            "name_en": "Business",
            "price_halalas": 250000,
            "currency": "SAR",
            "billing_interval": "monthly",
            "cv_limit": 1000,
            "user_limit": 5,
            "requires_cr_document": False,
            "payable": True,
            "features_ar": (
                "2,500 ريال شهريًا",
                "حتى 1,000 سيرة ذاتية",
                "5 مستخدمين",
                "10 وظائف مفتوحة",
                "ربط Gmail",
                "تقارير متقدمة",
                "تصدير Excel",
                "دعم أولوية",
            ),
            "_legal_documents": dict(_DEMO_LEGAL_DOCUMENTS),
        },
        {
            "code": "enterprise",
            "name_ar": "المؤسسات",
            "name_en": "Enterprise",
            "price_halalas": None,          # لا زر دفع — تواصل مع المبيعات فقط
            "currency": "SAR",
            "billing_interval": "monthly",
            "cv_limit": None,
            "user_limit": None,
            "requires_cr_document": False,
            "payable": False,
            "features_ar": (
                "السعر حسب الاتفاق",
                "عدد مستخدمين وحدود مخصصة",
                "مشروع أو بيئة مستقلة عند الحاجة",
            ),
            "_legal_documents": dict(_DEMO_LEGAL_DOCUMENTS),
        },
    ]


def plan_is_payable(plan: dict) -> bool:
    """زر الدفع يظهر فقط لباقة بسعر صحيح موجب — Enterprise ليست كذلك أبدًا."""
    price = (plan or {}).get("price_halalas")
    return (isinstance(price, int) and not isinstance(price, bool)
            and price > 0 and (plan or {}).get("payable") is not False)


def new_demo_reference() -> str:
    return "DEMO-" + secrets.token_urlsafe(9)


def _demo_plan(plan_code: Any) -> dict:
    normalized = str(plan_code or "").strip().lower()
    for plan in demo_plans():
        if plan["code"] == normalized:
            return plan
    raise RuntimeError("DEMO_PLAN_NOT_FOUND")


def _normalized_checkout(values: Mapping[str, Any] | None) -> dict[str, Any]:
    source = values if isinstance(values, Mapping) else {}
    forbidden = {
        str(key) for key in source
        if str(key) in _DEMO_FORBIDDEN_CHECKOUT_FIELDS
        or str(key) not in DEMO_CHECKOUT_FIELDS
    }
    if forbidden:
        # لا نضمّن أسماء أو قيم الحقول في الاستثناء العام.
        raise RuntimeError("DEMO_CHECKOUT_FIELD_FORBIDDEN")

    owner_email = str(source.get("owner_email") or "").strip().lower()
    billing_email = str(source.get("billing_email") or "").strip().lower()
    normalized = {
        "legal_name_ar": str(source.get("legal_name_ar") or "").strip()[:160],
        "owner_full_name": str(source.get("owner_full_name") or "").strip()[:120],
        "owner_email": owner_email[:254],
        "owner_mobile_e164": str(
            source.get("owner_mobile_e164") or "").strip()[:20],
        "commercial_registration_number": re.sub(
            r"\D", "", str(source.get("commercial_registration_number") or ""))[:15],
        "accept_legal_documents": source.get("accept_legal_documents") is True,
        "authorized_signer_confirmed":
            source.get("authorized_signer_confirmed") is True,
        "vat_number": re.sub(r"\D", "", str(source.get("vat_number") or ""))[:15],
        # يحاكي default الخادمي، ولا يأخذ بريدًا مؤجلًا من Checkout.
        "billing_email": (billing_email or owner_email)[:254],
        # واجهة فقط؛ لا يغير السعر ولا ينفذ خصمًا.
        "promo_code": str(source.get("promo_code") or "").strip()[:40],
    }
    email_pattern = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    if (
        not 2 <= len(normalized["legal_name_ar"]) <= 160
        or not 2 <= len(normalized["owner_full_name"]) <= 120
        or not 6 <= len(owner_email) <= 254
        or email_pattern.fullmatch(owner_email) is None
        or re.fullmatch(r"\+[1-9][0-9]{7,14}",
                        normalized["owner_mobile_e164"]) is None
        or not 7 <= len(normalized["commercial_registration_number"]) <= 15
        or normalized["accept_legal_documents"] is not True
        or normalized["authorized_signer_confirmed"] is not True
        or (normalized["vat_number"]
            and not 10 <= len(normalized["vat_number"]) <= 15)
        or (billing_email
            and (not 6 <= len(billing_email) <= 254
                 or email_pattern.fullmatch(billing_email) is None))
    ):
        # No field names or submitted values are included in this public demo
        # exception; the real Checkout already renders field-local messages.
        raise RuntimeError("DEMO_CHECKOUT_INVALID")
    return normalized


def start_demo_checkout(
        state: MutableMapping[str, Any], *, plan_code: Any,
        checkout_values: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Start the one-page checkout locally, using catalogue price only.

    The return value contains a fake reference and status proof for local UI
    routing.  Neither value authorizes anything and neither leaves ``state``.
    """
    plan = _demo_plan(plan_code)
    if not plan_is_payable(plan):
        raise RuntimeError("DEMO_PLAN_NOT_PAYABLE")
    checkout = _normalized_checkout(checkout_values)
    journey: dict[str, Any] = {
        "reference": new_demo_reference(),
        "status_token": "DEMO-STATUS-" + secrets.token_urlsafe(12),
        "stage": "checkout",
        "paid": False,
        "account_created": False,
        "activation_invite_sent": False,
        "gmail_connected": False,
        "gmail_provider_email": None,
        "profile_status": "pending",
        "plan_code": plan["code"],
        "plan_name_ar": plan["name_ar"],
        # السعر نسخة عرض من الكتالوج الداخلي فقط، وليس من بيانات النموذج.
        "price_halalas": plan["price_halalas"],
        "currency": plan["currency"],
        "checkout": checkout,
        "summary": {
            "legal_name_ar": checkout["legal_name_ar"],
            "owner_full_name": checkout["owner_full_name"],
            "owner_email": checkout["owner_email"],
        },
        "company_profile": {},
        "cr_document": None,
    }
    state[DEMO_JOURNEY_STATE_KEY] = journey
    return journey


def start_demo_journey(state: MutableMapping[str, Any], *, plan: dict,
                       form_values: dict) -> str:
    """Compatibility wrapper for callers migrating to ``start_demo_checkout``.

    It deliberately copies only the short-checkout allow-list; deferred fields
    from the retired seven-step form are never carried into the new journey.
    """
    source = form_values if isinstance(form_values, dict) else {}
    values = {key: source.get(key) for key in DEMO_CHECKOUT_FIELDS if key in source}
    if "accept_legal_documents" not in values:
        values["accept_legal_documents"] = all(
            source.get(key) is True
            for key in ("terms_accepted", "privacy_accepted", "dpa_accepted"))
    journey = start_demo_checkout(
        state, plan_code=(plan or {}).get("code"), checkout_values=values)
    return str(journey["reference"])


def demo_journey(state: MutableMapping[str, Any]) -> dict | None:
    journey = state.get(DEMO_JOURNEY_STATE_KEY)
    return journey if isinstance(journey, dict) else None


def simulate_successful_payment(state: MutableMapping[str, Any]) -> dict:
    """Simulate verified payment + one-time account creation, idempotently."""
    journey = demo_journey(state)
    if journey is None:
        raise RuntimeError("DEMO_JOURNEY_NOT_STARTED")
    if journey.get("paid") is True:
        return journey
    journey["paid"] = True
    journey["account_created"] = True
    journey["activation_invite_sent"] = True
    journey["stage"] = "account_created"
    state[DEMO_JOURNEY_STATE_KEY] = journey
    return journey


def simulate_gmail_connection(
        state: MutableMapping[str, Any], *, oauth_provider_email: Any = None,
) -> dict[str, Any]:
    """Simulate OAuth completion; the email is never accepted at Checkout."""
    journey = demo_journey(state)
    if journey is None or journey.get("account_created") is not True:
        raise RuntimeError("DEMO_ACCOUNT_NOT_READY")
    if journey.get("gmail_connected") is True:
        return journey
    email = str(oauth_provider_email or "google-account@demo.invalid").strip().lower()
    journey["gmail_connected"] = True
    journey["gmail_provider_email"] = email[:254]
    journey["stage"] = "gmail_connected"
    state[DEMO_JOURNEY_STATE_KEY] = journey
    return journey


def _normalized_profile(values: Mapping[str, Any] | None) -> dict[str, Any]:
    source = values if isinstance(values, Mapping) else {}
    unknown = {str(key) for key in source if str(key) not in DEMO_DEFERRED_PROFILE_FIELDS}
    if unknown:
        raise RuntimeError("DEMO_PROFILE_FIELD_FORBIDDEN")
    result: dict[str, Any] = {}
    for field in DEMO_DEFERRED_PROFILE_FIELDS:
        if field not in source:
            continue
        value = source.get(field)
        if field == "expected_monthly_cv_volume":
            try:
                volume = int(value)
            except (TypeError, ValueError):
                continue
            if 1 <= volume <= 100000:
                result[field] = volume
            continue
        text = str(value or "").strip()
        if text:
            result[field] = text[:400 if field == "billing_address" else 254]
    return result


def complete_demo_company_profile(
        state: MutableMapping[str, Any], *, values: Mapping[str, Any] | None,
        document_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Save deferred fields and non-secret document metadata in memory only."""
    journey = demo_journey(state)
    if journey is None or journey.get("account_created") is not True:
        raise RuntimeError("DEMO_ACCOUNT_NOT_READY")
    journey["company_profile"] = _normalized_profile(values)
    if isinstance(document_metadata, Mapping):
        # لا نحفظ bytes أو نص المستند في رحلة المعاينة.
        journey["cr_document"] = {
            key: document_metadata.get(key)
            for key in ("extension", "sha256", "size_bytes")
            if document_metadata.get(key) is not None
        } or None
    journey["profile_status"] = "completed"
    journey["stage"] = "profile_completion"
    state[DEMO_JOURNEY_STATE_KEY] = journey
    return journey


def skip_demo_company_profile(state: MutableMapping[str, Any]) -> dict[str, Any]:
    """Mark the optional step skipped without affecting the simulated account."""
    journey = demo_journey(state)
    if journey is None or journey.get("account_created") is not True:
        raise RuntimeError("DEMO_ACCOUNT_NOT_READY")
    journey["profile_status"] = "skipped"
    journey["stage"] = "profile_completion"
    state[DEMO_JOURNEY_STATE_KEY] = journey
    return journey


def demo_progress(journey: dict | None) -> list[dict]:
    """Deterministic progress; no stage is complete before its simulation."""
    data = journey if isinstance(journey, dict) else {}
    done = {
        "checkout": bool(data),
        "payment": data.get("paid") is True,
        "account_created": data.get("account_created") is True,
        "gmail_connected": data.get("gmail_connected") is True,
        "profile_completion": data.get("profile_status") in {"completed", "skipped"},
    }
    current_key = next((key for key, _ in DEMO_JOURNEY_STEPS if not done[key]), None)
    rows = []
    for key, label in DEMO_JOURNEY_STEPS:
        rows.append({
            "key": key,
            "label_ar": label,
            "done": done[key],
            "current": key == current_key,
        })
    return rows


__all__ = [
    "DEMO_NOTICE_AR", "DEMO_JOURNEY_STATE_KEY", "DEMO_JOURNEY_STEPS",
    "DEMO_CHECKOUT_FIELDS", "DEMO_DEFERRED_PROFILE_FIELDS",
    "resolve_demo_mode", "demo_plans", "plan_is_payable",
    "new_demo_reference", "start_demo_checkout", "start_demo_journey",
    "demo_journey", "simulate_successful_payment",
    "simulate_gmail_connection", "complete_demo_company_profile",
    "skip_demo_company_profile", "demo_progress",
]
