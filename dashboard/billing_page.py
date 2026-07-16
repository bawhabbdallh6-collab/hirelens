"""صفحة «الباقات والفوترة» — عرض الاشتراك وفواتير Moyasar Hosted Invoice.

حدود أمان هذه الصفحة:
- تعمل بعميل المستخدم (JWT + RLS) فقط — لا Service Role ولا أي مفتاح Moyasar.
- إنشاء الفاتورة يمر حصريًا عبر Edge Function مراجَعة (BILLING_EDGE_FUNCTION)؛
  إن لم تكن مهيأة فالدفع معطّل Fail-Closed.
- صفحة/رابط العودة من الدفع لا يفعّل الاشتراك إطلاقًا؛ التفعيل يحدث في الخلفية
  الموثوقة بعد التحقق من ميسر عبر الخادم (billing.apply_verified_payment).
- لا يُعرض ولا يُخزن رقم بطاقة أو CVV — آخر 4 أرقام فقط إن وُجدت من المزود.
"""
from __future__ import annotations

import streamlit as st

import billing
import config
import rbac

PAGE_TITLE = "الباقات والفوترة"

_ERROR_MESSAGES_AR = {
    "BILLING_DISABLED": "الدفع الإلكتروني غير مفعّل في هذه البيئة بعد. "
                        "راجع BILLING-SETUP-GUIDE.md لتفعيل Edge Function الفوترة.",
    "BILLING_ROLE_FORBIDDEN": "إدارة الفوترة متاحة للمالك والمدير فقط.",
    "ENTERPRISE_CONTACT_SALES": "باقة المؤسسات تُفعَّل عبر التواصل مع المبيعات.",
    "PLAN_CODE_INVALID": "الباقة المطلوبة غير صالحة.",
    "PLAN_NOT_FOUND": "الباقة المطلوبة غير متاحة حاليًا.",
    "HOSTED_URL_INVALID": "تعذر التحقق من رابط الدفع — لم يُفتح أي رابط.",
    "CURRENCY_NOT_ALLOWED": "العملة غير مدعومة — لم تُنشأ فاتورة.",
    "BILLING_EDGE_INVOKE_FAILED": "تعذر الوصول لخدمة الفوترة. حاول لاحقًا.",
    "BILLING_EDGE_RESPONSE_INVALID": "استجابة خدمة الفوترة غير صالحة — لم يُفتح أي رابط.",
    "BILLING_EDGE_REJECTED": "رفضت خدمة الفوترة الطلب.",
    "BILLING_PLANS_LOAD_FAILED": "تعذر تحميل الباقات.",
    "SUBSCRIPTION_LOAD_FAILED": "تعذر تحميل حالة الاشتراك.",
    "BILLING_INVOICES_LOAD_FAILED": "تعذر تحميل سجل الفواتير.",
    "TENANT_CONTEXT_REQUIRED": "تعذر تحديد المؤسسة الحالية.",
}

_STATUS_BADGE_COLOR = {
    "active": "green", "trialing": "sky", "past_due": "amber",
    "suspended": "red", "canceled": "slate", "none": "slate",
}


def _error_ar(error_code: str) -> str:
    return _ERROR_MESSAGES_AR.get(
        error_code, f"تعذر تنفيذ العملية [{error_code}].")


def _render_redirect_notice() -> None:
    """إشعار العودة من صفحة الدفع — عرض فقط، لا تفعيل ولا كتابة."""
    try:
        params = dict(st.query_params)
    except Exception:
        params = {}
    if not params.get("invoice_id") and not params.get("id"):
        return
    outcome = billing.handle_payment_redirect(params)
    st.info(outcome["message_ar"])
    st.caption("اضغط «تحديث الحالة» بعد دقيقة لمراجعة حالة الفاتورة بعد تحقق الخادم.")


def _render_subscription_card(subscription: dict | None) -> None:
    effective = billing.effective_subscription_status(subscription)
    access = billing.subscription_access(effective)
    label = billing.SUBSCRIPTION_STATUS_AR.get(effective, effective)
    with st.container(border=True, key="tfcard_billing_subscription"):
        c1, c2, c3 = st.columns([2, 1.4, 1.4])
        c1.markdown("**حالة الاشتراك**")
        c1.write(label)
        if subscription:
            c2.markdown("**نهاية الفترة الحالية**")
            c2.write(str(subscription.get("current_period_end") or "-")[:10])
            c3.markdown("**بداية الاشتراك**")
            c3.write(str(subscription.get("starts_at") or "-")[:10])
        if access["message_ar"]:
            if access["read_only"]:
                st.error(access["message_ar"])
            else:
                st.warning(access["message_ar"])


