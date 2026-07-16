"""Seven-step public self-service onboarding form (Arabic RTL)."""
from __future__ import annotations

import base64
import hashlib

import streamlit as st

import onboarding
from onboarding_shared import edge_client, public_error, render_public_shell, set_public_view
from public_plan_details import load_public_plans


_FORM_KEY = "onb_form_values"
_DOCUMENT_KEY = "onb_cr_document"
_STEP_KEY = "onb_form_step"
_IDEMPOTENCY_KEY = "onb_create_idempotency_key"
_PLAN_SCOPE_KEY = "onb_plan_code"
_STEPS = (
    "بيانات المنشأة", "مسؤول الحساب", "الفوترة", "بريد الربط",
    "المستندات", "الشروط", "المراجعة النهائية",
)


def _values() -> dict:
    return st.session_state.setdefault(_FORM_KEY, {})


def _save(**values: object) -> None:
    _values().update(values)


def _go(step: int) -> None:
    st.session_state[_STEP_KEY] = max(0, min(len(_STEPS) - 1, step))
    st.rerun()


def _step_header(step: int) -> None:
    st.progress((step + 1) / len(_STEPS), text=f"الخطوة {step + 1} من {len(_STEPS)}")
    st.markdown(f'<div class="onb-section-title">{_STEPS[step]}</div>',
                unsafe_allow_html=True)


def _navigation(step: int, *, submitted: bool) -> None:
    if not submitted:
        return
    _go(step + 1)


def _clear_removed_document() -> None:
    """A file-uploader X action must revoke the previously staged bytes."""
    if st.session_state.get("onb_cr_uploader") is None:
        st.session_state.pop(_DOCUMENT_KEY, None)


def _organization_step(step: int) -> None:
    data = _values()
    with st.form("onb_org_step"):
        legal_name_ar = st.text_input(
            "الاسم القانوني بالعربية", value=data.get("legal_name_ar", ""),
            placeholder="مثال: شركة التقنية المتقدمة")
        legal_name_en = st.text_input(
            "الاسم القانوني بالإنجليزية - اختياري",
            value=data.get("legal_name_en", ""), placeholder="Example: Advanced Tech Co.")
        c1, c2 = st.columns(2)
        commercial_registration_number = c1.text_input(
            "رقم السجل التجاري", value=data.get("commercial_registration_number", ""),
            placeholder="أرقام فقط")
        vat_number = c2.text_input(
            "الرقم الضريبي - اختياري", value=data.get("vat_number", ""),
            placeholder="أرقام فقط")
        c3, c4 = st.columns(2)
        industry_options = list(onboarding.INDUSTRIES)
        industry = c3.selectbox(
            "القطاع", industry_options,
            index=industry_options.index(data.get("industry"))
            if data.get("industry") in industry_options else 0)
        sizes = list(onboarding.COMPANY_SIZES)
        company_size = c4.selectbox(
            "حجم المنشأة", sizes,
            index=sizes.index(data.get("company_size"))
            if data.get("company_size") in sizes else 0)
        city = st.text_input("المدينة", value=data.get("city", ""),
                             placeholder="مثال: الرياض")
        billing_address = st.text_area(
            "عنوان الفوترة", value=data.get("billing_address", ""),
            placeholder="العنوان الوطني أو عنوان المنشأة", max_chars=400)
        website = st.text_input(
            "الموقع الإلكتروني - اختياري", value=data.get("website", ""),
            placeholder="https://example.sa")
        expected_monthly_cv_volume = st.number_input(
            "الحجم المتوقع للسير شهريًا", min_value=1, max_value=100000,
            value=int(data.get("expected_monthly_cv_volume") or 100), step=1)
        submitted = st.form_submit_button("التالي", type="primary")
    if submitted:
        _save(legal_name_ar=legal_name_ar, legal_name_en=legal_name_en,
              commercial_registration_number=commercial_registration_number,
              vat_number=vat_number, industry=industry, company_size=company_size,
              city=city, billing_address=billing_address, website=website,
              expected_monthly_cv_volume=int(expected_monthly_cv_volume))
    _navigation(step, submitted=submitted)


