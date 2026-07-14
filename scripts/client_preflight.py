"""فحص ما قبل نشر العميل (Client Preflight) — محلي بالكامل، بلا أي اتصال خارجي.

    venv\\Scripts\\python.exe scripts\\client_preflight.py
    venv\\Scripts\\python.exe scripts\\client_preflight.py --production

- لا ينشئ أي Supabase client، ولا يستورد Gmail/Gemini/pipeline.
- لا يطبع أي قيمة من .env إطلاقًا — أسماء إعدادات وحالات PASS/WARN/FAIL/UNKNOWN فقط.
- exit code = 1 عند وجود أي FAIL؛ WARN لا يمنع التشغيل.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from runtime_security import validate_runtime_security_config  # noqa: E402

PASS, WARN, FAIL, UNKNOWN = "PASS", "WARN", "FAIL", "UNKNOWN"

REQUIRED_FILES = [
    "dashboard/app.py", "dashboard/public_site.py",
    "src/config.py", "src/auth_client.py", "src/rbac.py", "src/storage.py",
    "src/ingestion_lock.py", "src/runtime_security.py",
    "src/file_security.py", "src/safe_log.py",
    "schema_current.sql", "MIGRATIONS-GUIDE.md", "requirements.lock",
    "migrations/add_auth_profiles.sql",
    "archive/development/schema_reset_unsafe.sql",
    ".streamlit/config.toml",
]

SUPABASE_ENV_NAMES = ("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
PUBLIC_KEY_NAMES = ("SUPABASE_PUBLISHABLE_KEY", "SUPABASE_ANON_KEY")

IGNORED_REQUIRED = [".env", "token.json", "credentials.json",
                    "venv/", "venv_broken/", ".runtime/", "__pycache__/"]
NEVER_TRACKED = [".env", ".env.backup", "token.json", "credentials.json"]

# ملفات وثائقية مقصودة تُستثنى من فحص "لا PDF/XLS متتبع" (لا يوجد حاليًا — القائمة للتوسعة)
TRACKED_BINARY_EXCEPTIONS: frozenset[str] = frozenset()


def _read_env_names_only(env_path: Path) -> dict:
    """يقرأ .env محليًا عبر dotenv دون أي طباعة لقيمه."""
    try:
        from dotenv import dotenv_values
        return {k: (v or "") for k, v in dotenv_values(env_path).items()}
    except Exception:
        return {}


def _git_lines(project_root: Path, *args: str) -> list[str] | None:
    try:
        result = subprocess.run(
            ["git", *args], cwd=str(project_root), capture_output=True,
            text=True, timeout=30)
    except Exception:
        return None
    if result.returncode not in (0, 1):  # check-ignore يرجع 1 لغير المتجاهل
        return None
    return result.stdout.splitlines()


def _is_ignored(project_root: Path, path: str) -> bool | None:
    lines = _git_lines(project_root, "check-ignore", path)
    if lines is None:
        return None
    return bool(lines)


def run_checks(project_root: Path, env_values: dict, production: bool) -> list[tuple[str, str, str]]:
    """يرجع [(status, name, note)] — بلا أي قيمة سرية في أي حقل."""
    checks: list[tuple[str, str, str]] = []

    def add(status: str, name: str, note: str = "") -> None:
        checks.append((status, name, note))

    # --- Python ---
    if sys.version_info >= (3, 11):
        add(PASS, "إصدار Python",
            f"{sys.version_info.major}.{sys.version_info.minor}")
    else:
        add(FAIL, "إصدار Python", "المطلوب 3.11+")

    # --- الملفات الأساسية ---
    for rel in REQUIRED_FILES:
        add(PASS if (project_root / rel).exists() else FAIL,
            f"وجود {rel}")

    # --- .env (وجود فقط — لا محتوى) ---
    env_exists = (project_root / ".env").exists()
    add(PASS if env_exists else FAIL, "وجود ملف .env", "لا يُعرض محتواه")

    # --- إعدادات بيئة التشغيل (أسماء وحالات فقط) ---
    app_env = str(env_values.get("APP_ENV") or "development").strip().lower()
    effective_production = production or app_env == "production"
    add(PASS if app_env in ("development", "test", "production") else FAIL,
        "APP_ENV", f"القيمة الحالية: {app_env}" if app_env in (
            "development", "test", "production") else "قيمة غير مقبولة")

    report = validate_runtime_security_config(
        app_env="production" if effective_production else app_env,
        auth_provider=env_values.get("AUTH_PROVIDER"),
        supabase_url=env_values.get("SUPABASE_URL"),
        supabase_publishable_key=env_values.get("SUPABASE_PUBLISHABLE_KEY"),
        supabase_anon_key=env_values.get("SUPABASE_ANON_KEY"),
        debug_dashboard=env_values.get("DEBUG_DASHBOARD"),
        dashboard_username=env_values.get("DASHBOARD_USERNAME"),
        dashboard_password=env_values.get("DASHBOARD_PASSWORD"),
    )
    mode_label = "production" if effective_production else app_env
    if report["ok"]:
        add(PASS, f"قواعد أمان بيئة التشغيل ({mode_label})")
    else:
        for code in report["errors"]:
            add(FAIL, f"قاعدة أمان ({mode_label})", code)
    for code in report.get("warnings", []):
        add(WARN, f"تنبيه بيئة ({mode_label})", code)

    provider = str(env_values.get("AUTH_PROVIDER") or "").strip().lower()
    if not effective_production and provider == "legacy":
        add(WARN, "AUTH_PROVIDER", "legacy مسموح في التطوير فقط — ممنوع في production")

    # --- أسماء متغيرات Supabase المطلوبة (وجود الاسم فقط) ---
    for name in SUPABASE_ENV_NAMES:
        add(PASS if str(env_values.get(name) or "").strip() else FAIL,
            f"تعريف {name}", "الاسم فقط — القيمة لا تُفحص هنا")
    has_public = any(str(env_values.get(n) or "").strip() for n in PUBLIC_KEY_NAMES)
    add(PASS if has_public else (FAIL if effective_production else WARN),
        "مفتاح عام (PUBLISHABLE أو ANON)")

    # --- Git: التجاهل وعدم التتبع ---
    for path in IGNORED_REQUIRED:
        # أنماط المجلدات (مثل __pycache__/) تُفحص بمسار ملف داخلها حتى تُطابق
        # بغض النظر عن وجود المجلد فعليًا في جذر المشروع.
        probe = f"{path}probe" if path.endswith("/") else path
        ignored = _is_ignored(project_root, probe)
        if ignored is None:
            add(UNKNOWN, f"تجاهل Git لـ {path}", "تعذر فحص git")
        else:
            add(PASS if ignored else FAIL, f"تجاهل Git لـ {path}")

    tracked = _git_lines(project_root, "ls-files")
    if tracked is None:
        add(UNKNOWN, "قائمة الملفات المتتبعة", "تعذر فحص git")
    else:
        tracked_set = set(tracked)
        for path in NEVER_TRACKED:
            add(FAIL if path in tracked_set else PASS, f"عدم تتبع {path}")
        binaries = [p for p in tracked
                    if p.lower().endswith((".pdf", ".xls", ".xlsx"))
                    and p not in TRACKED_BINARY_EXCEPTIONS]
        add(FAIL if binaries else PASS, "لا ملفات PDF/XLS/XLSX متتبعة",
            f"عدد المخالف: {len(binaries)}" if binaries else "")

    # --- Streamlit: حد الرفع ---
    toml_path = project_root / ".streamlit" / "config.toml"
    if toml_path.exists():
        content = toml_path.read_text(encoding="utf-8")
        normalized = content.replace(" ", "")
        add(PASS if "maxUploadSize=15" in normalized else FAIL,
            "maxUploadSize = 15 في .streamlit/config.toml")
    else:
        add(FAIL, "وجود .streamlit/config.toml")

    # --- schema_reset الرئيسي غير مدمر ---
    reset_path = project_root / "schema_reset.sql"
    if reset_path.exists():
        reset_sql = reset_path.read_text(encoding="utf-8").lower()
        destructive = ("drop table" in reset_sql or "drop schema" in reset_sql
                       or "cascade" in reset_sql)
        add(FAIL if destructive else PASS,
            "schema_reset.sql الرئيسي بلا DROP/CASCADE")
        add(PASS if "raise exception" in reset_sql else FAIL,
            "schema_reset.sql يحتوي منعًا فعليًا (raise exception)")
    else:
        add(FAIL, "وجود schema_reset.sql")

    # --- النسخة المؤرشفة بتحذيراتها ---
    unsafe_path = project_root / "archive" / "development" / "schema_reset_unsafe.sql"
    if unsafe_path.exists():
        unsafe_sql = unsafe_path.read_text(encoding="utf-8")
        add(PASS if "DEVELOPMENT ONLY" in unsafe_sql else FAIL,
            "الأرشيف يحمل تحذير DEVELOPMENT ONLY")
        add(PASS if "DESTRUCTIVE" in unsafe_sql else FAIL,
            "الأرشيف يحمل تحذير DESTRUCTIVE")
    else:
        add(FAIL, "وجود النسخة المؤرشفة schema_reset_unsafe.sql")

    return checks


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HireLens client preflight — محلي فقط، بلا اتصالات خارجية")
    parser.add_argument("--production", action="store_true",
                        help="فرض قواعد production بغض النظر عن APP_ENV في .env")
    args = parser.parse_args()

    env_values = _read_env_names_only(PROJECT_ROOT / ".env")
    checks = run_checks(PROJECT_ROOT, env_values, production=args.production)

    counts = {PASS: 0, WARN: 0, FAIL: 0, UNKNOWN: 0}
    for status, name, note in checks:
        counts[status] += 1
        line = f"[{status}] {name}"
        if note:
            line += f" — {note}"
        print(line)

    print()
    print(f"الملخص: PASS={counts[PASS]}  WARN={counts[WARN]}  "
          f"FAIL={counts[FAIL]}  UNKNOWN={counts[UNKNOWN]}")
    if counts[FAIL]:
        print("النتيجة: FAIL — عالج البنود أعلاه قبل النشر.")
        return 1
    if counts[UNKNOWN]:
        print("النتيجة: PASS مع بنود UNKNOWN — تحقق منها يدويًا.")
        return 0
    print("النتيجة: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
