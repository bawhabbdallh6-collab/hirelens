"""اختبارات المرحلة 5 (Production Validation) — محلية معزولة بالكامل.

لا شبكة، لا Supabase، لا Gmail/Gemini، لا تشغيل Streamlit أو watcher،
ولا أي تعديل على .env الحقيقي (يُتحقق من hash بايتاته دون عرضها).
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import rbac  # noqa: E402
from runtime_security import validate_runtime_security_config  # noqa: E402
import production_readiness_check as readiness  # noqa: E402
import local_health_check as health  # noqa: E402

SECRET_MARKER = "MARKER-prod-secret-4e81b2c9"

MOCK_PROD_OK = {
    "APP_ENV": "production", "AUTH_PROVIDER": "supabase",
    "SUPABASE_URL": "https://client.supabase.co",
    "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_mock",
    "DEBUG_DASHBOARD": "false",
}
MOCK_PROD_BAD = {
    "APP_ENV": "production", "AUTH_PROVIDER": "legacy",
    "SUPABASE_URL": "", "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "DEBUG_DASHBOARD": "true",
    "DASHBOARD_USERNAME": "u", "DASHBOARD_PASSWORD": SECRET_MARKER,
}
MOCK_DEV_OK = {
    "APP_ENV": "development", "AUTH_PROVIDER": "supabase",
    "SUPABASE_URL": "https://client.supabase.co",
    "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_mock",
    "DEBUG_DASHBOARD": "false",
}

NEW_PS_SCRIPTS = [
    "scripts/start_dashboard.ps1", "scripts/stop_dashboard.ps1",
    "scripts/start_watcher.ps1", "scripts/stop_watcher.ps1",
]
NEW_PY_SCRIPTS = [
    "scripts/production_readiness_check.py", "scripts/local_health_check.py",
    "scripts/test_production_validation.py",
]
NEW_DOCS = [
    "PRODUCTION-OPERATIONS-RUNBOOK.md",
    "PRODUCTION-VALIDATION-CHECKLIST.md",
    "MULTITENANT-MIGRATION-GUIDE.md",
    "TENANT-SECURITY-CHECKLIST.md",
]

_ENV_HASH_BEFORE = (hashlib.sha256((ROOT / ".env").read_bytes()).hexdigest()
                    if (ROOT / ".env").exists() else None)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _render(checks: list) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        for status, name, note in checks:
            print(f"[{status}] {name}" + (f" — {note}" if note else ""))
    return buffer.getvalue()


class ReadinessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # تشغيل واحد لكل بيئة — يعاد استخدامه عبر الاختبارات (compileall داخله)
        cls.ok_checks = readiness.run_readiness(ROOT, MOCK_PROD_OK, production=True)
        cls.ok_output = _render(cls.ok_checks)
        cls.bad_checks = readiness.run_readiness(ROOT, MOCK_PROD_BAD, production=True)
        cls.bad_output = _render(cls.bad_checks)

    def test_01_readiness_script_exists(self):
        self.assertTrue((ROOT / "scripts" / "production_readiness_check.py").exists())

    def test_02_readiness_has_no_external_connections(self):
        source = _read("scripts/production_readiness_check.py")
        for banned in ("create_client", "requests.", "urlopen", "http.client",
                       "gmail_client", "import pipeline", "ai_parser",
                       "google.genai", "anthropic"):
            self.assertNotIn(banned, source, banned)

    def test_03_readiness_prints_no_secret_marker(self):
        self.assertNotIn(SECRET_MARKER, self.ok_output)
        self.assertNotIn(SECRET_MARKER, self.bad_output)
        self.assertNotIn("sb_publishable_mock", self.ok_output)

    def test_04_unsafe_production_returns_fail(self):
        fails = [name for status, name, _ in self.bad_checks if status == "FAIL"]
        self.assertTrue(fails)
        notes = " ".join(note for s, _n, note in self.bad_checks if s == "FAIL")
        self.assertIn("AUTH_PROVIDER_LEGACY_FORBIDDEN", notes)

    def test_05_healthy_mock_production_passes(self):
        fails = [(name, note) for status, name, note in self.ok_checks
                 if status == "FAIL"]
        self.assertEqual(fails, [])

    def test_38_readiness_checks_requirements_lock(self):
        names = " ".join(name for _s, name, _n in self.ok_checks)
        self.assertIn("requirements.lock", names)

    def test_39_readiness_checks_git_secrets(self):
        source = _read("scripts/production_readiness_check.py")
        self.assertIn("ls-files", source)
        names = " ".join(name for _s, name, _n in self.ok_checks)
        self.assertIn("لا أسرار متتبعة", names)

    def test_40_readiness_checks_reset_guard(self):
        source = _read("scripts/production_readiness_check.py")
        self.assertIn("Destructive reset is disabled", source)
        names = " ".join(name for _s, name, _n in self.ok_checks)
        self.assertIn("درع schema_reset", names)


class StartStopScriptTests(unittest.TestCase):
    def test_06_start_dashboard_uses_relative_root(self):
        source = _read("scripts/start_dashboard.ps1")
        self.assertIn("$PSScriptRoot", source)
        self.assertNotIn("C:\\Users", source)

    def test_07_start_dashboard_binds_localhost_only(self):
        source = _read("scripts/start_dashboard.ps1")
        self.assertNotIn("0.0.0.0", source)
        self.assertIn("127.0.0.1", source)

    def test_08_start_dashboard_runs_preflight(self):
        source = _read("scripts/start_dashboard.ps1")
        self.assertIn("client_preflight.py", source)
        self.assertIn("--production", source)

    def test_09_start_dashboard_prevents_second_instance(self):
        source = _read("scripts/start_dashboard.ps1")
        self.assertIn("dashboard.pid", source)
        self.assertIn("already running", source)

    def test_10_stop_dashboard_verifies_pid_identity(self):
        source = _read("scripts/stop_dashboard.ps1")
        self.assertIn("Get-CimInstance", source)
        self.assertIn("CommandLine", source)

    def test_11_stop_dashboard_never_kills_foreign_process(self):
        source = _read("scripts/stop_dashboard.ps1")
        self.assertIn("streamlit", source)
        # الإيقاف مشروط بمطابقة سطر الأوامر — وإلا حذف ملف PID فقط
        self.assertIn("لن تُوقف العملية", source)

    def test_12_watch_gmail_does_not_run_on_import(self):
        source = (ROOT / "scripts" / "watch_gmail.py").read_text(encoding="utf-8")
        self.assertIn('if __name__ ==', source)

    def test_13_watcher_uses_separate_pid_file(self):
        start = _read("scripts/start_watcher.ps1")
        stop = _read("scripts/stop_watcher.ps1")
        self.assertIn("watcher.pid", start)
        self.assertIn("watcher.pid", stop)
        self.assertNotIn("dashboard.pid", start)

    def test_14_watcher_runs_preflight(self):
        self.assertIn("client_preflight.py", _read("scripts/start_watcher.ps1"))

    def test_34_pid_files_inside_runtime(self):
        for rel in NEW_PS_SCRIPTS:
            source = _read(rel)
            if ".pid" in source:
                self.assertIn(".runtime", source, rel)

    def test_35_logs_inside_runtime_logs(self):
        for rel in ("scripts/start_dashboard.ps1", "scripts/start_watcher.ps1"):
            source = _read(rel)
            self.assertIn("logs", source, rel)
            self.assertIn(".runtime", source, rel)

    def test_36_stop_scripts_safe_without_pid(self):
        for rel in ("scripts/stop_dashboard.ps1", "scripts/stop_watcher.ps1"):
            source = _read(rel)
            self.assertIn("Test-Path", source, rel)
            self.assertIn("exit 0", source, rel)

    def test_37_scripts_use_error_handling(self):
        for rel in NEW_PS_SCRIPTS:
            self.assertIn("$ErrorActionPreference = 'Stop'", _read(rel), rel)


class HealthCheckTests(unittest.TestCase):
    def test_15_health_has_no_external_connections(self):
        source = _read("scripts/local_health_check.py")
        for banned in ("create_client", "requests.", "urlopen", "supabase.co",
                       "googleapis", "gmail_client", "ai_parser"):
            self.assertNotIn(banned, source, banned)
        self.assertIn("127.0.0.1", source)  # الاتصال الوحيد: منفذ محلي

    def test_16_health_prints_no_env_values(self):
        checks = health.run_health(ROOT, MOCK_PROD_OK, port=1)  # منفذ ميت مقصود
        output = _render(checks)
        self.assertNotIn(SECRET_MARKER, output)
        self.assertNotIn("sb_publishable_mock", output)

    def test_17_health_handles_missing_pid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = health.run_health(Path(tmp), MOCK_DEV_OK, port=1)
        names = " ".join(f"{s}:{n}" for s, n, _ in checks)
        self.assertIn("عملية الداشبورد", names)
        # غياب الملف لا يسبب FAIL لبند العملية
        proc_checks = [s for s, n, _ in checks if n == "عملية الداشبورد"]
        self.assertNotIn("FAIL", proc_checks)

    def test_18_health_handles_stale_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime = Path(tmp) / ".runtime"
            runtime.mkdir()
            (runtime / "dashboard.pid").write_text("4194000", encoding="ascii")
            checks = health.run_health(Path(tmp), MOCK_DEV_OK, port=1)
        stale = [(s, n, note) for s, n, note in checks
                 if n == "عملية الداشبورد"]
        self.assertTrue(stale)
        self.assertIn(stale[0][0], ("WARN", "UNKNOWN"))

    def test_32_no_streamlit_started_by_imports(self):
        # استيراد وحدات المرحلة لا يشغّل streamlit — لا 'streamlit run' في مصادرها
        for rel in NEW_PY_SCRIPTS[:2]:
            self.assertNotIn("streamlit run", _read(rel), rel)

    def test_33_no_watcher_started_by_suite(self):
        from ingestion_lock import FileLock, WATCHER_LOCK_PATH
        probe = FileLock(WATCHER_LOCK_PATH)
        state = probe.acquire()
        if state == "acquired":
            probe.release()
        self.assertIn(state, ("acquired",),
                      "قفل الـ watcher محجوز — عملية watcher انطلقت أثناء الاختبارات؟")


class DocsTests(unittest.TestCase):
    def test_19_runbook_exists(self):
        self.assertTrue((ROOT / "PRODUCTION-OPERATIONS-RUNBOOK.md").exists())

    def test_20_validation_checklist_exists(self):
        checklist = _read("PRODUCTION-VALIDATION-CHECKLIST.md")
        self.assertIn("- [ ]", checklist)
        self.assertIn("Sign-off", checklist)

    def test_21_runbook_has_backup(self):
        self.assertIn("Backup", _read("PRODUCTION-OPERATIONS-RUNBOOK.md"))

    def test_22_runbook_has_restore(self):
        self.assertIn("Restore", _read("PRODUCTION-OPERATIONS-RUNBOOK.md"))

    def test_23_runbook_has_rollback(self):
        self.assertIn("Rollback", _read("PRODUCTION-OPERATIONS-RUNBOOK.md"))

    def test_24_runbook_forbids_schema_reset(self):
        runbook = _read("PRODUCTION-OPERATIONS-RUNBOOK.md")
        self.assertIn("schema_reset", runbook)
        self.assertIn("لا تشغّل", runbook)


class HygieneTests(unittest.TestCase):
    def test_25_no_secrets_in_new_files(self):
        import re
        jwt_like = re.compile(r"eyJ[A-Za-z0-9_-]{20,}")
        secret_prefix = "sb_" + "secret"  # مجمعة حتى لا تفشل على مصدر الفحوص نفسها
        for rel in NEW_PS_SCRIPTS + NEW_PY_SCRIPTS + NEW_DOCS:
            text = _read(rel)
            self.assertIsNone(jwt_like.search(text), rel)
            self.assertNotIn(secret_prefix, text, rel)

    def test_26_no_user_paths_in_new_scripts(self):
        for rel in NEW_PS_SCRIPTS + NEW_PY_SCRIPTS:
            self.assertNotIn("C:\\Users", _read(rel), rel)

    def test_27_no_service_role_value_in_docs(self):
        import re
        jwt_like = re.compile(r"eyJ[A-Za-z0-9_-]{20,}")
        for md in sorted(ROOT.glob("*.md")):
            self.assertIsNone(
                jwt_like.search(md.read_text(encoding="utf-8", errors="replace")),
                md.name)

    def test_28_production_blocks_legacy(self):
        report = validate_runtime_security_config(
            app_env="production", auth_provider="legacy",
            supabase_url="https://client.supabase.co",
            supabase_publishable_key="k", supabase_anon_key="",
            debug_dashboard="false", dashboard_username="", dashboard_password="")
        self.assertIn("AUTH_PROVIDER_LEGACY_FORBIDDEN", report["errors"])

    def test_29_rbac_extended_for_tenant_security(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.PULL_GMAIL))
        self.assertFalse(rbac.has_permission("viewer", rbac.EXPORT_EXCEL))
        self.assertTrue(rbac.has_permission("viewer", rbac.VIEW_SECURITY_SETTINGS))
        self.assertTrue(rbac.has_permission("owner", rbac.MANAGE_MEMBERS))
        self.assertTrue(rbac.has_permission("admin", rbac.MANAGE_MEMBERS))
        self.assertFalse(rbac.has_permission("recruiter", rbac.MANAGE_MEMBERS))
        self.assertEqual(len(rbac.ALL_PERMISSIONS), 20)

    def test_30_schema_current_untouched(self):
        porcelain = subprocess.run(
            ["git", "status", "--porcelain", "--", "schema_current.sql"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=30).stdout.strip()
        self.assertEqual(porcelain, "")

    def test_31_real_env_unchanged(self):
        if _ENV_HASH_BEFORE is None:
            self.skipTest(".env غير موجود")
        digest_now = hashlib.sha256((ROOT / ".env").read_bytes()).hexdigest()
        self.assertEqual(_ENV_HASH_BEFORE, digest_now)


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    unittest.main(verbosity=1)
