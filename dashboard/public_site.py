"""الموقع العام (Public Landing) داخل Streamlit — يظهر قبل تسجيل الدخول.

لا يعرض أي بيانات من Supabase ولا أي شيء حساس. يحتوي على أقسام تعريفية + نموذج دخول.
التصميم بنفس هوية الداشبورد (Enterprise · RTL · بلا emoji).
"""
from __future__ import annotations

import streamlit as st

import auth_client
import config

# ألوان الهوية (نفس design tokens)
_C = {"bg": "#F6F8FB", "card": "#FFFFFF", "text": "#0F172A",
      "muted": "#475569", "faint": "#64748B", "line": "#E2E8F0",
      "primary": "#4F46E5", "primary_soft": "#EEF2FF", "navy": "#0F172A"}

_CSS = f"""
<style>
/* إخفاء كامل لـ sidebar وأدوات الداشبورد قبل الدخول */
[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"],
[data-testid="collapsedControl"] {{ display: none !important; }}
[data-testid="stMainBlockContainer"] {{ max-width: 1100px !important; padding-top: 1.5rem !important; }}

.ps-nav {{ display:flex; align-items:center; justify-content:space-between;
  padding:14px 0 22px; border-bottom:1px solid {_C['line']}; margin-bottom:8px; }}
.ps-logo {{ color:{_C['primary']}; font-size:22px; font-weight:700; letter-spacing:-0.02em; }}
.ps-links {{ display:flex; gap:22px; }}
.ps-links a {{ color:{_C['muted']}; text-decoration:none; font-size:14px; font-weight:600; }}
.ps-links a:hover {{ color:{_C['primary']}; }}

.ps-hero {{ text-align:center; padding:52px 16px 40px; }}
.ps-badge {{ display:inline-block; background:{_C['primary_soft']}; color:{_C['primary']};
  font-size:13px; font-weight:700; padding:6px 16px; border-radius:999px; margin-bottom:22px; }}
.ps-hero h1 {{ font-size:40px; font-weight:700; color:{_C['navy']}; letter-spacing:-0.03em;
  line-height:1.35; max-width:820px; margin:0 auto; }}
.ps-hero h1 em {{ font-style:normal; color:{_C['primary']}; }}
.ps-hero p {{ font-size:18px; color:{_C['muted']}; max-width:620px; margin:18px auto 0; line-height:1.7; }}

.ps-section {{ padding:40px 0; }}
.ps-section h2 {{ font-size:24px; font-weight:700; color:{_C['navy']}; letter-spacing:-0.02em;
  text-align:center; margin-bottom:8px; }}
.ps-section .sub {{ text-align:center; color:{_C['faint']}; font-size:15px; margin-bottom:28px; }}
.ps-grid {{ display:grid; grid-template-columns:repeat(3,1fr); gap:18px; }}
.ps-card {{ background:{_C['card']}; border:1px solid {_C['line']}; border-radius:14px;
  padding:24px; box-shadow:0 1px 2px rgb(15 23 42 / .04); }}
.ps-card h3 {{ font-size:16px; font-weight:700; color:{_C['navy']}; margin-bottom:8px; }}
.ps-card p {{ font-size:14px; color:{_C['muted']}; line-height:1.7; margin:0; }}
.ps-step {{ display:flex; gap:14px; align-items:flex-start; }}
.ps-step .n {{ width:32px; height:32px; border-radius:999px; background:{_C['primary']}; color:#fff;
  display:flex; align-items:center; justify-content:center; font-weight:700; flex-shrink:0; }}

.ps-price {{ display:grid; grid-template-columns:repeat(3,1fr); gap:18px; }}
.ps-price .p {{ background:{_C['card']}; border:1px solid {_C['line']}; border-radius:14px; padding:26px; }}
.ps-price .p.featured {{ border:2px solid {_C['primary']}; }}
.ps-price h3 {{ font-size:18px; font-weight:700; color:{_C['navy']}; }}
.ps-price .amt {{ font-size:30px; font-weight:700; color:{_C['navy']}; margin:8px 0 2px; }}
.ps-price .amt small {{ font-size:14px; color:{_C['faint']}; font-weight:500; }}
.ps-price .setup {{ font-size:13px; color:{_C['faint']}; margin-bottom:14px; }}
.ps-price ul {{ list-style:none; padding:0; margin:0; }}
.ps-price li {{ font-size:13.5px; color:{_C['muted']}; padding:6px 0; border-bottom:1px dashed {_C['line']}; }}

.ps-footer {{ border-top:1px solid {_C['line']}; margin-top:36px; padding:24px 0;
  text-align:center; color:{_C['faint']}; font-size:13px; }}
.ps-login-card {{ max-width:420px; margin:0 auto; }}
@media (max-width:820px) {{ .ps-grid, .ps-price {{ grid-template-columns:1fr; }} }}
</style>
"""