def _owner_step(step: int) -> None:
    data = _values()
    with st.form("onb_owner_step"):
        owner_full_name = st.text_input(
            "اسم مسؤول الحساب", value=data.get("owner_full_name", ""),
            placeholder="الاسم الكامل")
        owner_job_title = st.text_input(
            "المسمى الوظيفي", value=data.get("owner_job_title", ""),
            placeholder="مثال: مدير الموارد البشرية")
        owner_email = st.text_input(
            "البريد الإلكتروني", value=data.get("owner_email", ""),
            placeholder="name@company.sa")
        owner_mobile_e164 = st.text_input(
            "رقم الجوال", value=data.get("owner_mobile_e164", ""),
            placeholder="مثال: 05xxxxxxxx")
        submitted = st.form_submit_button("التالي", type="primary")
    if st.button("السابق", key="onb_owner_back"):
        _go(step - 1)
    if submitted:
        _save(owner_full_name=owner_full_name, owner_job_title=owner_job_title,
              owner_email=owner_email, owner_mobile_e164=owner_mobile_e164)
    _navigation(step, submitted=submitted)


def _billing_step(step: int) -> None:
    data = _values()
    with st.form("onb_billing_step"):
        billing_email = st.text_input(
            "بريد الفوترة", value=data.get("billing_email", data.get("owner_email", "")),
            placeholder="billing@company.sa")
        backup_email = st.text_input(
            "بريد احتياطي - اختياري", value=data.get("backup_email", ""),
            placeholder="backup@company.sa")
        st.caption("لن تُطلب بيانات البطاقة داخل HireLens؛ الدفع يتم في صفحة ميسر المستضافة.")
        submitted = st.form_submit_button("التالي", type="primary")
    if st.button("السابق", key="onb_billing_back"):
        _go(step - 1)
    if submitted:
        _save(billing_email=billing_email, backup_email=backup_email)
    _navigation(step, submitted=submitted)


def _integration_step(step: int) -> None:
    data = _values()
    provider_labels = {"gmail": "Gmail / Google Workspace"}
    providers = {
        value: provider_labels.get(value, value)
        for value in onboarding.INTEGRATION_PROVIDERS
    }
    with st.form("onb_integration_step"):
        current = data.get("integration_provider", "gmail")
        integration_provider = st.selectbox(
            "مزوّد بريد التوظيف", list(providers),
            format_func=lambda value: providers[value],
            index=list(providers).index(current) if current in providers else 0)
        integration_email = st.text_input(
            "بريد استقبال السير", value=data.get("integration_email", ""),
            placeholder="careers@company.sa")
        inbox_label = st.text_input(
            "اسم التصنيف - اختياري", value=data.get("inbox_label", ""),
            placeholder="مثال: CV")
        historical_import_days = st.number_input(
            "عدد أيام الاستيراد التاريخي", min_value=0, max_value=365,
            value=int(data.get("historical_import_days", 30)), step=1)
        st.caption(
            "لا نطلب كلمة مرور البريد. الربط يتم لاحقًا عبر OAuth بأقل صلاحية "
            "لازمة لقراءة الرسائل وإدارة وسوم المعالجة.")
        submitted = st.form_submit_button("التالي", type="primary")
    if st.button("السابق", key="onb_integration_back"):
        _go(step - 1)
    if submitted:
        _save(integration_provider=integration_provider,
              integration_email=integration_email, inbox_label=inbox_label,
              historical_import_days=int(historical_import_days))
    _navigation(step, submitted=submitted)


def _document_step(step: int, *, required: bool) -> None:
    st.caption("الصيغ المسموحة PDF أو JPG أو PNG، وبحد أقصى 10MB. التخزين خاص.")
    uploaded = st.file_uploader(
        "مستند السجل التجاري" + (" (مطلوب)" if required else " - اختياري"),
        type=["pdf", "jpg", "jpeg", "png"], key="onb_cr_uploader",
        on_change=_clear_removed_document)
    error = None
    if uploaded is not None:
        raw = uploaded.getvalue()
        validation = onboarding.validate_cr_document(
            uploaded.name, raw, getattr(uploaded, "type", None))
        if validation.get("ok"):
            st.success("المستند صالح للرفع الخاص.")
            st.session_state[_DOCUMENT_KEY] = {
                "file_name": f"document.{validation['extension']}",
                "mime_type": getattr(uploaded, "type", None),
                "content_base64": base64.b64encode(raw).decode("ascii"),
                "sha256": validation["sha256"],
            }
        else:
            error = str(validation.get("error_code") or "CR_DOCUMENT_INVALID")
            st.error("المستند غير مسموح أو لا يطابق نوعه.")
    c1, c2 = st.columns(2)
    if c1.button("السابق", key="onb_document_back"):
        _go(step - 1)
    if c2.button("التالي", type="primary", key="onb_document_next"):
        if error or (required and not st.session_state.get(_DOCUMENT_KEY)):
            st.error("أرفق مستندًا صالحًا للمتابعة.")
            return
        _save(cr_document_uploaded=bool(st.session_state.get(_DOCUMENT_KEY)))
        _go(step + 1)


