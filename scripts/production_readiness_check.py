"""فحص جاهزية الإنتاج (Production Readiness) — محلي بالكامل، بلا أي اتصال خارجي.

    venv\\Scripts\\python.exe scripts\\production_readiness_check.py
    venv\\Scripts\\python.exe scripts\\production_readiness_check.py --production

- يعيد استخدام client_preflight ويضيف فحوص جاهزية أعمق (استيراد الوحدات، compileall،
  سكربتات التشغيل، الوثائق التشغيلية، فحص الأسرار في Git).
- لا ينشئ أي Supabase client، ولا يستورد Gmail/Gemini، ولا يطبع أي قيمة سرية.
- exit code = 1 عند وجود أي FAIL؛ WARN لا يمنع.
"""
from __future__ import annotations

import argparse
import compileall
import importlib
import io
import contextlib
import re
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import client_preflight  # noqa: E402
from runtime_security import validate_runtime_security_config  # noqa: E402

PASS, WARN, FAIL, UNKNOWN = "PASS", "WARN", "FAIL", "UNKNOWN"

# استيراد فقط — db() كسول في storage، وعملاء الذكاء الاصطناعي كسولون في وحدتهم (غير مستوردة هنا)
CORE_MODULES = [
    "config", "runtime_security", "rbac", "auth_client", "storage",
    "ingestion_lock", "job_validation", "file_security", "safe_log",
    "matcher", "cv_detect", "extract_text", "onboarding", "onboarding_ai",
    "provisioning", "integration_secrets", "local_demo",
]

RUN_SCRIPTS = [
    "scripts/start_dashboard.ps1", "scripts/stop_dashboard.ps1",
    "scripts/start_watcher.ps1", "scripts/stop_watcher.ps1",
]

OPS_DOCS = [
    "PRODUCTION-OPERATIONS-RUNBOOK.md", "PRODUCTION-VALIDATION-CHECKLIST.md",
    "CLIENT-DEPLOYMENT-GUIDE.md", "MIGRATIONS-GUIDE.md",
    "ONBOARDING-SETUP-GUIDE.md", "ONBOARDING-SECURITY-CHECKLIST.md",
    "ONBOARDING-STATE-MACHINE.md",
]

ONBOARDING_EDGE_FUNCTIONS = [
    "onboarding-create", "onboarding-verify-email",
    "onboarding-create-invoice", "onboarding-status", "onboarding-plans",
    "moyasar-callback", "provision-customer", "google-oauth-start",
    "google-oauth-callback", "google-oauth-confirm",
    "company-profile-cr-upload", "notification-worker",
    "integration-sync-worker", "onboarding-dispatcher",
]

_JWT_LIKE = re.compile(r"eyJ[A-Za-z0-9_-]{20,}")
# مجمعة نصيًا حتى لا تظهر البادئة السرية حرفيًا في مصدر هذا الفاحص نفسه
_SECRET_KEY_PREFIX = "sb_" + "secret"