def _login_form() -> None:
    provider = (config.AUTH_PROVIDER or "supabase").strip().lower()
    is_legacy = provider == "legacy"
    st.markdown('<div class="ps-login-card">', unsafe_allow_html=True)
    with st.container(border=True, key="tfcard_publogin"):
        st.markdown(f'<div style="text-align:center;margin-bottom:10px">'
                    f'<div style="color:{_C["primary"]};font-size:24px;font-weight:700">HireLens</div>'
                    f'<div style="color:{_C["navy"]};font-size:16px;font-weight:700;margin-top:10px">'
                    f'تسجيل الدخول</div>'
                    f'<div style="color:{_C["faint"]};font-size:13px;margin-top:4px">'
                    f'ادخل إلى لوحة التحكم لإدارة الوظائف والمرشحين.</div></div>',
                    unsafe_allow_html=True)
        if is_legacy:
            st.caption("وضع دخول محلي مؤقت للتطوير.")
        with st.form("login_form", clear_on_submit=True):
            u = st.text_input(
                "اسم المستخدم" if is_legacy else "البريد الإلكتروني",
                placeholder="اسم المستخدم" if is_legacy else "name@company.com",
                key="auth_login_identifier")
            p = st.text_input(
                "كلمة المرور", type="password", placeholder="••••••••",
                key="auth_login_password")
            submitted = st.form_submit_button("تسجيل الدخول", width="stretch", type="primary")
        if submitted:
            result = auth_client.sign_in(u, p, st.session_state)
            if result.get("ok"):
                st.rerun()
            elif result.get("status") in {"inactive", "profile_missing", "profile_error"}:
                st.error(auth_client.PROFILE_ACCESS_MESSAGE)
            elif result.get("status") == "config_error":
                st.error(auth_client.LEGACY_CONFIG_MESSAGE if is_legacy
                         else auth_client.AUTH_CONFIG_MESSAGE)
            else:
                st.error(auth_client.LOGIN_FAILURE_MESSAGE)
        if st.button("رجوع للموقع", width="stretch", key="back_to_site"):
            st.session_state["show_login"] = False
            st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)


