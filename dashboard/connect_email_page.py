"""Authenticated Owner/Admin page for Gmail OAuth connection."""
from __future__ import annotations

import streamlit as st

import onboarding
import rbac
from onboarding_shared import edge_client, public_error, safe_google_authorization_url


PAGE_TITLE = "ربط بريد التوظيف"


def _load_gmail_integrations(user_client, organization_id: str) -> list[dict]:
    try:
        response = user_client.rpc(
            "hirelens_my_gmail_integrations",
            {"p_organization_id": organization_id}).execute()
    except Exception:
        return []
    rows = getattr(response, "data", None) or []
    return [row for row in rows if isinstance(row, dict)]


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
    integrations = _load_gmail_integrations(user_client, organization_id)
    if not integrations:
        st.info("لم يكتمل إنشاء سجل الربط بعد. حدّث الصفحة بعد انتهاء تجهيز الحساب.")
        return
    if len(integrations) == 1:
        integration = integrations[0]
    else:
        by_id = {str(row.get("id") or ""): row for row in integrations
                 if row.get("id")}
        selected_id = st.selectbox(
            "بريد التوظيف المراد ربطه", list(by_id),
            format_func=lambda value: (
                f"{by_id[value].get('provider_email') or '—'} — "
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
    if outcome == "connected" and status == "connected":
        st.success("تم ربط البريد والتحقق منه. حدّث الحالة للتأكد من بدء المزامنة.")
    elif outcome == "connected":
        st.info("عدت من Google. ننتظر تأكيد حالة الربط الموثقة من الخادم.")
    elif outcome:
        st.warning("لم يكتمل ربط البريد. حاول مجددًا دون مشاركة أي رمز أو كلمة مرور.")
    if status != "connected":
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
    if authorization_url and status != "connected":
        st.link_button("متابعة إلى Google", authorization_url,
                       type="primary", width="stretch")
        st.caption(
            "سيطلب Google أقل صلاحية لازمة لقراءة الرسائل وإدارة وسوم المعالجة. "
            "يمكنك إلغاء الوصول لاحقًا.")
    if st.button("تحديث حالة الربط", key="refresh_email_integration"):
        st.session_state.pop("google_oauth_authorization_url", None)
        st.rerun()


__all__ = ["PAGE_TITLE", "render_connect_email_page"]