def _render_plans(user_client, context, *, current_plan_id: str | None) -> None:
    try:
        plans = billing.load_plans(user_client)
    except billing.BillingError as exc:
        st.error(_error_ar(exc.error_code))
        return
    if not plans:
        st.info("لا توجد باقات مفعّلة بعد — تُدار الباقات من الخلفية الموثوقة.")
        return

    st.subheader("الباقات")
    columns = st.columns(len(plans))
    for column, plan in zip(columns, plans):
        with column, st.container(border=True, key=f"tfcard_plan_{plan.get('code')}"):
            st.markdown(f"**{plan.get('name_ar') or plan.get('name_en')}**")
            price = plan.get("price_halalas")
            if isinstance(price, int):
                interval_label = ("سنويًا" if plan.get("billing_interval") == "yearly"
                                  else "شهريًا")
                st.markdown(f"### {billing.halalas_to_sar_text(price)} ر.س")
                st.caption(interval_label)
            else:
                st.markdown("### حسب النطاق")
                st.caption("تخصيص حسب الاحتياج")
            st.caption(
                f"حتى {plan.get('cv_limit') or 'غير محدود'} سيرة شهريًا · "
                f"{plan.get('user_limit') or 'غير محدود'} مستخدم")
            if current_plan_id and str(plan.get("id")) == str(current_plan_id):
                st.success("باقتك الحالية")
            if not isinstance(price, int):
                st.link_button("تواصل مع المبيعات", "mailto:contact@hirelens.sa",
                               width="stretch")
                continue
            if st.button("اشترك الآن", key=f"subscribe_{plan.get('code')}",
                         type="primary", width="stretch"):
                try:
                    result = billing.request_hosted_invoice(
                        user_client,
                        organization_id=context.organization_id,
                        organization_role=context.role,
                        plan_code=str(plan.get("code") or ""),
                    )
                except billing.BillingError as exc:
                    st.session_state["billing_flash"] = {
                        "kind": "error", "text": _error_ar(exc.error_code)}
                else:
                    st.session_state["billing_open_invoice"] = result
                    st.session_state["billing_flash"] = {
                        "kind": "success",
                        "text": "أُنشئت فاتورة الدفع — أكمل الدفع عبر صفحة ميسر الآمنة."}
                st.rerun()


def _render_open_invoice_link() -> None:
    open_invoice = st.session_state.get("billing_open_invoice")
    if not isinstance(open_invoice, dict):
        return
    url = str(open_invoice.get("hosted_payment_url") or "")
    if not url.startswith("https://"):
        st.session_state.pop("billing_open_invoice", None)
        return
    with st.container(border=True, key="tfcard_billing_pay"):
        st.markdown("**فاتورة بانتظار الدفع**")
        st.write(f"المبلغ: {billing.halalas_to_sar_text(open_invoice.get('amount_halalas'))} "
                 f"{open_invoice.get('currency') or 'SAR'}")
        st.link_button("الدفع عبر ميسر", url, type="primary", width="stretch")
        st.caption("يفتح الرابط صفحة دفع ميسر المستضافة — لا تُدخل بيانات البطاقة "
                   "داخل HireLens أبدًا. يُفعَّل الاشتراك تلقائيًا بعد تحقق الخادم من الدفع.")


def _render_invoices(user_client, context) -> None:
    st.subheader("سجل الفواتير")
    try:
        invoices = billing.load_invoices(user_client, context.organization_id)
    except billing.BillingError as exc:
        st.error(_error_ar(exc.error_code))
        return
    if not invoices:
        st.caption("لا فواتير بعد.")
        return
    for invoice in invoices:
        status = str(invoice.get("status") or "")
        status_label = billing.INVOICE_STATUS_AR.get(status, status)
        with st.container(border=True, key=f"tfcard_invoice_{invoice.get('id')}"):
            c1, c2, c3, c4 = st.columns([1.6, 1.4, 1.4, 1.6])
            c1.write(str(invoice.get("created_at") or "")[:10])
            c2.write(f"{billing.halalas_to_sar_text(invoice.get('amount_halalas'))} "
                     f"{invoice.get('currency') or 'SAR'}")
            c3.write(status_label)
            url = str(invoice.get("hosted_payment_url") or "")
            if status == "initiated" and url.startswith("https://"):
                c4.link_button("إكمال الدفع", url, width="stretch")
            elif invoice.get("paid_at"):
                c4.caption(f"دُفعت: {str(invoice.get('paid_at'))[:10]}")


def render_billing_page(user_client, context) -> None:
    """يرسمها app.py بعد بوابات MFA والمؤسسة وصلاحية MANAGE_ORGANIZATION."""
    # دفاع في العمق: حتى لو تغيّر ربط الصفحات لاحقًا تبقى الفوترة للمالك/المدير.
    if not billing.can_view_billing(getattr(context, "role", None)):
        st.error(rbac.PAGE_DENIED_MESSAGE)
        return

    flash = st.session_state.pop("billing_flash", None)
    if isinstance(flash, dict):
        (st.success if flash.get("kind") == "success" else st.error)(
            str(flash.get("text") or ""))

    _render_redirect_notice()

    if not str(config.BILLING_EDGE_FUNCTION or "").strip():
        st.warning(_ERROR_MESSAGES_AR["BILLING_DISABLED"])

    try:
        subscription = billing.load_subscription(
            user_client, context.organization_id)
    except billing.BillingError as exc:
        st.error(_error_ar(exc.error_code))
        subscription = None

    _render_subscription_card(subscription)
    _render_open_invoice_link()
    _render_plans(user_client, context,
                  current_plan_id=(subscription or {}).get("plan_id"))
    st.markdown("---")
    _render_invoices(user_client, context)
    if st.button("تحديث الحالة", key="billing_refresh"):
        st.rerun()


__all__ = ["PAGE_TITLE", "render_billing_page"]
