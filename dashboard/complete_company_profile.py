"""Authenticated, optional company-profile completion after payment.

The page never creates a service-role client.  Its default write path calls
``hirelens_complete_company_profile`` through the user-scoped Supabase client
already bound to the signed-in Streamlit session.  Upload and optional AI
review are dependency-injected so neither can silently acquire broader
privileges.

AI output is display-only until the customer explicitly applies suggestions;
it is never described as government verification and provider failure never
blocks saving or skipping this optional step.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import streamlit as st

import config
import local_demo
import onboarding


PAGE_TITLE = "إكمال بيانات المنشأة"
PROFILE_RPC = "hirelens_complete_company_profile"

DEFERRED_PROFILE_FIELDS = (
    "legal_name_en", "industry", "company_size", "country_code", "city",
    "billing_address", "website", "expected_monthly_cv_volume",
    "backup_email",
)

AI_SUGGESTION_FIELDS = frozenset({
    "legal_name_ar", "legal_name_en", "commercial_registration_number",
    "industry", "city",
})
AI_APPLICABLE_FIELDS = frozenset({
    "legal_name_en", "industry", "city",
})

_FORM_PREFIX = "complete_company_profile_"
_SCOPE_KEY = _FORM_PREFIX + "scope"
_ERRORS_KEY = _FORM_PREFIX + "errors"
_SUGGESTIONS_KEY = _FORM_PREFIX + "ai_suggestions"
_AI_STATUS_KEY = _FORM_PREFIX + "ai_status"
_CORE_VALUES_KEY = _FORM_PREFIX + "core_values"
_UPLOADER_KEY = _FORM_PREFIX + "cr_uploader"
_SKIPPED_KEY = _FORM_PREFIX + "skipped"

_FIELD_ERRORS_AR = {
    "LEGAL_NAME_EN_INVALID": "أدخل اسمًا إنجليزيًا صحيحًا، أو اترك الحقل فارغًا.",
    "INDUSTRY_INVALID": "اختر نشاطًا من القائمة، أو اتركه فارغًا.",
    "COMPANY_SIZE_INVALID": "اختر حجم المنشأة من القائمة، أو اتركه فارغًا.",
    "COUNTRY_CODE_INVALID": "استخدم رمز دولة من حرفين مثل SA.",
    "CITY_INVALID": "اسم المدينة قصير أو طويل بصورة غير مقبولة.",
    "BILLING_ADDRESS_INVALID": "عنوان الفوترة يجب أن يكون بين 5 و400 حرف.",
    "WEBSITE_INVALID": "استخدم رابطًا آمنًا يبدأ بـ https:// أو اتركه فارغًا.",
    "CV_VOLUME_INVALID": "العدد المتوقع يجب أن يكون بين 1 و100,000.",
    "BACKUP_EMAIL_INVALID": "البريد الاحتياطي غير صالح.",
}

_DOCUMENT_ERRORS_AR = {
    "CR_DOCUMENT_TYPE_NOT_ALLOWED": "الأنواع المسموحة: PDF أو JPG أو PNG.",
    "CR_DOCUMENT_MIME_NOT_ALLOWED": "نوع الملف المعلن لا يطابق الامتداد.",
    "CR_DOCUMENT_EMPTY": "الملف فارغ.",
    "CR_DOCUMENT_TOO_LARGE": "حجم الملف يتجاوز 10MB.",
    "CR_DOCUMENT_CONTENT_MISMATCH": "محتوى الملف لا يطابق نوعه.",
}


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _canonical_uuid(value: Any) -> str | None:
    try:
        parsed = UUID(str(value or "").strip())
    except (AttributeError, TypeError, ValueError):
        return None
    return str(parsed) if parsed.int else None


def _clean_optional(value: Any, *, minimum: int, maximum: int) -> str | None:
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
    if not cleaned:
        return None
    return cleaned if minimum <= len(cleaned) <= maximum else ""


def normalize_company_profile(values: Mapping[str, Any] | None) -> dict[str, Any]:
    """Allow-list and validate deferred fields; blank fields remain omitted."""
    source = values if isinstance(values, Mapping) else {}
    errors: dict[str, str] = {}
    cleaned: dict[str, Any] = {}

    legal_name_en = _clean_optional(
        source.get("legal_name_en"), minimum=2, maximum=160)
    if legal_name_en == "":
        errors["legal_name_en"] = "LEGAL_NAME_EN_INVALID"
    elif legal_name_en:
        cleaned["legal_name_en"] = legal_name_en

    industry = str(source.get("industry") or "").strip()
    if industry:
        if industry in onboarding.INDUSTRIES:
            cleaned["industry"] = industry
        else:
            errors["industry"] = "INDUSTRY_INVALID"

    company_size = str(source.get("company_size") or "").strip()
    if company_size:
        if company_size in onboarding.COMPANY_SIZES:
            cleaned["company_size"] = company_size
        else:
            errors["company_size"] = "COMPANY_SIZE_INVALID"

    country_code = str(source.get("country_code") or "").strip().upper()
    if country_code:
        if re.fullmatch(r"[A-Z]{2}", country_code):
            cleaned["country_code"] = country_code
        else:
            errors["country_code"] = "COUNTRY_CODE_INVALID"

    for field, minimum, maximum, error_code in (
        ("city", 2, 80, "CITY_INVALID"),
        ("billing_address", 5, 400, "BILLING_ADDRESS_INVALID"),
    ):
        value = _clean_optional(source.get(field), minimum=minimum, maximum=maximum)
        if value == "":
            errors[field] = error_code
        elif value:
            cleaned[field] = value

    website = str(source.get("website") or "").strip()
    if website:
        try:
            parsed = urlsplit(website)
        except ValueError:
            parsed = None
        if (parsed is None or parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or len(website) > 200 or any(char.isspace() for char in website)):
            errors["website"] = "WEBSITE_INVALID"
        else:
            cleaned["website"] = parsed.geturl()

    volume = source.get("expected_monthly_cv_volume")
    if volume not in (None, ""):
        try:
            normalized_volume = int(volume)
        except (TypeError, ValueError):
            normalized_volume = 0
        if 1 <= normalized_volume <= 100000:
            cleaned["expected_monthly_cv_volume"] = normalized_volume
        else:
            errors["expected_monthly_cv_volume"] = "CV_VOLUME_INVALID"

    backup_source = str(source.get("backup_email") or "").strip()
    if backup_source:
        backup_email = onboarding.normalize_email(backup_source)
        if backup_email:
            cleaned["backup_email"] = backup_email
        else:
            errors["backup_email"] = "BACKUP_EMAIL_INVALID"

    return {"ok": not errors, "errors": errors, "cleaned": cleaned}


def safe_ai_suggestions(result: Any) -> dict[str, str]:
    """Extract only display-safe suggestions from a dict or AI result object."""
    source = _read(result, "suggestions", {})
    if not isinstance(source, Mapping):
        return {}
    suggestions: dict[str, str] = {}
    for key, value in source.items():
        field = str(key)
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if field not in AI_SUGGESTION_FIELDS or not text:
            continue
        if field == "commercial_registration_number":
            text = re.sub(r"\D", "", text)[:15]
        else:
            text = text[:160]
        if text:
            suggestions[field] = text
    return suggestions


def validate_profile_document(file_name: str, data: bytes,
                              mime_type: str | None = None) -> dict[str, Any]:
    """Local extension/MIME/magic/size validation; no upload or AI call."""
    return onboarding.validate_cr_document(file_name, data, mime_type)


def complete_profile_rpc(user_client: Any, *, organization_id: Any,
                         profile: Mapping[str, Any]) -> dict[str, Any]:
    """Authenticated user-client RPC boundary; fail closed with safe codes."""
    canonical_organization_id = _canonical_uuid(organization_id)
    if canonical_organization_id is None or user_client is None:
        return {"ok": False, "error_code": "COMPANY_PROFILE_CONTEXT_REQUIRED"}
    normalized = normalize_company_profile(profile)
    if not normalized["ok"]:
        return {"ok": False, "error_code": "COMPANY_PROFILE_INVALID",
                "errors": normalized["errors"]}
    try:
        response = user_client.rpc(PROFILE_RPC, {
            "p_organization_id": canonical_organization_id,
            "p_profile": normalized["cleaned"],
        }).execute()
    except Exception:
        return {"ok": False, "error_code": "COMPANY_PROFILE_SAVE_FAILED"}
    data = getattr(response, "data", None)
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, Mapping):
        return {"ok": False, "error_code": "COMPANY_PROFILE_SAVE_FAILED"}
    status = str(data.get("status") or "").strip().lower()
    if status not in {"completed", "updated"}:
        candidate = str(data.get("error_code") or "").strip().upper()
        safe_code = (candidate if re.fullmatch(r"[A-Z0-9_]{2,64}", candidate)
                     else "COMPANY_PROFILE_SAVE_FAILED")
        return {"ok": False, "error_code": safe_code}
    return {"ok": True, "data": dict(data),
            "profile": normalized["cleaned"]}


def _widget_key(field: str) -> str:
    return _FORM_PREFIX + field


def _clear_scope_state(state: MutableMapping[str, Any]) -> None:
    for key in tuple(state):
        if str(key).startswith(_FORM_PREFIX) and key != _SCOPE_KEY:
            state.pop(key, None)


def _prepare_scope(state: MutableMapping[str, Any], *, scope: str,
                   initial_profile: Mapping[str, Any] | None) -> None:
    if state.get(_SCOPE_KEY) != scope:
        _clear_scope_state(state)
        state[_SCOPE_KEY] = scope
    initial = initial_profile if isinstance(initial_profile, Mapping) else {}
    state.setdefault(_CORE_VALUES_KEY, {
        key: str(initial.get(key) or "")
        for key in ("legal_name_ar", "commercial_registration_number")
    })
    for field in DEFERRED_PROFILE_FIELDS:
        default: Any = initial.get(field)
        if field == "country_code" and not default:
            default = "SA"
        elif field == "expected_monthly_cv_volume":
            try:
                default = int(default) if default not in (None, "") else None
            except (TypeError, ValueError):
                default = None
        state.setdefault(
            _widget_key(field),
            default if field == "expected_monthly_cv_volume"
            else (default if default is not None else ""),
        )


def _field_error(errors: Mapping[str, str], field: str) -> None:
    code = str(errors.get(field) or "")
    if code:
        st.error(_FIELD_ERRORS_AR.get(code, "القيمة غير صالحة."))


def _document_payload(uploaded: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if uploaded is None:
        return None, {"ok": True}
    try:
        data = uploaded.getvalue()
    except Exception:
        return None, {"ok": False, "error_code": "CR_DOCUMENT_EMPTY"}
    file_name = str(getattr(uploaded, "name", "") or "").replace("\\", "/")
    file_name = file_name.rsplit("/", 1)[-1][:200]
    mime_type = str(getattr(uploaded, "type", "") or "")[:80]
    validation = validate_profile_document(file_name, data, mime_type)
    if not validation.get("ok"):
        return None, validation
    return {
        "file_name": file_name,
        "mime_type": mime_type,
        "data": bytes(data),
        "extension": validation["extension"],
        "sha256": validation["sha256"],
        "size_bytes": validation["size_bytes"],
    }, validation


def _invoke_callback(callback: Callable[..., Any], **kwargs: Any) -> dict[str, Any]:
    try:
        result = callback(**kwargs)
    except Exception:
        return {"ok": False, "error_code": "COMPANY_PROFILE_CALLBACK_FAILED"}
    if isinstance(result, Mapping) and result.get("ok") is False:
        return dict(result)
    return {"ok": True, "data": result}


def render_complete_company_profile(
        user_client: Any = None, context: Any = None, *,
        initial_profile: Mapping[str, Any] | None = None,
        save_callback: Callable[..., Any] | None = None,
        upload_callback: Callable[..., Any] | None = None,
        ai_review: Callable[..., Any] | None = None,
        on_complete: Callable[..., Any] | None = None,
        on_skip: Callable[..., Any] | None = None,
) -> None:
    """Render the post-payment page.

    Callback contracts:

    - ``save_callback(organization_id=str, profile=dict) -> mapping|object``
    - ``upload_callback(organization_id=str, document=dict) -> mapping|object``
    - ``ai_review(document=bytes, mime_type=str, provided_fields=dict)``
    - ``on_complete(profile=dict)`` / ``on_skip()``

    Without ``save_callback``, the authenticated user client invokes
    ``hirelens_complete_company_profile``.  No default upload exists: Storage
    wiring must be explicit and user-scoped.
    """
    demo_mode = bool(config.LOCAL_CUSTOMER_DEMO_MODE)
    organization_id = _canonical_uuid(_read(context, "organization_id"))
    role = str(_read(context, "role", "") or "").strip().lower()

    if demo_mode:
        journey = local_demo.demo_journey(st.session_state)
        if not journey or journey.get("account_created") is not True:
            st.error("أكمل محاكاة الدفع وإنشاء الحساب أولًا.")
            return
        scope = "local-demo:" + str(journey.get("reference") or "unknown")
    else:
        if organization_id is None or user_client is None:
            st.error("تعذر تحديد المؤسسة أو جلسة المستخدم.")
            return
        if role not in {"owner", "admin"}:
            st.error("هذه الصفحة متاحة لمالك المؤسسة أو المدير فقط.")
            return
        scope = organization_id

    _prepare_scope(st.session_state, scope=scope, initial_profile=initial_profile)

    st.title(PAGE_TITLE)
    st.caption(
        "هذه البيانات مؤجلة واختيارية ويمكن إكمالها لاحقًا. عدم إكمالها لا "
        "يوقف الحساب المدفوع أو يمنع الدخول.")
    if demo_mode:
        st.warning(local_demo.DEMO_NOTICE_AR)

    st.subheader("السجل التجاري — اختياري")
    st.caption("PDF أو JPG أو PNG، بحد أقصى 10MB. لا يُرفع الملف إلا عند الحفظ.")
    uploaded = st.file_uploader(
        "رفع نسخة السجل التجاري", type=["pdf", "jpg", "jpeg", "png"],
        key=_UPLOADER_KEY)
    document, document_validation = _document_payload(uploaded)
    if not document_validation.get("ok"):
        code = str(document_validation.get("error_code") or "")
        st.error(_DOCUMENT_ERRORS_AR.get(code, "تعذر قبول الملف."))
    elif document is not None:
        st.success("اجتاز الملف فحص النوع والحجم محليًا. هذا ليس تحققًا حكوميًا.")
        st.caption(
            "عند اختيار استخراج الاقتراحات تُرسل نسخة المستند إلى مزود AI "
            "المهيأ للنظام. يمكنك تجاهل الخطوة وإدخال البيانات يدويًا.")

    if document is not None and st.button(
            "استخراج اقتراحات من المستند", key=_FORM_PREFIX + "run_ai"):
        if ai_review is None:
            st.session_state[_SUGGESTIONS_KEY] = {}
            st.session_state[_AI_STATUS_KEY] = "unavailable"
        else:
            provided_fields = {
                field: st.session_state.get(_widget_key(field), "")
                for field in DEFERRED_PROFILE_FIELDS
            }
            provided_fields.update(st.session_state.get(_CORE_VALUES_KEY) or {})
            try:
                result = ai_review(
                    document=document["data"], mime_type=document["mime_type"],
                    provided_fields=provided_fields)
            except Exception:
                result = None
            suggestions = safe_ai_suggestions(result)
            st.session_state[_SUGGESTIONS_KEY] = suggestions
            st.session_state[_AI_STATUS_KEY] = "ready" if suggestions else "failed"

    ai_status = st.session_state.get(_AI_STATUS_KEY)
    suggestions = st.session_state.get(_SUGGESTIONS_KEY)
    if ai_status in {"unavailable", "failed"}:
        st.warning(
            "تعذر استخراج اقتراحات آليًا. يمكنك إدخال البيانات يدويًا أو "
            "تخطي الصفحة؛ الحساب المدفوع لن يتأثر.")
    if isinstance(suggestions, Mapping) and suggestions:
        with st.container(border=True, key=_FORM_PREFIX + "ai_card"):
            st.markdown("**اقتراحات AI للمراجعة**")
            st.warning(
                "هذه قيم مقترحة من المستند وليست تحققًا حكوميًا. راجعها قبل تطبيقها.")
            labels = {
                "legal_name_ar": "الاسم العربي المقترح",
                "legal_name_en": "الاسم الإنجليزي المقترح",
                "commercial_registration_number": "رقم السجل المقترح",
                "industry": "النشاط المقترح",
                "city": "المدينة المقترحة",
            }
            for field, value in suggestions.items():
                st.write(f"{labels.get(field, field)}: {value}")
            if st.button("تطبيق المقترحات القابلة للتحرير",
                         key=_FORM_PREFIX + "apply_ai"):
                for field in AI_APPLICABLE_FIELDS:
                    value = suggestions.get(field)
                    if not value:
                        continue
                    if field == "industry" and value not in onboarding.INDUSTRIES:
                        continue
                    st.session_state[_widget_key(field)] = value
                st.session_state[_AI_STATUS_KEY] = "applied"
                st.rerun()

    prior_errors = st.session_state.get(_ERRORS_KEY)
    errors = prior_errors if isinstance(prior_errors, Mapping) else {}
    with st.form(_FORM_PREFIX + "form"):
        c1, c2 = st.columns(2)
        with c1:
            legal_name_en = st.text_input(
                "الاسم القانوني بالإنجليزية — اختياري",
                key=_widget_key("legal_name_en"),
                placeholder="Example Company Ltd.")
            _field_error(errors, "legal_name_en")
            industry_options = [""] + list(onboarding.INDUSTRIES)
            industry = st.selectbox(
                "النشاط — اختياري", industry_options,
                key=_widget_key("industry"),
                format_func=lambda value: value or "اختر لاحقًا")
            _field_error(errors, "industry")
            size_options = [""] + list(onboarding.COMPANY_SIZES)
            company_size = st.selectbox(
                "حجم المنشأة — اختياري", size_options,
                key=_widget_key("company_size"),
                format_func=lambda value: value or "اختر لاحقًا")
            _field_error(errors, "company_size")
            country_code = st.text_input(
                "رمز الدولة — اختياري", max_chars=2,
                key=_widget_key("country_code"), placeholder="SA")
            _field_error(errors, "country_code")
            city = st.text_input(
                "المدينة — اختياري", key=_widget_key("city"),
                placeholder="مثال: الرياض")
            _field_error(errors, "city")
        with c2:
            billing_address = st.text_area(
                "عنوان الفوترة — اختياري", key=_widget_key("billing_address"),
                placeholder="الحي، الشارع، الرمز البريدي")
            _field_error(errors, "billing_address")
            website = st.text_input(
                "الموقع الإلكتروني — اختياري", key=_widget_key("website"),
                placeholder="https://company.example")
            _field_error(errors, "website")
            expected_volume = st.number_input(
                "عدد السير المتوقع شهريًا — اختياري", min_value=1,
                max_value=100000, value=None, step=1,
                key=_widget_key("expected_monthly_cv_volume"),
                placeholder="مثال: 500")
            _field_error(errors, "expected_monthly_cv_volume")
            backup_email = st.text_input(
                "البريد الاحتياطي — اختياري", key=_widget_key("backup_email"),
                placeholder="backup@company.sa")
            _field_error(errors, "backup_email")

        submitted = st.form_submit_button(
            "حفظ بيانات المنشأة", type="primary", width="stretch")

    skip_clicked = st.button(
        "إكمالها لاحقًا", key=_FORM_PREFIX + "skip", width="stretch")
    if skip_clicked:
        if demo_mode:
            local_demo.skip_demo_company_profile(st.session_state)
        st.session_state[_SKIPPED_KEY] = True
        if on_skip is not None:
            _invoke_callback(on_skip)
        st.info("يمكنك العودة لإكمال البيانات لاحقًا من إعدادات المؤسسة.")
        return

    if not submitted:
        return

    values = {
        "legal_name_en": legal_name_en,
        "industry": industry,
        "company_size": company_size,
        "country_code": country_code,
        "city": city,
        "billing_address": billing_address,
        "website": website,
        "expected_monthly_cv_volume": expected_volume,
        "backup_email": backup_email,
    }
    normalized = normalize_company_profile(values)
    st.session_state[_ERRORS_KEY] = normalized["errors"]
    if not normalized["ok"]:
        st.error("راجع الحقول المحددة ثم حاول مجددًا. لم تُمسح بقية البيانات.")
        st.rerun()

    if demo_mode:
        saved = local_demo.complete_demo_company_profile(
            st.session_state, values=normalized["cleaned"],
            document_metadata=document_validation if document is not None else None)
        save_result = {"ok": bool(saved)}
    elif save_callback is not None:
        save_result = _invoke_callback(
            save_callback, organization_id=organization_id,
            profile=normalized["cleaned"])
    else:
        save_result = complete_profile_rpc(
            user_client, organization_id=organization_id,
            profile=normalized["cleaned"])

    if not save_result.get("ok"):
        st.error("تعذر حفظ بيانات المنشأة. الحساب المدفوع لم يتأثر؛ حاول لاحقًا.")
        return

    upload_result = {"ok": True}
    if document is not None and not demo_mode:
        if upload_callback is None:
            upload_result = {"ok": False, "error_code": "UPLOAD_NOT_CONFIGURED"}
        else:
            upload_result = _invoke_callback(
                upload_callback, organization_id=organization_id,
                document=document)

    st.session_state[_ERRORS_KEY] = {}
    if not upload_result.get("ok"):
        st.warning(
            "حُفظت بيانات المنشأة، لكن تعذر رفع السجل التجاري. يمكنك إعادة "
            "محاولة رفعه لاحقًا، والحساب المدفوع لم يتأثر.")
    else:
        st.success("تم حفظ بيانات المنشأة.")
    if on_complete is not None:
        _invoke_callback(on_complete, profile=normalized["cleaned"])


__all__ = [
    "PAGE_TITLE", "PROFILE_RPC", "DEFERRED_PROFILE_FIELDS",
    "AI_SUGGESTION_FIELDS", "normalize_company_profile",
    "safe_ai_suggestions", "validate_profile_document",
    "complete_profile_rpc", "render_complete_company_profile",
]
