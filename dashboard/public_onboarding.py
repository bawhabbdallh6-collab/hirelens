"""One-page public Checkout for self-service HireLens subscriptions."""
from __future__ import annotations

import json
import hashlib
from urllib.parse import urlsplit

import streamlit as st
import streamlit.components.v1 as components

import config
import local_demo
import onboarding
from onboarding_shared import (
    edge_client,
    public_error,
    render_public_shell,
    safe_moyasar_url,
    set_public_view,
)
from public_plan_details import load_public_plans


_PLAN_SCOPE_KEY = "checkout_plan_code"
_ERRORS_KEY = "checkout_validation_errors"
_FIRST_INVALID_KEY = "checkout_first_invalid"
_CREATE_KEY = "checkout_create_idempotency_key"
_INVOICE_KEY = "checkout_invoice_idempotency_key"

_FIELD_KEYS = {
    "legal_name_ar": "checkout_legal_name_ar",
    "owner_full_name": "checkout_owner_full_name",
    "owner_email": "checkout_owner_email",
    "owner_mobile_e164": "checkout_owner_mobile_e164",
    "commercial_registration_number": "checkout_cr_number",
    "vat_number": "checkout_vat_number",
    "billing_email": "checkout_billing_email",
    "promo_code": "checkout_promo_code",
    "accept_legal_documents": "checkout_accept_legal_documents",
    "authorized_signer_confirmed": "checkout_authorized_signer_confirmed",
}

_FIELD_LABELS = {
    "legal_name_ar": "اسم المنشأة",
    "owner_full_name": "اسم مسؤول الحساب",
    "owner_email": "البريد الوظيفي",
    "owner_mobile_e164": "رقم الجوال",
    "commercial_registration_number": "رقم السجل التجاري",
    "vat_number": "الرقم الضريبي — اختياري",
    "billing_email": "بريد الفاتورة — اختياري",
    "promo_code": "الرمز الترويجي — اختياري",
    "accept_legal_documents": "الموافقة على الوثائق القانونية",
    "authorized_signer_confirmed": "تأكيد التفويض",
}

_ERROR_AR = {
    "LEGAL_NAME_AR_INVALID": "أدخل اسم منشأة صحيحًا من حرفين على الأقل.",
    "OWNER_FULL_NAME_INVALID": "أدخل اسم مسؤول الحساب من حرفين على الأقل.",
    "OWNER_EMAIL_INVALID": "أدخل بريدًا وظيفيًا صحيحًا.",
    "OWNER_MOBILE_E164_INVALID": "أدخل رقم جوال صحيحًا، مثل 05xxxxxxxx.",
    "COMMERCIAL_REGISTRATION_NUMBER_INVALID":
        "أدخل رقم سجل تجاري صحيحًا من 7 إلى 15 رقمًا.",
    "VAT_NUMBER_INVALID": "تحقق من الرقم الضريبي أو اتركه فارغًا.",
    "BILLING_EMAIL_INVALID": "تحقق من بريد الفاتورة أو اتركه فارغًا.",
    "ACCEPTANCE_REQUIRED": "هذا التأكيد مطلوب للانتقال إلى الدفع.",
}


def _clear_checkout_widgets() -> None:
    for key in list(st.session_state):
        if str(key).startswith("checkout_"):
            st.session_state.pop(key, None)


def _scope_checkout(plan_code: str) -> None:
    current = str(st.session_state.get(_PLAN_SCOPE_KEY) or "")
    if current and current != plan_code:
        _clear_checkout_widgets()
    st.session_state[_PLAN_SCOPE_KEY] = plan_code


def _error(field: str) -> None:
    code = str((st.session_state.get(_ERRORS_KEY) or {}).get(field) or "")
    if code:
        st.caption(f"⚠️ {_ERROR_AR.get(code, 'راجع هذا الحقل وحاول مجددًا.')}")


