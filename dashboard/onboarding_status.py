"""Backend-backed onboarding progress; payment redirects are never trusted."""
from __future__ import annotations

import hashlib

import streamlit as st

import config
import local_demo
import onboarding
from onboarding_shared import (
    edge_client, public_error, render_public_shell, safe_moyasar_url,
    set_public_view,
)


def _render_demo_status() -> bool:
    """رحلة المعاينة المحلية — تُعرض فقط عند تفعيل وضع Demo ووجود رحلة محلية.

    لا نداء لميسر ولا لأي Edge Function هنا: «محاكاة الدفع الناجح» تغيّر حالة
    العرض داخل session_state فقط ثم تعرض رحلة العميل النهائية.
    """
    if not config.LOCAL_CUSTOMER_DEMO_MODE:
        return False
    journey = local_demo.demo_journey(st.session_state)
    if journey is None:
        return False
    st.warning(local_demo.DEMO_NOTICE_AR)
    st.subheader(str(journey.get("plan_name_ar") or "اشتراك HireLens") + " — معاينة")
    summary = journey.get("summary") or {}
    if summary.get("legal_name_ar"):
        st.caption(
            f"المنشأة: {summary.get('legal_name_ar')} · "
            f"المسؤول: {summary.get('owner_full_name') or '—'}")
    for item in local_demo.demo_progress(journey):
        css = "done" if item["done"] else "current" if item["current"] else ""
        marker = "تم" if item["done"] else "الآن" if item["current"] else "لاحقًا"
        st.markdown(
            f'<div class="onb-step {css}"><strong>{item["label_ar"]}</strong> — {marker}</div>',
            unsafe_allow_html=True)
    if not journey.get("paid"):
        if st.button("محاكاة الدفع الناجح", type="primary",
                     key="demo_simulate_payment"):
            local_demo.simulate_successful_payment(st.session_state)
            st.rerun()
        st.caption("زر المحاكاة يغيّر حالة العرض محليًا فقط — لا اتصال بميسر ولا أي مبلغ حقيقي.")
    elif not journey.get("gmail_connected"):
        st.success("تم إنشاء الحساب وإرسال رابط التفعيل — محاكاة محلية.")
        st.caption(
            "في الرحلة الحقيقية يختار العميل حسابه لدى Google؛ لا يأتي بريد "
            "الربط من Checkout.")
        if st.button("محاكاة ربط Gmail", type="primary",
                     key="demo_simulate_gmail"):
            local_demo.simulate_gmail_connection(st.session_state)
            st.rerun()
    else:
        st.success("تم ربط حساب Google المختار — محاكاة محلية.")
        st.caption(
            f"حساب OAuth التجريبي: {journey.get('gmail_provider_email') or '—'}")
        if journey.get("profile_status") == "pending":
            if st.button("إكمال بيانات المنشأة — اختياري",
                         key="demo_complete_profile", width="stretch"):
                set_public_view("complete-profile-demo")
        else:
            st.success("تم إنهاء خطوة بيانات المنشأة الاختيارية — محاكاة.")
    if st.button("بدء معاينة جديدة", key="demo_restart"):
        st.session_state.pop(local_demo.DEMO_JOURNEY_STATE_KEY, None)
        set_public_view("plans")
    return True


def _status_credentials(reference_hint: str | None) -> tuple[str, str]:
    hinted_reference = str(reference_hint or "").strip()
    session_reference = str(
        st.session_state.get("onboarding_public_reference") or "").strip()
    if hinted_reference and hinted_reference != session_reference:
        # A public reference is not authentication. Never combine a newly
        # opened reference with the proof retained for another request.
        st.session_state["onboarding_public_reference"] = hinted_reference
        st.session_state.pop("onboarding_status_token", None)
        session_reference = hinted_reference
    reference = session_reference or hinted_reference
    proof = str(st.session_state.get("onboarding_status_token") or "").strip()
    if reference and proof:
        return reference, proof
    st.info("أدخل رمز الطلب ورمز المتابعة اللذين صدرا من Checkout.")
    with st.form("onboarding_status_credentials"):
        entered_reference = st.text_input(
            "رمز الطلب", value=reference, max_chars=64,
            placeholder="رمز الطلب العام")
        entered_proof = st.text_input(
            "رمز المتابعة", type="password", max_chars=128,
            placeholder="رمز سري منفصل عن رمز الطلب")
        submitted = st.form_submit_button("عرض الحالة", type="primary")
    if submitted:
        st.session_state["onboarding_public_reference"] = entered_reference.strip()
        st.session_state["onboarding_status_token"] = entered_proof.strip()
        st.rerun()
    return "", ""


def _render_progress(status: str) -> None:
    if status == "checkout_ready":
        st.info("تم قبول بيانات Checkout وجارٍ تجهيز صفحة الدفع.")
    elif status == "email_verification_pending":
        st.warning("بانتظار التحقق من البريد الإلكتروني.")
    elif status == "email_verified":
        st.info("تم التحقق من البريد. لم تُنشأ فاتورة بعد.")
    elif status == "invoice_created":
        st.info("الفاتورة جاهزة وبانتظار الدفع والتحقق من ميسر.")
    elif status == "reconciliation_required":
        st.warning(
            "تعذر تأكيد نتيجة إنشاء الفاتورة. لن يعيد النظام طلب الدفع "
            "تلقائيًا؛ تواصل مع الدعم واذكر رمز الطلب فقط.")
    elif status in {"expired", "canceled", "failed"}:
        st.error("تعذر إكمال الطلب تلقائيًا. تواصل مع الدعم واذكر رمز الطلب فقط.")
    for item in onboarding.progress_tracker(status):
        css = "done" if item["done"] else "current" if item["current"] else ""
        marker = "تم" if item["done"] else "الآن" if item["current"] else "لاحقًا"
        st.markdown(
            f'<div class="onb-step {css}"><strong>{item["label_ar"]}</strong> — {marker}</div>',
            unsafe_allow_html=True)