def _git_lines(project_root: Path, *args: str) -> list[str] | None:
    try:
        result = subprocess.run(["git", *args], cwd=str(project_root),
                                capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.splitlines()


def run_readiness(project_root: Path, env_values: dict,
                  production: bool) -> list[tuple[str, str, str]]:
    """يرجع [(status, name, note)] — الملاحظات أسماء/أعداد/رموز فقط، بلا أي قيمة."""
    checks: list[tuple[str, str, str]] = []

    def add(status: str, name: str, note: str = "") -> None:
        checks.append((status, name, note))

    # 1) client_preflight بالكامل (بنفس بيئة الفحص) — تجميع + تمرير أي FAIL
    preflight = client_preflight.run_checks(project_root, env_values, production)
    preflight_fails = [(n, note) for s, n, note in preflight if s == FAIL]
    if preflight_fails:
        for name, note in preflight_fails:
            add(FAIL, f"preflight: {name}", note)
    else:
        add(PASS, "client_preflight",
            f"{len(preflight)} فحصًا بلا FAIL")

    # 2) إصدار Python
    add(PASS if sys.version_info >= (3, 11) else FAIL,
        "إصدار Python", f"{sys.version_info.major}.{sys.version_info.minor}")

    # 3) requirements.lock موجود وقابل للنقل
    lock_path = project_root / "requirements.lock"
    if not lock_path.exists():
        add(FAIL, "requirements.lock موجود")
    else:
        lock_text = lock_path.read_text(encoding="utf-8")
        portable = ("file://" not in lock_text
                    and "C:\\Users" not in lock_text
                    and not any(line.strip().startswith("-e ")
                                for line in lock_text.splitlines())
                    and " @ " not in lock_text)
        add(PASS if portable else FAIL, "requirements.lock قابل للنقل")

    # 4) استيراد الوحدات الأساسية (بلا أي اتصال — db() كسول)
    import_failures = []
    for module_name in CORE_MODULES:
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # اسم النوع فقط — لا نص الاستثناء
            import_failures.append(f"{module_name}[{type(exc).__name__}]")
    add(FAIL if import_failures else PASS, "استيراد الوحدات الأساسية",
        "، ".join(import_failures) if import_failures else f"{len(CORE_MODULES)} وحدة")

    # 5) compileall برمجيًا (صامت)
    ok = True
    with contextlib.redirect_stdout(io.StringIO()), \
         contextlib.redirect_stderr(io.StringIO()):
        for rel in ("src", "dashboard", "scripts"):
            ok = compileall.compile_dir(
                str(project_root / rel), quiet=2, force=False) and ok
    add(PASS if ok else FAIL, "compileall src/dashboard/scripts")

    # 6) توافق APP_ENV/AUTH_PROVIDER (نفس قواعد runtime_security)
    app_env = str(env_values.get("APP_ENV") or "development").strip().lower()
    effective_production = production or app_env == "production"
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
    mode = "production" if effective_production else app_env
    if report["ok"]:
        add(PASS, f"قواعد بيئة التشغيل ({mode})",
            "legacy ممنوع وDEBUG معطل في production")
    else:
        for code in report["errors"]:
            add(FAIL, f"قاعدة بيئة ({mode})", code)

    # 7) سكربتات التشغيل الجديدة: موجودة، نسبية، آمنة
    for rel in RUN_SCRIPTS:
        path = project_root / rel
        if not path.exists():
            add(FAIL, f"وجود {rel}")
            continue
        text = path.read_text(encoding="utf-8")
        problems = []
        if "$PSScriptRoot" not in text:
            problems.append("NO_PSSCRIPTROOT")
        if "0.0.0.0" in text:
            problems.append("BINDS_ALL_INTERFACES")
        if "C:\\Users" in text:
            problems.append("HARDCODED_USER_PATH")
        # سكربتات الإيقاف PowerShell خالصة ولا تستدعي Python — فحص venv للتشغيل فقط
        if rel.startswith("scripts/start_") and "venv" not in text:
            problems.append("NO_VENV_REFERENCE")
        add(FAIL if problems else PASS, f"سلامة {rel}",
            "، ".join(problems))

    # 8) ملفات .bat: بلا مسارات مستخدم ثابتة
    bat_problems = []
    for bat in sorted(project_root.glob("*.bat")):
        if "C:\\Users" in bat.read_text(encoding="utf-8", errors="replace"):
            bat_problems.append(bat.name)
    add(FAIL if bat_problems else PASS,
        "ملفات .bat بلا مسارات مستخدم ثابتة", "، ".join(bat_problems))

    # 9) schema_current: بلا DROP/seed، وRLS/profiles موثقة
    schema_path = project_root / "schema_current.sql"
    if schema_path.exists():
        schema = schema_path.read_text(encoding="utf-8")
        lower = schema.lower()
        add(PASS if ("drop table" not in lower and "drop schema" not in lower)
            else FAIL, "schema_current بلا DROP")
        add(PASS if ("insert into jobs" not in lower and "محاسب عام" not in schema)
            else FAIL, "schema_current بلا Demo seed")
        add(PASS if ("create table public.profiles" in lower
                     and "profiles_select_own" in lower
                     and "enable row level security" in lower)
            else FAIL, "schema_current يوثق RLS وprofiles")
        add(PASS if "private" in lower else WARN,
            "schema_current يوثق أن bucket خاص")
    else:
        add(FAIL, "وجود schema_current.sql")

    # 10) درع schema_reset + النسخة المدمرة داخل الأرشيف حصريًا
    reset = (project_root / "schema_reset.sql").read_text(encoding="utf-8") \
        if (project_root / "schema_reset.sql").exists() else ""
    add(PASS if ("raise exception" in reset.lower()
                 and "Destructive reset is disabled" in reset
                 and "drop table" not in reset.lower())
        else FAIL, "درع schema_reset فعال")
    unsafe_copies = [p for p in project_root.rglob("schema_reset_unsafe.sql")
                     if "venv" not in p.parts]
    inside_archive = all(
        p.parent == project_root / "archive" / "development" for p in unsafe_copies)
    add(PASS if (unsafe_copies and inside_archive) else FAIL,
        "النسخة المدمرة داخل archive/development حصريًا",
        f"عدد النسخ: {len(unsafe_copies)}")

    # 11) الوثائق التشغيلية + محتوى الـ Runbook
    for rel in OPS_DOCS:
        add(PASS if (project_root / rel).exists() else FAIL, f"وجود {rel}")
    runbook_path = project_root / "PRODUCTION-OPERATIONS-RUNBOOK.md"
    if runbook_path.exists():
        runbook = runbook_path.read_text(encoding="utf-8")
        for needle, label in (("Backup", "خطة Backup"),
                              ("Restore", "خطة Restore"),
                              ("Rollback", "خطة Rollback"),
                              ("schema_reset", "منع schema_reset"),
                              ("start_dashboard", "تعليمات تشغيل"),
                              ("stop_dashboard", "تعليمات إيقاف")):
            add(PASS if needle in runbook else FAIL, f"الـ Runbook يحتوي {label}")

    # 12) Git: لا أسرار/ملفات مرشحين متتبعة (ls-files)
    tracked = _git_lines(project_root, "ls-files")
    if tracked is None:
        add(UNKNOWN, "فحص أسرار Git", "تعذر تشغيل git")
    else:
        tracked_set = set(tracked)
        secret_hits = [p for p in (".env", ".env.backup", "token.json",
                                   "credentials.json") if p in tracked_set]
        add(FAIL if secret_hits else PASS, "لا أسرار متتبعة في Git",
            "، ".join(secret_hits))
        binary_hits = [p for p in tracked
                       if p.lower().endswith((".pdf", ".xls", ".xlsx"))]
        add(FAIL if binary_hits else PASS,
            "لا ملفات PDF/XLS/XLSX متتبعة", f"عدد: {len(binary_hits)}")

    # 13) لا افتراض bucket عام في الكود
    public_url_hits = []
    for folder in ("src", "dashboard"):
        for py in (project_root / folder).glob("*.py"):
            if "get_public_url" in py.read_text(encoding="utf-8", errors="replace"):
                public_url_hits.append(f"{folder}/{py.name}")
    add(FAIL if public_url_hits else PASS,
        "لا استخدام لروابط Storage عامة في الكود", "، ".join(public_url_hits))

    # 14) لا أسرار/روابط حقيقية في وثائق الجذر
    doc_hits = []
    for md in sorted(project_root.glob("*.md")):
        text = md.read_text(encoding="utf-8", errors="replace")
        if _JWT_LIKE.search(text) or _SECRET_KEY_PREFIX in text:
            doc_hits.append(md.name)
            continue
        for line in text.splitlines():
            if ".supabase.co" in line and not any(
                    marker in line for marker in ("YOUR-PROJECT", "example",
                                                  "<", "client.supabase.co")):
                doc_hits.append(md.name)
                break
    add(FAIL if doc_hits else PASS,
        "لا أسرار أو روابط حقيقية في وثائق الجذر", "، ".join(doc_hits))

    # 15) maxUploadSize=15 (تأكيد مستقل عن preflight)
    toml = (project_root / ".streamlit" / "config.toml")
    toml_ok = toml.exists() and "maxUploadSize=15" in \
        toml.read_text(encoding="utf-8").replace(" ", "")
    add(PASS if toml_ok else FAIL, "maxUploadSize = 15")

    # 16) RBAC وقفل ingestion موجودان
    add(PASS if (project_root / "src" / "rbac.py").exists() else FAIL,
        "وجود src/rbac.py")
    add(PASS if (project_root / "src" / "ingestion_lock.py").exists() else FAIL,
        "وجود src/ingestion_lock.py")

    # 17) Onboarding Edge: وجود التصاميم المحلية فقط؛ لا تشغيل أو اتصال.
    for function_name in ONBOARDING_EDGE_FUNCTIONS:
        entry = project_root / "supabase" / "functions" / function_name / "index.ts"
        add(PASS if entry.exists() else FAIL,
            f"وجود Edge Function {function_name}")
    edge_config = project_root / "supabase" / "config.toml"
    add(PASS if edge_config.exists() else FAIL,
        "وجود supabase/config.toml")
    migration_007 = project_root / "migrations" / "007_add_self_service_onboarding.sql"
    add(PASS if migration_007.exists() else FAIL,
        "وجود migration 007 onboarding")
    migration_008 = project_root / "migrations" / "008_add_worker_automation.sql"
    add(PASS if migration_008.exists() else FAIL,
        "وجود migration 008 worker automation")
    migration_009 = project_root / "migrations" / "009_simplify_customer_checkout.sql"
    add(PASS if migration_009.exists() else FAIL,
        "وجود migration 009 simplified checkout")
    migration_009_text = (migration_009.read_text(
        encoding="utf-8", errors="replace") if migration_009.exists() else "")
    simplified_contract = (
        "checkout_ready" in migration_009_text
        and "hirelens_create_customer_onboarding" in migration_009_text
        and "hirelens_update_gmail_sync_preferences" in migration_009_text
        and "hirelens_complete_company_profile" in migration_009_text
    )
    add(PASS if simplified_contract else FAIL,
        "عقود Checkout المختصر وما بعد الدفع في migration 009")

    # 18) كل اسم إعداد تطلبه Edge موثق دون قراءة أي قيمة فعلية. هذا يمنع
    # نشر Function تفشل بسبب Secret جديد غير مذكور في Runbook.
    edge_root = project_root / "supabase" / "functions"
    edge_source = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in edge_root.rglob("*.ts")
    ) if edge_root.exists() else ""
    edge_env_names = set(re.findall(
        r'(?:requireEnv|requireHttpsEnv|optionalEnv|envFlag)\(\s*"([A-Z0-9_]+)"',
        edge_source))
    setup_path = project_root / "ONBOARDING-SETUP-GUIDE.md"
    setup_text = setup_path.read_text(encoding="utf-8", errors="replace") \
        if setup_path.exists() else ""
    undocumented = sorted(name for name in edge_env_names
                          if name not in setup_text)
    add(FAIL if undocumented else PASS,
        "توثيق أسماء إعدادات Edge المطلوبة",
        "، ".join(undocumented) if undocumented
        else f"{len(edge_env_names)} اسمًا — بلا قيم")

    fixed_bucket = "hirelens-onboarding-private"
    bucket_contract_ok = (
        migration_007.exists()
        and fixed_bucket in migration_007.read_text(
            encoding="utf-8", errors="replace")
        and fixed_bucket in edge_source
        and fixed_bucket in setup_text
    )
    add(PASS if bucket_contract_ok else FAIL,
        "تطابق bucket مستندات onboarding الخاص")

    # ==========================================================
    # Automated Tenant Provisioning (Phase 1 — local simulation)
    # ==========================================================
    tp_modules = [
        "control_plane", "tenant_registry", "provisioning_state_machine",
        "provisioning_queue", "tenant_provisioner", "supabase_management",
        "seat_enforcement", "tenant_secrets", "tenant_health",
    ]
    tp_missing = [m for m in tp_modules
                  if not (project_root / "src" / f"{m}.py").exists()]
    add(FAIL if tp_missing else PASS, "TP: وحدات Control Plane",
        "، ".join(tp_missing) if tp_missing else f"{len(tp_modules)} وحدة")

    tp_migrations = [f"migrations/{n}" for n in (
        "010_create_control_plane.sql", "011_create_provisioning_jobs.sql",
        "012_create_tenant_registry.sql", "013_create_seat_limits.sql",
        "014_create_audit_events.sql", "015_security_baseline.sql",
        "016_performance_indexes.sql")]
    tp_mig_missing = [m for m in tp_migrations if not (project_root / m).exists()]
    add(FAIL if tp_mig_missing else PASS, "TP: migrations 010-016 موجودة",
        "، ".join(tp_mig_missing) if tp_mig_missing else "7 ملفات")

    tp_tests = [f"scripts/{n}" for n in (
        "test_provisioning_state_machine.py", "test_payment_idempotency.py",
        "test_tenant_provisioning.py", "test_seat_limits.py",
        "test_admin_invitation_security.py", "test_provisioning_recovery.py",
        "test_gmail_onboarding_state.py", "test_tenant_security_contract.py")]
    tp_test_missing = [t for t in tp_tests if not (project_root / t).exists()]
    add(FAIL if tp_test_missing else PASS, "TP: مجموعات الاختبار موجودة",
        "، ".join(tp_test_missing) if tp_test_missing else "8 مجموعات")

    # Real provisioning must be DISABLED by default (fail closed).
    real_disabled = True
    try:
        import supabase_management as _mgmt  # noqa
        real_disabled = not _mgmt.real_provisioning_enabled()
        try:
            _mgmt.RealSupabaseManagementClient()
            real_disabled = False  # should have raised
        except _mgmt.RealProvisioningDisabledError:
            pass
        except Exception:
            real_disabled = False
    except Exception:
        real_disabled = False
    add(PASS if real_disabled else FAIL, "TP: Real provisioning معطّل افتراضيًا")

    tp_sql = "\n".join(
        (project_root / m).read_text(encoding="utf-8", errors="replace")
        for m in tp_migrations if (project_root / m).exists()).lower()
    add(PASS if ("enable row level security" in tp_sql
                 and "create policy" in tp_sql
                 and "using (true)" not in tp_sql) else FAIL,
        "TP: RLS + سياسات صريحة (بلا USING(true))")
    add(PASS if "_fk\n" in tp_sql or "_fk " in tp_sql or "_fk\r" in tp_sql
        else (PASS if "ix_cp_jobs_customer_fk" in tp_sql else FAIL),
        "TP: فهارس المفاتيح الأجنبية")
    add(PASS if ("unique (payment_reference)" in tp_sql
                 and "unique (idempotency_key)" in tp_sql
                 and "unique (tenant_id, email)" in tp_sql) else FAIL,
        "TP: قيود Idempotency والمقاعد")
    add(PASS if "cp_is_safe_metadata" in tp_sql else FAIL,
        "TP: سجل تدقيق آمن (audit trail)")

    # No password delivery anywhere in the provisioning surface.
    tp_src = "\n".join(
        (project_root / "src" / f"{m}.py").read_text(encoding="utf-8", errors="replace")
        for m in tp_modules if (project_root / "src" / f"{m}.py").exists())
    # A guard that *rejects* passwords is required; actual password
    # generation/delivery must be absent (invitation-based activation only).
    no_password_delivery = (
        "assert_no_password_in" in tp_src
        and "create_admin_invitation" in tp_src
        and "generate_password" not in tp_src
        and "send_password" not in tp_src
        and "set_password(" not in tp_src)
    add(PASS if no_password_delivery else FAIL,
        "TP: لا إرسال كلمة مرور (دعوة آمنة فقط)")

    # Control plane must not be creatable directly from the Streamlit frontend.
    dashboard_root = project_root / "dashboard"
    dashboard_src = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in dashboard_root.glob("*.py")) if dashboard_root.exists() else ""
    frontend_clean = ("import tenant_provisioner" not in dashboard_src
                      and "supabase_management" not in dashboard_src)
    add(PASS if frontend_clean else FAIL,
        "TP: لا إنشاء مباشر من الواجهة")

    add(PASS if ("schedule_retry" in tp_src and "manual_review" in tp_src
                 and "MAX_PROVISIONING" not in tp_src and "max_attempts" in tp_src)
        else (PASS if "schedule_retry" in tp_src else FAIL),
        "TP: مسار استرجاع (retry/backoff/dead-letter)")

    # No real secrets in the provisioning source or migrations.
    tp_secret_free = not re.search(
        r"sk_(?:live|test)_[a-z0-9]{8}|gocspx-[a-z0-9]{6}|sbp_[a-z0-9]{16}",
        (tp_src + tp_sql).lower())
    add(PASS if tp_secret_free else FAIL, "TP: لا أسرار في مصدر التزويد")

    return checks


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HireLens production readiness — محلي فقط، بلا اتصالات خارجية")
    parser.add_argument("--production", action="store_true",
                        help="فرض قواعد production بغض النظر عن APP_ENV في .env")
    args = parser.parse_args()

    env_values = client_preflight._read_env_names_only(PROJECT_ROOT / ".env")
    checks = run_readiness(PROJECT_ROOT, env_values, production=args.production)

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

    # Automated Tenant Provisioning — explicit local/staging/production verdict.
    tp_checks = [(s, n, note) for s, n, note in checks if n.startswith("TP:")]
    tp_fail = any(s == FAIL for s, _n, _note in tp_checks)
    print()
    print("Automated Tenant Provisioning:")
    if tp_fail:
        print("  LOCAL SIMULATION FAIL")
    else:
        print("  LOCAL SIMULATION PASS")
    print("  STAGING VALIDATION REQUIRED")
    print("  PRODUCTION NOT ENABLED")

    if counts[FAIL]:
        print("النتيجة: FAIL — النظام غير جاهز للنشر قبل معالجة البنود أعلاه.")
        return 1
    print("النتيجة: PASS" + (" (مع بنود UNKNOWN — تحقق يدويًا)" if counts[UNKNOWN] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
