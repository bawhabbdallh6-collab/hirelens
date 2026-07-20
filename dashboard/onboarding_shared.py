"""Shared public-onboarding UI helpers (publishable key only)."""
from __future__ import annotations

from urllib.parse import urlsplit

import streamlit as st

import config
import onboarding


PUBLIC_ERROR_AR = {
    "ONBOARDING_DISABLED": "خدمة الاشتراك الذاتي غير مهيأة حاليًا.",
    "ONBOARDING_SERVICE_UNREACHABLE": "تعذر الوصول إلى خدمة الاشتراك. حاول لاحقًا.",
    "ONBOARDING_REQUEST_REJECTED": "تعذر إكمال الطلب. راجع البيانات وحاول مجددًا.",
    "CHECKOUT_FIELD_NOT_ALLOWED": "يحتوي الطلب على حقل غير مسموح في Checkout.",
    "CLIENT_TRUST_FIELD_FORBIDDEN": "تعذر قبول بيانات دفع أو صلاحيات من المتصفح.",
    "LEGAL_ACCEPTANCE_REQUIRED": "يلزم قبول الوثائق القانونية وتأكيد التفويض.",
    "LEGAL_VERSION_STALE": "تم تحديث إحدى الوثائق القانونية. راجعها ثم حاول مجددًا.",
    "PLAN_NOT_FOUND": "الباقة غير متاحة حاليًا.",
    "ENTERPRISE_CONTACT_SALES": "باقة المؤسسات تتطلب التواصل مع فريق المبيعات.",
    "EMAIL_VERIFICATION_REQUIRED": "تحقق من بريدك أولًا قبل إنشاء الفاتورة.",
    "STATUS_PROOF_INVALID": "رمز متابعة الطلب غير صالح أو منتهي.",
    "TOKEN_EXPIRED": "انتهت صلاحية رابط التحقق.",
    "TOKEN_ALREADY_USED": "استُخدم رابط التحقق سابقًا.",
    "RATE_LIMITED": "تم تجاوز عدد المحاولات. انتظر قليلًا ثم حاول مجددًا.",
    "TURNSTILE_REQUIRED": "تعذر التحقق من طلب المتصفح. أعد تحميل الصفحة.",
    "INVOICE_CREATION_IN_PROGRESS": "جارٍ إنشاء الفاتورة. انتظر لحظات ثم حدّث الحالة.",
    "INVOICE_CREATION_RECONCILIATION_REQUIRED":
        "تعذر تأكيد نتيجة إنشاء الفاتورة. تواصل مع الدعم قبل المحاولة مجددًا.",
    "INVOICE_RECONCILIATION_REQUIRED":
        "تعذر تأكيد نتيجة إنشاء الفاتورة. تواصل مع الدعم قبل المحاولة مجددًا.",
}

PUBLIC_CSS = """
<style>
.onb-wrap {direction:rtl;text-align:right;max-width:1050px;margin:0 auto;}
.onb-hero {padding:1.4rem 0 .8rem;}
.onb-hero h1 {color:#0F172A;font-size:2rem;margin:0 0 .5rem;}
.onb-hero p,.onb-muted {color:#64748B;line-height:1.8;}
.onb-card {background:#fff;border:1px solid #E2E8F0;border-radius:14px;
  padding:1.25rem;margin:.8rem 0;box-shadow:0 1px 2px rgb(15 23 42 / .04);}
.onb-price {font-size:1.65rem;font-weight:750;color:#4F46E5;}
.onb-step {border-right:3px solid #CBD5E1;padding:.45rem .8rem;margin:.35rem 0;}
.onb-step.done {border-color:#16A34A;color:#166534;}
.onb-step.current {border-color:#4F46E5;background:#EEF2FF;color:#3730A3;}
.onb-section-title {font-size:1.15rem;font-weight:700;color:#0F172A;margin:.5rem 0 1rem;}
[data-testid="stForm"], [data-testid="stVerticalBlockBorderWrapper"] {direction:rtl;}
input, textarea {text-align:right !important;direction:rtl !important;}
</style>
"""


def render_public_shell(title: str, subtitle: str) -> None:
    st.markdown(PUBLIC_CSS, unsafe_allow_html=True)
    st.markdown(
        f'<div class="onb-wrap"><div class="onb-hero"><h1>{title}</h1>'
        f'<p>{subtitle}</p></div></div>', unsafe_allow_html=True)


def edge_client() -> onboarding.OnboardingPublicClient:
    base_url = str(config.SUPABASE_URL or "").rstrip("/")
    key = str(config.SUPABASE_PUBLISHABLE_KEY or config.SUPABASE_ANON_KEY or "")
    if not base_url or not key:
        raise onboarding.OnboardingError("ONBOARDING_DISABLED")
    return onboarding.OnboardingPublicClient(
        functions_base_url=f"{base_url}/functions/v1", anon_key=key)


def public_error(error: Exception) -> str:
    code = getattr(error, "error_code", "ONBOARDING_REQUEST_REJECTED")
    return PUBLIC_ERROR_AR.get(str(code), "تعذر إكمال العملية بأمان. حاول لاحقًا.")


def set_public_view(view: str, **params: str) -> None:
    values = {"view": str(view)}
    values.update({key: str(value) for key, value in params.items() if value})
    st.query_params.clear()
    for key, value in values.items():
        st.query_params[key] = value
    st.rerun()


def format_price(price_halalas: object, interval: str = "monthly") -> str:
    if not isinstance(price_halalas, int):
        return "حسب النطاق"
    cadence = "شهريًا" if interval == "monthly" else "سنويًا"
    return f"{price_halalas / 100:,.0f} ر.س {cadence}"


def safe_moyasar_url(value: object) -> str | None:
    try:
        parsed = urlsplit(str(value or ""))
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "moyasar.com" or host.endswith(".moyasar.com")):
        return None
    return parsed.geturl()


def safe_google_authorization_url(value: object) -> str | None:
    try:
        parsed = urlsplit(str(value or ""))
    except ValueError:
        return None
    return parsed.geturl() if (parsed.scheme == "https"
                               and parsed.hostname == "accounts.google.com") else None


__all__ = [
    "PUBLIC_ERROR_AR", "PUBLIC_CSS", "render_public_shell", "edge_client",
    "public_error", "set_public_view", "format_price", "safe_moyasar_url",
    "safe_google_authorization_url",
]
