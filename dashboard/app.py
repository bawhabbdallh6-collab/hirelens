"""داشبورد نظام فلترة السير الذاتية — Streamlit.

التشغيل من مجلد المشروع:
    streamlit run dashboard/app.py
"""
from __future__ import annotations

import html as _html
import importlib.util
import os
import sys
import time
from pathlib import Path

# ثبّت مسار src وحمّل config المحلي صراحةً قبل أي مكتبة خارجية.
# هذا يمنع تعارض الاسم مع أي حزمة خارجية قد تسجّل module باسم "config".
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = (_PROJECT_ROOT / "src").resolve()
# Tell the shared settings module to load only the Dashboard allow-list. In
# particular, the Streamlit process must never import the worker credential.
os.environ["HIRELENS_PROCESS_ROLE"] = "dashboard"
_SRC_DIR_TEXT = str(_SRC_DIR)
if _SRC_DIR_TEXT in sys.path:
    sys.path.remove(_SRC_DIR_TEXT)
sys.path.insert(0, _SRC_DIR_TEXT)


def _load_hirelens_config():
    expected_path = (_SRC_DIR / "config.py").resolve()
    current = sys.modules.get("config")
    current_path = getattr(current, "__file__", None)
    if current is not None and current_path:
        try:
            if Path(current_path).resolve() == expected_path:
                return current
        except (OSError, RuntimeError, TypeError, ValueError):
            pass

    spec = importlib.util.spec_from_file_location("config", expected_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"تعذر تحميل ملف إعدادات HireLens: {expected_path}")

    module = importlib.util.module_from_spec(spec)
    sys.modules["config"] = module
    spec.loader.exec_module(module)
    return module


config = _load_hirelens_config()

# ملاحظة أداء: pandas يُستورد كسولًا داخل صفحة السجلات فقط (استيراده يستغرق ثوانيَ
# على بعض الأجهزة ويؤخر أول تحميل للداشبورد بلا حاجة).
import streamlit as st
import streamlit.components.v1 as components

import auth_client  # noqa: E402
import extract_text  # noqa: E402
import file_security  # noqa: E402
import job_validation  # noqa: E402
import rbac  # noqa: E402
import runtime_security  # noqa: E402
import safe_log  # noqa: E402
import tenant_context  # noqa: E402
import user_storage  # noqa: E402
import onboarding_ai  # noqa: E402

import billing_page  # noqa: E402  (وحدة داشبورد — بجوار هذا الملف)
import complete_company_profile  # noqa: E402
import connect_email_page  # noqa: E402
import onboarding_shared  # noqa: E402

st.set_page_config(page_title="HireLens — منصة قرارات التوظيف", page_icon="H", layout="wide")

# ---------- بوابة أمان بيئة التشغيل (Client Hardening) — قبل أي شيء آخر ----------
# في production بإعداد غير آمن (legacy/مفاتيح ناقصة/DEBUG): إيقاف كامل Fail-Closed —
# لا داشبورد، لا صفحة دخول، لا استعلامات بيانات. تُعرض أسماء الإعدادات فقط، لا قيمها.
_runtime_report = runtime_security.current_runtime_report(config)
if not _runtime_report["ok"]:
    st.error(runtime_security.RUNTIME_SECURITY_MESSAGE_AR)
    st.caption("الإعدادات المطلوب مراجعتها: " + "، ".join(_runtime_report["errors"]))
    st.stop()


_USER_SCOPED_KEYS = {
    "page", "selected_job", "selected_candidate", "editing_job_id",
    "job_detail_filters", "cand_filters", "pull_summary", "job_added_msg",
    "job_update_flash", "reset_job_status_widget", "rematch_msg",
    "mu_result", "mu_status", "mu_error", "jd_page_no", "cand_page_no",
    "sidebar_organization_switch", "google_oauth_authorization_url",
    "selected_gmail_integration_id", "_gmail_integration_scope",
}
_USER_SCOPED_PREFIXES = (
    "xlsx_", "dl_", "preview_", "allpages_", "resume_sel_", "rawtxt_",
    "edit_job_", "jobstatus_", "st_", "mklink_", "show_", "more_",
    "add_job_", "tenant_",
    "auth_widget_",
    "complete_company_profile_",
    # حالة الفوترة مرتبطة بمؤسسة محددة — تُمسح مع تبديل المؤسسة/المستخدم.
    "billing_",
)


def _clear_user_scoped_state() -> None:
    """Remove transient PII/file artifacts without touching Auth session keys."""
    for key in list(st.session_state):
        key_text = str(key)
        if key in _USER_SCOPED_KEYS or key_text.startswith(_USER_SCOPED_PREFIXES):
            st.session_state.pop(key, None)
    st.session_state.pop("_rbac_user_scope", None)


def _clear_public_onboarding_draft() -> None:
    """Discard anonymous form PII and uploaded bytes outside the form route."""
    for key in list(st.session_state):
        if str(key).startswith(("onb_", "checkout_")):
            st.session_state.pop(key, None)


def _clear_public_onboarding_state() -> None:
    """Discard all anonymous onboarding proofs/artifacts at the auth boundary."""
    _clear_public_onboarding_draft()
    for key in list(st.session_state):
        if str(key).startswith("onboarding_"):
            st.session_state.pop(key, None)


def _sync_user_scope() -> None:
    provider = str(st.session_state.get("auth_session_provider") or "")
    principal = (st.session_state.get("auth_user_id")
                 or st.session_state.get("auth_email") or "")
    organization_id = str(st.session_state.get("active_organization_id") or "")
    organization_role = str(st.session_state.get("organization_role") or "")
    scope = f"{provider}:{principal}:{organization_id}:{organization_role}"
    if st.session_state.get("_rbac_user_scope") != scope:
        _clear_user_scoped_state()
        st.session_state["_rbac_user_scope"] = scope

# قياس أداء التشغيل (يُعرض فقط عند DEBUG_DASHBOARD=true — بلا PII)
_PAGE_T0 = time.perf_counter()
st.session_state["_dbg_timings"] = []


def _dbg_record(label: str, ms: float) -> None:
    if config.DEBUG_DASHBOARD:
        st.session_state["_dbg_timings"].append((label, ms))


# ستايل TalentFlow (مستخرج من تصميم Google Stitch) — RTL + بطاقات + badges
_CSS_PATH = Path(__file__).resolve().parent / "styles.css"


@st.cache_data(show_spinner=False)
def _load_css(path: str) -> str:
    p = Path(path)
    return p.read_text(encoding="utf-8") if p.exists() else ""


_css = _load_css(str(_CSS_PATH))
if _css:
    st.markdown(f"<style>{_css}</style>", unsafe_allow_html=True)
else:  # احتياط إن حُذف ملف الستايل
    st.markdown("""<style>
      .stApp {direction: rtl;}
      [data-testid="stSidebar"] {direction: rtl;}
      th, td {text-align: right !important;}
    </style>""", unsafe_allow_html=True)

# ---------- بوابات الهوية → MFA → المؤسسة → RBAC ----------
def _logout_from_gate(key: str) -> None:
    if st.button("تسجيل الخروج", key=key):
        tenant_context.clear_tenant_context(st.session_state)
        _clear_user_scoped_state()
        auth_client.sign_out(st.session_state)
        st.rerun()


def _auth_widget_key(name: str) -> str:
    user_id = str(st.session_state.get("auth_user_id") or "anonymous")
    return f"auth_widget_{user_id}_{name}"


def _render_mfa_gate() -> None:
    """TOTP enrollment/challenge screen; no Dashboard data is loaded here."""
    st.title("التحقق بخطوتين")
    status = str(st.session_state.get("mfa_status") or "mfa_error")
    if status == "mfa_error":
        st.error("تعذر التحقق من إعداد المصادقة متعددة العوامل. حاول تسجيل الدخول مجددًا.")
        _logout_from_gate("mfa_error_logout")
        return

    if status in {"enrollment_required", "enrollment_pending"}:
        st.info("لحماية بيانات المؤسسات، يجب ربط تطبيق مصادقة قبل فتح لوحة التحكم.")
        if not st.session_state.get("pending_factor_id"):
            if st.button("بدء إعداد تطبيق المصادقة", type="primary"):
                result = auth_client.enroll_totp(st.session_state)
                if result.get("ok"):
                    st.rerun()
                st.error("تعذر بدء إعداد المصادقة. حاول مرة أخرى.")
        else:
            qr_code = st.session_state.get("pending_totp_qr")
            if qr_code:
                st.image(qr_code, width=260)
            st.caption("امسح الرمز في تطبيق المصادقة، ثم أدخل الرمز المكوّن من 6 أرقام.")
            with st.form("mfa_enrollment_verify"):
                code = st.text_input(
                    "رمز التحقق", max_chars=6, type="password",
                    key=_auth_widget_key("enrollment_code"))
                submitted = st.form_submit_button("تأكيد وربط الجهاز", type="primary")
            if submitted:
                challenge = auth_client.challenge_totp(
                    st.session_state, st.session_state.get("pending_factor_id"))
                result = (auth_client.verify_totp(st.session_state, code)
                          if challenge.get("ok") else challenge)
                if result.get("ok"):
                    st.success("تم تفعيل المصادقة متعددة العوامل.")
                    st.rerun()
                st.error("تعذر التحقق من الرمز. تأكد من الرمز وحاول مجددًا.")
            if st.button("إلغاء الإعداد", key="cancel_mfa_enrollment"):
                auth_client.cancel_totp_enrollment(st.session_state)
                st.rerun()
    else:
        factors_result = auth_client.list_mfa_factors(st.session_state)
        if not factors_result.get("ok"):
            st.error("تعذر التحقق من أجهزة المصادقة. سجّل الدخول مجددًا.")
            _logout_from_gate("mfa_factor_list_error_logout")
            return
        factors = [factor for factor in factors_result.get("factors", [])
                   if factor.get("status") == "verified"]
        if not factors:
            st.session_state["mfa_status"] = "enrollment_required"
            st.rerun()
        labels = {
            factor["id"]: (factor.get("friendly_name") or "تطبيق المصادقة")
            for factor in factors
        }
        factor_id = st.selectbox(
            "جهاز المصادقة", list(labels), format_func=lambda value: labels[value],
            key=_auth_widget_key("login_factor"))
        with st.form("mfa_login_verify"):
            code = st.text_input(
                "رمز التحقق", max_chars=6, type="password",
                key=_auth_widget_key("login_code"))
            submitted = st.form_submit_button("تحقق", type="primary")
        if submitted:
            challenge = auth_client.challenge_totp(st.session_state, factor_id)
            result = (auth_client.verify_totp(st.session_state, code)
                      if challenge.get("ok") else challenge)
            if result.get("ok"):
                st.rerun()
            st.error("رمز التحقق غير صحيح أو انتهت صلاحيته.")
    _logout_from_gate("mfa_gate_logout")


def _clear_tenant_transients(_state) -> None:
    _clear_user_scoped_state()


def _render_tenant_selector(user_client) -> None:
    st.title("اختر المؤسسة")
    st.caption("ستُعرض بيانات المؤسسة المختارة فقط، ويمكن تغييرها لاحقًا من القائمة الجانبية.")
    organizations = st.session_state.get("available_organizations") or []
    by_id = {item["organization_id"]: item for item in organizations}
    selected = st.selectbox(
        "المؤسسة", list(by_id),
        format_func=lambda value: by_id[value]["organization_name"],
    )
    if st.button("متابعة", type="primary"):
        result = tenant_context.select_organization(
            st.session_state, user_client, selected,
            transient_clearer=_clear_tenant_transients)
        if result.get("ok"):
            st.rerun()
        st.error("تعذر اختيار المؤسسة أو لم تعد العضوية فعالة.")
    _logout_from_gate("tenant_selector_logout")


# Public onboarding is intentionally routed before authentication. Its Edge
# proofs remain authoritative, so a signed-in browser neither bypasses nor
# loses a verification/status link. Leaving these routes clears anonymous PII.
_public_params = dict(st.query_params)
_public_view = str(_public_params.get("view") or "").strip().lower()
_public_onboarding_views = {
    "plans", "plan-details", "onboarding", "verify-email", "onboarding-status",
}
if config.LOCAL_CUSTOMER_DEMO_MODE:
    _public_onboarding_views.add("complete-profile-demo")
if _public_view in _public_onboarding_views:
    if _public_view == "onboarding":
        pass
    elif _public_view in {"verify-email", "onboarding-status"}:
        _clear_public_onboarding_draft()
    else:
        _clear_public_onboarding_state()
    with st.sidebar:
        st.markdown('<span style="display:none">.</span>', unsafe_allow_html=True)
    if _public_view in {"plans", "plan-details"}:
        import public_plan_details  # noqa: E402
        public_plan_details.render_public_plan_details(
            str(_public_params.get("plan") or ""))
    elif _public_view == "onboarding":
        import public_onboarding  # noqa: E402
        public_onboarding.render_public_onboarding(
            str(_public_params.get("plan") or ""))
    elif _public_view == "verify-email":
        import public_onboarding  # noqa: E402
        public_onboarding.render_email_verification(
            str(_public_params.get("token") or ""))
    elif _public_view == "complete-profile-demo":
        import complete_company_profile  # noqa: E402
        complete_company_profile.render_complete_company_profile()
    else:
        import onboarding_status  # noqa: E402
        onboarding_status.render_onboarding_status(
            str(_public_params.get("ref") or ""))
    st.stop()
else:
    _clear_public_onboarding_state()

auth_gate = auth_client.restore_session(st.session_state)
if not auth_client.is_authenticated(st.session_state):
    tenant_context.clear_tenant_context(
        st.session_state, transient_clearer=_clear_tenant_transients)
    _clear_user_scoped_state()
    with st.sidebar:
        st.markdown('<span style="display:none">.</span>', unsafe_allow_html=True)
    if auth_gate.get("status") in {"inactive", "profile_missing", "profile_error"}:
        st.error(rbac.PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE)
    elif auth_gate.get("status") == "session_expired":
        st.warning("انتهت جلسة تسجيل الدخول. سجّل الدخول مجددًا.")
    import public_site  # noqa: E402
    public_site.render_public_site()
    st.stop()

if not auth_gate.get("ok") or not auth_client.mfa_access_allowed(st.session_state):
    _render_mfa_gate()
    st.stop()

try:
    _tenant_user_client = user_storage.create_user_client(st.session_state)
except user_storage.UserStorageError:
    st.error("تعذر إنشاء جلسة بيانات آمنة. سجّل الخروج ثم حاول مجددًا.")
    _logout_from_gate("tenant_client_logout")
    st.stop()

_tenant_gate = tenant_context.restore_tenant_context(
    st.session_state, _tenant_user_client,
    transient_clearer=_clear_tenant_transients)
if not _tenant_gate.get("ok"):
    if _tenant_gate.get("status") == "selection_required":
        _render_tenant_selector(_tenant_user_client)
    elif _tenant_gate.get("status") == "no_memberships":
        st.title("قبول دعوة مؤسسة")
        st.info("لا توجد عضوية فعالة. أدخل رمز الدعوة الذي وصلك من مسؤول المؤسسة.")
        with st.form(_auth_widget_key("accept_invitation_form"), clear_on_submit=True):
            invitation_token = st.text_input(
                "رمز الدعوة", type="password",
                key=_auth_widget_key("accept_invitation_token"))
            accept_submitted = st.form_submit_button("قبول الدعوة", type="primary")
        if accept_submitted:
            accepted = user_storage.accept_invitation_from_state(
                st.session_state, invitation_token)
            if accepted.get("ok"):
                st.success("تم قبول الدعوة.")
                st.rerun()
            st.error("الدعوة غير صالحة أو منتهية أو لا تطابق هذا الحساب.")
        _logout_from_gate("invitation_gate_logout")
    else:
        st.error("لا توجد عضوية مؤسسة فعالة لهذا الحساب أو تعذر التحقق منها.")
        _logout_from_gate("tenant_context_logout")
    st.stop()