def _terms_step(step: int, legal_documents: dict) -> None:
    data = _values()
    documents = legal_documents if isinstance(legal_documents, dict) else {}
    expected = {}
    for code in ("terms", "privacy", "dpa"):
        document = documents.get(code)
        if not isinstance(document, dict):
            st.error("تعذر تحميل الوثائق القانونية الحالية. حاول لاحقًا.")
            return
        version = str(document.get("version") or "").strip()
        url = str(document.get("url") or "").strip()
        if not version or not url.startswith("https://"):
            st.error("تعذر التحقق من إصدار الوثائق القانونية الحالية.")
            return
        expected[code] = {"version": version, "url": url}
    st.markdown(
        f"[شروط الاستخدام — الإصدار {expected['terms']['version']}]"
        f"({expected['terms']['url']})  \n"
        f"[سياسة الخصوصية — الإصدار {expected['privacy']['version']}]"
        f"({expected['privacy']['url']})  \n"
        f"[اتفاقية معالجة البيانات — الإصدار {expected['dpa']['version']}]"
        f"({expected['dpa']['url']})")
    with st.form("onb_terms_step"):
        terms = st.checkbox("قرأت وأوافق على شروط الاستخدام", value=bool(data.get("terms_accepted")))
        privacy = st.checkbox("قرأت وأوافق على سياسة الخصوصية", value=bool(data.get("privacy_accepted")))
        dpa = st.checkbox("قرأت وأوافق على اتفاقية معالجة البيانات", value=bool(data.get("dpa_accepted")))
        signer = st.checkbox(
            "أؤكد أنني مخول بالتوقيع والاشتراك باسم المنشأة",
            value=bool(data.get("authorized_signer_confirmed")))
        submitted = st.form_submit_button("التالي", type="primary")
    if st.button("السابق", key="onb_terms_back"):
        _go(step - 1)
    if submitted:
        _save(terms_accepted=terms, privacy_accepted=privacy,
              dpa_accepted=dpa, authorized_signer_confirmed=signer,
              terms_version_seen=expected["terms"]["version"],
              privacy_version_seen=expected["privacy"]["version"],
              dpa_version_seen=expected["dpa"]["version"])
    _navigation(step, submitted=submitted)


def _review_step(step: int, plan: dict, *, required_document: bool) -> None:
    data = _values()
    validation = onboarding.validate_onboarding_form(
        data, cr_document_required=required_document)
    st.subheader("راجع الطلب قبل الإرسال")
    st.write("المنشأة:", data.get("legal_name_ar") or "—")
    st.write("مسؤول الحساب:", data.get("owner_full_name") or "—")
    st.write("البريد:", data.get("owner_email") or "—")
    st.write("بريد الربط:", data.get("integration_email") or "—")
    st.write("الباقة:", plan.get("name_ar") or plan.get("name_en") or plan.get("code"))
    st.caption("بعد الإرسال سنرسل رابط تحقق للبريد. لا تُنشأ فاتورة قبل التحقق.")
    if validation["errors"]:
        st.error("بعض الحقول غير مكتملة. ارجع للخطوات السابقة وراجعها.")
    c1, c2 = st.columns(2)
    if c1.button("السابق", key="onb_review_back"):
        _go(step - 1)
    if c2.button("إرسال طلب التحقق", type="primary", key="onb_submit",
                 disabled=not validation["ok"]):
        idempotency_key = st.session_state.setdefault(
            _IDEMPOTENCY_KEY, onboarding.new_idempotency_key())
        try:
            result = edge_client().create_onboarding(
                plan_code=str(plan.get("code") or ""),
                # الخادم يعيد التطبيع والتحقق؛ نتيجة التحقق المحلي للراحة فقط.
                form=dict(data),
                idempotency_key=idempotency_key,
                turnstile_token=st.session_state.get("onboarding_turnstile_token"),
                document=st.session_state.get(_DOCUMENT_KEY),
            )
        except onboarding.OnboardingError as exc:
            st.error(public_error(exc))
            return
        reference = str(result.get("public_reference") or "")
        proof = str(result.get("status_token") or "")
        if not reference or not proof:
            st.error("تعذر إنشاء رمز متابعة آمن. لم تُنشأ فاتورة.")
            return
        st.session_state["onboarding_public_reference"] = reference
        st.session_state["onboarding_status_token"] = proof
        for key in (_FORM_KEY, _DOCUMENT_KEY, _STEP_KEY, _IDEMPOTENCY_KEY,
                    "onb_cr_uploader"):
            st.session_state.pop(key, None)
        st.success("تم استلام الطلب. تحقق من البريد لإكمال الاشتراك.")
        set_public_view("onboarding-status", ref=reference)


