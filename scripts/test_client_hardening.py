"""اختبارات المرحلة 4 (Client Hardening) — محلية معزولة بالكامل.

لا شبكة، لا Supabase client، لا Gmail/Gemini، لا قراءة أو تعديل لقيم .env الحقيقي
(يُفحص hash بايتاته فقط للتأكد من عدم تغيره — دون عرض المحتوى).
"""
from __future__ import annotations

import hashlib
import io
import contextlib
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import auth_client  # noqa: E402
import rbac  # noqa: E402
import runtime_security  # noqa: E402
from runtime_security import validate_runtime_security_config  # noqa: E402
import client_preflight  # noqa: E402


def _validate(**overrides):
    base = dict(app_env="production", auth_provider="supabase",
                supabase_url="https://client.supabase.co",
                supabase_publishable_key="sb_publishable_test",
                supabase_anon_key="", debug_dashboard="false",
                dashboard_username="", dashboard_password="")
    base.update(overrides)
    return validate_runtime_security_config(**base)


PROD_SETTINGS_LEGACY = auth_client.AuthSettings(
    provider="legacy", supabase_url="https://client.supabase.co",
    public_key="sb_publishable_test", legacy_username="dev-user",
    legacy_password="dev-pass", app_env="production")
DEV_SETTINGS_LEGACY = auth_client.AuthSettings(
    provider="legacy", supabase_url="https://client.supabase.co",
    public_key="sb_publishable_test", legacy_username="dev-user",
    legacy_password="dev-pass", app_env="development")

# قيمة سرية علامة — يجب ألا تظهر في أي مخرجات preflight
SECRET_MARKER = "MARKER-service-role-secret-9f3a7c"
ANON_JWT = "e30.eyJyb2xlIjoiYW5vbiJ9.signature"
SERVICE_ROLE_JWT = "e30.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.signature"

MOCK_ENV_PROD_OK = {
    "APP_ENV": "production", "AUTH_PROVIDER": "supabase",
    "SUPABASE_URL": "https://client.supabase.co",
    "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
    "DEBUG_DASHBOARD": "false",
}
MOCK_ENV_PROD_BAD = {
    "APP_ENV": "production", "AUTH_PROVIDER": "legacy",
    "SUPABASE_URL": "", "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "DEBUG_DASHBOARD": "true",
    "DASHBOARD_USERNAME": "u", "DASHBOARD_PASSWORD": SECRET_MARKER,
}
MOCK_ENV_DEV_OK = {
    "APP_ENV": "development", "AUTH_PROVIDER": "supabase",
    "SUPABASE_URL": "https://client.supabase.co",
    "SUPABASE_SERVICE_KEY": SECRET_MARKER,
    "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
    "DEBUG_DASHBOARD": "false",
}


def _run_preflight_output(env_values: dict, production: bool) -> tuple[list, str]:
    checks = client_preflight.run_checks(ROOT, env_values, production=production)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        for status, name, note in checks:
            print(f"[{status}] {name}" + (f" — {note}" if note else ""))
    return checks, buffer.getvalue()


def _git_ignored(path: str) -> bool:
    result = subprocess.run(["git", "check-ignore", path], cwd=str(ROOT),
                            capture_output=True, text=True, timeout=30)
    return result.returncode == 0