_CURRENT_ROLE = rbac.effective_tenant_role(
    authenticated=auth_client.is_authenticated(st.session_state),
    provider=st.session_state.get("auth_session_provider"),
    profile_status=st.session_state.get("auth_profile_status"),
    is_active=st.session_state.get("auth_is_active"),
    auth_aal=st.session_state.get("auth_aal"),
    mfa_verified=st.session_state.get("mfa_verified"),
    app_env=config.APP_ENV,
    tenant_status=st.session_state.get("tenant_context_status"),
    organization_role=st.session_state.get("organization_role"),
)
if _CURRENT_ROLE is None:
    st.error(rbac.PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE)
    if st.button("تسجيل الخروج", key="rbac_profile_logout"):
        tenant_context.clear_tenant_context(st.session_state)
        _clear_user_scoped_state()
        auth_client.sign_out(st.session_state)
        st.rerun()
    st.stop()

_sync_user_scope()

# One JWT-bound repository for this Streamlit rerun only. It is neither global
# across users nor cached across reruns, and the tenant context was freshly
# revalidated immediately above.
_TENANT_REPOSITORY = user_storage.UserStorage(
    _tenant_user_client,
    tenant_context.require_tenant_context(st.session_state),
)


def _can(permission: str) -> bool:
    return rbac.has_permission(_CURRENT_ROLE, permission)


def guard_page(permission: str) -> bool:
    try:
        rbac.require_permission(_CURRENT_ROLE, permission)
    except rbac.PermissionDenied:
        st.error(rbac.PAGE_DENIED_MESSAGE)
        return False
    return True


def guard_action(permission: str) -> bool:
    try:
        rbac.require_permission(_CURRENT_ROLE, permission)
    except rbac.PermissionDenied:
        st.error(rbac.permission_denied_message(permission))
        return False
    return True


def _clear_state_disallowed_for_role() -> None:
    """Drop privileged artifacts immediately if a profile role is downgraded."""
    denied_prefixes: list[str] = []
    denied_keys: set[str] = set()
    if not _can(rbac.EXPORT_EXCEL):
        denied_prefixes.append("xlsx_")
    if not _can(rbac.DOWNLOAD_CV):
        denied_prefixes.extend(("dl_", "mklink_"))
    if not _can(rbac.UPLOAD_CV):
        denied_keys.update({"mu_result", "mu_status", "mu_error"})
    if not _can(rbac.PULL_GMAIL):
        denied_keys.add("pull_summary")
    if not _can(rbac.EDIT_JOB):
        denied_keys.update({"editing_job_id", "job_update_flash"})
        denied_prefixes.append("edit_job_")
    if not _can(rbac.CHANGE_JOB_STATUS):
        denied_prefixes.append("jobstatus_")
    if not _can(rbac.CHANGE_CANDIDATE_STATUS):
        denied_prefixes.append("st_")
    for key in list(st.session_state):
        prefix_denied = any(
            str(key).startswith(prefix) for prefix in denied_prefixes)
        if key in denied_keys or prefix_denied:
            st.session_state.pop(key, None)


_clear_state_disallowed_for_role()

# تثبيت Sidebar الداشبورد فقط بعد تسجيل الدخول. نبقيها داخل flex flow الخاص
# بـStreamlit كي يظل عرضها (القابل للتغيير) محجوزًا ولا يدخل المحتوى الرئيسي تحتها.
# في RTL يجب عكس اتجاه حركة collapse الافتراضية حتى تخرج القائمة نحو يمين الشاشة.
st.markdown("""
<style>
  section[data-testid="stSidebar"] {
    position: sticky !important;
    top: 0 !important;
    right: 0 !important;
    left: auto !important;
    align-self: flex-start !important;
    flex-shrink: 0 !important;
    height: 100vh !important;
    height: 100dvh !important;
    max-height: 100vh !important;
    max-height: 100dvh !important;
  }

  section[data-testid="stSidebar"] > div[data-testid="stSidebarContent"] {
    height: 100% !important;
    max-height: 100vh !important;
    max-height: 100dvh !important;
    overflow-y: auto !important;
    overflow-x: hidden !important;
    overscroll-behavior: contain;
    scrollbar-gutter: stable;
  }

  /* Streamlit 1.58 يحرّك القائمة يسارًا افتراضيًا؛ في RTL نطويها إلى اليمين. */
  section[data-testid="stSidebar"][aria-expanded="false"] {
    transform: translateX(100%) !important;
    overflow: hidden !important;
  }

  /* القائمة باقية في التدفق؛ هذا الحشو يضيف فجوة فقط ولا يكرر عرض القائمة. */
  section[data-testid="stMain"] {
    min-width: 0 !important;
    box-sizing: border-box !important;
    padding-inline-start: clamp(.75rem, 1.5vw, 1.25rem) !important;
  }

  @media (max-width: 768px) {
    section[data-testid="stMain"] {
      /* ألغِ overlay الافتراضي عند فتح القائمة على شاشة ضيقة؛ الطي التلقائي يبقى فعالًا. */
      position: relative !important;
      top: auto !important;
      right: auto !important;
      bottom: auto !important;
      left: auto !important;
      padding-inline-start: .5rem !important;
    }
  }
</style>
""", unsafe_allow_html=True)

STATUS_AR = {"new": "جديد", "suitable": "مناسب", "needs_review": "بحاجة مراجعة",
             "rejected": "مرفوض", "contacted": "تم التواصل",
             "interview": "مقابلة", "hired": "قبول"}
STATUS_EN = {v: k for k, v in STATUS_AR.items()}

# ألوان badges الحالات (مطابقة لدرجات تصميم Stitch)
STATUS_BADGE = {"new": "sky", "suitable": "green", "needs_review": "amber", "rejected": "red",
                "contacted": "indigo", "interview": "violet", "hired": "teal"}
EMAIL_BADGES = {"processed": ("تمت المعالجة", "green"), "failed": ("فشل", "red"),
                "pending": ("قيد الانتظار", "amber"), "duplicate": ("مكرر", "slate"),
                "no_attachment": ("بدون مرفق", "slate"),
                "unsupported_format": ("صيغة غير مدعومة", "slate"),
                "skipped": ("تُجوهل (ليست سيرة)", "slate")}

# ترجمة أنواع شروط الوظيفة إلى عربي (بدل عرضها خام مثل required_skill)
REQ_TYPE_AR = {"required_skill": "المهارات المطلوبة", "preferred_skill": "المهارات المفضلة",
               "certification": "الشهادات", "language": "اللغات",
               "must_have": "الشروط الإلزامية", "nice_to_have": "شروط إضافية"}
REQ_TYPE_BADGE = {"required_skill": "indigo", "preferred_skill": "sky", "certification": "teal",
                  "language": "violet", "must_have": "red", "nice_to_have": "slate"}
# ترتيب عرض الأنواع
REQ_TYPE_ORDER = ["must_have", "required_skill", "preferred_skill",
                  "certification", "language", "nice_to_have"]

# التخصصات إلى عربي (بدل accounting / it_software الخام)
SPEC_AR = {"accounting": "محاسبة", "sales": "مبيعات", "marketing": "تسويق",
           "it_software": "تقنية - برمجيات", "it_infrastructure": "تقنية - بنية تحتية",
           "hr": "موارد بشرية", "engineering": "هندسة", "operations": "عمليات",
           "customer_service": "خدمة عملاء", "admin": "إدارية", "other": "أخرى"}

# حالة الوظيفة إلى عربي + لون badge
JOB_STATUS_AR = {"open": "مفتوحة", "paused": "موقوفة", "closed": "مغلقة"}
JOB_STATUS_BADGE = {"open": "green", "paused": "amber", "closed": "slate"}


def spec_ar(spec: str) -> str:
    return SPEC_AR.get(spec, spec or "-")


# ---------- مكوّنات العرض (HTML خالص — لا منطق) ----------
def esc(v) -> str:
    return _html.escape(str(v if v is not None else ""))


def badge(text: str, kind: str) -> str:
    return f'<span class="tf-badge {kind}">{esc(text)}</span>'


def status_badge(status: str) -> str:
    return badge(STATUS_AR.get(status, status or "-"), STATUS_BADGE.get(status, "slate"))


def email_badge(status: str) -> str:
    text, kind = EMAIL_BADGES.get(status, (status or "-", "slate"))
    return badge(text, kind)


def match_level_ar(score: float, hard_failed: bool = False) -> str:
    if hard_failed or score < 40:
        return "غير مناسب"
    if score >= 75:
        return "ترشيح قوي"
    if score >= 60:
        return "جيد"
    return "بحاجة مراجعة"


def score_color(score: float, hard_failed: bool = False) -> str:
    if hard_failed or score < 40:
        return "#b91c1c"
    if score >= 75:
        return "#059669"
    if score >= 60:
        return "#0284c7"
    return "#b45309"


def score_bar(score: float, hard_failed: bool = False) -> str:
    color = score_color(score, hard_failed)
    pct = max(0.0, min(100.0, float(score)))
    return (f'<div class="tf-score"><div class="tf-score-track">'
            f'<div class="tf-score-fill" style="width:{pct:.0f}%;background:{color}"></div></div>'
            f'<span class="tf-score-num" style="color:{color}">{pct:.0f}%</span></div>')


# حد أقصى للعرض المضمّن (base64 يزيد الحجم ~33%؛ فوقه نكتفي بزر التحميل)
MAX_INLINE_PDF_MB = 12


def _fetch_resume_bytes(path: str) -> bytes:
    """Downloads an authorized object through the current user's JWT and RLS."""
    return _db().download_file(path)


# أقصى عدد صفحات تُعرض كصور في المعاينة
MAX_PREVIEW_PAGES = 10


