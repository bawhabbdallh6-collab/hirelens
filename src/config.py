"""الإعدادات المركزية — تُقرأ من ملف .env في جذر المشروع."""
from __future__ import annotations

import os
import re
from io import StringIO
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_PATH = PROJECT_ROOT / ".env"
IS_DASHBOARD_PROCESS = (
    os.getenv("HIRELENS_PROCESS_ROLE", "").strip().lower() == "dashboard"
)

# Streamlit receives only settings its user-scoped code needs. A filtered
# stream avoids loading worker-only Gmail settings or SUPABASE_SERVICE_KEY from
# the local .env into the Dashboard process. Deployments should likewise avoid
# injecting those worker secrets into the Streamlit service environment.
_DASHBOARD_ENV_ALLOWLIST = frozenset({
    "AI_PROVIDER", "ANTHROPIC_API_KEY", "CLAUDE_MODEL",
    "GEMINI_API_KEY", "GEMINI_MODEL",
    "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_ANON_KEY",
    "SUPABASE_STORAGE_BUCKET", "APP_ENV", "AUTH_PROVIDER",
    "INVITATION_EDGE_FUNCTION", "BILLING_EDGE_FUNCTION",
    "LOCAL_CUSTOMER_DEMO_MODE",
    "DASHBOARD_USERNAME", "DASHBOARD_PASSWORD",
    "STRONG_MATCH_THRESHOLD", "DEBUG_DASHBOARD",
})