class RuntimeSecurityTests(unittest.TestCase):
    def test_01_production_rejects_legacy(self):
        report = _validate(auth_provider="legacy")
        self.assertFalse(report["ok"])
        self.assertIn("AUTH_PROVIDER_LEGACY_FORBIDDEN", report["errors"])

    def test_02_production_accepts_valid_supabase(self):
        self.assertTrue(_validate()["ok"])

    def test_03_production_rejects_missing_supabase_url(self):
        report = _validate(supabase_url="")
        self.assertIn("SUPABASE_URL_MISSING", report["errors"])
        report2 = _validate(supabase_url="https://YOUR-PROJECT.supabase.co")
        self.assertIn("SUPABASE_URL_MISSING", report2["errors"])

    def test_04_production_rejects_missing_public_key(self):
        report = _validate(supabase_publishable_key="", supabase_anon_key="")
        self.assertIn("SUPABASE_PUBLIC_KEY_MISSING", report["errors"])
        # anon وحده يكفي
        self.assertTrue(_validate(supabase_publishable_key="",
                                  supabase_anon_key=ANON_JWT)["ok"])

    def test_04b_production_rejects_privileged_key_in_public_slot(self):
        for value in ("sb_secret_test_only", SERVICE_ROLE_JWT):
            with self.subTest(kind=runtime_security.classify_supabase_client_key(value)):
                report = _validate(supabase_publishable_key=value)
                self.assertFalse(report["ok"])
                self.assertIn("SUPABASE_PUBLIC_KEY_PRIVILEGED", report["errors"])
                self.assertNotIn(value, repr(report))

    def test_04c_production_rejects_unrecognized_public_key(self):
        value = "not-a-public-key"
        report = _validate(supabase_publishable_key=value)
        self.assertIn("SUPABASE_PUBLIC_KEY_UNRECOGNIZED", report["errors"])
        self.assertNotIn(value, repr(report))

    def test_04d_auth_boundary_rejects_service_role_key(self):
        settings = auth_client.AuthSettings(
            provider="supabase", supabase_url="https://client.supabase.co",
            public_key=SERVICE_ROLE_JWT, legacy_username="", legacy_password="",
            app_env="production")
        status = auth_client.auth_config_status(settings)
        self.assertFalse(status["ok"])
        self.assertEqual(status["error_code"], "SUPABASE_PUBLIC_KEY_PRIVILEGED")
        self.assertNotIn(SERVICE_ROLE_JWT, repr(status))

    def test_05_production_rejects_debug_dashboard(self):
        report = _validate(debug_dashboard="true")
        self.assertIn("DEBUG_DASHBOARD_ENABLED", report["errors"])
        self.assertIn("DEBUG_DASHBOARD_ENABLED", _validate(debug_dashboard=True)["errors"])

    def test_06_production_fails_on_legacy_credentials(self):
        report = _validate(dashboard_username="someone")
        self.assertFalse(report["ok"])
        self.assertIn("LEGACY_CREDENTIALS_PRESENT", report["errors"])
        report2 = _validate(dashboard_password="p")
        self.assertIn("LEGACY_CREDENTIALS_PRESENT", report2["errors"])

    def test_07_development_allows_legacy(self):
        report = _validate(app_env="development", auth_provider="legacy",
                           dashboard_username="dev", dashboard_password="dev")
        self.assertTrue(report["ok"])

    def test_08_test_environment_works(self):
        self.assertTrue(_validate(app_env="test")["ok"])
        self.assertTrue(_validate(app_env="test", auth_provider="legacy",
                                  dashboard_username="d", dashboard_password="d")["ok"])

    def test_09_invalid_app_env_rejected(self):
        report = _validate(app_env="staging")
        self.assertFalse(report["ok"])
        self.assertEqual(report["errors"], ["APP_ENV_INVALID"])

    def test_10_rbac_matrix_unchanged_by_hardening(self):
        self.assertTrue(rbac.has_permission("owner", rbac.PULL_GMAIL))
        self.assertTrue(rbac.has_permission("recruiter", rbac.EXPORT_EXCEL))
        self.assertFalse(rbac.has_permission("viewer", rbac.UPLOAD_CV))
        self.assertFalse(rbac.has_permission("viewer", rbac.VIEW_EMAIL_LOGS))
        self.assertIsNone(rbac.effective_role(
            authenticated=True, provider="supabase", role="viewer",
            profile_status="profile_error", is_active=True))


class SchemaResetProtectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reset_sql = (ROOT / "schema_reset.sql").read_text(encoding="utf-8")
        cls.unsafe_sql = (ROOT / "archive" / "development"
                          / "schema_reset_unsafe.sql").read_text(encoding="utf-8")

    def test_11_main_reset_has_no_drop_table(self):
        self.assertNotIn("drop table", self.reset_sql.lower())

    def test_12_main_reset_has_no_drop_schema(self):
        self.assertNotIn("drop schema", self.reset_sql.lower())

    def test_13_main_reset_actively_blocks(self):
        self.assertIn("raise exception", self.reset_sql.lower())
        self.assertIn("Destructive reset is disabled", self.reset_sql)

    def test_14_archive_has_development_only_warning(self):
        self.assertIn("DEVELOPMENT ONLY", self.unsafe_sql)
        self.assertIn("NEVER RUN ON CLIENT OR PRODUCTION DATABASE", self.unsafe_sql)

    def test_15_archive_has_destructive_warning(self):
        self.assertIn("DESTRUCTIVE", self.unsafe_sql)
        self.assertIn("drop table", self.unsafe_sql.lower())  # الأرشيف هو المدمر فعلاً


class SchemaCurrentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = ROOT / "schema_current.sql"
        cls.sql = cls.path.read_text(encoding="utf-8")
        cls.lower = cls.sql.lower()

    def test_16_schema_current_exists(self):
        self.assertTrue(self.path.exists())

    def test_17_no_demo_seed(self):
        self.assertNotIn("محاسب عام", self.sql)
        self.assertNotIn("insert into jobs", self.lower)
        self.assertNotIn("insert into job_requirements", self.lower)
        self.assertNotIn("insert into candidates", self.lower)

    def test_18_contains_profiles(self):
        self.assertIn("create table public.profiles", self.lower)
        self.assertIn("references auth.users(id)", self.lower)
        self.assertIn("profiles_role_check", self.lower)

    def test_19_contains_rls(self):
        self.assertIn("alter table public.profiles enable row level security",
                      self.lower)
        for table in ("candidates", "resumes", "jobs", "email_logs",
                      "candidate_job_matches", "processing_logs"):
            self.assertIn(f"alter table {table} enable row level security",
                          self.lower, table)

    def test_20_contains_profiles_select_own_policy(self):
        self.assertIn("create policy profiles_select_own", self.lower)
        self.assertIn("auth.uid()", self.lower)

    def test_21_contains_jobs_description(self):
        self.assertIn("description text", self.lower)

    def test_22_contains_maximum_years_experience(self):
        self.assertIn("maximum_years_experience", self.lower)

    def test_23_no_drop_table(self):
        self.assertNotIn("drop table", self.lower)
        self.assertNotIn("drop schema", self.lower)