def _focus_first_invalid() -> None:
    field = str(st.session_state.pop(_FIRST_INVALID_KEY, "") or "")
    label = _FIELD_LABELS.get(field)
    if not label:
        return
    # The label comes exclusively from the static allow-list above.  This tiny
    # helper only improves keyboard/error navigation; it sends no data out.
    encoded = json.dumps(label, ensure_ascii=False)
    components.html(
        f"""<script>
        setTimeout(() => {{
          const label = {encoded};
          const inputs = [...parent.document.querySelectorAll('input')];
          const target = inputs.find((node) => node.getAttribute('aria-label') === label);
          if (target) {{
            target.scrollIntoView({{behavior: 'smooth', block: 'center'}});
            target.focus({{preventScroll: true}});
          }}
        }}, 250);
        </script>""",
        height=0,
    )


def _legal_documents(plan: dict) -> dict[str, dict[str, str]] | None:
    source = plan.get("_legal_documents")
    if not isinstance(source, dict):
        return None
    result: dict[str, dict[str, str]] = {}
    for code in ("terms", "privacy", "dpa"):
        row = source.get(code)
        if not isinstance(row, dict):
            return None
        version = str(row.get("version") or "").strip()
        url = str(row.get("url") or "").strip()
        try:
            parsed = urlsplit(url)
        except ValueError:
            return None
        if (not version or len(version) > 40 or parsed.scheme != "https"
                or not parsed.hostname):
            return None
        result[code] = {"version": version, "url": parsed.geturl()}
    return result


def _render_plan_summary(plan: dict) -> None:
    name = str(plan.get("name_ar") or plan.get("name_en") or "الباقة")
    price = plan.get("price_halalas")
    with st.container(border=True, key="checkout_plan_summary"):
        left, right = st.columns([3, 1])
        with left:
            st.subheader(name)
            if isinstance(price, int) and not isinstance(price, bool):
                st.markdown(
                    f'<div class="onb-price">{price / 100:,.0f} ر.س شهريًا</div>',
                    unsafe_allow_html=True,
                )
            features = plan.get("features_ar") or ()
            for feature in list(features)[:4]:
                st.write(f"✓ {feature}")
        with right:
            if st.button("تغيير الباقة", key="checkout_change_plan", width="stretch"):
                set_public_view("plans")
        st.caption("يمكنك إكمال إعدادات المنشأة وربط Gmail بعد تأكيد الدفع.")


def _form_values(legal_documents: dict[str, dict[str, str]]) -> dict:
    return {
        field: st.session_state.get(widget_key)
        for field, widget_key in _FIELD_KEYS.items()
    } | {
        "terms_version_seen": legal_documents["terms"]["version"],
        "privacy_version_seen": legal_documents["privacy"]["version"],
        "dpa_version_seen": legal_documents["dpa"]["version"],
    }


def _render_legal_links(documents: dict[str, dict[str, str]]) -> None:
    columns = st.columns(3)
    labels = {
        "terms": "شروط الاستخدام",
        "privacy": "سياسة الخصوصية",
        "dpa": "اتفاقية معالجة البيانات",
    }
    for column, code in zip(columns, ("terms", "privacy", "dpa")):
        column.link_button(
            f"{labels[code]} — {documents[code]['version']}",
            documents[code]["url"],
            width="stretch",
        )


