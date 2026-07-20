"""Authenticated Owner/Admin page for Gmail OAuth connection."""
from __future__ import annotations

from uuid import UUID

import streamlit as st

import onboarding
import rbac
from onboarding_shared import edge_client, public_error, safe_google_authorization_url


PAGE_TITLE = "ربط بريد التوظيف"


def _valid_uuid(value: object) -> bool:
    try:
        return UUID(str(value or "")).int != 0
    except (TypeError, ValueError, AttributeError):
        return False


def _load_gmail_integrations(
        user_client, organization_id: str) -> tuple[list[dict], str | None]:
    try:
        response = user_client.rpc(
            "hirelens_my_gmail_integrations",
            {"p_organization_id": organization_id}).execute()
    except Exception:
        return [], "GMAIL_METADATA_UNAVAILABLE"
    rows = getattr(response, "data", None)
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        return [], "GMAIL_METADATA_INVALID"
    valid = [row for row in rows
             if isinstance(row, dict) and _valid_uuid(row.get("id"))]
    if len(valid) != len(rows):
        return [], "GMAIL_METADATA_INVALID"
    return valid, None


def _prepare_gmail_integration(user_client, organization_id: str) -> dict:
    """Create/reuse the tenant Gmail stub through an authenticated RPC."""
    try:
        response = user_client.rpc(
            "hirelens_prepare_gmail_integration",
            {"p_organization_id": organization_id}).execute()
    except Exception:
        return {"ok": False, "error_code": "GMAIL_PREPARE_UNAVAILABLE"}
    data = getattr(response, "data", None)
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return {"ok": False, "error_code": "GMAIL_PREPARE_UNAVAILABLE"}
    integration_id = str(data.get("integration_id") or "")
    return {
        "ok": (str(data.get("status") or "") in {"created", "existing"}
               and _valid_uuid(integration_id)),
        "integration_id": integration_id,
        "error_code": str(data.get("error_code") or "GMAIL_PREPARE_UNAVAILABLE"),
    }


def _save_sync_preferences(user_client, *, organization_id: str,
                           integration_id: str, inbox_label: str,
                           historical_import_days: int,
                           attachment_policy: str) -> dict:
    try:
        response = user_client.rpc(
            "hirelens_update_gmail_sync_preferences",
            {
                "p_organization_id": organization_id,
                "p_integration_id": integration_id,
                "p_inbox_label": str(inbox_label or "").strip() or None,
                "p_historical_import_days": int(historical_import_days),
                "p_attachment_policy": attachment_policy,
            },
        ).execute()
    except Exception:
        return {"ok": False, "error_code": "GMAIL_PREFERENCES_UNAVAILABLE"}
    data = getattr(response, "data", None)
    if isinstance(data, list):
        data = data[0] if data else None
    if not isinstance(data, dict):
        return {"ok": False, "error_code": "GMAIL_PREFERENCES_UNAVAILABLE"}
    return {"ok": str(data.get("status") or "") in {"saved", "unchanged"}, **data}