class ArtifactsTests(unittest.TestCase):
    def test_24_migrations_guide_exists(self):
        guide = (ROOT / "MIGRATIONS-GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("schema_current.sql", guide)
        self.assertIn("add_auth_profiles", guide)

    def test_25_requirements_lock_exists(self):
        self.assertTrue((ROOT / "requirements.lock").exists())

    def test_26_lock_has_no_file_urls(self):
        lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
        self.assertNotIn("file://", lock)

    def test_27_lock_has_no_local_windows_paths(self):
        lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
        self.assertNotIn("C:\\Users", lock)
        self.assertNotIn("c:\\users", lock.lower())

    def test_28_lock_has_no_editable_installs(self):
        lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
        for line in lock.splitlines():
            self.assertFalse(line.strip().startswith("-e "), line)
        self.assertNotIn(" @ ", lock)


class GitIgnoreTests(unittest.TestCase):
    def test_29_env_ignored(self):
        self.assertTrue(_git_ignored(".env"))

    def test_30_token_ignored(self):
        self.assertTrue(_git_ignored("token.json"))

    def test_31_credentials_ignored(self):
        self.assertTrue(_git_ignored("credentials.json"))

    def test_32_venv_ignored(self):
        self.assertTrue(_git_ignored("venv"))
        self.assertTrue(_git_ignored("venv_broken"))


class PreflightTests(unittest.TestCase):
    def test_33_preflight_prints_no_secret_values(self):
        for env, prod in ((MOCK_ENV_PROD_OK, True), (MOCK_ENV_PROD_BAD, True),
                          (MOCK_ENV_DEV_OK, False)):
            _checks, output = _run_preflight_output(env, production=prod)
            self.assertNotIn(SECRET_MARKER, output)
            self.assertNotIn("sb_publishable_test", output)

    def test_34_unsafe_production_returns_fail(self):
        checks, _output = _run_preflight_output(MOCK_ENV_PROD_BAD, production=True)
        statuses = {status for status, _n, _note in checks}
        self.assertIn("FAIL", statuses)
        fail_notes = " ".join(note for s, _n, note in checks if s == "FAIL")
        self.assertIn("AUTH_PROVIDER_LEGACY_FORBIDDEN", fail_notes)
        self.assertIn("LEGACY_CREDENTIALS_PRESENT", fail_notes)

    def test_35_healthy_development_has_no_env_rule_fail(self):
        checks, _output = _run_preflight_output(MOCK_ENV_DEV_OK, production=False)
        env_rule_fails = [name for status, name, _note in checks
                          if status == "FAIL" and "قاعدة أمان" in name]
        self.assertEqual(env_rule_fails, [])

    def test_36_deployment_guide_exists(self):
        guide = (ROOT / "CLIENT-DEPLOYMENT-GUIDE.md").read_text(encoding="utf-8")
        self.assertIn("APP_ENV=production", guide)
        self.assertIn("requirements.lock", guide)

    def test_37_checklist_exists(self):
        checklist = (ROOT / "CLIENT-HARDENING-CHECKLIST.md").read_text(encoding="utf-8")
        self.assertIn("- [ ]", checklist)
        self.assertIn("AUTH_PROVIDER=supabase", checklist)

    def test_38_preflight_never_creates_supabase_client(self):
        source = (ROOT / "scripts" / "client_preflight.py").read_text(encoding="utf-8")
        self.assertNotIn("create_client", source)
        self.assertNotIn("import storage", source)
        self.assertNotIn("from supabase", source)

    def test_39_preflight_never_imports_gmail(self):
        source = (ROOT / "scripts" / "client_preflight.py").read_text(encoding="utf-8")
        self.assertNotIn("gmail_client", source)
        self.assertNotIn("import pipeline", source)
        for mod in ("gmail_client", "pipeline"):
            self.assertNotIn(mod, sys.modules)

    def test_40_preflight_never_imports_gemini(self):
        source = (ROOT / "scripts" / "client_preflight.py").read_text(encoding="utf-8")
        self.assertNotIn("ai_parser", source)
        self.assertNotIn("google", source)
        for mod in ("ai_parser", "google", "google.genai", "anthropic"):
            self.assertNotIn(mod, sys.modules)


class AuthLegacyPolicyTests(unittest.TestCase):
    def test_41_legacy_still_available_for_development(self):
        status = auth_client.auth_config_status(DEV_SETTINGS_LEGACY)
        self.assertTrue(status["ok"])
        state: dict = {}
        result = auth_client.sign_in("dev-user", "dev-pass", state,
                                     settings=DEV_SETTINGS_LEGACY, now=1000.0)
        self.assertTrue(result["ok"])
        self.assertEqual(state.get("auth_role"), "owner")

    def test_42_legacy_forbidden_in_production(self):
        status = auth_client.auth_config_status(PROD_SETTINGS_LEGACY)
        self.assertFalse(status["ok"])
        self.assertEqual(status["error_code"], "AUTH_PROVIDER_LEGACY_FORBIDDEN")
        state: dict = {}
        result = auth_client.sign_in("dev-user", "dev-pass", state,
                                     settings=PROD_SETTINGS_LEGACY, now=1000.0)
        self.assertFalse(result["ok"])
        self.assertFalse(state.get("authenticated"))
        restore = auth_client.restore_session(
            {"authenticated": True, "auth_session_version": 2,
             "auth_session_provider": "legacy", "auth_role": "owner",
             "auth_profile_status": "legacy", "auth_is_active": True},
            settings=PROD_SETTINGS_LEGACY)
        self.assertFalse(restore["ok"])


class StreamlitConfigTests(unittest.TestCase):
    def test_43_max_upload_size_is_15(self):
        content = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
        self.assertIn("maxUploadSize = 15", content)


class SecretsHygieneTests(unittest.TestCase):
    def test_44_service_role_marker_absent_from_all_reports(self):
        # نفس فحص 33 لكن على production الصالح الذي يحمل SECRET_MARKER كمفتاح service
        _checks, output = _run_preflight_output(MOCK_ENV_PROD_OK, production=True)
        self.assertNotIn(SECRET_MARKER, output)

    def test_45_real_env_file_unchanged_by_suite(self):
        env_path = ROOT / ".env"
        if not env_path.exists():
            self.skipTest(".env غير موجود في هذه البيئة")
        digest_before = hashlib.sha256(env_path.read_bytes()).hexdigest()
        # إعادة تشغيل كل مسارات preflight بالبيئات الوهمية لا يجب أن تلمس .env
        _run_preflight_output(MOCK_ENV_PROD_BAD, production=True)
        _run_preflight_output(MOCK_ENV_DEV_OK, production=False)
        digest_after = hashlib.sha256(env_path.read_bytes()).hexdigest()
        self.assertEqual(digest_before, digest_after)


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    unittest.main(verbosity=1)