def render_public_site() -> None:
    """يعرض الموقع العام، ويتصل بـAuth فقط عند إرسال نموذج الدخول."""
    st.markdown(_CSS, unsafe_allow_html=True)

    # الهيدر
    st.markdown(
        '<div class="ps-nav"><div class="ps-logo">HireLens</div>'
        '<div class="ps-links">'
        '<a href="#features">المميزات</a><a href="#how">كيف يعمل</a>'
        '<a href="?view=plans">الباقات والاشتراك</a><a href="#contact">تواصل معنا</a>'
        '</div></div>', unsafe_allow_html=True)

    # وضع تسجيل الدخول
    if st.session_state.get("show_login"):
        st.markdown('<div class="ps-hero" style="padding-bottom:24px"><span class="ps-badge">'
                    'الدخول إلى لوحة التحكم</span></div>', unsafe_allow_html=True)
        _login_form()
        st.markdown('<div class="ps-footer">© 2026 HireLens — الترشيح آلي ومبدئي، '
                    'والقرار النهائي دائمًا لمسؤول التوظيف.</div>', unsafe_allow_html=True)
        return

    # Hero
    st.markdown(
        '<div class="ps-hero"><span class="ps-badge">فرز السير الذاتية بذكاء… والقرار يبقى لك</span>'
        '<h1>حوّل فرز السير الذاتية من <em>ساعات إلى دقائق</em></h1>'
        '<p>HireLens يحلل السير الذاتية ويرتب المرشحين لكل وظيفة حسب درجة توافق واضحة، '
        'مع أسباب الترشيح والاستبعاد بالعربية.</p></div>', unsafe_allow_html=True)

    # أزرار الدعوة
    _, cmid, _ = st.columns([1, 1.2, 1])
    with cmid:
        b1, b2 = st.columns(2)
        if b1.button("تسجيل الدخول", width="stretch", type="primary", key="cta_login"):
            st.session_state["show_login"] = True
            st.rerun()
        b2.link_button("احجز ديمو", "mailto:contact@hirelens.sa", width="stretch")

    # المشكلة والحل
    st.markdown(
        '<div class="ps-section" id="features"><h2>مصمم لفرق التوظيف الحديثة</h2>'
        '<div class="sub">كل ما تحتاجه لاتخاذ قرارات توظيف أسرع وأعدل</div>'
        '<div class="ps-grid">'
        '<div class="ps-card"><h3>استقبال تلقائي</h3><p>يسحب السير من بريد التوظيف أو بالرفع '
        'المباشر، ويكتشف السير الذاتية تلقائيًا دون تصنيف يدوي.</p></div>'
        '<div class="ps-card"><h3>تحليل بالذكاء الاصطناعي</h3><p>استخراج أكثر من 30 حقلًا: '
        'الخبرات، المهارات، الشهادات، اللغات، والمدينة.</p></div>'
        '<div class="ps-card"><h3>درجة توافق شفافة</h3><p>Match Score من 100 بمعادلة معلنة، '
        'مع أسباب الترشيح والاستبعاد مكتوبة بالعربية.</p></div>'
        '</div></div>', unsafe_allow_html=True)

    # كيف يعمل
    st.markdown(
        '<div class="ps-section" id="how"><h2>كيف يعمل HireLens</h2>'
        '<div class="sub">أربع خطوات تحدث تلقائيًا</div>'
        '<div class="ps-grid">'
        '<div class="ps-card ps-step"><div class="n">1</div><div><h3>استقبال</h3>'
        '<p>من بريد التوظيف أو بالرفع المباشر (PDF / DOCX).</p></div></div>'
        '<div class="ps-card ps-step"><div class="n">2</div><div><h3>تحليل</h3>'
        '<p>استخراج بيانات المرشح كاملة عبر الذكاء الاصطناعي.</p></div></div>'
        '<div class="ps-card ps-step"><div class="n">3</div><div><h3>مطابقة</h3>'
        '<p>ترتيب المرشحين حسب توافقهم مع كل وظيفة مفتوحة.</p></div></div>'
        '</div></div>', unsafe_allow_html=True)

    # التسعير
    st.markdown(
        '<div class="ps-section" id="pricing"><h2>خطط تناسب حجم أعمالك</h2>'
        '<div class="sub">تأسيس مرة واحدة ثم اشتراك شهري ثابت</div>'
        '<div class="ps-price">'
        '<div class="p"><h3>الأساسي</h3><div class="amt">1,200 <small>ر.س/شهر</small></div>'
        '<div class="setup">+ تأسيس 3,500 ر.س</div><ul><li>حتى 200 سيرة شهريًا</li>'
        '<li>مستخدمان</li><li>رفع يدوي + بريد واحد</li></ul></div>'
        '<div class="p featured"><h3>الأعمال</h3><div class="amt">2,500 <small>ر.س/شهر</small></div>'
        '<div class="setup">+ تأسيس 7,500 ر.س</div><ul><li>حتى 1,000 سيرة شهريًا</li>'
        '<li>5 مستخدمين</li><li>بريد + رفع يدوي + تقارير</li></ul></div>'
        '<div class="p"><h3>المؤسسات</h3><div class="amt">حسب النطاق</div>'
        '<div class="setup">تخصيص حسب الاحتياج</div><ul><li>3,000+ سيرة شهريًا</li>'
        '<li>مستخدمون غير محدودين</li><li>بيئة خاصة ودعم متقدم</li></ul></div>'
        '</div></div>', unsafe_allow_html=True)
    _, pricing_cta, _ = st.columns([1, 1.2, 1])
    with pricing_cta:
        if st.button("عرض تفاصيل الباقات والاشتراك", type="primary",
                     width="stretch", key="public_plans_cta"):
            st.query_params.clear()
            st.query_params["view"] = "plans"
            st.rerun()

    # الأسئلة الشائعة
    with st.container():
        st.markdown('<div class="ps-section"><h2>الأسئلة الشائعة</h2></div>', unsafe_allow_html=True)
        _, fmid, _ = st.columns([1, 3, 1])
        with fmid:
            with st.expander("هل يتخذ النظام قرار التوظيف؟"):
                st.write("لا. النظام يرتب ويشرح فقط، والقرار النهائي لمسؤول التوظيف لديكم.")
            with st.expander("كيف يُحسب الـ Match Score؟"):
                st.write("بمعادلة معلنة من 100: المهارات 30% · الخبرة 20% · التخصص 15% · "
                         "الشهادات 10% · الموقع 10% · اللغة 10% · عوامل إضافية 5%.")
            with st.expander("هل بيانات المرشحين آمنة؟"):
                st.write("لكل شركة بيئة معزولة، وملفات السير في تخزين خاص بروابط مؤقتة، "
                         "والبيانات تُعالج لغرض التوظيف فقط.")

    # تواصل
    st.markdown(
        '<div class="ps-section" id="contact"><h2>جاهز لتجربة HireLens؟</h2>'
        '<div class="sub">تواصل معنا على contact@hirelens.sa لحجز عرض تجريبي</div></div>',
        unsafe_allow_html=True)

    st.markdown('<div class="ps-footer">© 2026 HireLens — الترشيح آلي ومبدئي، '
                'والقرار النهائي دائمًا لمسؤول التوظيف.</div>', unsafe_allow_html=True)