def _render_checkout_form(plan: dict, documents: dict[str, dict[str, str]]) -> bool:
    price = plan.get("price_halalas")
    price_text = f"{price / 100:,.0f}" if isinstance(price, int) else "—"
    _render_legal_links(documents)
    with st.container(border=True, key="checkout_form_card"):
        with st.form("customer_checkout", clear_on_submit=False):
            st.subheader("بيانات الاشتراك")
            st.text_input(
                _FIELD_LABELS["legal_name_ar"],
                key=_FIELD_KEYS["legal_name_ar"],
                placeholder="مثال: شركة التقنية المتقدمة",
                autocomplete="organization",
                max_chars=160,
            )
            _error("legal_name_ar")
            st.text_input(
                _FIELD_LABELS["owner_full_name"],
                key=_FIELD_KEYS["owner_full_name"],
                placeholder="الاسم الكامل",
                autocomplete="name",
                max_chars=120,
            )
            _error("owner_full_name")
            c1, c2 = st.columns(2)
            with c1:
                st.text_input(
                    _FIELD_LABELS["owner_email"],
                    key=_FIELD_KEYS["owner_email"],
                    placeholder="name@company.sa",
                    autocomplete="email",
                    max_chars=254,
                )
                _error("owner_email")
            with c2:
                st.text_input(
                    _FIELD_LABELS["owner_mobile_e164"],
                    key=_FIELD_KEYS["owner_mobile_e164"],
                    placeholder="05xxxxxxxx",
                    autocomplete="tel",
                    max_chars=24,
                )
                _error("owner_mobile_e164")
            st.text_input(
                _FIELD_LABELS["commercial_registration_number"],
                key=_FIELD_KEYS["commercial_registration_number"],
                placeholder="أرقام فقط",
                max_chars=20,
            )
            _error("commercial_registration_number")

            with st.expander("بيانات الفاتورة — اختياري", expanded=False):
                st.text_input(
                    _FIELD_LABELS["vat_number"],
                    key=_FIELD_KEYS["vat_number"],
                    placeholder="اتركه فارغًا إن لم ينطبق",
                    max_chars=20,
                )
                _error("vat_number")
                st.text_input(
                    _FIELD_LABELS["billing_email"],
                    key=_FIELD_KEYS["billing_email"],
                    placeholder="يُستخدم البريد الوظيفي تلقائيًا عند تركه فارغًا",
                    autocomplete="email",
                    max_chars=254,
                )
                _error("billing_email")
                st.text_input(
                    _FIELD_LABELS["promo_code"],
                    key=_FIELD_KEYS["promo_code"],
                    placeholder="واجهة تجريبية — لا يطبق خصمًا حاليًا",
                    max_chars=40,
                )
                st.caption("الرمز الترويجي لا يغيّر السعر في الإصدار الحالي.")

            st.checkbox(
                "قرأت وأوافق على شروط الاستخدام وسياسة الخصوصية وDPA",
                key=_FIELD_KEYS["accept_legal_documents"],
            )
            _error("accept_legal_documents")
            st.checkbox(
                "أؤكد أنني مخوّل بالاشتراك والتوقيع باسم المنشأة",
                key=_FIELD_KEYS["authorized_signer_confirmed"],
            )
            _error("authorized_signer_confirmed")
            submitted = st.form_submit_button(
                f"الانتقال للدفع — {price_text} ر.س شهريًا",
                type="primary",
                width="stretch",
            )
        st.caption("الدفع يتم عبر صفحة ميسر الآمنة.")
        st.caption("يمكن إلغاء الاشتراك حسب السياسة.")
        st.caption("لن يتم طلب كلمة مرور البريد الإلكتروني.")
    return submitted


def _validation_failed(validation: dict) -> None:
    errors = dict(validation.get("errors") or {})
    st.session_state[_ERRORS_KEY] = errors
    order = (
        *onboarding.CHECKOUT_PRIMARY_FIELDS,
        "vat_number", "billing_email", "accept_legal_documents",
        "authorized_signer_confirmed",
    )
    first = next((field for field in order if field in errors), "")
    if first:
        st.session_state[_FIRST_INVALID_KEY] = first
    st.rerun()


def _open_payment(url: str) -> None:
    """Offer an already allow-listed Moyasar URL as an explicit navigation."""
    st.success("تم تجهيز صفحة الدفع الآمنة.")
    st.link_button("متابعة إلى ميسر", url, type="primary", width="stretch")
    # Keep navigation user-initiated. Besides preserving the Checkout context,
    # this avoids embedding a provider-controlled path/query inside a script.