def _pdf_page_pngs(path: str, max_pages: int = MAX_PREVIEW_PAGES) -> tuple[list[bytes], int]:
    """يحوّل صفحات PDF إلى صور PNG — يرجع (الصور, إجمالي الصفحات).

    مُخزّن مؤقتًا حتى لا يُعاد التحويل مع كل تفاعل في الصفحة.
    """
    import fitz  # PyMuPDF — موجود أصلًا لاستخراج النصوص
    import file_security
    pdf_bytes = _fetch_resume_bytes(path)
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        scale = 1.5
        pages: list[bytes] = []
        for i in range(min(len(doc), max_pages)):
            page = doc.load_page(i)
            try:
                # حارس قنبلة الأبعاد: تخطَّ الصفحة العملاقة بدل استنزاف الذاكرة.
                file_security.assert_safe_render_area(
                    page.rect.width, page.rect.height, scale)
            except file_security.FileSecurityError:
                continue
            pages.append(page.get_pixmap(
                matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png"))
        return pages, len(doc)
    finally:
        doc.close()


def render_pdf_pages(path: str, max_pages: int = MAX_PREVIEW_PAGES) -> None:
    """الطريقة الأساسية للمعاينة: عرض صفحات PDF كصور داخل الصفحة.

    لا تعتمد على iframe/base64 الذي قد يحظره Chrome — st.image يعمل دائمًا.
    """
    pages, total = _pdf_page_pngs(path, max_pages)
    if total == 0:
        st.warning("ملف PDF لا يحتوي على صفحات قابلة للعرض.")
        return
    st.caption(f"عدد الصفحات: {total}")
    for i, png in enumerate(pages):
        st.image(png, caption=f"صفحة {i + 1}", width="stretch")
    if total > max_pages:
        st.info(f"تم عرض أول {max_pages} صفحات فقط من أصل {total} صفحة.")


def render_pdf_inline(pdf_bytes: bytes, height: int = 850) -> None:
    """يعرض PDF داخل الصفحة كـ base64 (data URI) — يتجاوز حجب Chrome للـ iframe الخارجي."""
    import base64
    b64 = base64.b64encode(pdf_bytes).decode("utf-8")
    html = (
        f'<div style="width:100%;height:{height}px;border:1px solid #E2E8F0;'
        f'border-radius:16px;overflow:hidden;background:#fff;">'
        f'<object data="data:application/pdf;base64,{b64}" type="application/pdf" '
        f'width="100%" height="100%">'
        f'<embed src="data:application/pdf;base64,{b64}" type="application/pdf" '
        f'width="100%" height="100%"/>'
        f'</object></div>'
    )
    components.html(html, height=height + 24)


def stat_card(icon: str, label: str, value, tone: str = "indigo",
              accent: bool = False, pill: str = "") -> str:
    pill_html = f'<span class="tf-pill">{esc(pill)}</span>' if (accent and pill) else ""
    return (f'<div class="tf-stat{" accent" if accent else ""}">{pill_html}'
            f'<div class="tf-icon {tone}"><span class="material-symbols-outlined">{icon}</span></div>'
            f'<div class="tf-stat-label">{esc(label)}</div>'
            f'<div class="tf-stat-value">{esc(value)}</div></div>')


def page_head(title: str, sub: str = ""):
    sub_html = f'<p class="tf-page-sub">{esc(sub)}</p>' if sub else ""
    st.markdown(
        '<div class="tf-page-head">'
        '<div class="tf-page-context">'
        '<span class="tf-page-eyebrow">HIRELENS / TALENT INTELLIGENCE</span>'
        '<span class="tf-system-state"><i></i> النظام جاهز</span>'
        '</div>'
        f'<h1 class="tf-page-title">{esc(title)}</h1>{sub_html}'
        '</div>',
        unsafe_allow_html=True,
    )


def render_decision_engine_panel() -> None:
    # Restrained three-dimensional architecture panel for the overview page.
    st.markdown(
        '''<section class="tf-engine" aria-label="محرك قرار HireLens">
          <div class="tf-engine-copy">
            <span class="tf-engine-kicker">بنية القرار</span>
            <h2>محرك توظيف قابل للمراجعة والتفسير</h2>
            <p>تعمل المنصة عبر طبقات مستقلة لاستخراج البيانات، تطبيق شروط الوظيفة، ثم إصدار ترتيب واضح مع أسباب النتيجة.</p>
            <div class="tf-engine-specs">
              <div><span>المطابقة</span><strong>Rule-based</strong></div>
              <div><span>التفسير</span><strong>Explainable</strong></div>
              <div><span>الصلاحيات</span><strong>RBAC</strong></div>
            </div>
          </div>
          <div class="tf-engine-stage">
            <div class="tf-engine-stage-head"><span>Decision Pipeline</span><b>Operational</b></div>
            <div class="tf-engine-stack">
              <article class="tf-engine-layer layer-1"><small>01</small><strong>Candidate Intake</strong><span>Gmail / PDF / DOCX</span></article>
              <article class="tf-engine-layer layer-2"><small>02</small><strong>AI Parsing</strong><span>Skills / Experience / Certificates</span></article>
              <article class="tf-engine-layer layer-3"><small>03</small><strong>Matching Engine</strong><span>Weights / Hard Filters</span></article>
              <article class="tf-engine-layer layer-4"><small>04</small><strong>Decision Output</strong><span>Rank / Reasons / Export</span></article>
            </div>
          </div>
        </section>''',
        unsafe_allow_html=True,
    )


def empty_state(icon: str, title: str, sub: str = ""):
    sub_html = f'<div class="tf-empty-sub">{esc(sub)}</div>' if sub else ""
    st.markdown(f'<div class="tf-empty"><span class="material-symbols-outlined">{icon}</span>'
                f'<div class="tf-empty-title">{esc(title)}</div>{sub_html}</div>',
                unsafe_allow_html=True)


def _db():
    # Per-rerun only; never stored in session_state or a Streamlit cache.
    return _TENANT_REPOSITORY


def _tenant_widget_key(name: str) -> str:
    """Namespace widget state so values can never follow a tenant switch."""
    organization_id = str(
        st.session_state.get("active_organization_id") or "no-tenant")
    safe_name = "".join(
        character if character.isalnum() or character in "_-" else "_"
        for character in str(name or "widget"))
    return f"tenant_{organization_id}_{safe_name}"


# =====================================================================
# طبقة جلب البيانات المكاشة — كل قراءات Supabase للداشبورد تمر من هنا.
# TTL قصيرة (15-30 ثانية) توازن بين السلاسة وحداثة البيانات، وأي عملية كتابة
# تستدعي invalidate_data_caches() فتظهر النتيجة فورًا.
# لا يُكاش هنا: signed URLs، الأسرار، حالة تسجيل الدخول.
# =====================================================================
def _timed_call(label: str, fn):
    t0 = time.perf_counter()
    result = fn()
    _dbg_record(label, (time.perf_counter() - t0) * 1000)
    return result


# أعمدة العرض فقط — raw_text/extracted_json وبقية الحقول الثقيلة لا تُجلب مع القوائم.
_EMAIL_LOG_COLS = "id, sender_email, subject, processing_status, failure_reason, received_at, created_at"
_CANDIDATE_LIST_COLS = ("id, full_name, email, phone, specialization, city, "
                        "years_of_experience, current_status, skills, software_skills, first_seen_at")
_RESUME_LIST_COLS = (
    "id, candidate_id, file_name, file_type, file_url, preview_paths, "
    "received_date, is_latest"
)


def fetch_overview_data() -> dict:
    """بيانات صفحة النظرة العامة في 3 استعلامات (كانت 7): العدادات + إحصائيات المجالات."""
    db = _db()
    cands = db.table("candidates").select(
        "id, specialization, current_status").execute().data
    jobs = db.table("jobs").select("id, status").execute().data
    matches = db.table("candidate_job_matches").select(
        "candidate_id, job_id, total_score").execute().data
    open_ids = {j["id"] for j in jobs if j.get("status") == "open"}
    return {
        "n_candidates": len(cands),
        "n_jobs": len(open_ids),
        "n_new": sum(1 for c in cands if c.get("current_status") == "new"),
        "n_strong": sum(1 for m in matches
                        if float(m.get("total_score") or 0) >= config.STRONG_MATCH_THRESHOLD),
        "candidates": cands,
        "open_job_ids": list(open_ids),
        "matches": matches,
    }


def fetch_recent_emails(limit: int = 10) -> list[dict]:
    return _db().table("email_logs").select(_EMAIL_LOG_COLS).order(
        "created_at", desc=True).limit(limit).execute().data


def fetch_jobs(status: str | None = None) -> list[dict]:
    # جدول الوظائف صغير ونموذج التعديل يحتاج كل الأعمدة — select("*") مقصود هنا.
    q = _db().table("jobs").select("*")
    if status:
        q = q.eq("status", status)
    return q.order("created_at", desc=True).execute().data


def fetch_job_match_counts() -> dict:
    """استعلام واحد بدل استعلامي count لكل وظيفة: {job_id: (total, strong)}."""
    rows = _db().table("candidate_job_matches").select("job_id, total_score").execute().data
    counts: dict[str, list] = {}
    for r in rows:
        jid = r.get("job_id")
        c = counts.setdefault(jid, [0, 0])
        c[0] += 1
        if float(r.get("total_score") or 0) >= 75:
            c[1] += 1
    return {k: tuple(v) for k, v in counts.items()}


def fetch_job_requirements_cached(job_id: str) -> list[dict]:
    return _db().table("job_requirements").select("*").eq("job_id", job_id).execute().data


def fetch_job_matches(job_id: str) -> list[dict]:
    """مطابقات وظيفة للعرض فقط — أعمدة خفيفة. تقرير Excel له مساره الكامل عند الطلب."""
    return _db().table("candidate_job_matches").select(
        "id, candidate_id, total_score, hard_filter_failed, explanation_ar, "
        "candidates(id, full_name, job_title, specialization, city, "
        "years_of_experience, current_status)"
    ).eq("job_id", job_id).order("total_score", desc=True).execute().data


def fetch_job_matches_full(job_id: str) -> list[dict]:
    """الحمولة الكاملة (score_breakdown/match_reasons/كل حقول المرشح) — تُجلب فقط
    عند ضغط زر تجهيز تقرير Excel، ولا تُكاش حتى لا تشغل الذاكرة بلا حاجة."""
    return _db().table("candidate_job_matches").select(
        "*, candidates(*)").eq("job_id", job_id).order("total_score", desc=True).execute().data


def fetch_candidates_all() -> list[dict]:
    return _db().table("candidates").select(_CANDIDATE_LIST_COLS).order(
        "first_seen_at", desc=True).execute().data


def fetch_latest_resumes() -> list[dict]:
    """أحدث سيرة مرتبطة بكل مرشح لعرضها مباشرة في قائمة المرشحين."""
    if _CURRENT_ROLE == rbac.VIEWER:
        return _db().list_resume_previews(latest_only=True)
    return _db().table("resumes").select(
        "id,candidate_id,file_name,file_type,received_date,is_latest"
    ).eq("is_latest", True).order("received_date", desc=True).execute().data


def fetch_candidate(cid: str) -> dict | None:
    rows = _db().table("candidates").select("*").eq("id", cid).execute().data
    return rows[0] if rows else None


def fetch_candidate_matches(cid: str) -> list[dict]:
    return _db().table("candidate_job_matches").select(
        "id, total_score, hard_filter_failed, explanation_ar, score_breakdown, jobs(job_title)"
    ).eq("candidate_id", cid).order("total_score", desc=True).execute().data


def fetch_candidate_resumes(cid: str) -> list[dict]:
    # بلا raw_text (حتى 100KB لكل سيرة) — يُجلب كسولًا عبر fetch_resume_raw_text عند الحاجة.
    if _CURRENT_ROLE == rbac.VIEWER:
        return _db().list_resume_previews(candidate_id=cid)
    return _db().table("resumes").select(_RESUME_LIST_COLS).eq("candidate_id", cid).order(
        "received_date", desc=True).execute().data


def fetch_resume_raw_text(resume_id: str) -> str:
    """النص المستخرج لسيرة واحدة — فقط عند معاينة DOCX (لا يُجلب مع القوائم)."""
    rows = _db().table("resumes").select("raw_text").eq("id", resume_id).limit(1).execute().data
    return (rows[0].get("raw_text") or "") if rows else ""


def fetch_candidate_history(cid: str) -> list[dict]:
    return _db().table("candidate_status_history").select(
        "changed_at, old_status, new_status").eq(
        "candidate_id", cid).order("changed_at", desc=True).execute().data


def fetch_email_logs(limit: int = 50) -> list[dict]:
    return _db().table("email_logs").select(_EMAIL_LOG_COLS).order(
        "created_at", desc=True).limit(limit).execute().data


def fetch_failed_steps(email_log_ids: tuple[str, ...]) -> dict:
    """استعلام واحد لكل خطوات الرسائل الفاشلة بدل استعلام لكل رسالة: {id: [steps]}."""
    if not email_log_ids:
        return {}
    rows = _db().table("processing_logs").select(
        "email_log_id, step, status, error_message, created_at").in_(
        "email_log_id", list(email_log_ids)).order("created_at").execute().data
    grouped: dict[str, list] = {}
    for r in rows:
        grouped.setdefault(r.get("email_log_id"), []).append(r)
    return grouped


DATA_FETCHERS = [
    fetch_overview_data, fetch_recent_emails, fetch_jobs, fetch_job_match_counts,
    fetch_job_requirements_cached, fetch_job_matches, fetch_candidates_all,
    fetch_latest_resumes, fetch_candidate, fetch_candidate_matches, fetch_candidate_resumes,
    fetch_resume_raw_text, fetch_candidate_history, fetch_email_logs, fetch_failed_steps,
]


def invalidate_data_caches() -> None:
    """Clear only cache-aware helpers; tenant data functions are intentionally uncached."""
    for fn in DATA_FETCHERS:
        clear = getattr(fn, "clear", None)
        if callable(clear):
            clear()


def tier_icon(score: float, hard_failed: bool = False) -> str:
    if hard_failed:
        return "🔴"
    return "🟢" if score >= 75 else "🟡" if score >= 60 else "🟠" if score >= 40 else "🔴"


# =====================================================================
# كرت: مجالات المتقدمين ونسبة تطابقهم مع الوظائف (قراءة فقط — بلا AI)
# =====================================================================
def _field_match_level(pct: float) -> tuple[str, str, str]:
    """يرجع (النص, لون النص, خلفية ناعمة) حسب مستوى التطابق."""
    if pct >= 75:
        return "تطابق قوي", "#16A34A", "#ECFDF3"
    if pct >= 50:
        return "تطابق متوسط", "#D97706", "#FFF7ED"
    return "تطابق ضعيف", "#DC2626", "#FEF2F2"


def _field_match_stats(cands: list[dict], open_ids: set, matches: list[dict]) -> list[dict]:
    """يجمع المرشحين حسب التخصص ويحسب متوسط أفضل تطابق مع الوظائف المفتوحة فقط.

    يستقبل البيانات جاهزة (من fetch_overview_data المكاشة) بدل استعلامها بنفسه —
    لا استدعاء Gemini، لا إعادة تحليل، لا مطابقة جديدة. متوسط المجال = متوسط
    (أفضل درجة تطابق لكل مرشح مع وظيفة مفتوحة) عبر مرشحي المجال الذين لديهم مطابقة.
    """
    # أفضل درجة تطابق لكل مرشح مع أي وظيفة مفتوحة
    best: dict[str, float] = {}
    for m in matches:
        if m.get("job_id") in open_ids:
            s = float(m.get("total_score") or 0)
            cid = m.get("candidate_id")
            if s > best.get(cid, -1.0):
                best[cid] = s

    counts: dict[str, int] = {}
    scores: dict[str, list] = {}
    for c in cands:
        spec = c.get("specialization") or "other"
        counts[spec] = counts.get(spec, 0) + 1
        if c["id"] in best:
            scores.setdefault(spec, []).append(best[c["id"]])

    fields = []
    for spec, cnt in counts.items():
        sc = scores.get(spec, [])
        fields.append({
            "spec": spec,
            "label": spec_ar(spec),
            "count": cnt,
            "avg": (sum(sc) / len(sc)) if sc else 0.0,
            "has_match": bool(sc),
        })
    # الأعلى تطابقًا أولًا، ثم الأكثر متقدمين عند التساوي
    fields.sort(key=lambda f: (f["avg"], f["count"]), reverse=True)
    return fields


def render_field_match_card(cands: list[dict], open_ids: set, matches: list[dict]) -> None:
    """يعرض كرت المجالات كقائمة أشرطة أفقية رسمية + ملخص أعلى/أضعف مجال + Legend."""
    fields = _field_match_stats(cands, open_ids, matches)
    matched = [f for f in fields if f["has_match"]]
    if not fields or not matched:
        empty_state("insights", "لا توجد بيانات مطابقة كافية حتى الآن",
                    "ستظهر مجالات المتقدمين ومتوسط تطابقهم بعد مطابقتهم مع وظائف مفتوحة")
        return

    rows_html = []
    for f in fields:
        pct = max(0.0, min(100.0, f["avg"]))
        _lvl, color, soft = _field_match_level(pct)
        rows_html.append(
            '<div class="tf-fm-row">'
            f'<div class="tf-fm-name"><span class="tf-fm-dot" style="background:{color}"></span>'
            f'{esc(f["label"])}</div>'
            '<div class="tf-fm-bar"><div class="tf-fm-track">'
            f'<div class="tf-fm-fill" style="width:{pct:.0f}%;background:{color}"></div></div></div>'
            f'<div class="tf-fm-pct" style="color:{color}">{pct:.0f}%</div>'
            f'<div class="tf-fm-count">{f["count"]} متقدمين</div>'
            '</div>')

    top, weak = matched[0], matched[-1]
    _t, top_color, top_soft = _field_match_level(top["avg"])
    _w, weak_color, weak_soft = _field_match_level(weak["avg"])
    summary_html = (
        '<div class="tf-fm-summary">'
        f'<div class="tf-fm-sum" style="background:{weak_soft};border-color:{weak_color}22">'
        '<div class="tf-fm-sum-label">أضعف مجال تطابقًا</div>'
        f'<div class="tf-fm-sum-field">{esc(weak["label"])}</div>'
        f'<div class="tf-fm-sum-pct" style="color:{weak_color}">{weak["avg"]:.0f}%</div></div>'
        f'<div class="tf-fm-sum" style="background:{top_soft};border-color:{top_color}22">'
        '<div class="tf-fm-sum-label">أعلى مجال تطابقًا</div>'
        f'<div class="tf-fm-sum-field">{esc(top["label"])}</div>'
        f'<div class="tf-fm-sum-pct" style="color:{top_color}">{top["avg"]:.0f}%</div></div>'
        '</div>')
    legend_html = (
        '<div class="tf-fm-legend">'
        '<span><i style="background:#16A34A"></i>تطابق قوي (≥75%)</span>'
        '<span><i style="background:#D97706"></i>تطابق متوسط (50% - 74%)</span>'
        '<span><i style="background:#DC2626"></i>تطابق ضعيف (&lt;50%)</span>'
        '</div>')

    st.markdown(
        '<div class="tf-fm-card">'
        '<div class="tf-fm-head">'
        '<div class="tf-fm-title">مجالات المتقدمين ونسبة تطابقهم مع الوظائف</div>'
        '<div class="tf-fm-sub">عرض عدد المتقدمين ومتوسط نسبة التوافق حسب المجال</div>'
        '</div>'
        '<div class="tf-fm-cols"><span class="tf-fm-col-count">عدد المتقدمين</span>'
        '<span class="tf-fm-col-bar">متوسط نسبة التطابق</span>'
        '<span class="tf-fm-col-name">المجال</span></div>'
        f'<div class="tf-fm-rows">{"".join(rows_html)}</div>'
        f'{summary_html}{legend_html}'
        '</div>',
        unsafe_allow_html=True)


# =====================================================================
# الصفحات
# =====================================================================
def page_overview():
    if not guard_page(rbac.VIEW_OVERVIEW):
        return
    page_head("نظرة عامة", "تابع أداء التوظيف ومؤشرات الفلترة الذكية")

    # Gmail ingestion is a trusted worker boundary. The Dashboard never imports
    # or invokes the service-role pipeline directly.
    if _can(rbac.PULL_GMAIL):
        st.caption("سحب Gmail يعمل عبر Worker معزول للمؤسسة؛ التشغيل المباشر من الداشبورد معطّل أمنيًا.")
        st.button("سحب السير من Gmail", disabled=True, key="pull_now", width="stretch",
                  help="استخدم Worker المؤسسة بعد تهيئة secret_reference ومراجعة خطة OAuth.")
    else:
        st.session_state.pop("pull_summary", None)

    st.markdown('<div class="tf-gap-sm"></div>', unsafe_allow_html=True)
    ov = _timed_call("fetch_overview_data", fetch_overview_data)

    c1, c2, c3, c4 = st.columns(4)
    c1.markdown(stat_card("group", "إجمالي المرشحين", ov["n_candidates"], "indigo"), unsafe_allow_html=True)
    c2.markdown(stat_card("work", "وظائف مفتوحة", ov["n_jobs"], "orange"), unsafe_allow_html=True)
    c3.markdown(stat_card("person_add", "مرشحون جدد", ov["n_new"], "teal"), unsafe_allow_html=True)
    c4.markdown(stat_card("verified", f"مطابقات قوية (≥{config.STRONG_MATCH_THRESHOLD:.0f})", ov["n_strong"],
                          accent=True, pill="MATCHING ENGINE"), unsafe_allow_html=True)

    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    render_decision_engine_panel()

    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    render_field_match_card(ov["candidates"], set(ov["open_job_ids"]), ov["matches"])

    st.write("")
    if _can(rbac.VIEW_EMAIL_LOGS):
        recent = _timed_call("fetch_recent_emails", lambda: fetch_recent_emails(10))
        if recent:
            rows_html = "".join(
                f"<tr><td style='font-weight:600'>{esc(safe_log.mask_email(r.get('sender_email')))}</td>"
                f"<td class='tf-td-muted'>{esc(safe_log.mask_subject(r.get('subject')))}</td>"
                f"<td>{email_badge(r.get('processing_status'))}</td>"
                f"<td class='tf-td-muted'>{esc(str(r.get('received_at') or '')[:16].replace('T', ' '))}</td></tr>"
                for r in recent)
            st.markdown(
                '<div class="tf-table-wrap"><div class="tf-table-head">آخر السير الواردة</div>'
                '<table class="tf-table"><thead><tr>'
                '<th>المرسل</th><th>الموضوع</th><th>الحالة</th><th>تاريخ الاستلام</th>'
                f'</tr></thead><tbody>{rows_html}</tbody></table></div>',
                unsafe_allow_html=True)
        else:
            empty_state("mail", "لا توجد رسائل بعد", "شغّل الـ pipeline لسحب السير من Gmail")


def _form_number(value, default=None):
    """Convert a stored numeric value to a Streamlit-safe int/float default."""
    if value is None or value == "":
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return int(number) if number.is_integer() else number


def _number_field(area, label: str, value, *, key: str, minimum: int,
                  maximum: int, step: int, optional: bool = False,
                  placeholder: str | None = None):
    """Render an integer-like number input while preserving legacy decimals."""
    current = _form_number(value, None if optional else minimum)
    uses_decimal = isinstance(current, float) and not current.is_integer()
    if uses_decimal:
        return area.number_input(
            label,
            min_value=float(minimum), max_value=float(maximum), value=current,
            step=float(step), format="%.2f", key=key, placeholder=placeholder,
        )
    return area.number_input(
        label,
        min_value=minimum, max_value=maximum, value=current,
        step=step, format="%d", key=key, placeholder=placeholder,
    )


def _render_job_form_fields(prefix: str, job: dict | None = None,
                            requirements: list[dict] | None = None) -> dict:
    """Render the shared add/edit job fields with namespaced widget keys."""
    current = job or {}
    is_edit = job is not None
    requirement_text = job_validation.requirements_to_form_input(requirements)
    specializations = list(config.SPECIALIZATIONS)
    current_specialization = str(current.get("required_specialization") or "")
    if current_specialization and current_specialization not in specializations:
        specializations.append(current_specialization)
    specialization_index = (specializations.index(current_specialization)
                            if current_specialization in specializations else 0)
    statuses = list(JOB_STATUS_AR.keys())
    current_status = current.get("status") or "open"
    status_index = statuses.index(current_status) if current_status in statuses else 0

    with st.container(border=True, key=f"form_section_{prefix}_job_info"):
        st.markdown('<div class="tf-form-card-title">معلومات الوظيفة</div>',
                    unsafe_allow_html=True)
        c1, c2 = st.columns(2, gap="large")
        title = c1.text_input(
            "المسمى الوظيفي *", value=str(current.get("job_title") or ""),
            placeholder="مثال: مهندس ميكانيكي", key=f"{prefix}_job_title")
        spec = c2.selectbox(
            "التخصص المطلوب *", specializations, index=specialization_index,
            format_func=spec_ar, key=f"{prefix}_required_specialization")
        c1, c2, c3 = st.columns(3, gap="large")
        location = c1.text_input(
            "المدينة", value=str(current.get("location") or ""),
            placeholder="مثال: الرياض", key=f"{prefix}_location")
        dept = c2.text_input(
            "القسم", value=str(current.get("department") or ""),
            placeholder="مثال: الصيانة", key=f"{prefix}_department")
        status = c3.selectbox(
            "حالة الوظيفة", statuses, index=status_index,
            format_func=lambda value: JOB_STATUS_AR.get(value, value),
            help="المغلقة أو الموقوفة لا تدخل في مطابقة المرشحين الجدد",
            key=f"{prefix}_status")

    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    with st.container(border=True, key=f"form_section_{prefix}_candidate_requirements"):
        st.markdown('<div class="tf-form-card-title">متطلبات المرشح</div>',
                    unsafe_allow_html=True)
        min_col, max_col = st.columns(2, gap="large")
        min_years = _number_field(
            min_col, "الحد الأدنى لسنوات الخبرة",
            current.get("minimum_years_experience", 0),
            key=f"{prefix}_minimum_years_experience",
            minimum=0, maximum=40, step=1)
        min_col.caption("مثال: 5 يعني قبول المرشحين من 5 سنوات خبرة فأكثر.")
        max_years = _number_field(
            max_col, "الحد الأعلى لسنوات الخبرة - اختياري",
            current.get("maximum_years_experience"),
            key=f"{prefix}_maximum_years_experience",
            minimum=0, maximum=40, step=1, optional=True,
            placeholder="بدون حد أعلى")

        req_skills = st.text_area(
            "المهارات المطلوبة *", value=requirement_text["required_skills"],
            placeholder="مثال: Excel, إعداد الميزانيات, التقارير",
            help="اكتب المهارات مفصولة بفاصلة", key=f"{prefix}_required_skills")
        c1, c2 = st.columns(2, gap="large")
        certs = c1.text_area(
            "الشهادات", value=requirement_text["certifications"],
            placeholder="مثال: SOCPA, PMP, هيئة المهندسين",
            help="اكتب الشهادات مفصولة بفاصلة", key=f"{prefix}_certifications")
        langs = c2.text_area(
            "اللغات", value=requirement_text["languages"],
            placeholder="مثال: Arabic: fluent, English: intermediate",
            help="اكتب اللغة والمستوى، مفصولين بفاصلة", key=f"{prefix}_languages")

        st.markdown('<div class="tf-form-hint">متطلبات إضافية اختيارية</div>',
                    unsafe_allow_html=True)
        c1, c2 = st.columns(2, gap="large")
        pref_skills = c1.text_area(
            "المهارات المفضلة", value=requirement_text["preferred_skills"],
            placeholder="مثال: Power BI, SAP, القيادة",
            help="مهارات اختيارية تمنح المرشح أفضلية", key=f"{prefix}_preferred_skills")
        must = c2.text_area(
            "الشروط الإلزامية", value=requirement_text["must_have"],
            placeholder="مثال: خبرة في المقاولات, الإقامة في الرياض",
            help="عدم تحقق شرط إلزامي يخفض تقييم المرشح — افصل الشروط بفاصلة",
            key=f"{prefix}_must_have")

    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    with st.container(border=True, key=f"form_section_{prefix}_salary_notes"):
        st.markdown('<div class="tf-form-card-title">الراتب والملاحظات</div>',
                    unsafe_allow_html=True)
        c1, c2 = st.columns(2, gap="large")
        salary_default_min = current.get("salary_min") if is_edit else 0
        salary_default_max = current.get("salary_max") if is_edit else 0
        sal_min = _number_field(
            c1, "الراتب من (ر.س)", salary_default_min,
            key=f"{prefix}_salary_min", minimum=0, maximum=100000, step=500,
            optional=is_edit, placeholder="غير محدد")
        sal_max = _number_field(
            c2, "الراتب إلى (ر.س)", salary_default_max,
            key=f"{prefix}_salary_max", minimum=0, maximum=100000, step=500,
            optional=is_edit, placeholder="غير محدد")
        description = st.text_area(
            "ملاحظات داخلية أو تفاصيل إضافية",
            value=str(current.get("description") or ""),
            placeholder="اكتب تفاصيل الوظيفة أو أي ملاحظات إضافية هنا...",
            key=f"{prefix}_description")

    return {
        "job_title": title,
        "department": dept,
        "required_specialization": spec,
        "minimum_years_experience": min_years,
        "maximum_years_experience": max_years,
        "location": location,
        "salary_min": sal_min,
        "salary_max": sal_max,
        "status": status,
        "description": description,
        "required_skills": req_skills,
        "preferred_skills": pref_skills,
        "certifications": certs,
        "languages": langs,
        "must_have": must,
    }


def _clear_job_edit_state(job_id: str | None = None) -> None:
    if job_id:
        prefix = f"edit_job_{job_id}_"
        for key in [key for key in st.session_state if str(key).startswith(prefix)]:
            del st.session_state[key]
    st.session_state.pop("editing_job_id", None)


def _clear_job_excel(job_id: str) -> None:
    st.session_state.pop(f"xlsx_{job_id}", None)


def _render_add_job_form(db) -> None:
    if not _can(rbac.CREATE_JOB):
        return
    form_scope = _tenant_widget_key("add_job")
    with st.expander("إضافة وظيفة جديدة", expanded=False):
        with st.form(f"{form_scope}_form"):
            fields = _render_job_form_fields(form_scope)
            title = fields["job_title"]
            spec = fields["required_specialization"]
            location = fields["location"]
            dept = fields["department"]
            status_new = fields["status"]
            min_years = fields["minimum_years_experience"]
            max_years = fields["maximum_years_experience"]
            req_skills = fields["required_skills"]
            pref_skills = fields["preferred_skills"]
            certs = fields["certifications"]
            langs = fields["languages"]
            must = fields["must_have"]
            sal_min = fields["salary_min"]
            sal_max = fields["salary_max"]
            description = fields["description"]

            st.markdown('<div class="tf-gap-sm"></div>', unsafe_allow_html=True)
            submitted = st.form_submit_button(
                "إضافة الوظيفة", type="primary", width="stretch")
            if submitted:
                if not guard_action(rbac.CREATE_JOB):
                    return
                if not title.strip():
                    st.error("المسمى الوظيفي مطلوب")
                    return
                base = {
                    "job_title": title.strip(), "department": dept.strip() or None,
                    "required_specialization": spec,
                    "minimum_years_experience": min_years,
                    "location": location.strip() or None,
                    "salary_min": sal_min or None, "salary_max": sal_max or None,
                    "status": status_new,
                }
                extra = {}
                if max_years is not None:
                    extra["maximum_years_experience"] = max_years
                if description.strip():
                    extra["description"] = description.strip()
                reqs = []
                for requirement_type, text in [
                        ("required_skill", req_skills),
                        ("preferred_skill", pref_skills),
                        ("certification", certs),
                        ("must_have", must)]:
                    for value in [
                            item.strip() for item in (text or "").replace("\n", ",").split(",")
                            if item.strip()]:
                        reqs.append({
                            "type": requirement_type,
                            "value": value})
                for pair in [
                        item.strip() for item in (langs or "").replace("\n", ",").split(",")
                        if item.strip()]:
                    lang, _, level = pair.partition(":")
                    reqs.append({
                        "type": "language",
                        "value": lang.strip(),
                        "level": (level or "intermediate").strip(),
                    })
                created = db.create_job_with_requirements(
                    {**base, **extra}, reqs)
                if not created.get("ok"):
                    if created.get("status") == "outcome_unknown":
                        st.error("تعذر تأكيد نتيجة إنشاء الوظيفة. حدّث قائمة الوظائف قبل إعادة المحاولة.")
                    else:
                        st.error("تعذر إنشاء الوظيفة؛ تحقق من القيم وحاول مجددًا.")
                    return
                job = created["job"]
                rm = {"status": "not_authorized"}
                if guard_action(rbac.REMATCH_CANDIDATES):
                    rm = db.rematch_existing_candidates_for_job(job["id"])
                matched_note = (
                    f" — وتمت مطابقة {rm['matched']} مرشح حالي معها "
                    f"({rm['strong']} ترشيح قوي)"
                    if rm.get("status") == "ok" else "")
                st.session_state["job_added_msg"] = (
                    f"أُضيفت وظيفة: {title.strip()}{matched_note}")
                invalidate_data_caches()
                st.rerun()


def page_jobs():
    if not guard_page(rbac.VIEW_JOBS):
        return
    db = _db()
    page_head("الوظائف", "إدارة الوظائف المفتوحة ومتابعة مرشحيها")

    # رسالة نجاح إضافة الوظيفة + المطابقة التلقائية (تظهر بعد rerun)
    msg = st.session_state.pop("job_added_msg", None)
    if msg:
        st.success(msg)

    _render_add_job_form(db)

    st.write("")
    status_f = st.radio("الحالة", ["open", "paused", "closed"], horizontal=True,
                        format_func={"open": "مفتوحة", "paused": "موقوفة", "closed": "مغلقة"}.get)
    jobs = _timed_call("fetch_jobs", lambda: fetch_jobs(status_f))
    if not jobs:
        empty_state("work_off", "لا توجد وظائف بهذه الحالة",
                    "أضف وظيفة جديدة من النموذج بالأعلى")
        return
    match_counts = _timed_call("fetch_job_match_counts", fetch_job_match_counts)
    for job in jobs:
        matches, strong = match_counts.get(job["id"], (0, 0))
        with st.container(border=True, key=f"tfcard_job_{job['id']}"):
            c1, c2, c3, c4 = st.columns([3.4, 2.6, 2.4, 1], gap="medium")
            c1.markdown(
                f"<div style='font-weight:700;font-size:16px;line-height:1.4;overflow-wrap:break-word'>"
                f"{esc(job['job_title'])} {badge(JOB_STATUS_AR.get(job.get('status'), ''), JOB_STATUS_BADGE.get(job.get('status'), 'slate'))}</div>"
                f"<div class='tf-td-muted' style='font-size:13px;margin-top:4px;overflow-wrap:break-word'>"
                f"{esc(job.get('department') or '—')} · {esc(spec_ar(job.get('required_specialization')))}</div>",
                unsafe_allow_html=True)
            c2.markdown(
                "<div class='tf-td-muted' style='font-size:13px;padding-top:6px;overflow-wrap:break-word'>"
                f"<span class='material-symbols-outlined' style='font-size:16px;vertical-align:-3px'>location_on</span> "
                f"{esc(job.get('location') or '-')} &nbsp;·&nbsp; "
                f"خبرة {esc(job.get('minimum_years_experience'))}+ سنوات</div>",
                unsafe_allow_html=True)
            c3.markdown(
                f"<div style='padding-top:6px;line-height:2'>{badge(f'{matches} مرشح', 'slate')} "
                f"{badge(f'{strong} ترشيح قوي', 'green')}</div>",
                unsafe_allow_html=True)
            if c4.button("فتح", key=f"open_{job['id']}", width="stretch"):
                st.session_state["selected_job"] = job["id"]
                st.session_state["page"] = "تفاصيل وظيفة"
                st.rerun()


def _render_job_excel_export(db, job: dict) -> None:
    """Render the on-demand Excel controls only for authorized roles."""
    job_id = job["id"]
    xlsx_key = f"xlsx_{job_id}"
    if not _can(rbac.EXPORT_EXCEL):
        st.session_state.pop(xlsx_key, None)
        return

    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    prep_col, dl_col, _sp = st.columns([1, 1, 1])
    if prep_col.button("📊 تجهيز تقرير Excel", width="stretch",
                       key=f"xlsx_prep_{job_id}"):
        if not guard_action(rbac.EXPORT_EXCEL):
            return
        import excel_export
        with st.spinner("جاري تجهيز التقرير..."):
            # الحمولة الكاملة (score_breakdown + كل حقول المرشح) تُجلب هنا فقط —
            # قائمة العرض أصبحت بأعمدة خفيفة ولا تكفي للتقرير.
            full_matches = fetch_job_matches_full(job["id"])
            cand_ids = [c["id"] for c in
                        (m.get("candidates") or {} for m in full_matches) if c.get("id")]
            resume_names: dict[str, str] = {}
            if cand_ids:
                try:
                    rows_rn = db.table("resumes").select("candidate_id, file_name").eq(
                        "is_latest", True).in_("candidate_id", cand_ids).execute().data
                    resume_names = {r["candidate_id"]: r["file_name"] for r in rows_rn}
                except Exception:
                    pass
            export_cands = []
            for match in full_matches:
                candidate = dict(match.get("candidates") or {})
                if candidate.get("id"):
                    candidate["resume_file_name"] = resume_names.get(candidate["id"])
                export_cands.append(candidate)
            for key in [key for key in st.session_state
                        if str(key).startswith("xlsx_") and key != xlsx_key]:
                del st.session_state[key]
            st.session_state[xlsx_key] = excel_export.create_candidates_excel_report(
                job, export_cands, full_matches)

    if st.session_state.get(xlsx_key):
        if not guard_action(rbac.EXPORT_EXCEL):
            st.session_state.pop(xlsx_key, None)
            return
        import excel_export
        dl_col.download_button(
            "تحميل التقرير",
            data=st.session_state[xlsx_key],
            file_name=excel_export.report_filename(job),
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch",
            key=f"xlsx_dl_{job_id}",
        )


def page_job_details():
    if not guard_page(rbac.VIEW_JOB_DETAILS):
        return
    db = _db()
    page_head("تفاصيل الوظيفة والمرشحون", "اختر وظيفة لعرض مرشحيها مرتبين حسب درجة التوافق")
    jobs = _timed_call("fetch_jobs(all)", lambda: fetch_jobs(None))
    if not jobs:
        empty_state("work_off", "لا توجد وظائف بعد", "أضف وظيفة أولًا من صفحة الوظائف")
        return
    job_ids = {j["id"] for j in jobs}
    editing_job_id = st.session_state.get("editing_job_id")
    if editing_job_id and not _can(rbac.EDIT_JOB):
        _clear_job_edit_state(editing_job_id)
        editing_job_id = None
    if editing_job_id and editing_job_id not in job_ids:
        _clear_job_edit_state(editing_job_id)
        editing_job_id = None
    options = {f"{j['job_title']} — {JOB_STATUS_AR.get(j['status'], j['status'])}": j["id"]
               for j in jobs}
    default_idx = 0
    if st.session_state.get("selected_job"):
        ids = list(options.values())
        if st.session_state["selected_job"] in ids:
            default_idx = ids.index(st.session_state["selected_job"])
    st.markdown('<div class="tf-gap-lg"></div>', unsafe_allow_html=True)
    sel = st.selectbox(
        "اختر الوظيفة", list(options.keys()), index=default_idx,
        disabled=bool(editing_job_id),
        help="ألغِ أو احفظ نموذج التعديل قبل الانتقال إلى وظيفة أخرى."
        if editing_job_id else None)
    job_id = options[sel]
    job = next(j for j in jobs if j["id"] == job_id)
    st.session_state["selected_job"] = job_id
    job_status = job.get("status") or "open"
    if st.session_state.pop("reset_job_status_widget", None) == job_id:
        st.session_state.pop(f"jobstatus_{job_id}", None)
    editing = editing_job_id == job_id
    reqs = _timed_call(
        "fetch_job_requirements", lambda: fetch_job_requirements_cached(job_id))

    flash = st.session_state.pop("job_update_flash", None)
    if flash and flash.get("job_id") == job_id:
        for kind, text in flash.get("messages", []):
            if kind == "warning":
                st.warning(text)
            else:
                st.success(text)

    # ---- بطاقة معلومات الوظيفة + التحكم بالحالة ----
    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    with st.container(border=True, key="tfcard_jobinfo"):
        info_col, ctrl_col = st.columns([2.4, 1.6], gap="large")
        info_col.markdown(
            f"<div style='font-weight:700;font-size:19px;line-height:1.5;overflow-wrap:break-word'>"
            f"{esc(job['job_title'])} "
            f"{badge(JOB_STATUS_AR.get(job_status, ''), JOB_STATUS_BADGE.get(job_status, 'slate'))}</div>"
            f"<div class='tf-td-muted' style='font-size:13.5px;margin-top:8px;line-height:1.9;overflow-wrap:break-word'>"
            f"<span class='material-symbols-outlined' style='font-size:16px;vertical-align:-3px'>badge</span> "
            f"{esc(job.get('department') or '—')} · {esc(spec_ar(job.get('required_specialization')))}<br>"
            f"<span class='material-symbols-outlined' style='font-size:16px;vertical-align:-3px'>location_on</span> "
            f"{esc(job.get('location') or '-')} &nbsp;·&nbsp; خبرة {esc(job.get('minimum_years_experience'))}+ سنوات</div>",
            unsafe_allow_html=True)
        with ctrl_col:
            if _can(rbac.CHANGE_JOB_STATUS):
                new_js = st.selectbox("حالة الوظيفة", list(JOB_STATUS_AR.keys()),
                                      index=list(JOB_STATUS_AR.keys()).index(job_status),
                                      format_func=lambda s: JOB_STATUS_AR.get(s, s),
                                      key=f"jobstatus_{job_id}",
                                      disabled=editing,
                                      help="إغلاق الوظيفة يوقف مطابقة أي مرشحين جدد عليها (لن يُستهلك رصيد الذكاء الاصطناعي).")
                if new_js != job_status and not editing:
                    if not guard_action(rbac.CHANGE_JOB_STATUS):
                        return
                    status_result = _db().update_job(job_id, {"status": new_js})
                    if status_result.get("ok"):
                        _clear_job_excel(job_id)
                        message = "تم تحديث حالة الوظيفة."
                        if new_js == "closed":
                            message = "تم إغلاق الوظيفة، ولن يتم مطابقة مرشحين جدد عليها."
                        elif new_js == "open" and job_status == "closed":
                            message = "تمت إعادة فتح الوظيفة، ويمكن إعادة مطابقة المرشحين عليها."
                        st.session_state["job_update_flash"] = {
                            "job_id": job_id, "messages": [("success", message)]}
                        invalidate_data_caches()
                        st.rerun()
                    else:
                        st.session_state["reset_job_status_widget"] = job_id
                        st.session_state["job_update_flash"] = {
                            "job_id": job_id,
                            "messages": [("warning", "تعذر تحديث حالة الوظيفة بأمان [JOB_UPDATE_FAILED].")],
                        }
                        st.rerun()
            else:
                st.caption(f"الحالة: {JOB_STATUS_AR.get(job_status, job_status)}")

            if _can(rbac.EDIT_JOB) and st.button(
                    "تعديل الوظيفة", key=f"edit_job_button_{job_id}",
                    width="stretch", disabled=editing):
                if not guard_action(rbac.EDIT_JOB):
                    return
                previous_edit = st.session_state.get("editing_job_id")
                if previous_edit:
                    _clear_job_edit_state(previous_edit)
                st.session_state["editing_job_id"] = job_id
                st.rerun()

            if (_can(rbac.CHANGE_JOB_STATUS) and job_status == "closed"
                    and not editing):
                if st.button("إعادة فتح الوظيفة", key=f"reopen_{job_id}", width="stretch"):
                    if not guard_action(rbac.CHANGE_JOB_STATUS):
                        return
                    reopen_result = _db().update_job(job_id, {"status": "open"})
                    if reopen_result.get("ok"):
                        st.session_state["reset_job_status_widget"] = job_id
                        _clear_job_excel(job_id)
                        invalidate_data_caches()
                        st.rerun()
                    st.error("تعذر إعادة فتح الوظيفة بأمان [JOB_UPDATE_FAILED].")
            if _can(rbac.REMATCH_CANDIDATES) and job_status == "open" and not editing:
                if st.button("🔁 مطابقة المرشحين الحاليين مع هذه الوظيفة",
                             key=f"rematch_{job_id}", width="stretch",
                             help="يعيد حساب التوافق لكل المرشحين المحفوظين مع هذه الوظيفة — "
                                  "بدون أي استهلاك للذكاء الاصطناعي."):
                    if not guard_action(rbac.REMATCH_CANDIDATES):
                        return
                    try:
                        with st.spinner("جاري مطابقة المرشحين الحاليين..."):
                            rm = _db().rematch_existing_candidates_for_job(job_id)
                    except Exception:
                        st.warning("تعذرت إعادة المطابقة [JOB_REMATCH_ERROR]. يمكنك المحاولة لاحقًا.")
                    else:
                        if rm.get("status") == "ok":
                            st.session_state["rematch_msg"] = (
                                f"تمت مطابقة المرشحين الحاليين مع الوظيفة. "
                                f"({rm['matched']} مرشح — {rm['strong']} ترشيح قوي)")
                            _clear_job_excel(job_id)
                            invalidate_data_caches()
                            st.rerun()
                        else:
                            st.warning("تعذرت إعادة المطابقة [JOB_REMATCH_NOT_AVAILABLE].")

    rmsg = st.session_state.pop("rematch_msg", None)
    if rmsg:
        st.success(rmsg)

    if editing and _can(rbac.EDIT_JOB):
        with st.expander("تعديل الوظيفة", expanded=True):
            with st.form(f"edit_job_form_{job_id}"):
                edit_fields = _render_job_form_fields(
                    f"edit_job_{job_id}", job=job, requirements=reqs)
                if _can(rbac.REMATCH_CANDIDATES):
                    rematch_requested = st.checkbox(
                        "إعادة مطابقة المرشحين بعد حفظ التعديلات",
                        value=True,
                        help="لن تعمل إعادة المطابقة إلا إذا كانت الوظيفة مفتوحة وتغيّر حقل يقرأه matcher. "
                             "لا تستخدم Gemini ولا تعيد تحليل ملفات السيرة.",
                        key=f"edit_job_{job_id}_rematch")
                else:
                    rematch_requested = False
                st.markdown('<div class="tf-gap-sm"></div>', unsafe_allow_html=True)
                save_col, cancel_col = st.columns(2, gap="large")
                save_edit = save_col.form_submit_button(
                    "حفظ التعديلات", type="primary", width="stretch")
                cancel_edit = cancel_col.form_submit_button(
                    "إلغاء", width="stretch")

            if cancel_edit:
                _clear_job_edit_state(job_id)
                st.rerun()

            if save_edit:
                if not guard_action(rbac.EDIT_JOB):
                    return
                normalized = job_validation.normalize_job_update_input(edit_fields)
                validation = job_validation.validate_job_update(normalized)
                if not validation["ok"]:
                    for error in validation["errors"]:
                        st.error(error["message"])
                else:
                    job_changes = job_validation.changed_job_fields(job, normalized["job"])
                    requirements_changed = job_validation.requirements_need_storage_update(
                        reqs, normalized["requirements"])
                    if not job_changes and not requirements_changed:
                        st.info("لا توجد تغييرات جديدة للحفظ.")
                    else:
                        new_job = {**job, **normalized["job"]}
                        needs_rematch = job_validation.job_update_requires_rematch(
                            job, new_job, reqs, normalized["requirements"])
                        update_result = _db().update_job_with_requirements(
                            job_id,
                            job_changes,
                            normalized["requirements"] if requirements_changed else None,
                        )
                        if update_result.get("ok"):
                            messages = [("success", "تم حفظ تعديلات الوظيفة بنجاح.")]
                            if "status" in job_changes:
                                st.session_state["reset_job_status_widget"] = job_id
                            _clear_job_excel(job_id)
                            if rematch_requested and needs_rematch:
                                if not guard_action(rbac.REMATCH_CANDIDATES):
                                    messages.append((
                                        "warning",
                                        "تم حفظ الوظيفة، لكن الحساب غير مخوّل لإعادة المطابقة.",
                                    ))
                                    rematch_requested = False
                            if rematch_requested and needs_rematch:
                                try:
                                    with st.spinner("جاري إعادة مطابقة المرشحين الحاليين..."):
                                        rematch_result = _db().rematch_existing_candidates_for_job(job_id)
                                except Exception:
                                    messages.append((
                                        "warning",
                                        "تم حفظ الوظيفة، لكن تعذرت إعادة المطابقة "
                                        "[JOB_REMATCH_ERROR]. يمكنك إعادة المحاولة لاحقًا.",
                                    ))
                                else:
                                    if rematch_result.get("status") == "ok":
                                        messages.append((
                                            "success",
                                            f"تمت مراجعة وتحديث مطابقة {rematch_result.get('matched', 0)} "
                                            f"مرشح ({rematch_result.get('strong', 0)} ترشيح قوي).",
                                        ))
                                    else:
                                        messages.append((
                                            "warning",
                                            "تم حفظ الوظيفة، لكن لم تتوفر إعادة المطابقة "
                                            "[JOB_REMATCH_NOT_AVAILABLE].",
                                        ))
                            invalidate_data_caches()
                            _clear_job_edit_state(job_id)
                            st.session_state["selected_job"] = job_id
                            st.session_state["job_update_flash"] = {
                                "job_id": job_id, "messages": messages}
                            st.rerun()
                        elif update_result.get("status") == "not_found":
                            st.error("الوظيفة غير موجودة أو لم تعد متاحة للتعديل.")
                            invalidate_data_caches()
                        elif (update_result.get("error_code") == "JOB_UPDATE_PARTIAL_ERROR"
                              and not update_result.get("rolled_back")):
                            st.error(
                                "تعذر إكمال تحديث الوظيفة بصورة متسقة "
                                "[JOB_UPDATE_PARTIAL_ERROR]. قد يلزم فحص السجل بواسطة المسؤول قبل المحاولة مجددًا.")
                        elif update_result.get("error_code") == "JOB_UPDATE_PARTIAL_ERROR":
                            st.error(
                                "تعذر إكمال الحفظ، وتمت استعادة القيم السابقة بأفضل تسلسل آمن "
                                "[JOB_UPDATE_PARTIAL_ERROR].")
                        elif update_result.get("status") == "validation_error":
                            st.error("تعذر حفظ القيم لأنها لم تجتز التحقق الآمن.")
                        else:
                            st.error("تعذر حفظ تعديلات الوظيفة [JOB_UPDATE_DATABASE_ERROR].")

    if job_status != "open":
        st.info("ℹ️ هذه الوظيفة غير مفتوحة — لن تُحسب لها مطابقات جديدة. "
                "المرشحون السابقون يبقون ظاهرين للمراجعة أدناه.")

    # ---- شروط الوظيفة كـ badges منظمة حسب النوع ----
    st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
    with st.expander("📋 شروط الوظيفة", expanded=True):
        if not reqs:
            st.caption("لا شروط مسجّلة لهذه الوظيفة.")
        else:
            grouped: dict[str, list] = {}
            for r in reqs:
                grouped.setdefault(r.get("type"), []).append(r)
            for t in REQ_TYPE_ORDER:
                items = grouped.get(t)
                if not items:
                    continue
                chips = " ".join(
                    badge(r["value"] + (f" — {r['level']}" if r.get("level") else ""),
                          REQ_TYPE_BADGE.get(t, "slate"))
                    for r in items)
                st.markdown(
                    f"<div style='margin-bottom:12px'>"
                    f"<div style='font-weight:700;font-size:13.5px;margin-bottom:6px'>{esc(REQ_TYPE_AR.get(t, t))}</div>"
                    f"<div style='line-height:2.1'>{chips}</div></div>",
                    unsafe_allow_html=True)

    matches = _timed_call("fetch_job_matches", lambda: fetch_job_matches(job_id))
    if not matches:
        st.markdown('<div class="tf-gap-md"></div>', unsafe_allow_html=True)
        empty_state("group_off", "لا مرشحين بعد لهذه الوظيفة",
                    "شغّل الـ pipeline أو ارفع سيرة يدويًا" if job_status == "open"
                    else "هذه الوظيفة مغلقة ولم يُطابَق عليها مرشحون")
        return

    # ---- تصدير Excel عند الطلب فقط (لا يُبنى تلقائيًا مع كل rerun) ----
    _render_job_excel_export(db, job)

    # الفلاتر داخل form: لا rerun إلا عند "تطبيق الفلاتر" — والفلترة محلية بلا استعلام جديد
    st.markdown('<div class="tf-gap-lg"></div>', unsafe_allow_html=True)
    applied = st.session_state.get("job_detail_filters", {})
    filter_scope = _tenant_widget_key("job_detail_filter")
    with st.container(border=True, key=f"{filter_scope}_card"):
        with st.form(f"{filter_scope}_form", border=False):
            st.markdown('<div class="tf-form-card-title">تصفية النتائج</div>',
                        unsafe_allow_html=True)
            c1, c2, c3 = st.columns(3, gap="large")
            min_score = c1.number_input(
                "الحد الأدنى لنسبة التوافق",
                min_value=0, max_value=100, value=int(applied.get("min_score", 0)),
                step=1, format="%d", key=f"{filter_scope}_min_score")
            status_filter = c2.multiselect("حالة المرشح", list(STATUS_AR.values()),
                                           default=applied.get("status", []),
                                           key=f"{filter_scope}_status")
            city_filter = c3.text_input(
                "المدينة تحتوي", value=applied.get("city", ""),
                key=f"{filter_scope}_city")
            b1, b2, _b3 = st.columns([1, 1, 2])
            if b1.form_submit_button("تطبيق الفلاتر", type="primary", width="stretch"):
                st.session_state["job_detail_filters"] = {
                    "min_score": min_score, "status": status_filter, "city": city_filter}
                st.rerun()
            if b2.form_submit_button("مسح الفلاتر", width="stretch"):
                st.session_state.pop("job_detail_filters", None)
                st.rerun()
    applied = st.session_state.get("job_detail_filters", {})
    min_score = applied.get("min_score", 0)
    status_filter = applied.get("status", [])
    city_filter = applied.get("city", "")

    def _match_row(m) -> bool:
        c = m.get("candidates") or {}
        if m["total_score"] < min_score:
            return False
        if status_filter and STATUS_AR.get(c.get("current_status"), "") not in status_filter:
            return False
        if city_filter and city_filter.strip() not in str(c.get("city") or ""):
            return False
        return True

    filtered = [m for m in matches if _match_row(m)]

    # Pagination: عرض دفعات صغيرة بدل كل المرشحين دفعة واحدة
    st.markdown('<div class="tf-gap-lg"></div>', unsafe_allow_html=True)
    pg_col1, pg_col2, pg_col3 = st.columns([1, 1, 2])
    page_size = pg_col1.selectbox("عدد النتائج بالصفحة", [20, 50, 100], index=0,
                                  key=_tenant_widget_key("jd_page_size"))
    n_pages = max(1, (len(filtered) + page_size - 1) // page_size)
    page_no = int(st.session_state.get("jd_page_no", 1))
    page_no = min(max(1, page_no), n_pages)
    if pg_col2.button("◀ السابق", disabled=page_no <= 1,
                      key=_tenant_widget_key("jd_prev"), width="stretch"):
        st.session_state["jd_page_no"] = page_no - 1
        st.rerun()
    if pg_col3.button("التالي ▶", disabled=page_no >= n_pages,
                      key=_tenant_widget_key("jd_next")):
        st.session_state["jd_page_no"] = page_no + 1
        st.rerun()
    start = (page_no - 1) * page_size
    page_rows = filtered[start:start + page_size]

    for m in page_rows:
        c = m.get("candidates") or {}
        icon = tier_icon(m["total_score"], m["hard_filter_failed"])
        with st.container(border=True, key=f"tfcard_cand_{m['id']}"):
            c1, c2, c3, c4 = st.columns([3, 1, 2, 2], gap="medium")
            c1.markdown(f"{icon} **{c.get('full_name')}** — {c.get('job_title') or c.get('specialization')}")
            c2.metric("التوافق", f"{m['total_score']:.0f}")
            c3.write(f"📍 {c.get('city') or '-'} | خبرة {c.get('years_of_experience') or '?'} سنة")
            if _can(rbac.CHANGE_CANDIDATE_STATUS):
                new_status = c4.selectbox(
                    "الحالة", list(STATUS_AR.values()),
                    index=list(STATUS_AR.keys()).index(c.get("current_status", "new")),
                    key=f"st_{m['id']}")
                if STATUS_EN[new_status] != c.get("current_status"):
                    if not guard_action(rbac.CHANGE_CANDIDATE_STATUS):
                        return
                    db.table("candidates").update(
                        {"current_status": STATUS_EN[new_status]}).eq("id", c["id"]).execute()
                    st.toast("تم تحديث حالة المرشح.")
                    invalidate_data_caches()
                    st.rerun()
            else:
                c4.write(STATUS_AR.get(c.get("current_status"), "-"))
            with st.expander("سبب الترشيح / الاستبعاد"):
                st.text(m.get("explanation_ar") or "")
                if st.button("فتح الملف الشخصي", key=f"prof_{m['id']}"):
                    st.session_state["selected_candidate"] = c["id"]
                    st.session_state["page"] = "ملف مرشح"
                    st.rerun()
        st.markdown('<div class="tf-gap-sm"></div>', unsafe_allow_html=True)
    _dbg_record("rows_shown(job_details)", len(page_rows))
    st.caption(f"عرض {start + 1 if page_rows else 0}–{start + len(page_rows)} "
               f"من {len(filtered)} مرشح مطابق للفلاتر (الإجمالي {len(matches)}) — "
               f"صفحة {page_no}/{n_pages}")


def page_candidates():
    if not guard_page(rbac.VIEW_CANDIDATES):
        return
    page_head("المرشحون", "قائمة كل المرشحين مع البحث والتصفية")
    rows = _timed_call("fetch_candidates_all", fetch_candidates_all)
    if not rows:
        st.info("لا مرشحين بعد.")
        return

    latest_resumes = _timed_call("fetch_latest_resumes", fetch_latest_resumes)
    resume_by_candidate = {
        r.get("candidate_id"): r for r in latest_resumes if r.get("candidate_id")
    }
    st.caption(
        f"{len(rows)} مرشح · {len(resume_by_candidate)} سيرة مرفوعة · "
        f"{max(0, len(rows) - len(resume_by_candidate))} سجل بدون سيرة"
    )

    # الفلاتر داخل form: لا rerun أثناء الكتابة — التطبيق عند الضغط فقط، والفلترة محلية
    applied = st.session_state.get("cand_filters", {})
    spec_options = sorted({r.get("specialization") for r in rows if r.get("specialization")})
    filter_scope = _tenant_widget_key("candidate_filter")
    with st.container(border=True, key=f"{filter_scope}_card"):
        with st.form(f"{filter_scope}_form", border=False):
            st.markdown('<div class="tf-form-card-title">تصفية النتائج</div>',
                        unsafe_allow_html=True)
            c1, c2, c3 = st.columns(3, gap="large")
            q = c1.text_input("بحث", value=applied.get("q", ""),
                              placeholder="الاسم أو البريد أو الجوال",
                              key=f"{filter_scope}_query")
            spec = c2.multiselect(
                "التخصص", spec_options, default=applied.get("spec", []),
                key=f"{filter_scope}_specialization")
            city = c3.text_input("المدينة", value=applied.get("city", ""),
                                 placeholder="اكتب اسم المدينة",
                                 key=f"{filter_scope}_city")
            c1, c2, c3, c4 = st.columns(4, gap="large")
            status = c1.multiselect("الحالة", list(STATUS_AR.values()),
                                    default=applied.get("status", []),
                                    key=f"{filter_scope}_status")
            exp_min = c2.number_input(
                "الحد الأدنى للخبرة",
                min_value=0, max_value=40, value=int(applied.get("exp_min", 0)),
                step=1, format="%d",
                help="مثال: 5 يعني عرض المرشحين من 5 سنوات خبرة فأكثر.",
                key=f"{filter_scope}_experience")
            skill_q = c3.text_input("مهارة تحتوي", value=applied.get("skill_q", ""),
                                    placeholder="مثال: Excel",
                                    key=f"{filter_scope}_skill")
            resume_filter = c4.selectbox(
                "السيرة الذاتية", ["الكل", "مرفوعة", "غير مرفوعة"],
                index=["الكل", "مرفوعة", "غير مرفوعة"].index(
                    applied.get("resume_filter", "الكل")
                    if applied.get("resume_filter", "الكل") in ["الكل", "مرفوعة", "غير مرفوعة"]
                    else "الكل"
                ),
                key=f"{filter_scope}_resume",
            )
            b1, b2, _b3 = st.columns([1, 1, 2])
            if b1.form_submit_button("تطبيق الفلاتر", type="primary", width="stretch"):
                st.session_state["cand_filters"] = {
                    "q": q, "spec": spec, "city": city, "status": status,
                    "exp_min": exp_min, "skill_q": skill_q,
                    "resume_filter": resume_filter}
                st.session_state["cand_page_no"] = 1
                st.rerun()
            if b2.form_submit_button("مسح الفلاتر", width="stretch"):
                st.session_state.pop("cand_filters", None)
                st.session_state["cand_page_no"] = 1
                st.rerun()
    applied = st.session_state.get("cand_filters", {})
    q = applied.get("q", "")
    spec = applied.get("spec", [])
    city = applied.get("city", "")
    status = applied.get("status", [])
    exp_min = applied.get("exp_min", 0)
    skill_q = applied.get("skill_q", "")
    resume_filter = applied.get("resume_filter", "الكل")

    def _match(r) -> bool:
        if q and q.lower() not in f"{r.get('full_name','')} {r.get('email','')} {r.get('phone','')}".lower():
            return False
        if spec and r.get("specialization") not in spec:
            return False
        if city and city.strip() not in str(r.get("city") or ""):
            return False
        if status and STATUS_AR.get(r.get("current_status")) not in status:
            return False
        y = r.get("years_of_experience")
        if y is not None and float(y) < exp_min:
            return False
        if skill_q:
            skills = " ".join(str(s) for s in (r.get("skills") or []) + (r.get("software_skills") or []))
            if skill_q.lower() not in skills.lower():
                return False
        has_resume = r.get("id") in resume_by_candidate
        if resume_filter == "مرفوعة" and not has_resume:
            return False
        if resume_filter == "غير مرفوعة" and has_resume:
            return False
        return True

    filtered = [r for r in rows if _match(r)]

    # Pagination
    pg_col1, pg_col2, pg_col3 = st.columns([1, 1, 2])
    page_size = pg_col1.selectbox("عدد النتائج بالصفحة", [20, 50, 100], index=0,
                                  key=_tenant_widget_key("cand_page_size"))
    n_pages = max(1, (len(filtered) + page_size - 1) // page_size)
    page_no = int(st.session_state.get("cand_page_no", 1))
    page_no = min(max(1, page_no), n_pages)
    if pg_col2.button("◀ السابق", disabled=page_no <= 1,
                      key=_tenant_widget_key("cand_prev"), width="stretch"):
        st.session_state["cand_page_no"] = page_no - 1
        st.rerun()
    if pg_col3.button("التالي ▶", disabled=page_no >= n_pages,
                      key=_tenant_widget_key("cand_next")):
        st.session_state["cand_page_no"] = page_no + 1
        st.rerun()
    start = (page_no - 1) * page_size
    page_rows = filtered[start:start + page_size]

    st.caption(f"عرض {start + 1 if page_rows else 0}–{start + len(page_rows)} "
               f"من {len(filtered)} مرشح (الإجمالي {len(rows)}) — صفحة {page_no}/{n_pages}")
    _dbg_record("rows_shown(candidates)", len(page_rows))
    for r in page_rows:
        resume = resume_by_candidate.get(r.get("id"))
        c1, c2, c3, c4, c5, c6 = st.columns([2.5, 1.5, 2, 2.2, 1, 1.1])
        c1.markdown(f"**{r['full_name']}** — {r.get('specialization') or '-'}")
        c2.write(f"{r.get('city') or '-'} | {r.get('years_of_experience') or '?'} سنة")
        c3.write(f"{r.get('email') or '-'}")
        if resume:
            c4.markdown(
                f"**سيرة مرفوعة**  \n{esc(resume.get('file_name') or '-')}",
                unsafe_allow_html=False,
            )
        else:
            c4.caption("لا توجد سيرة مرفوعة")
        c5.write(STATUS_AR.get(r.get("current_status"), "-"))
        button_label = "فتح السيرة" if resume else "فتح الملف"
        if c6.button(button_label, key=f"cand_{r['id']}"):
            st.session_state["selected_candidate"] = r["id"]
            st.session_state["page"] = "ملف مرشح"
            st.rerun()


def _render_resume_viewer(cid: str) -> None:
    """محتوى تبويب «السير المرفوعة» — يُستدعى فقط عندما يكون التبويب مفتوحًا."""
    resumes = _timed_call("fetch_candidate_resumes", lambda: fetch_candidate_resumes(cid))
    if not resumes:
        empty_state("description", "لا سير مرفوعة لهذا المرشح")
        return
    # أكثر من سيرة → اختيار (الأحدث أولًا)
    if len(resumes) > 1:
        def _lbl(i):
            r = resumes[i]
            tag = " (الأحدث)" if r.get("is_latest") else ""
            return f"{r['file_name']}{tag} — {str(r.get('received_date',''))[:10]}"
        idx = st.selectbox("اختر السيرة", range(len(resumes)), format_func=_lbl,
                           key=f"resume_sel_{cid}")
    else:
        idx = 0
    res = resumes[idx]
    ftype = (res.get("file_type") or "").lower()
    preview_key = f"preview_{res['id']}"
    download_key = f"dl_{res['id']}"
    if not _can(rbac.DOWNLOAD_CV):
        st.session_state.pop(download_key, None)

    # بطاقة معلومات السيرة + الأزرار — لا تنزيل ولا رابط موقّع قبل الطلب
    with st.container(border=True, key=f"tfcard_resume_{res['id']}"):
        cc1, cc2, cc3 = st.columns([2.6, 1.2, 1.2], gap="medium")
        download_note = (
            "<br>🔒 رابط التحميل صالح لمدة 15 دقيقة فقط"
            if _can(rbac.DOWNLOAD_CV) else ""
        )
        cc1.markdown(
            f"<div style='font-weight:700;font-size:15px;overflow-wrap:break-word'>{esc(res['file_name'])}</div>"
            f"<div class='tf-td-muted' style='font-size:12.5px;margin-top:6px;line-height:1.8'>"
            f"تاريخ الرفع: {esc(str(res.get('received_date',''))[:10])}"
            f"{download_note}</div>",
            unsafe_allow_html=True)
        # زر تحديث المعاينة — يمسح كاش الملفات ويعيد التنزيل عند العرض التالي
        if (_can(rbac.PREVIEW_CV)
                and cc2.button("تحديث المعاينة", key=f"refresh_{res['id']}",
                               width="stretch")):
            if not guard_action(rbac.PREVIEW_CV):
                return
            # Tenant file bytes are never globally cached; rerun fetches them anew.
            st.rerun()
        # الرابط الموقّع يُولَّد عند الطلب فقط (لا يُكاش ولا يُعرض كنص)
        if _can(rbac.DOWNLOAD_CV):
            if not st.session_state.get(download_key):
                if cc3.button("إنشاء رابط التحميل", key=f"mklink_{res['id']}",
                              width="stretch"):
                    if not guard_action(rbac.DOWNLOAD_CV):
                        return
                    st.session_state[download_key] = True
                    st.rerun()
            else:
                if not guard_action(rbac.DOWNLOAD_CV):
                    st.session_state.pop(download_key, None)
                    return
                try:
                    url = _db().signed_url(res["file_url"])
                except Exception:
                    url = ""
                if url:
                    cc3.link_button("تحميل السيرة", url, width="stretch")
                else:
                    cc3.button("تحميل السيرة", disabled=True,
                               width="stretch")

    # المعاينة كسولة: لا تنزيل بايتات ولا تحويل صور قبل ضغط زر العرض
    st.markdown('<div class="tf-gap-sm"></div>', unsafe_allow_html=True)
    if ftype == "pdf":
        if not st.session_state.get(preview_key):
            if (_can(rbac.PREVIEW_CV)
                    and st.button("عرض السيرة الذاتية", key=f"show_{res['id']}",
                                  type="primary")):
                if not guard_action(rbac.PREVIEW_CV):
                    return
                st.session_state[preview_key] = True
                st.rerun()
            if _can(rbac.PREVIEW_CV):
                st.caption("المعاينة لا تُحمَّل تلقائيًا لتسريع فتح الصفحة — اضغط الزر لعرضها.")
        else:
            if not guard_action(rbac.PREVIEW_CV):
                st.session_state.pop(preview_key, None)
                return
            if _CURRENT_ROLE == rbac.VIEWER:
                preview_paths = [str(path) for path in (res.get("preview_paths") or [])
                                 if isinstance(path, str)]
                if not preview_paths:
                    st.warning("لم تُجهّز معاينة آمنة لهذه السيرة بعد. تواصل مع مسؤول التوظيف.")
                    return
                limit = (MAX_PREVIEW_PAGES if st.session_state.get(
                    f"allpages_{res['id']}") else 3)
                repository = _db()
                for page_number, preview_path in enumerate(preview_paths[:limit], start=1):
                    try:
                        image_bytes = repository.download_file(preview_path, preview=True)
                    except Exception:
                        st.warning("تعذر تحميل صفحة المعاينة الآمنة.")
                        return
                    st.image(image_bytes, caption=f"صفحة {page_number}", width="stretch")
                if len(preview_paths) > limit and st.button(
                        f"عرض بقية الصفحات (حتى {MAX_PREVIEW_PAGES})",
                        key=f"more_{res['id']}"):
                    st.session_state[f"allpages_{res['id']}"] = True
                    st.rerun()
                return
            # أول 3 صفحات افتراضيًا؛ زر لعرض بقية الصفحات (حتى 10)
            max_pages = MAX_PREVIEW_PAGES if st.session_state.get(
                f"allpages_{res['id']}") else 3
            try:
                render_pdf_pages(res["file_url"], max_pages=max_pages)
                if max_pages == 3:
                    _pages, total = _pdf_page_pngs(res["file_url"], 3)
                    if total > 3 and st.button(
                            f"عرض بقية الصفحات (حتى {MAX_PREVIEW_PAGES})",
                            key=f"more_{res['id']}"):
                        if not guard_action(rbac.PREVIEW_CV):
                            return
                        st.session_state[f"allpages_{res['id']}"] = True
                        st.rerun()
            except Exception:
                # إرسال PDF كامل كـbase64 يعادل تنزيله؛ لا يُسمح به لمن
                # يملك المعاينة فقط دون صلاحية download_cv.
                if not _can(rbac.DOWNLOAD_CV):
                    st.warning("تعذّر عرض صفحات السيرة. جرّب «تحديث المعاينة».")
                    return
                if not guard_action(rbac.DOWNLOAD_CV):
                    return
                try:
                    pdf_bytes = _fetch_resume_bytes(res["file_url"])
                    size_mb = len(pdf_bytes) / (1024 * 1024)
                    if size_mb > MAX_INLINE_PDF_MB:
                        st.info(f"حجم السيرة كبير ({size_mb:.1f}MB) — استخدم "
                                "«إنشاء رابط التحميل» لفتحها.")
                    else:
                        render_pdf_inline(pdf_bytes, height=850)
                except Exception as e:
                    retry_message = "تعذّر تحميل السيرة للمعاينة — اضغط «تحديث المعاينة»"
                    retry_message += " أو استخدم «إنشاء رابط التحميل»"
                    st.warning(retry_message + ".")
                    st.caption(f"({type(e).__name__})")
    elif ftype in ("doc", "docx") and _can(rbac.PREVIEW_CV):
        if not guard_action(rbac.PREVIEW_CV):
            return
        st.info("المعاينة المباشرة متاحة حاليًا لملفات PDF فقط.")
        if _CURRENT_ROLE == rbac.VIEWER:
            st.warning("لم تُجهّز معاينة مشتقة آمنة لهذا الملف بعد.")
            return
        # النص المستخرج يُجلب كسولًا لهذه السيرة فقط (لا يأتي مع قائمة السير)
        raw_text = _timed_call(
            "fetch_resume_raw_text",
            lambda: fetch_resume_raw_text(res["id"]))
        if raw_text:
            st.text_area("النص المستخرج من السيرة", raw_text,
                         height=500, key=f"rawtxt_{res['id']}")
    else:
        message = "صيغة غير مدعومة للمعاينة."
        if _can(rbac.DOWNLOAD_CV):
            message += " استخدم «إنشاء رابط التحميل»."
        st.warning(message)


def page_candidate_profile():
    if not guard_page(rbac.VIEW_CANDIDATE_PROFILE):
        return
    page_head("ملف المرشح", "الملف الكامل للمرشح ومعلوماته ومطابقاته")
    st.caption("قد يحتوي تحليل الذكاء الاصطناعي على أخطاء، يرجى مراجعة السيرة الأصلية قبل اتخاذ القرار.")
    db = _db()
    cid = st.session_state.get("selected_candidate")
    if not cid:
        st.info("افتح مرشحًا من صفحة المرشحين أو تفاصيل الوظيفة.")
        return
    c = _timed_call("fetch_candidate", lambda: fetch_candidate(cid))
    if not c:
        st.error("المرشح غير موجود")
        return

    c1, c2 = st.columns([2, 1])
    with c1:
        st.header(c["full_name"])
        st.write(f"**{c.get('job_title') or ''}** — {c.get('specialization')} | خبرة {c.get('years_of_experience') or '?'} سنة")
        st.write(f"📧 {c.get('email') or '-'} | 📱 {c.get('phone') or '-'} | 📍 {c.get('city') or '-'} | 🌍 {c.get('nationality') or '-'}")
        if c.get("expected_salary_amount"):
            st.write(f"💰 الراتب المتوقع: {c['expected_salary_amount']} {c.get('expected_salary_currency') or ''}")
        st.info(c.get("cv_summary") or "")
    with c2:
        if _can(rbac.CHANGE_CANDIDATE_STATUS):
            new_status = st.selectbox(
                "حالة المرشح", list(STATUS_AR.values()),
                index=list(STATUS_AR.keys()).index(c.get("current_status", "new")))
            if STATUS_EN[new_status] != c.get("current_status"):
                if not guard_action(rbac.CHANGE_CANDIDATE_STATUS):
                    return
                db.table("candidates").update(
                    {"current_status": STATUS_EN[new_status]}).eq("id", cid).execute()
                invalidate_data_caches()
                st.success("تم تحديث الحالة")
        else:
            st.write(f"**حالة المرشح:** {STATUS_AR.get(c.get('current_status'), '-')}")
        conf = c.get("confidence_score")
        if conf is not None:
            st.metric("ثقة الاستخراج", f"{float(conf)*100:.0f}%")
            if float(conf) < 0.6:
                st.warning("⚠️ ثقة منخفضة — راجع البيانات مقابل الملف الأصلي")

    # تبويبات ديناميكية (on_change="rerun"): محتوى التبويب لا يُبنى ولا تُنفذ
    # استعلاماته إلا وهو المفتوح — تُفتح «السير المرفوعة» أولًا ليظهر الملف مباشرة.
    t3, t2, t1, t4 = st.tabs(
        ["السير المرفوعة", "التوافق مع الوظائف", "المهارات والتعليم", "سجل الحالة"],
        on_change="rerun")
    if t1.open:
        with t1:
            c1, c2 = st.columns(2)
            c1.write("**المهارات:** " + ("، ".join(c.get("skills") or []) or "-"))
            c1.write("**البرامج:** " + ("، ".join(c.get("software_skills") or []) or "-"))
            c1.write("**الشهادات:** " + ("، ".join(c.get("certifications") or []) or "-"))
            c2.write("**نقاط القوة:** " + ("، ".join(c.get("strengths") or []) or "-"))
            c2.write("**النواقص:** " + ("، ".join(c.get("weaknesses") or []) or "-"))
            c2.write("**معلومات ناقصة:** " + ("، ".join(c.get("missing_information") or []) or "-"))
            for e in c.get("education") or []:
                st.write(f"🎓 {e.get('degree','')} {e.get('major','')} — {e.get('institution','')} ({e.get('year') or ''})")
            for comp in c.get("previous_companies") or []:
                st.write(f"🏢 {comp.get('title','')} @ {comp.get('company','')} ({comp.get('from') or ''} - {comp.get('to') or ''})")
    if t2.open:
        with t2:
            matches = _timed_call("fetch_candidate_matches", lambda: fetch_candidate_matches(cid))
            for m in matches:
                icon = tier_icon(m["total_score"], m["hard_filter_failed"])
                st.write(f"{icon} **{(m.get('jobs') or {}).get('job_title')}** — {m['total_score']:.0f}/100")
                with st.expander("التفاصيل"):
                    st.text(m.get("explanation_ar") or "")
                    st.json(m.get("score_breakdown") or {})
    if t3.open:
        with t3:
            _render_resume_viewer(cid)
    if t4.open:
        with t4:
            hist = _timed_call("fetch_candidate_history", lambda: fetch_candidate_history(cid))
            for h in hist:
                st.write(f"🕐 {str(h['changed_at'])[:16]}: {STATUS_AR.get(h.get('old_status'),'—')} ← {STATUS_AR.get(h['new_status'])}")


def page_manual_upload():
    if not guard_page(rbac.UPLOAD_CV):
        return
    page_head("رفع السير الذاتية يدويًا", "ارفع ملف PDF أو DOCX وسيتم تحليله وحفظه تلقائيًا")
    upload_scope = _tenant_widget_key("manual_upload")
    uploaded = st.file_uploader("اختر ملف السيرة الذاتية", type=["pdf", "docx"],
                                help="الحد الأقصى للملف: 15MB — الصيغ: PDF / DOCX",
                                key=f"{upload_scope}_file")
    if uploaded is None:
        st.session_state.pop("mu_result", None)
        empty_state("upload_file", "لم يتم اختيار ملف بعد", "الصيغ المدعومة: PDF · DOCX")
        return

    st.markdown(f"<div class='tf-td-muted' style='margin:4px 0 10px'>{esc(uploaded.name)} — "
                f"{uploaded.size // 1024} KB</div>", unsafe_allow_html=True)

    if st.button("معالجة السيرة", type="primary",
                 key=f"{upload_scope}_process"):
        if not guard_action(rbac.UPLOAD_CV):
            return
        import manual_upload
        st.session_state.pop("mu_result", None)
        with st.status("جاري معالجة السيرة الذاتية...", expanded=True) as sbox:
            st.write("✅ تم رفع الملف")
            try:
                result = manual_upload.process_uploaded_cv(
                    uploaded.name, uploaded.getvalue(),
                    on_step=lambda msg: st.write("✅ " + msg),
                    repository=_db())
                if result["status"] == "duplicate":
                    sbox.update(label="سيرة مكررة", state="error")
                else:
                    st.session_state["mu_result"] = result
                    sbox.update(label="اكتملت المعالجة بنجاح", state="complete")
                    invalidate_data_caches()
                st.session_state["mu_status"] = result["status"]
            except (file_security.FileSecurityError, extract_text.ExtractionError) as e:
                # رسائل تحقق مخصَّصة بالعربي وآمنة للعرض المباشر (لا تحتوي أسرارًا)
                sbox.update(label="فشلت المعالجة", state="error")
                st.session_state["mu_status"] = "failed"
                st.session_state["mu_error"] = str(e)
            except Exception as e:  # AIParseError / Supabase / غير متوقع
                sbox.update(label="فشلت المعالجة", state="error")
                st.session_state["mu_status"] = "failed"
                st.session_state["mu_error"] = (
                    f"حدث خطأ أثناء المعالجة [{safe_log.safe_error(e)}]. راجع سجل النظام.")

    status = st.session_state.get("mu_status")
    if status == "duplicate":
        st.warning("⚠️ هذه السيرة موجودة مسبقًا ولم تتم معالجتها مرة أخرى.")
        return
    if status == "failed":
        st.error(f"❌ {st.session_state.get('mu_error', '')}")
        return

    res = st.session_state.get("mu_result")
    if not res:
        return
    c = res["candidate"]
    if res.get("warning"):
        st.warning("⚠️ " + res["warning"])
    st.success(f"✅ {'أُضيف مرشح جديد' if res['is_new'] else 'تم تحديث مرشح موجود'} بنجاح")
    with st.container(border=True, key="tfcard_mu_result"):
        r1, r2 = st.columns([2, 1])
        with r1:
            st.markdown(f"<p class='tf-profile-name'>{esc(c['name'])}</p>"
                        f"<p class='tf-profile-meta'>{esc(c['specialization'])} · "
                        f"خبرة {esc(c['years'] if c['years'] is not None else '?')} سنة</p>"
                        f"<div class='tf-contact-line'>"
                        f"<span class='material-symbols-outlined'>mail</span>{esc(c['email'] or '-')} &nbsp;&nbsp;"
                        f"<span class='material-symbols-outlined'>call</span>"
                        f"<span dir='ltr'>{esc(c['phone'] or '-')}</span></div>",
                        unsafe_allow_html=True)
        with r2:
            best = res.get("best_match")
            if best:
                st.markdown("<div class='tf-stat-label'>أعلى وظيفة مطابقة</div>"
                            f"<div style='font-weight:700;margin:4px 0'>{esc(best['job_title'])}</div>"
                            + score_bar(best["score"], best["hard_filter_failed"]),
                            unsafe_allow_html=True)
            else:
                st.markdown("<div class='tf-td-muted'>لا توجد وظائف مفتوحة للمطابقة حاليًا.</div>",
                            unsafe_allow_html=True)
        if st.button("فتح ملف المرشح", key=f"{upload_scope}_open_profile"):
            st.session_state["selected_candidate"] = res["candidate_id"]
            st.session_state["page"] = "ملف مرشح"
            st.rerun()


def page_logs():
    if not guard_page(rbac.VIEW_EMAIL_LOGS):
        return
    page_head("سجل الإيميلات", "سجل معالجة الرسائل الواردة وحالة كل منها")
    logs_scope = _tenant_widget_key("email_logs")
    size_col, _sp = st.columns([1, 3])
    limit = size_col.selectbox(
        "عدد السجلات", [25, 50, 100], index=1,
        key=f"{logs_scope}_limit")
    rows = _timed_call("fetch_email_logs", lambda: fetch_email_logs(limit))
    if not rows:
        st.info("لا سجلات بعد.")
        return
    import pandas as pd
    df = pd.DataFrame(rows)
    status_f = st.multiselect(
        "الحالة", df["processing_status"].unique().tolist(),
        key=f"{logs_scope}_status")
    if status_f:
        df = df[df["processing_status"].isin(status_f)]
    show = df[["sender_email", "subject", "processing_status", "failure_reason", "received_at"]].copy()
    show["sender_email"] = show["sender_email"].apply(safe_log.mask_email)
    show["subject"] = show["subject"].apply(safe_log.mask_subject)
    show["failure_reason"] = show["failure_reason"].apply(
        lambda s: safe_log.processing_error_code(s) or "")
    show.columns = ["المرسل", "الموضوع", "الحالة", "سبب الفشل", "الاستلام"]
    st.dataframe(show, width="stretch", hide_index=True)
    _dbg_record("rows_shown(logs)", len(show))

    failed = [r for r in rows if r["processing_status"] == "failed"][:10]
    if failed:
        st.subheader("خطوات المعالجة للرسائل الفاشلة")
        # استعلام واحد لكل الرسائل الفاشلة بدل استعلام لكل رسالة
        steps_by_email = _timed_call(
            "fetch_failed_steps",
            lambda: fetch_failed_steps(tuple(f["id"] for f in failed)))
        for f in failed:
            expander_label = safe_log.mask_subject(f.get("subject")) if f.get("subject") else f["id"]
            with st.expander(expander_label):
                for s in steps_by_email.get(f["id"], []):
                    err = safe_log.processing_error_code(s.get("error_message")) or ""
                    st.write(f"- {s['step']}: {s['status']} {err}")


def page_security_settings():
    if not guard_page(rbac.VIEW_SECURITY_SETTINGS):
        return
    page_head("إعدادات الأمان", "إدارة أجهزة المصادقة الخاصة بحسابك")
    factors_result = auth_client.list_mfa_factors(st.session_state)
    if not factors_result.get("ok"):
        st.error("تعذر تحميل أجهزة المصادقة.")
        return
    factors = [factor for factor in factors_result.get("factors", [])
               if factor.get("status") == "verified"]
    st.subheader("أجهزة TOTP المسجلة")
    if not factors:
        st.warning("لا يوجد جهاز مصادقة مسجل.")
    for index, factor in enumerate(factors, start=1):
        label = factor.get("friendly_name") or f"جهاز المصادقة {index}"
        st.write(f"- {label} — مفعّل")

    if not st.session_state.get("pending_factor_id"):
        if st.button("إضافة جهاز مصادقة"):
            enrolled = auth_client.enroll_totp(
                st.session_state, friendly_name="HireLens")
            if enrolled.get("ok"):
                st.rerun()
            st.error("تعذر بدء إضافة الجهاز.")
    else:
        st.subheader("ربط جهاز جديد")
        qr_code = st.session_state.get("pending_totp_qr")
        if qr_code:
            st.image(qr_code, width=240)
        with st.form("security_add_totp"):
            add_code = st.text_input(
                "رمز التطبيق", max_chars=6, type="password",
                key=_auth_widget_key("add_factor_code"))
            add_submit = st.form_submit_button("تأكيد الجهاز", type="primary")
        if add_submit:
            challenged = auth_client.challenge_totp(
                st.session_state, st.session_state.get("pending_factor_id"))
            verified = (auth_client.verify_totp(st.session_state, add_code)
                        if challenged.get("ok") else challenged)
            if verified.get("ok"):
                st.success("تمت إضافة الجهاز.")
                st.rerun()
            st.error("تعذر التحقق من الرمز.")
        if st.button("إلغاء إضافة الجهاز", key="cancel_security_mfa"):
            auth_client.cancel_totp_enrollment(st.session_state)
            st.rerun()

    if factors:
        st.subheader("حذف جهاز")
        factor_labels = {
            factor["id"]: (factor.get("friendly_name") or f"جهاز {index + 1}")
            for index, factor in enumerate(factors)
        }
        remove_id = st.selectbox(
            "اختر الجهاز", list(factor_labels),
            format_func=lambda value: factor_labels[value],
            key=_auth_widget_key("remove_factor"))
        confirmed = st.checkbox(
            "أؤكد حذف جهاز المصادقة المحدد",
            key=_auth_widget_key("remove_factor_confirm"))
        if st.button("حذف الجهاز", disabled=not confirmed):
            removed = auth_client.unenroll_totp(st.session_state, remove_id)
            if removed.get("ok"):
                st.success("تم حذف الجهاز.")
                st.rerun()
            elif removed.get("error_code") == "MFA_LAST_FACTOR_REQUIRED":
                st.warning("لا يمكن حذف آخر جهاز مصادقة في بيئة الإنتاج.")
            else:
                st.error("تعذر حذف الجهاز.")
    st.info("للاسترداد: تواصل مع مالك المؤسسة وفق إجراء التحقق من الهوية. "
            "لا يخزن HireLens أكواد استرداد أو أسرار TOTP محليًا.")

    st.subheader("الانضمام إلى مؤسسة أخرى")
    st.caption("أدخل رمز دعوة صالحًا. ستُراجع العضوية من قاعدة البيانات قبل تبديل المؤسسة.")
    invitation_scope = _tenant_widget_key("accept_additional_organization")
    with st.form(invitation_scope, clear_on_submit=True):
        invitation_token = st.text_input(
            "رمز الدعوة", type="password",
            key=f"{invitation_scope}_token")
        join_submitted = st.form_submit_button("قبول الدعوة")
    if join_submitted:
        accepted = user_storage.accept_invitation_from_state(
            st.session_state, invitation_token)
        if accepted.get("ok"):
            try:
                switch_client = user_storage.create_user_client(st.session_state)
                switched = tenant_context.select_organization(
                    st.session_state, switch_client,
                    accepted.get("organization_id"),
                    transient_clearer=_clear_tenant_transients)
            except user_storage.UserStorageError:
                switched = {"ok": False}
            if switched.get("ok"):
                st.success("تم قبول الدعوة وتبديل المؤسسة.")
                st.rerun()
        st.error("الدعوة غير صالحة أو منتهية أو لا تطابق هذا الحساب.")


def page_organization_management():
    if not guard_page(rbac.MANAGE_MEMBERS):
        return
    page_head("إدارة المؤسسة", "الأعضاء والدعوات ضمن المؤسسة الحالية فقط")
    management_scope = _tenant_widget_key("organization_management")
    repository = _db()
    try:
        members = repository.list_members()
    except user_storage.UserStorageError:
        st.error("تعذر تحميل أعضاء المؤسسة.")
        return
    st.subheader("الأعضاء")
    for member in members:
        status = "فعّال" if member.get("is_active") else "موقوف"
        role_label = rbac.role_label_ar(member.get("role")) or "دور غير صالح"
        st.write(f"- عضو {safe_log.short_id(member.get('user_id'))} — {role_label} — {status}")

    if members:
        st.subheader("تعديل عضوية")
        member_map = {str(member["user_id"]): member for member in members}
        member_id = st.selectbox(
            "العضو", list(member_map),
            format_func=lambda value: f"عضو {safe_log.short_id(value)}",
            key=f"{management_scope}_member")
        current_member = member_map[member_id]
        allowed_roles = [rbac.ADMIN, rbac.RECRUITER, rbac.VIEWER]
        if _CURRENT_ROLE == rbac.OWNER:
            allowed_roles.insert(0, rbac.OWNER)
        selected_role = st.selectbox(
            "الدور", allowed_roles,
            index=(allowed_roles.index(current_member.get("role"))
                   if current_member.get("role") in allowed_roles else 0),
            format_func=lambda role: rbac.role_label_ar(role) or role,
            key=f"{management_scope}_member_role_{member_id}")
        member_active = st.checkbox(
            "عضوية فعالة", value=bool(current_member.get("is_active")),
            key=f"{management_scope}_member_active_{member_id}")
        confirm_member_change = st.checkbox(
            "أؤكد تعديل العضوية المحددة",
            key=f"{management_scope}_member_confirm_{member_id}")
        if st.button("حفظ العضوية", disabled=not confirm_member_change,
                     key=f"{management_scope}_member_save_{member_id}"):
            changed = repository.update_member(
                member_id, role=selected_role, is_active=member_active)
            if changed.get("ok"):
                st.success("تم تحديث العضوية.")
                st.rerun()
            elif changed.get("error_code") == "LAST_ACTIVE_OWNER_REQUIRED":
                st.warning("لا يمكن تعطيل أو تخفيض آخر مالك فعال.")
            else:
                st.error("تعذر تحديث العضوية. تحقق من الصلاحيات ووجود مالك فعال آخر.")

    st.subheader("دعوة عضو")
    invitation_delivery_ready = bool(config.INVITATION_EDGE_FUNCTION)
    st.caption("ترسل الدعوة عبر Edge Function موثوقة، ولا يُحفظ رمز الدعوة الخام في قاعدة البيانات.")
    with st.form(f"{management_scope}_invitation_form"):
        invite_email = st.text_input(
            "البريد الإلكتروني", key=f"{management_scope}_invite_email")
        invite_role = st.selectbox(
            "الدور", [rbac.ADMIN, rbac.RECRUITER, rbac.VIEWER],
            format_func=lambda role: rbac.role_label_ar(role) or role,
            key=f"{management_scope}_invite_role")
        invite_submit = st.form_submit_button(
            "إرسال الدعوة", disabled=not invitation_delivery_ready)
    if invite_submit:
        invitation = repository.create_invitation(invite_email, invite_role)
        if invitation.get("ok"):
            st.success("تم إرسال الدعوة.")
            st.rerun()
        st.error("تعذر إرسال الدعوة أو توجد دعوة معلقة لنفس البريد.")
    elif not invitation_delivery_ready:
        st.info("خدمة إرسال الدعوات غير مهيأة بعد؛ راجع دليل الترحيل قبل تفعيلها.")
    try:
        invitations = repository.list_invitations()
    except user_storage.UserStorageError:
        invitations = []
    if invitations:
        st.subheader("الدعوات")
        for invitation in invitations:
            state_label = "مقبولة" if invitation.get("accepted_at") else "قيد الانتظار"
            st.write(
                f"- {safe_log.mask_email(invitation.get('email'))} — "
                f"{rbac.role_label_ar(invitation.get('role')) or '-'} — {state_label}")


def page_billing():
    # الصفحة تعمل بعميل المستخدم (RLS) وسياق المؤسسة المتحقق منه لهذا الـ rerun فقط.
    billing_page.render_billing_page(
        _tenant_user_client, _TENANT_REPOSITORY.context)


def page_connect_email():
    connect_email_page.render_connect_email_page(
        _tenant_user_client, _TENANT_REPOSITORY.context,
        access_token=str(st.session_state.get("access_token") or ""))


def page_complete_company_profile():
    adapter = onboarding_ai.configured_document_adapter(config)

    def ai_review(*, document, mime_type, provided_fields):
        return onboarding_ai.review_document_optional(
            adapter, document, mime_type=mime_type,
            provided_fields=provided_fields)

    def upload_document(*, organization_id, document):
        try:
            result = onboarding_shared.edge_client().upload_company_profile_document(
                access_token=str(st.session_state.get("access_token") or ""),
                organization_id=organization_id,
                document=document,
            )
        except Exception:
            return {"ok": False, "error_code": "CR_DOCUMENT_UPLOAD_FAILED"}
        return {
            "ok": (str(result.get("status") or "") == "attached"
                   and result.get("document_uploaded") is True),
        }

    complete_company_profile.render_complete_company_profile(
        _tenant_user_client,
        _TENANT_REPOSITORY.context,
        upload_callback=upload_document,
        ai_review=ai_review,
    )


PAGES = {
    "نظرة عامة": page_overview,
    "الوظائف": page_jobs,
    "تفاصيل وظيفة": page_job_details,
    "المرشحون": page_candidates,
    "ملف مرشح": page_candidate_profile,
    "رفع CV يدويًا": page_manual_upload,
    "سجل الإيميلات": page_logs,
    "إعدادات الأمان": page_security_settings,
    "إدارة المؤسسة": page_organization_management,
    billing_page.PAGE_TITLE: page_billing,
    connect_email_page.PAGE_TITLE: page_connect_email,
    complete_company_profile.PAGE_TITLE: page_complete_company_profile,
}

# صفحات إضافية مربوطة بصلاحيات RBAC القائمة دون تعديل مصفوفة rbac المجمّدة.
# «الباقات والفوترة» تتبع MANAGE_ORGANIZATION: المالك والمدير فقط.
_EXTRA_PAGE_PERMISSIONS = {
    billing_page.PAGE_TITLE: rbac.MANAGE_ORGANIZATION,
    connect_email_page.PAGE_TITLE: rbac.MANAGE_ORGANIZATION,
    complete_company_profile.PAGE_TITLE: rbac.MANAGE_ORGANIZATION,
}


def _page_permission(page_name):
    return (rbac.page_permission(page_name)
            or _EXTRA_PAGE_PERMISSIONS.get(page_name))


_allowed_page_names = [name for name in rbac.allowed_pages(_CURRENT_ROLE) if name in PAGES]
_allowed_page_names += [
    name for name, permission in _EXTRA_PAGE_PERMISSIONS.items()
    if name in PAGES and name not in _allowed_page_names
    and rbac.has_permission(_CURRENT_ROLE, permission)
]
_requested_page = st.session_state.get("page")
_post_auth_page = str(st.session_state.pop("post_auth_page", "") or "")
if _post_auth_page in _allowed_page_names:
    _requested_page = _post_auth_page
    st.session_state["page"] = _post_auth_page
_page_was_denied = bool(_requested_page and _requested_page not in _allowed_page_names)
if not _allowed_page_names:
    st.error(rbac.PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE)
    st.stop()
if _page_was_denied or not _requested_page:
    st.session_state["page"] = _allowed_page_names[0]

with st.sidebar:
    st.markdown(
        '<div class="tf-brand">'
        '<div class="tf-brand-row"><span class="tf-brand-mark">HL</span>'
        '<div><p class="tf-brand-title">HireLens</p>'
        '<p class="tf-brand-sub">Talent Intelligence Platform</p></div></div>'
        '<div class="tf-brand-status"><i></i> بيئة تشغيل خاصة</div>'
        '</div>',
        unsafe_allow_html=True,
    )
    current_user = auth_client.get_current_user(st.session_state) or {}
    user_label = current_user.get("full_name") or current_user.get("email")
    if user_label:
        st.caption(str(user_label))
    active_org_name = st.session_state.get("active_organization_name")
    if active_org_name:
        st.caption(f"المؤسسة: {active_org_name}")
    available_orgs = st.session_state.get("available_organizations") or []
    if len(available_orgs) > 1:
        org_map = {item["organization_id"]: item for item in available_orgs}
        current_org_id = st.session_state.get("active_organization_id")
        selected_org_id = st.selectbox(
            "تبديل المؤسسة", list(org_map),
            index=list(org_map).index(current_org_id) if current_org_id in org_map else 0,
            format_func=lambda value: org_map[value]["organization_name"],
            key="sidebar_organization_switch",
        )
        if selected_org_id != current_org_id and st.button(
                "تأكيد تبديل المؤسسة", width="stretch"):
            try:
                switch_client = user_storage.create_user_client(st.session_state)
                switched = tenant_context.select_organization(
                    st.session_state, switch_client, selected_org_id,
                    transient_clearer=_clear_tenant_transients)
            except user_storage.UserStorageError:
                switched = {"ok": False}
            if switched.get("ok"):
                st.rerun()
            tenant_context.clear_tenant_context(
                st.session_state, transient_clearer=_clear_tenant_transients)
            st.error("تعذر تبديل المؤسسة.")
            st.stop()
    role_label = rbac.role_label_ar(_CURRENT_ROLE)
    if role_label:
        st.caption(f"الدور: {role_label}")
        role_description = rbac.role_description_ar(_CURRENT_ROLE)
        if role_description:
            st.caption(role_description)
    page = st.radio("الصفحات", _allowed_page_names,
                    index=_allowed_page_names.index(st.session_state["page"]),
                    label_visibility="collapsed")
    st.session_state["page"] = page
    if _can(rbac.REFRESH_DATA):
        if st.button("تحديث البيانات", width="stretch",
                     help="يمسح الكاش المؤقت ويعيد جلب أحدث البيانات من قاعدة البيانات"):
            if guard_action(rbac.REFRESH_DATA):
                invalidate_data_caches()
                st.rerun()
    st.markdown('<div class="tf-sidebar-note">النظام يقدّم ترتيبًا وتفسيرًا للنتائج، بينما يبقى قرار التوظيف النهائي لدى الفريق المختص.</div>',
                unsafe_allow_html=True)
    if st.button("تسجيل الخروج", width="stretch"):
        tenant_context.clear_tenant_context(st.session_state)
        _clear_user_scoped_state()
        auth_client.sign_out(st.session_state)
        st.rerun()

selected_page = st.session_state.get("page")
selected_permission = _page_permission(selected_page)
if _page_was_denied:
    st.error(rbac.PAGE_DENIED_MESSAGE)
elif selected_page not in PAGES or selected_permission is None:
    st.error(rbac.PAGE_DENIED_MESSAGE)
elif guard_page(selected_permission):
    PAGES[selected_page]()

# لوحة الأداء — تظهر فقط عند DEBUG_DASHBOARD=true في .env (بلا PII ولا أسرار)
if config.DEBUG_DASHBOARD:
    with st.sidebar.expander("⏱ الأداء (DEBUG)", expanded=False):
        st.caption(f"زمن بناء الصفحة: {(time.perf_counter() - _PAGE_T0) * 1000:.0f}ms")
        for label, ms in st.session_state.get("_dbg_timings", []):
            st.caption(f"{label}: {ms:.0f}" + ("ms" if "rows_shown" not in label else " صف"))