def render_public_onboarding(plan_code: str) -> None:
    render_public_shell(
        "ابدأ اشتراك HireLens",
        "سبع خطوات واضحة؛ لن تُنشأ فاتورة أو مؤسسة قبل اجتياز بوابات التحقق المطلوبة.",
    )
    normalized_plan_code = str(plan_code or "").strip().lower()
    prior_scope = str(st.session_state.get(_PLAN_SCOPE_KEY) or "")
    if prior_scope and prior_scope != normalized_plan_code:
        for key in list(st.session_state):
            if str(key).startswith(("onb_", "onboarding_")):
                st.session_state.pop(key, None)
    st.session_state[_PLAN_SCOPE_KEY] = normalized_plan_code
    try:
        plans = load_public_plans()
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return
    plan = next((row for row in plans
                 if str(row.get("code")) == normalized_plan_code), None)
    if not plan:
        st.error("الباقة المطلوبة غير متاحة.")
        return
    if plan.get("price_halalas") is None:
        st.info("باقة المؤسسات تُجهّز عبر فريق المبيعات ولا تنشئ فاتورة ذاتيًا.")
        st.link_button("تواصل مع المبيعات", "mailto:sales@hirelens.sa")
        return
    required_document = bool(plan.get("requires_cr_document"))
    step = int(st.session_state.get(_STEP_KEY, 0))
    _step_header(step)
    renderers = (
        lambda: _organization_step(step), lambda: _owner_step(step),
        lambda: _billing_step(step), lambda: _integration_step(step),
        lambda: _document_step(step, required=required_document),
        lambda: _terms_step(step, plan.get("_legal_documents") or {}),
        lambda: _review_step(step, plan, required_document=required_document),
    )
    renderers[step]()


def render_email_verification(token: str) -> None:
    render_public_shell("التحقق من البريد", "يُستخدم رابط التحقق مرة واحدة فقط ولمدة محدودة.")
    raw = str(token or "").strip()
    if not raw:
        st.error("رابط التحقق غير صالح.")
        return
    token_fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if st.session_state.get("onboarding_verified_token_hash") == token_fingerprint:
        reference = str(st.session_state.get("onboarding_public_reference") or "")
        proof = str(st.session_state.get("onboarding_status_token") or "")
        if not reference or not proof:
            st.error("تعذر استعادة رموز المتابعة الآمنة. افتح رابط التحقق الأصلي مجددًا أو تواصل مع الدعم.")
            return
        st.success("تم التحقق من البريد.")
        if st.button("متابعة إلى الدفع", type="primary",
                     key="continue_after_verified_email"):
            set_public_view("onboarding-status", ref=reference)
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
    st.session_state["onboarding_verified_token_hash"] = token_fingerprint
    st.session_state["onboarding_public_reference"] = reference
    st.session_state["onboarding_status_token"] = proof
    st.success("تم التحقق من البريد بنجاح. يمكنك الآن مراجعة الطلب وإنشاء فاتورة ميسر.")
    if st.button("متابعة إلى الدفع", type="primary",
                 key="continue_after_new_email_verification"):
        set_public_view("onboarding-status", ref=reference)


__all__ = ["render_public_onboarding", "render_email_verification"]
