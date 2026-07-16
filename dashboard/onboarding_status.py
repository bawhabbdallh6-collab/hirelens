"""Backend-backed onboarding progress; payment redirects are never trusted."""
from __future__ import annotations

import hashlib

import streamlit as st

import onboarding
from onboarding_shared import (
    edge_client, public_error, render_public_shell, safe_moyasar_url,
)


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
    st.info("أدخل رمز الطلب ورمز المتابعة اللذين صدرا بعد التحقق من البريد.")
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
    if status == "email_verification_pending":
        st.warning("بانتظار التحقق من البريد الإلكتروني.")
    elif status == "email_verified":
        st.info("تم التحقق من البريد. لم تُنشأ فاتورة بعد.")
    elif status == "invoice_created":
        st.info("الفاتورة جاهزة وبانتظار الدفع والتحقق من ميسر.")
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
    st.write("القطاع:", review.get("industry") or "—")
    st.write("حجم المنشأة:", review.get("company_size") or "—")
    st.write("المدينة:", review.get("city") or "—")
    st.write("مسؤول الحساب:", review.get("owner_full_name") or "—")
    st.write("بريد المسؤول:", review.get("owner_email_masked") or "—")
    st.write("بريد الربط:", review.get("integration_email_masked") or "—")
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
    if current == "email_verified" and st.button(
            "إنشاء فاتورة ميسر", type="primary", key="create_onboarding_invoice"):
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
    if invoice_url and current in {"email_verified", "invoice_created"}:
        st.link_button("الدفع عبر ميسر", invoice_url, type="primary", width="stretch")
        st.caption("صفحة العودة من الدفع لا تنشئ حسابًا ولا تفعّل الاشتراك.")


def render_onboarding_status(reference_hint: str | None = None) -> None:
    render_public_shell(
        "حالة تجهيز حسابك",
        "تعرض هذه الصفحة الحالة الموثقة من الخلفية؛ لا تعتمد على نتيجة redirect أو قيمة في الرابط.",
    )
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
    if st.button("تحديث الحالة", key="refresh_onboarding_status"):
        st.rerun()


__all__ = ["render_onboarding_status"]
