"""Public Arabic RTL plan catalogue for self-service onboarding."""
from __future__ import annotations

import streamlit as st

import config
import local_demo
import onboarding
from onboarding_shared import (
    edge_client, format_price, public_error, render_public_shell, set_public_view,
)


@st.cache_data(ttl=300, max_entries=4, show_spinner=False)
def load_public_plans() -> list[dict]:
    """The Edge Function exposes an allow-listed public catalogue only.

    وضع المعاينة المحلية (تطوير فقط): الكتالوج من src/local_demo.py مباشرة —
    لا نداء لـ onboarding-plans ولا لأي Backend.
    """
    if config.LOCAL_CUSTOMER_DEMO_MODE:
        return local_demo.demo_plans()
    response = edge_client().list_plans()
    plans = response.get("plans") if isinstance(response, dict) else None
    legal_documents = (response.get("legal_documents")
                       if isinstance(response, dict) else None)
    if not isinstance(legal_documents, dict):
        legal_documents = {}
    return [dict(row, _legal_documents=legal_documents)
            for row in (plans or []) if isinstance(row, dict)]


def _plan_limits(plan: dict) -> list[str]:
    features = plan.get("features_ar")
    if isinstance(features, (list, tuple)) and features:
        return [str(item) for item in features]
    cv_limit = plan.get("cv_limit")
    user_limit = plan.get("user_limit")
    return [
        f"حتى {cv_limit:,} سيرة شهريًا" if isinstance(cv_limit, int)
        else "حجم سير ذاتية حسب الاتفاق",
        f"حتى {user_limit:,} مستخدمين" if isinstance(user_limit, int)
        else "عدد مستخدمين حسب الاتفاق",
        "عزل كامل لبيانات المؤسسة",
        "دعم الرفع وربط البريد بأقل صلاحية لازمة للقراءة ووسوم المعالجة",
    ]


def _render_plan(plan: dict, *, selected: bool) -> None:
    code = str(plan.get("code") or "")
    name = str(plan.get("name_ar") or plan.get("name_en") or "الباقة")
    with st.container(border=True, key=f"public_plan_{code}"):
        if selected:
            st.caption("الباقة المختارة")
        st.subheader(name)
        st.markdown(
            f'<div class="onb-price">{format_price(plan.get("price_halalas"), str(plan.get("billing_interval") or "monthly"))}</div>',
            unsafe_allow_html=True)
        for item in _plan_limits(plan):
            st.write(f"— {item}")
        if not local_demo.plan_is_payable(plan):
            # Enterprise: لا زر دفع أبدًا — تواصل مع المبيعات فقط.
            st.link_button("تواصل مع المبيعات", "mailto:sales@hirelens.sa",
                           width="stretch")
        elif st.button("ابدأ الاشتراك", key=f"start_onboarding_{code}",
                       type="primary", width="stretch"):
            set_public_view("onboarding", plan=code)


def render_public_plan_details(selected_plan_code: str | None = None) -> None:
    render_public_shell(
        "اختر الباقة المناسبة لفريقك",
        "السعر والحدود تُقرأ مباشرة من كتالوج HireLens؛ لا تعتمد عملية الدفع على أي مبلغ من المتصفح.",
    )
    if config.LOCAL_CUSTOMER_DEMO_MODE:
        st.warning(local_demo.DEMO_NOTICE_AR)
        st.caption("وضع المعاينة المحلية مفعّل — الباقات تُعرض من الكتالوج المحلي بلا أي Backend.")
    try:
        plans = load_public_plans()
    except onboarding.OnboardingError as exc:
        st.error(public_error(exc))
        return
    if not plans:
        st.info("لا توجد باقات متاحة للاشتراك الذاتي حاليًا.")
        return
    selected = str(selected_plan_code or "").strip().lower()
    columns = st.columns(min(3, len(plans)))
    for index, plan in enumerate(plans):
        with columns[index % len(columns)]:
            _render_plan(plan, selected=str(plan.get("code")) == selected)
    st.caption(
        "جميع الباقات المدفوعة تُفعّل فقط بعد تحقق الخادم من فاتورة ميسر. "
        "باقة المؤسسات لا تنشئ Checkout تلقائيًا.")


__all__ = ["load_public_plans", "render_public_plan_details"]
