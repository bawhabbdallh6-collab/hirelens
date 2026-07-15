"""تحقق مركزي نقي من أمان إعدادات بيئة التشغيل — Client Hardening.

هذه الوحدة بلا Streamlit وبلا شبكة وبلا قراءة مباشرة لمتغيرات البيئة: تستقبل القيم
كمعاملات صريحة (قابلة للاختبار بالكامل محليًا). لا تطبع ولا تُرجع أي قيمة سرية —
الأخطاء أسماء إعدادات/رموز ثابتة فقط.

قواعد production (كلها Fail-Closed):
  - AUTH_PROVIDER=supabase حصريًا (legacy ممنوع).
  - SUPABASE_URL موجود وغير placeholder.
  - SUPABASE_PUBLISHABLE_KEY أو SUPABASE_ANON_KEY موجود.
  - DEBUG_DASHBOARD ليس مفعّلًا.
  - وجود DASHBOARD_USERNAME أو DASHBOARD_PASSWORD = إعداد غير آمن (FAIL).

development / test: يبقى legacy مسموحًا مؤقتًا للتطوير والرجوع المحلي فقط.
"""
from __future__ import annotations

from typing import Any

VALID_APP_ENVS = frozenset({"development", "test", "production"})
PRODUCTION = "production"

RUNTIME_SECURITY_MESSAGE_AR = "إعدادات الأمان الخاصة ببيئة التشغيل غير مكتملة."

# نفس أسلوب اكتشاف القوالب غير المعبأة في auth_client/config — بلا كشف قيم
_PLACEHOLDER_MARKERS = ("←", "اكتب", "ضع_", "YOUR-PROJECT")


def _configured(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(text) and not any(marker in text for marker in _PLACEHOLDER_MARKERS)


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def validate_runtime_security_config(*, app_env: Any, auth_provider: Any,
                                     supabase_url: Any,
                                     supabase_publishable_key: Any,
                                     supabase_anon_key: Any,
                                     debug_dashboard: Any,
                                     dashboard_username: Any,
                                     dashboard_password: Any) -> dict:
    """يرجع {"ok", "app_env", "errors": [رموز], "warnings": [رموز]} — بلا أي قيمة سرية."""
    errors: list[str] = []
    warnings: list[str] = []

    env = str(app_env or "").strip().lower() or "development"
    if env not in VALID_APP_ENVS:
        return {"ok": False, "app_env": env,
                "errors": ["APP_ENV_INVALID"], "warnings": []}

    provider = str(auth_provider or "").strip().lower()
    debug_on = debug_dashboard if isinstance(debug_dashboard, bool) else _truthy(debug_dashboard)
    has_legacy_creds = bool(str(dashboard_username or "").strip()
                            or str(dashboard_password or "").strip())

    if env == PRODUCTION:
        if provider != "supabase":
            errors.append("AUTH_PROVIDER_LEGACY_FORBIDDEN"
                          if provider == "legacy" else "AUTH_PROVIDER_INVALID")
        if not _configured(supabase_url):
            errors.append("SUPABASE_URL_MISSING")
        if not (_configured(supabase_publishable_key) or _configured(supabase_anon_key)):
            errors.append("SUPABASE_PUBLIC_KEY_MISSING")
        if debug_on:
            errors.append("DEBUG_DASHBOARD_ENABLED")
        if has_legacy_creds:
            # وجودها في production إعداد غير آمن حتى لو AUTH_PROVIDER=supabase
            errors.append("LEGACY_CREDENTIALS_PRESENT")
    else:
        # development/test: legacy مسموح مؤقتًا؛ تنبيهات فقط دون منع
        if debug_on:
            warnings.append("DEBUG_DASHBOARD_ENABLED")
        if provider == "legacy" and not has_legacy_creds:
            warnings.append("LEGACY_CREDENTIALS_NOT_SET")

    return {"ok": not errors, "app_env": env, "errors": errors, "warnings": warnings}


def current_runtime_report(config_module: Any | None = None) -> dict:
    """يقيّم إعدادات config الحالية دون الاعتماد على اسم module عالمي ملتبس.

    يمكن تمرير وحدة config المحلية صراحةً من نقطة التشغيل. عند عدم تمريرها يبقى
    السلوك السابق متاحًا للسكربتات والاختبارات، مع قيم افتراضية آمنة للتوافق.
    """
    if config_module is None:
        import config as config_module

    return validate_runtime_security_config(
        app_env=getattr(config_module, "APP_ENV", "development"),
        auth_provider=getattr(config_module, "AUTH_PROVIDER", "supabase"),
        supabase_url=getattr(config_module, "SUPABASE_URL", ""),
        supabase_publishable_key=getattr(config_module, "SUPABASE_PUBLISHABLE_KEY", ""),
        supabase_anon_key=getattr(config_module, "SUPABASE_ANON_KEY", ""),
        debug_dashboard=getattr(config_module, "DEBUG_DASHBOARD", False),
        dashboard_username=getattr(config_module, "DASHBOARD_USERNAME", ""),
        dashboard_password=getattr(config_module, "DASHBOARD_PASSWORD", ""),
    )