def _render_sync_preferences(user_client, *, organization_id: str,
                             integration: dict) -> None:
    integration_id = str(integration.get("id") or "")
    already_saved = bool(integration.get("sync_preferences_confirmed_at"))
    title = "إعداد الاستيراد الأول" if not already_saved else "إعدادات الاستيراد"
    st.subheader(title)
    st.caption(
        "اختر ما تتم مراقبته قبل بدء الاستيراد. يمكنك تعديل الإعدادات لاحقًا.")
    current_days = integration.get("historical_import_days")
    days_options = [7, 30, 90]
    days_index = (days_options.index(int(current_days))
                  if str(current_days or "").isdigit()
                  and int(current_days) in days_options else 1)
    current_policy = str(integration.get("attachment_policy") or "pdf_docx")
    policies = ["pdf_docx", "all"]
    with st.form(f"gmail_sync_preferences_{integration_id}"):
        inbox_label = st.text_input(
            "التصنيف أو المجلد المراد مراقبته",
            value=str(integration.get("inbox_label") or "INBOX"),
            placeholder="مثال: CV أو INBOX",
            max_chars=80,
        )
        import_days = st.selectbox(
            "استيراد الرسائل من آخر",
            days_options,
            index=days_index,
            format_func=lambda value: f"{value} يومًا",
        )
        attachment_policy = st.radio(
            "المرفقات المراد معالجتها",
            policies,
            index=policies.index(current_policy) if current_policy in policies else 0,
            format_func=lambda value: (
                "PDF وDOCX فقط" if value == "pdf_docx" else "جميع المرفقات المدعومة"
            ),
        )
        submitted = st.form_submit_button(
            "حفظ وبدء المزامنة" if not already_saved else "حفظ الإعدادات",
            type="primary",
        )
    if submitted:
        result = _save_sync_preferences(
            user_client,
            organization_id=organization_id,
            integration_id=integration_id,
            inbox_label=inbox_label,
            historical_import_days=int(import_days),
            attachment_policy=attachment_policy,
        )
        if result.get("ok"):
            st.success("تم حفظ الإعدادات وجدولة المزامنة الأولى.")
            st.rerun()
        st.error("تعذر حفظ إعدادات الاستيراد بأمان. حاول لاحقًا.")