def _load_dashboard_environment() -> None:
    if not _ENV_PATH.exists():
        return
    selected_lines: list[str] = []
    assignment = re.compile(
        r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
    with _ENV_PATH.open("r", encoding="utf-8-sig") as handle:
        for line in handle:
            match = assignment.match(line)
            if match and match.group(1) in _DASHBOARD_ENV_ALLOWLIST:
                selected_lines.append(line)
    if selected_lines:
        load_dotenv(stream=StringIO("".join(selected_lines)), override=False)


if IS_DASHBOARD_PROCESS:
    # An inherited worker secret is a deployment error. Remove it from this
    # process and keep the exported config attribute empty/fail-closed.
    os.environ.pop("SUPABASE_SERVICE_KEY", None)
    os.environ.pop("MOYASAR_SECRET_KEY", None)
    os.environ.pop("ONBOARDING_WORKER_SECRET", None)
    os.environ.pop("GOOGLE_OAUTH_CLIENT_SECRET", None)
    _load_dashboard_environment()
else:
    load_dotenv(_ENV_PATH)


def _get(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _get_float(name: str, default: float) -> float:
    try:
        return float(_get(name, str(default)))
    except ValueError:
        return default


# ===== مزوّد الذكاء الاصطناعي =====
# anthropic = Claude · gemini = Google Gemini (الافتراضي)
AI_PROVIDER = _get("AI_PROVIDER", "gemini").lower()

# ===== Anthropic (Claude) =====
ANTHROPIC_API_KEY = _get("ANTHROPIC_API_KEY")
CLAUDE_MODEL = _get("CLAUDE_MODEL", "claude-sonnet-5")

# ===== Google Gemini =====
GEMINI_API_KEY = _get("GEMINI_API_KEY")
GEMINI_MODEL = _get("GEMINI_MODEL", "gemini-2.5-flash")

# ===== Supabase =====
SUPABASE_URL = _get("SUPABASE_URL")
SUPABASE_SERVICE_KEY = "" if IS_DASHBOARD_PROCESS else _get("SUPABASE_SERVICE_KEY")
SUPABASE_PUBLISHABLE_KEY = _get("SUPABASE_PUBLISHABLE_KEY")
SUPABASE_ANON_KEY = _get("SUPABASE_ANON_KEY")
SUPABASE_STORAGE_BUCKET = _get("SUPABASE_STORAGE_BUCKET", "cvs")

# ===== بيئة التشغيل =====
# development (الافتراضي) | test | production — في production تُفرض قواعد أمان صارمة
# عبر src/runtime_security.py (منع legacy، منع DEBUG_DASHBOARD، إلزام مفاتيح Supabase).
APP_ENV = _get("APP_ENV", "development").strip().lower()

# ===== وضع المعاينة المحلية لواجهة العميل (تطوير فقط) =====
# يعرض الباقات ونموذج الاشتراك ورحلة الحالة محليًا بلا أي Backend.
# ممنوع نهائيًا في production: التفعيل هناك يوقف التشغيل فورًا وبوضوح
# (المنطق النقي في src/local_demo.py — resolve_demo_mode).
def _resolve_local_demo_mode() -> bool:
    enabled = _get("LOCAL_CUSTOMER_DEMO_MODE", "false").lower() in (
        "1", "true", "yes", "on")
    if enabled and APP_ENV == "production":
        raise RuntimeError(
            "LOCAL_CUSTOMER_DEMO_MODE=true مع APP_ENV=production غير مسموح — "
            "وضع المعاينة المحلية للتطوير فقط. عطّل الإعداد ثم أعد التشغيل.")
    return enabled


LOCAL_CUSTOMER_DEMO_MODE = _resolve_local_demo_mode()

# ===== المصادقة =====
# supabase هو الوضع الافتراضي. legacy انتقال مؤقت للتطوير فقط — ممنوع في production.
AUTH_PROVIDER = _get("AUTH_PROVIDER", "supabase").lower()
# Reviewed Supabase Edge Function that delivers one-time organization invites.
# Empty means invitation creation remains disabled (fail closed).
INVITATION_EDGE_FUNCTION = _get("INVITATION_EDGE_FUNCTION")

# ===== Gmail =====
# المسارات النسبية تُحل من جذر المشروع حتى يعمل التشغيل من أي مجلد
GMAIL_CREDENTIALS_FILE = str((PROJECT_ROOT / _get("GMAIL_CREDENTIALS_FILE", "credentials.json")).resolve())
GMAIL_TOKEN_FILE = str((PROJECT_ROOT / _get("GMAIL_TOKEN_FILE", "token.json")).resolve())
# Multi-tenant worker identity. Both values are mandatory for any worker cycle;
# there is no silent default organization.
GMAIL_ORGANIZATION_ID = _get("GMAIL_ORGANIZATION_ID")
GMAIL_INTEGRATION_ID = _get("GMAIL_INTEGRATION_ID")
# local_file is development-only. Production requires a reviewed Vault/Secret
# Manager adapter before multi-client OAuth is enabled.
GMAIL_SECRET_PROVIDER = _get("GMAIL_SECRET_PROVIDER", "local_file").lower()
GMAIL_SOURCE_LABEL = _get("GMAIL_SOURCE_LABEL", "INBOX")
GMAIL_PROCESSED_LABEL = _get("GMAIL_PROCESSED_LABEL", "CV_Processed")
GMAIL_FAILED_LABEL = _get("GMAIL_FAILED_LABEL", "CV_Failed")
GMAIL_SKIPPED_LABEL = _get("GMAIL_SKIPPED_LABEL", "CV_Skipped")
# وضع المسح: auto = فحص عام للبريد واكتشاف السير تلقائيًا | label = السحب من تصنيف محدد فقط
GMAIL_SCAN_MODE = _get("GMAIL_SCAN_MODE", "auto").lower()
GMAIL_SEARCH_QUERY = _get("GMAIL_SEARCH_QUERY",
                          "in:inbox has:attachment newer_than:7d "
                          "-label:CV_Processed -label:CV_Failed -label:CV_Skipped")
# الوضع السريع: يتخطى المرفقات غير المرشّحة بالاسم/العنوان دون تنزيلها (يوفّر وقتًا كبيرًا)
GMAIL_FAST_MODE = _get("GMAIL_FAST_MODE", "true").lower() in ("1", "true", "yes", "on")
# أقصى عدد رسائل تُسحب في كل تشغيل
try:
    GMAIL_MAX_MESSAGES = int(_get("GMAIL_MAX_MESSAGES", "10") or "10")
except ValueError:
    GMAIL_MAX_MESSAGES = 10

# ===== الفوترة (Moyasar) =====
# المفتاح السري للخلفية الموثوقة فقط (workers / Edge) — يُحذف من عملية الداشبورد
# أعلاه ولا يُطبع أبدًا. الداشبورد يرى اسم Edge Function فقط.
MOYASAR_SECRET_KEY = "" if IS_DASHBOARD_PROCESS else _get("MOYASAR_SECRET_KEY")

# ===== أتمتة عمال Onboarding (worker فقط — لا شيء منها في الداشبورد) =====
# سر قدرة الجدولة نفسه المستخدم لدى Edge (Bearer للعمال) — ليس service key.
ONBOARDING_WORKER_SECRET = ("" if IS_DASHBOARD_PROCESS
                            else _get("ONBOARDING_WORKER_SECRET"))
# اعتماد Google OAuth للعامل المحلي (تبادل Refresh→Access في الذاكرة فقط).
GOOGLE_OAUTH_CLIENT_ID = _get("GOOGLE_OAUTH_CLIENT_ID")
GOOGLE_OAUTH_CLIENT_SECRET = ("" if IS_DASHBOARD_PROCESS
                              else _get("GOOGLE_OAUTH_CLIENT_SECRET"))
try:
    ONBOARDING_DISPATCH_INTERVAL_SECONDS = int(
        _get("ONBOARDING_DISPATCH_INTERVAL_SECONDS", "60") or "60")
except ValueError:
    ONBOARDING_DISPATCH_INTERVAL_SECONDS = 60
MOYASAR_API_BASE = _get("MOYASAR_API_BASE", "https://api.moyasar.com/v1")
# اسم Supabase Edge Function المراجَعة لإنشاء فواتير Hosted Invoice.
# فارغ = الدفع من الداشبورد معطّل (Fail Closed).
BILLING_EDGE_FUNCTION = _get("BILLING_EDGE_FUNCTION")
# فترة السماح بعد استحقاق التجديد قبل الإيقاف (أيام)
try:
    BILLING_GRACE_DAYS = int(_get("BILLING_GRACE_DAYS", "7") or "7")
except ValueError:
    BILLING_GRACE_DAYS = 7

# ===== حماية الداشبورد =====
# تُستخدم فقط عندما AUTH_PROVIDER=legacy؛ لا تُستخدم لتسجيل دخول Supabase.
DASHBOARD_USERNAME = _get("DASHBOARD_USERNAME")
DASHBOARD_PASSWORD = _get("DASHBOARD_PASSWORD")

# ===== إعدادات النظام =====
STRONG_MATCH_THRESHOLD = _get_float("STRONG_MATCH_THRESHOLD", 75)
NOTIFY_EMAIL = _get("NOTIFY_EMAIL")
POLL_INTERVAL_MINUTES = _get_float("POLL_INTERVAL_MINUTES", 3)
# المراقبة التلقائية للبريد (scripts/watch_gmail.py) — false تعطّل المراقب دون لمس الكود
GMAIL_AUTO_POLL = _get("GMAIL_AUTO_POLL", "true").lower() in ("1", "true", "yes", "on")
# عرض قياسات أداء الداشبورد (أزمنة الاستعلامات/الصفحات) — للتطوير فقط، بلا PII
DEBUG_DASHBOARD = _get("DEBUG_DASHBOARD", "false").lower() in ("1", "true", "yes", "on")

# ===== ثوابت =====
ALLOWED_EXTENSIONS = {".pdf", ".doc", ".docx"}

# القائمة المغلقة للتخصصات (مطابقة لبرومبت الاستخراج وجدول candidates)
SPECIALIZATIONS = [
    "accounting", "sales", "marketing", "it_software", "it_infrastructure",
    "hr", "engineering", "operations", "customer_service", "admin", "other",
]

# أقل عدد أحرف يُعتبر معه النص المستخرج صالحًا للتحليل
MIN_EXTRACT_CHARS = 80
# تحت هذا الحد نضيف تحذير "قد يحتاج OCR"
SHORT_TEXT_WARN_CHARS = 200
# سيرة بثقة استخراج أقل من هذا → حالتها "بحاجة مراجعة"
LOW_CONFIDENCE_THRESHOLD = 0.6


def _is_placeholder(value: str) -> bool:
    """قيمة لم تُعبأ بعد (مأخوذة كما هي من القالب)."""
    return any(marker in value for marker in ("←", "اكتب", "ضع_", "YOUR-PROJECT"))


def check_required(*names: str) -> None:
    """يرمي خطأ واضحًا إذا كانت قيم .env المطلوبة ناقصة أو لم تُعبأ."""
    missing = [n for n in names
               if not globals().get(n) or _is_placeholder(str(globals()[n]))]
    if missing:
        raise RuntimeError(
            "قيم ناقصة أو غير معبأة في ملف .env: " + ", ".join(missing)
            + f"\nافتح الملف {PROJECT_ROOT / '.env'} وعبّئ القيم الحقيقية."
        )


def require_ai_key() -> None:
    """يتأكد أن مفتاح المزوّد المختار موجود — برسالة عربية واضحة."""
    if AI_PROVIDER == "gemini":
        if not GEMINI_API_KEY or _is_placeholder(GEMINI_API_KEY):
            raise RuntimeError("مفتاح Gemini غير موجود في .env "
                               "(عيّن GEMINI_API_KEY أو غيّر AI_PROVIDER=anthropic)")
    elif AI_PROVIDER == "anthropic":
        if not ANTHROPIC_API_KEY or _is_placeholder(ANTHROPIC_API_KEY):
            raise RuntimeError("مفتاح Anthropic غير موجود في .env "
                               "(عيّن ANTHROPIC_API_KEY أو غيّر AI_PROVIDER=gemini)")
    else:
        raise RuntimeError(f"AI_PROVIDER غير مدعوم: {AI_PROVIDER} — استخدم gemini أو anthropic")