def _render_verified_review(status: dict) -> None:
    review = status.get("review")
    if not isinstance(review, dict):
        return
    st.subheader("مراجعة بيانات الطلب الموثقة")
    st.write("المنشأة:", review.get("legal_name_ar") or "—")
    st.write("السجل التجاري:", review.get("commercial_registration_masked") or "—")
    st.write("مسؤول الحساب:", review.get("owner_full_name") or "—")
    st.write("بريد المسؤول:", review.get("owner_email_masked") or "—")
    st.caption(
        "نسخ الموافقات: "
        f"الشروط {review.get('terms_version') or '—'}، "
        f"الخصوصية {review.get('privacy_version') or '—'}، "
        f"DPA {review.get('dpa_version') or '—'}")


def _render_invoice_action(reference: str, proof: str, status: dict) -> None:
    current = str(status.get("status") or "")
    reference_scope = hashlib.sha256(
        reference.encode("utf-8")).hexdigest()[:16]
    invoice_url_key = f"onboarding_invoice_url_{reference_scope}"
    invoice_url = safe_moyasar_url(
        st.session_state.get(invoice_url_key)
        or status.get("hosted_payment_url"))
    needs_invoice_request = (
        current in {"checkout_ready", "email_verified"}
        or (current == "invoice_created" and invoice_url is None)
    )
    if needs_invoice_request and st.button(
            "متابعة تجهيز الدفع", type="primary", key="create_onboarding_invoice"):
        try:
            invoice_idempotency_key = st.session_state.setdefault(
                f"onboarding_invoice_idempotency_key_{reference_scope}",
                onboarding.new_idempotency_key())
            result = edge_client().create_invoice(
                public_reference=reference, status_token=proof,
                idempotency_key=invoice_idempotency_key)
        except onboarding.OnboardingError as exc:
            st.error(public_error(exc))
            return
        invoice_url = safe_moyasar_url(result.get("hosted_payment_url"))
        if invoice_url:
            st.session_state[invoice_url_key] = invoice_url
            st.success("أُنشئت الفاتورة. يُفعّل التجهيز فقط بعد callback موثوق من ميسر.")
        else:
            st.info("جارٍ تجهيز الفاتورة. حدّث الحالة بعد لحظات.")
    if invoice_url and current in {"checkout_ready", "email_verified", "invoice_created"}:
        st.link_button("الدفع عبر ميسر", invoice_url, type="primary", width="stretch")
        st.caption("صفحة العودة من الدفع لا تنشئ حسابًا ولا تفعّل الاشتراك.")


def _continue_after_login(page_name: str) -> None:
    # Internal allow-listed destination only.  Authentication, MFA, tenant
    # context and RBAC still run normally before the page can be rendered.
    st.session_state["post_auth_page"] = page_name
    st.session_state["show_login"] = True
    st.query_params.clear()
    st.rerun()


def _render_post_payment_actions(status: dict) -> None:
    current = str(status.get("status") or "")
    paid_states = {"paid", "provisioning", "account_created",
                   "waiting_integration", "active"}
    account_states = {"account_created", "waiting_integration", "active"}
    if current not in paid_states:
        return
    st.success("تم تأكيد الدفع.")
    if current in {"paid", "provisioning"}:
        st.info("يتم إنشاء مساحة العمل الآن.")
    else:
        st.success("تم إنشاء مساحة العمل.")
    if current in account_states:
        st.success("تم إرسال رابط تفعيل الحساب إلى بريد مسؤول الحساب.")
        st.caption(
            "يمكن تسجيل الدخول من رابط التفعيل، ثم ربط Gmail أو إكمال بيانات "
            "المنشأة في أي وقت.")
        c1, c2 = st.columns(2)
        if c1.button("ربط Gmail", type="primary", key="status_connect_gmail",
                     width="stretch"):
            _continue_after_login("ربط بريد التوظيف")
        if c2.button("إكمال بيانات المنشأة — اختياري",
                     key="status_complete_company_profile", width="stretch"):
            _continue_after_login("إكمال بيانات المنشأة")
        st.caption("يمكنك إكمال بيانات منشأتك لاحقًا؛ ذلك ليس شرطًا للدخول.")


def render_onboarding_status(reference_hint: str | None = None) -> None:
    render_public_shell(
        "حالة تجهيز حسابك",
        "تعرض هذه الصفحة الحالة الموثقة من الخلفية؛ لا تعتمد على نتيجة redirect أو قيمة في الرابط.",
    )
    if _render_demo_status():
        return
    params = dict(st.query_params)
    if params.get("id") or params.get("invoice_id") or params.get("status"):
        st.info("عدت من صفحة الدفع. نتحقق الآن من الحالة المسجلة في الخادم؛ قد يستغرق ذلك لحظات.")
    reference, proof = _status_credentials(reference_hint)
    if not reference or not proof:
        return
    try:
        response = onboarding.fetch_public_status(
            edge_client(), reference, proof)
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return
    status = response.get("onboarding") if isinstance(response, dict) else None
    if not isinstance(status, dict):
        status = response
    if not isinstance(status, dict) or not status.get("status"):
        st.error("تعذر العثور على الطلب بهذه الرموز.")
        return
    st.subheader(str(status.get("plan_name_ar") or "اشتراك HireLens"))
    _render_progress(str(status.get("status")))
    _render_verified_review(status)
    _render_invoice_action(reference, proof, status)
    _render_post_payment_actions(status)
    if st.button("تحديث الحالة", key="refresh_onboarding_status"):
        st.rerun()


__all__ = ["render_onboarding_status"]