def render_connect_email_page(user_client, context, *, access_token: str) -> None:
    st.title(PAGE_TITLE)
    st.caption(
        "يربط HireLens بريد التوظيف عبر OAuth الرسمي. لا نطلب كلمة مرور Gmail "
        "ولا نخزن refresh token في الجداول العامة.")
    role = str(getattr(context, "role", "") or "").lower()
    if role not in {"owner", "admin"}:
        st.error(rbac.PAGE_DENIED_MESSAGE)
        return
    organization_id = str(getattr(context, "organization_id", "") or "")
    integrations, load_error = _load_gmail_integrations(
        user_client, organization_id)
    if load_error:
        st.error("تعذر تحميل حالة ربط Gmail بأمان. حاول تحديث الصفحة لاحقًا.")
        return
    if not integrations:
        # The short provisioning path intentionally does not invent a Gmail
        # identity. Visiting this authenticated page creates only a pending,
        # tenant-scoped stub; the email still comes exclusively from Google.
        prepared = _prepare_gmail_integration(user_client, organization_id)
        if not prepared.get("ok"):
            st.error("تعذر تهيئة ربط Gmail بأمان. حاول لاحقًا.")
            return
        integrations = [{
            "id": prepared["integration_id"],
            "status": "pending",
            "provider_email": None,
            "granted_scopes": [],
        }]
    if len(integrations) == 1:
        integration = integrations[0]
    else:
        by_id = {str(row.get("id") or ""): row for row in integrations
                 if row.get("id")}
        if not by_id:
            st.error("تعذر التحقق من سجلات ربط Gmail بأمان.")
            return
        selected_id = st.selectbox(
            "ربط Gmail المراد إدارته", list(by_id),
            format_func=lambda value: (
                f"{by_id[value].get('provider_email') or 'حساب Gmail'} — "
                f"{by_id[value].get('status') or 'pending'}"),
            key="selected_gmail_integration_id",
        )
        integration = by_id[selected_id]
    integration_scope = str(integration.get("id") or "")
    if st.session_state.get("_gmail_integration_scope") != integration_scope:
        st.session_state.pop("google_oauth_authorization_url", None)
        st.session_state["_gmail_integration_scope"] = integration_scope
    status = str(integration.get("status") or "pending")
    labels = {
        "pending": "بانتظار الربط", "connected": "متصل",
        "confirmation_required": "بانتظار تأكيد حساب Google",
        "preferences_required": "بانتظار إعداد الاستيراد",
        "error": "يحتاج إعادة ربط", "revoked": "تم إلغاء التفويض",
    }
    with st.container(border=True, key="email_integration_status"):
        st.subheader(labels.get(status, "غير معروف"))
        st.write("البريد:", integration.get("provider_email") or "—")
        scopes = integration.get("granted_scopes") or []
        if scopes:
            st.caption("الصلاحية الممنوحة: قراءة رسائل Gmail وإدارة وسوم المعالجة فقط.")
        if integration.get("last_sync_at"):
            st.caption(f"آخر مزامنة: {str(integration.get('last_sync_at'))[:19]}")
        if status == "error":
            st.warning("تعذر اختبار الاتصال. لم يصبح الحساب نشطًا، ويمكن إعادة التفويض.")
    # google-oauth-callback uses a display-only `result` parameter. The actual
    # integration state is always re-read above through the authenticated RLS client.
    outcome = str(st.query_params.get("result") or "")
    if outcome == "connected" and status in {"confirmation_required", "preferences_required"}:
        st.success("تم استلام تفويض Google. راجع الحساب الظاهر وأكّد اختياره.")
    elif outcome == "connected" and status == "connected":
        st.success("تم ربط البريد من Google بنجاح.")
    elif outcome == "connected":
        st.info("عدت من Google. ننتظر تأكيد حالة الربط الموثقة من الخادم.")
    elif outcome:
        st.warning("لم يكتمل ربط البريد. حاول مجددًا دون مشاركة أي رمز أو كلمة مرور.")
    if status == "confirmation_required":
        provider_email = str(integration.get("provider_email") or "")
        if not provider_email:
            st.error("تعذر تحميل حساب Google المخوّل. أعد بدء الربط.")
        else:
            st.info(f"حساب Google الذي اخترته: {provider_email}")
            st.caption("أكد أن هذا هو البريد الذي تريد أن يستورد منه HireLens السير الذاتية.")
            if st.button("تأكيد هذا الحساب", type="primary",
                         key="confirm_google_account", width="stretch"):
                try:
                    confirmed = edge_client().confirm_google_oauth(
                        access_token=access_token,
                        integration_id=str(integration.get("id") or ""),
                    )
                except onboarding.OnboardingError as exc:
                    st.error(public_error(exc))
                    return
                if str(confirmed.get("status") or "") in {
                        "confirmed", "already_confirmed"}:
                    st.success("تم تأكيد حساب Google.")
                    st.rerun()
                st.error("تعذر تأكيد الحساب بأمان.")
        return

    if status in {"pending", "error", "revoked"}:
        if st.button("الربط الآمن مع Google", type="primary", key="start_google_oauth"):
            try:
                result = edge_client().start_google_oauth(
                    access_token=access_token,
                    integration_id=str(integration.get("id") or ""),
                )
            except onboarding.OnboardingError as exc:
                st.error(public_error(exc))
                return
            authorization_url = safe_google_authorization_url(
                result.get("authorization_url"))
            if not authorization_url:
                st.error("تعذر التحقق من رابط Google. لم يُفتح أي رابط.")
                return
            st.session_state["google_oauth_authorization_url"] = authorization_url
    authorization_url = safe_google_authorization_url(
        st.session_state.get("google_oauth_authorization_url"))
    if authorization_url and status in {"pending", "error", "revoked"}:
        st.link_button("متابعة إلى Google", authorization_url,
                       type="primary", width="stretch")
        st.caption(
            "سيطلب Google أقل صلاحية لازمة لقراءة الرسائل وإدارة وسوم المعالجة. "
            "يمكنك إلغاء الوصول لاحقًا.")
    if status in {"preferences_required", "connected"}:
        _render_sync_preferences(
            user_client,
            organization_id=organization_id,
            integration=integration,
        )
    if st.button("تحديث حالة الربط", key="refresh_email_integration"):
        st.session_state.pop("google_oauth_authorization_url", None)
        st.rerun()


__all__ = ["PAGE_TITLE", "render_connect_email_page"]