def _submit_checkout(plan: dict, documents: dict[str, dict[str, str]]) -> None:
    validation = onboarding.validate_checkout_form(_form_values(documents))
    if not validation.get("ok"):
        _validation_failed(validation)
        return
    st.session_state.pop(_ERRORS_KEY, None)
    form = dict(validation["cleaned"])

    if config.LOCAL_CUSTOMER_DEMO_MODE:
        demo_values = {
            field: form.get(field)
            for field in local_demo.DEMO_CHECKOUT_FIELDS
            if field in form
        }
        journey = local_demo.start_demo_checkout(
            st.session_state,
            plan_code=str(plan.get("code") or ""),
            checkout_values=demo_values,
        )
        reference = str(journey["reference"])
        st.session_state["onboarding_public_reference"] = reference
        st.session_state["onboarding_status_token"] = str(journey["status_token"])
        set_public_view("onboarding-status", ref=reference)
        return

    create_key = st.session_state.setdefault(
        _CREATE_KEY, onboarding.new_idempotency_key())
    invoice_key = st.session_state.setdefault(
        _INVOICE_KEY, onboarding.new_idempotency_key())
    try:
        client = edge_client()
        created = client.create_onboarding(
            plan_code=str(plan.get("code") or ""),
            form=form,
            idempotency_key=create_key,
            turnstile_token=st.session_state.get("onboarding_turnstile_token"),
        )
        reference = str(created.get("public_reference") or "")
        proof = str(created.get("status_token") or "")
        if not reference or not proof:
            raise onboarding.OnboardingError("ONBOARDING_CREATE_RESPONSE_INVALID")
        st.session_state["onboarding_public_reference"] = reference
        st.session_state["onboarding_status_token"] = proof
        invoice = client.create_invoice(
            public_reference=reference,
            status_token=proof,
            idempotency_key=invoice_key,
        )
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return

    payment_url = safe_moyasar_url(invoice.get("hosted_payment_url"))
    if payment_url:
        reference_scope = hashlib.sha256(
            reference.encode("utf-8")).hexdigest()[:16]
        st.session_state[
            f"onboarding_invoice_url_{reference_scope}"] = payment_url
        _open_payment(payment_url)
        return
    st.info("جارٍ تجهيز صفحة الدفع. يمكنك متابعة الحالة دون إعادة إدخال بياناتك.")
    set_public_view("onboarding-status", ref=reference)


def render_public_onboarding(plan_code: str) -> None:
    render_public_shell(
        "إتمام الاشتراك",
        "Checkout واحد وسريع؛ إعداد Gmail وبيانات المنشأة الإضافية يأتيان بعد الدفع.",
    )
    if config.LOCAL_CUSTOMER_DEMO_MODE:
        st.warning(local_demo.DEMO_NOTICE_AR)
    normalized = str(plan_code or "").strip().lower()
    _scope_checkout(normalized)
    try:
        plans = load_public_plans()
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return
    plan = next((row for row in plans if str(row.get("code")) == normalized), None)
    if not plan:
        st.error("الباقة المطلوبة غير متاحة.")
        return
    if not local_demo.plan_is_payable(plan):
        st.info("باقة المؤسسات تُجهّز عبر فريق المبيعات ولا تعرض دفعًا تلقائيًا.")
        st.link_button("تواصل مع المبيعات", "mailto:sales@hirelens.sa")
        return
    documents = _legal_documents(plan)
    if documents is None:
        st.error("تعذر تحميل الوثائق القانونية الحالية. لم يتم فتح Checkout.")
        return

    _render_plan_summary(plan)
    _focus_first_invalid()
    if _render_checkout_form(plan, documents):
        _submit_checkout(plan, documents)


def render_email_verification(token: str) -> None:
    """Legacy recovery route for requests created before migration 009.

    The new Checkout never links here or requires this step.  Keeping the
    handler temporarily prevents already-issued, single-use links from being
    broken during rollout.
    """
    render_public_shell(
        "التحقق من طلب سابق",
        "هذه الصفحة مخصصة فقط لطلبات بدأت قبل تحديث Checkout.",
    )
    raw = str(token or "").strip()
    if not raw:
        st.error("رابط التحقق غير صالح.")
        return
    fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if st.session_state.get("onboarding_verified_token_hash") == fingerprint:
        if st.button("متابعة الطلب السابق", type="primary"):
            set_public_view(
                "onboarding-status",
                ref=str(st.session_state.get("onboarding_public_reference") or ""),
            )
        return
    try:
        result = edge_client().verify_email(token=raw)
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return
    reference = str(result.get("public_reference") or "")
    proof = str(result.get("status_token") or "")
    if not reference or not proof:
        st.error("تعذر إصدار رمز متابعة آمن.")
        return
    st.session_state["onboarding_verified_token_hash"] = fingerprint
    st.session_state["onboarding_public_reference"] = reference
    st.session_state["onboarding_status_token"] = proof
    st.success("تم التحقق من الطلب السابق.")
    if st.button("متابعة الطلب السابق", type="primary", key="legacy_verified_continue"):
        set_public_view("onboarding-status", ref=reference)


__all__ = ["render_public_onboarding", "render_email_verification"]
