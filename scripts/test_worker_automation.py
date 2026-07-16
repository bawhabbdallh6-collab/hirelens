"""Offline tests proving onboarding automation actually runs unattended.

In-memory fakes only — no Supabase, no Google, no Edge deployment, no ``.env``
values are used. The refresh-token value used here is a marker that must never
surface in any output, state, exception, or recorded call.
"""
from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

_previous_config = sys.modules.get("config")
_fake_config = ModuleType("config")
_fake_config.SUPABASE_URL = "https://unit.test"
_fake_config.SUPABASE_SERVICE_KEY = "service-test"
_fake_config.ONBOARDING_WORKER_SECRET = "W" * 48
_fake_config.GOOGLE_OAUTH_CLIENT_ID = "client-id.apps.googleusercontent.com"
_fake_config.GOOGLE_OAUTH_CLIENT_SECRET = "client-secret-test"
_fake_config.ONBOARDING_DISPATCH_INTERVAL_SECONDS = 60
_fake_config.IS_DASHBOARD_PROCESS = False
sys.modules["config"] = _fake_config

import onboarding_workers as workers  # noqa: E402
import provisioning  # noqa: E402

if _previous_config is not None:
    sys.modules["config"] = _previous_config
else:
    sys.modules.pop("config", None)

ORG_A = "11111111-1111-4111-8111-111111111111"
JOB_1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
INTEGRATION_1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
REFRESH_MARKER = "MARKER-refresh-token-3f9d1c77aa"


class _FakeHttpResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeEdgeTransport:
    """يحاكي دوال Edge: provision-customer يلتقط من طابور مشترك skip-locked."""

    def __init__(self, provisioning_queue=None, notification_result=None):
        self.queue = list(provisioning_queue or [])
        self.notification_result = notification_result or {
            "status": "none", "sent": 0}
        self.calls = []

    def __call__(self, *, method, url, json=None, data=None, headers=None,
                 timeout=None):
        self.calls.append({"url": url, "json": json, "headers": dict(headers or {})})
        name = url.rsplit("/", 1)[-1]
        if name == "provision-customer":
            if self.queue:
                job = self.queue.pop(0)  # القفل الذري يسلم المهمة مرة واحدة
                return _FakeHttpResponse(200, {"status": "waiting_integration",
                                               "job_id": job})
            return _FakeHttpResponse(200, {"status": "none"})
        if name == "notification-worker":
            return _FakeHttpResponse(200, dict(self.notification_result))
        return _FakeHttpResponse(404, {})


class _FakeServiceClient:
    """rpc() قابل للبرمجة مع تسجيل كامل للنداءات."""

    def __init__(self, handlers):
        self.handlers = handlers
        self.calls = []

    def rpc(self, name, params):
        self.calls.append((name, dict(params)))
        handler = self.handlers.get(name)
        result = handler(params) if callable(handler) else handler

        class _Rpc:
            def __init__(self, data):
                self.data = data

            def execute(self):
                return self

        if isinstance(result, Exception):
            raise result
        return _Rpc(result)


def _invoker(transport):
    return workers.EdgeWorkerInvoker(
        base_url="https://unit.test", worker_secret="W" * 48,
        transport=transport)


# =====================================================================
# 1) الدفع → التجهيز يبدأ تلقائيًا، والتكرار لا ينشئ مؤسستين
# =====================================================================
class AutomaticProvisioningTests(unittest.TestCase):
    def test_01_provisioning_starts_automatically_after_payment(self):
        """بعد الدفع تُحضَّر مهمة (reconcile) ثم يستهلكها المُرسل تلقائيًا."""
        service = _FakeServiceClient({
            "hirelens_reconcile_onboarding_jobs": {
                "status": "ok", "prepared_missing_jobs": 1,
                "released_provisioning_jobs": 0,
                "released_notifications": 0, "released_sync_jobs": 0},
            "hirelens_claim_integration_sync_job": {"status": "none"},
        })
        transport = _FakeEdgeTransport(provisioning_queue=[JOB_1])
        runtime = workers.OnboardingWorkerRuntime(
            service_client=service, invoker=_invoker(transport))
        summary = runtime.run_cycle()
        self.assertEqual(summary["reconcile"]["prepared_missing_jobs"], 1)
        self.assertEqual(summary["provisioning"]["processed"], 1)
        provision_calls = [c for c in transport.calls
                           if c["url"].endswith("provision-customer")]
        self.assertEqual(len(provision_calls), 2)  # مهمة + none للتوقف

    def test_02_duplicate_dispatcher_cycle_processes_nothing_twice(self):
        service = _FakeServiceClient({
            "hirelens_reconcile_onboarding_jobs": {
                "status": "ok", "prepared_missing_jobs": 0,
                "released_provisioning_jobs": 0,
                "released_notifications": 0, "released_sync_jobs": 0},
            "hirelens_claim_integration_sync_job": {"status": "none"},
        })
        transport = _FakeEdgeTransport(provisioning_queue=[JOB_1])
        runtime = workers.OnboardingWorkerRuntime(
            service_client=service, invoker=_invoker(transport))
        first = runtime.run_cycle()
        second = runtime.run_cycle()   # dispatcher مكرر
        self.assertEqual(first["provisioning"]["processed"], 1)
        self.assertEqual(second["provisioning"]["processed"], 0)

    def test_03_concurrent_dispatchers_never_take_same_job(self):
        """طابور مشترك واحد (يحاكي SKIP LOCKED): مهمة واحدة لا تُعالج مرتين."""
        shared = _FakeEdgeTransport(provisioning_queue=[JOB_1])
        dispatcher_a = workers.ProvisioningDispatcher(_invoker(shared))
        dispatcher_b = workers.ProvisioningDispatcher(_invoker(shared))
        result_a = dispatcher_a.run()
        result_b = dispatcher_b.run()
        self.assertEqual(result_a["processed"] + result_b["processed"], 1)

    def test_04_worker_error_stops_drain_without_crash(self):
        class _FailingTransport(_FakeEdgeTransport):
            def __call__(self, **kwargs):
                return _FakeHttpResponse(503, {})

        dispatcher = workers.ProvisioningDispatcher(
            _invoker(_FailingTransport()))
        result = dispatcher.run()
        self.assertEqual(result["processed"], 0)
        self.assertTrue(result["last_status"].startswith("worker_error"))


# =====================================================================
# 2) استعادة المهام العالقة (المصالحة)
# =====================================================================
class ReconciliationTests(unittest.TestCase):
    def test_05_stale_lock_rule_matches_sql_ttl(self):
        now = datetime(2026, 7, 16, 12, 0, tzinfo=timezone.utc)
        fresh = (now - timedelta(minutes=5)).isoformat()
        stale = (now - timedelta(minutes=11)).isoformat()
        self.assertFalse(workers.lease_expired(fresh, now=now))
        self.assertTrue(workers.lease_expired(stale, now=now))
        self.assertFalse(workers.lease_expired(None, now=now))
        self.assertTrue(workers.lease_expired("not-a-date", now=now))

    def test_06_stuck_job_recovered_then_dispatched(self):
        """قفل منتهٍ: المصالحة تحرره ثم يلتقطه المُرسل في الدورة نفسها."""
        released = {"count": 1}

        def reconcile(_params):
            count = released.pop("count", 0)
            return {"status": "ok", "prepared_missing_jobs": 0,
                    "released_provisioning_jobs": count,
                    "released_notifications": 0, "released_sync_jobs": 0}

        service = _FakeServiceClient({
            "hirelens_reconcile_onboarding_jobs": reconcile,
            "hirelens_claim_integration_sync_job": {"status": "none"},
        })
        transport = _FakeEdgeTransport(provisioning_queue=[JOB_1])
        runtime = workers.OnboardingWorkerRuntime(
            service_client=service, invoker=_invoker(transport))
        summary = runtime.run_cycle()
        self.assertEqual(summary["reconcile"]["released_provisioning_jobs"], 1)
        self.assertEqual(summary["provisioning"]["processed"], 1)

    def test_07_reconcile_failure_does_not_stop_dispatch(self):
        service = _FakeServiceClient({
            "hirelens_reconcile_onboarding_jobs": RuntimeError("db down"),
            "hirelens_claim_integration_sync_job": {"status": "none"},
        })
        transport = _FakeEdgeTransport(provisioning_queue=[JOB_1])
        runtime = workers.OnboardingWorkerRuntime(
            service_client=service, invoker=_invoker(transport))
        summary = runtime.run_cycle()
        self.assertEqual(summary["reconcile"]["error_code"],
                         "RECONCILE_RPC_FAILED")
        self.assertEqual(summary["provisioning"]["processed"], 1)


# =====================================================================
# 3) البريد لا يُرسل مرتين
# =====================================================================
class NotificationDedupeTests(unittest.TestCase):
    def test_08_notification_batch_reports_sent_once(self):
        transport = _FakeEdgeTransport(
            notification_result={"status": "none", "sent": 3})
        dispatcher = workers.NotificationDispatcher(_invoker(transport))
        first = dispatcher.run()
        transport.notification_result = {"status": "none", "sent": 0}
        second = dispatcher.run()   # إعادة النداء: dedupe/lease لا يعيد الإرسال
        self.assertEqual(first["processed"], 3)
        self.assertEqual(second["processed"], 0)

    def test_09_batch_size_is_bounded(self):
        transport = _FakeEdgeTransport()
        workers.NotificationDispatcher(_invoker(transport),
                                       batch_size=500).run()
        sent_body = [c["json"] for c in transport.calls
                     if c["url"].endswith("notification-worker")][0]
        self.assertLessEqual(sent_body["batch_size"], 50)


# =====================================================================
# 4) المزامنة التلقائية: تبدأ للتكامل المتصل وتُرفض للموقوف
# =====================================================================
class IntegrationSyncTests(unittest.TestCase):
    def _sync_handlers(self, *, claim_result, material_result=None):
        state = {"claimed": False}

        def claim(_params):
            if state["claimed"]:
                return {"status": "none"}
            state["claimed"] = True
            return claim_result

        return {
            "hirelens_claim_integration_sync_job": claim,
            "hirelens_integration_sync_material": material_result
                or {"status": "ok", "organization_id": ORG_A,
                    "integration_id": INTEGRATION_1,
                    "provider_email": "hr@client.example",
                    "historical_import_days": 30,
                    "secret_material": REFRESH_MARKER},
            "hirelens_complete_integration_sync_job": {"status": "completed"},
            "hirelens_fail_integration_sync_job": {"status": "failed"},
        }

    def test_10_initial_gmail_sync_starts_automatically(self):
        handlers = self._sync_handlers(claim_result={
            "status": "processing", "job_id": JOB_1,
            "organization_id": ORG_A, "integration_id": INTEGRATION_1})
        service = _FakeServiceClient(handlers)
        captured = {}

        def executor(**kwargs):
            captured.update(kwargs)
            return {"ok": True, "messages_found": 12}

        dispatcher = workers.SyncDispatcher(service, executor,
                                            worker_id="pysync-test")
        result = dispatcher.run()
        self.assertEqual(result["processed"], 1)
        self.assertEqual(captured["organization_id"], ORG_A)
        completed = [c for c in service.calls
                     if c[0] == "hirelens_complete_integration_sync_job"]
        self.assertEqual(len(completed), 1)

    def test_11_suspended_subscription_is_never_synced(self):
        """الحارس الحتمي: mailbox_sync_allowed + الالتقاط لا يسلم شيئًا."""
        self.assertFalse(provisioning.mailbox_sync_allowed(
            "suspended", integration_status="connected"))
        self.assertFalse(provisioning.mailbox_sync_allowed(
            "active", integration_status="revoked"))
        self.assertTrue(provisioning.mailbox_sync_allowed(
            "active", integration_status="connected"))

        executor_calls = []
        service = _FakeServiceClient({
            # claim RPC يفلتر suspended داخل SQL — يعيد none
            "hirelens_claim_integration_sync_job": {"status": "none"},
        })
        dispatcher = workers.SyncDispatcher(
            service, lambda **kwargs: executor_calls.append(kwargs) or
            {"ok": True}, worker_id="pysync-test")
        result = dispatcher.run()
        self.assertEqual(result["processed"], 0)
        self.assertEqual(executor_calls, [])

    def test_12_material_rejection_fails_job_safely(self):
        """التكامل فُصل بعد الالتقاط: فشل آمن دون استدعاء المنفذ."""
        handlers = self._sync_handlers(
            claim_result={"status": "processing", "job_id": JOB_1},
            material_result={"status": "rejected",
                             "error_code": "SYNC_NOT_ALLOWED"})
        service = _FakeServiceClient(handlers)
        executor_calls = []
        dispatcher = workers.SyncDispatcher(
            service, lambda **kwargs: executor_calls.append(kwargs) or
            {"ok": True}, worker_id="pysync-test")
        result = dispatcher.run()
        self.assertEqual(result["failed"], 1)
        self.assertEqual(executor_calls, [])
        failed = [c for c in service.calls
                  if c[0] == "hirelens_fail_integration_sync_job"]
        self.assertEqual(failed[0][1]["p_error_code"], "SYNC_NOT_ALLOWED")

    def test_13_executor_failure_marks_job_failed_not_completed(self):
        handlers = self._sync_handlers(claim_result={
            "status": "processing", "job_id": JOB_1})
        service = _FakeServiceClient(handlers)
        dispatcher = workers.SyncDispatcher(
            service, lambda **kwargs: {"ok": False,
                                       "error_code": "GMAIL_INVENTORY_FAILED"},
            worker_id="pysync-test")
        result = dispatcher.run()
        self.assertEqual(result["failed"], 1)
        self.assertFalse([c for c in service.calls
                          if c[0] == "hirelens_complete_integration_sync_job"])

    def test_14_refresh_token_never_leaks_from_sync_path(self):
        handlers = self._sync_handlers(claim_result={
            "status": "processing", "job_id": JOB_1})
        service = _FakeServiceClient(handlers)
        dispatcher = workers.SyncDispatcher(
            service, lambda **kwargs: {"ok": True}, worker_id="pysync-test")
        result = dispatcher.run()
        self.assertNotIn(REFRESH_MARKER, str(result))
        self.assertNotIn(REFRESH_MARKER, repr(dispatcher.__dict__))
        # نداءات إكمال/فشل المهمة لا تحمل المادة السرية
        for name, params in service.calls:
            if name != "hirelens_integration_sync_material":
                self.assertNotIn(REFRESH_MARKER, str(params), name)


# =====================================================================
# 5) منفذ Gmail الحقيقي (token refresh + جرد آمن) — transport وهمي
# =====================================================================
class GmailBootstrapExecutorTests(unittest.TestCase):
    def test_15_executor_refreshes_and_counts_without_leaking(self):
        calls = []

        def transport(*, method, url, data=None, headers=None, timeout=None):
            calls.append({"method": method, "url": url, "data": data})
            if "oauth2.googleapis.com" in url:
                return _FakeHttpResponse(200, {"access_token": "A" * 40})
            return _FakeHttpResponse(200, {"resultSizeEstimate": 17})

        outcome = workers.gmail_bootstrap_executor(
            organization_id=ORG_A, integration_id=INTEGRATION_1,
            provider_email="hr@client.example", historical_import_days=30,
            secret_material=REFRESH_MARKER, transport=transport,
            client_id="cid", client_secret="csecret")
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["messages_found"], 17)
        self.assertNotIn(REFRESH_MARKER, str(outcome))
        gmail_call = calls[1]
        self.assertIn("has%3Aattachment", gmail_call["url"])

    def test_16_refresh_failure_is_safe_error_code_only(self):
        def transport(**kwargs):
            return _FakeHttpResponse(400, {"error": "invalid_grant",
                                           "token_debug": REFRESH_MARKER})

        outcome = workers.gmail_bootstrap_executor(
            organization_id=ORG_A, integration_id=INTEGRATION_1,
            provider_email="x@y.example", historical_import_days=30,
            secret_material=REFRESH_MARKER, transport=transport,
            client_id="cid", client_secret="csecret")
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["error_code"], "OAUTH_REFRESH_FAILED")
        self.assertNotIn(REFRESH_MARKER, str(outcome))

    def test_17_missing_google_config_fails_closed(self):
        outcome = workers.gmail_bootstrap_executor(
            organization_id=ORG_A, integration_id=INTEGRATION_1,
            provider_email="x@y.example", historical_import_days=30,
            secret_material=REFRESH_MARKER, transport=lambda **k: None,
            client_id="", client_secret="")
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["error_code"], "GOOGLE_OAUTH_CONFIG_REQUIRED")


# =====================================================================
# 6) عقود المشغّل والأسرار
# =====================================================================
class RuntimeContractTests(unittest.TestCase):
    def test_18_invoker_requires_https_and_strong_secret(self):
        with self.assertRaises(workers.WorkerRuntimeError):
            workers.EdgeWorkerInvoker(base_url="http://unit.test",
                                      worker_secret="W" * 48)
        with self.assertRaises(workers.WorkerRuntimeError) as ctx:
            workers.EdgeWorkerInvoker(base_url="https://unit.test",
                                      worker_secret="short")
        self.assertEqual(ctx.exception.error_code, "WORKER_SECRET_REQUIRED")

    def test_19_invoker_never_exposes_secret(self):
        invoker = workers.EdgeWorkerInvoker(
            base_url="https://unit.test", worker_secret="S" * 48,
            transport=lambda **kwargs: (_ for _ in ()).throw(
                RuntimeError("Authorization: Bearer " + "S" * 48)))
        self.assertNotIn("S" * 48, repr(invoker))
        result = invoker.invoke("provision-customer", {})
        self.assertEqual(result["status"], "worker_unreachable")

    def test_20_lease_is_bytea_hex_of_32_bytes(self):
        raw, lease_hash = workers.new_lease()
        self.assertTrue(lease_hash.startswith("\\x"))
        self.assertTrue(re.fullmatch(r"\\x[0-9a-f]{64}", lease_hash))
        self.assertNotIn(raw, lease_hash)

    def test_21_run_forever_respects_stop_and_interval_floor(self):
        class _StubRuntime:
            def __init__(self):
                self.cycles = 0

            def run_cycle(self):
                self.cycles += 1
                return {"cycle": self.cycles}

        sleeps = []
        stub = _StubRuntime()
        count = workers.run_forever(
            stub, interval_seconds=1,
            on_summary=lambda summary: None,
            should_stop=lambda: stub.cycles >= 3,
            sleeper=lambda seconds: sleeps.append(seconds))
        self.assertEqual(count, 3)
        self.assertTrue(all(seconds >= 15 for seconds in sleeps))


# =====================================================================
# 7) فحوص ساكنة: 008 والجدولة والمُرسل وعامل المزامنة
# =====================================================================
class StaticAutomationArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = (ROOT / "migrations" /
                   "008_add_worker_automation.sql").read_text(
                       encoding="utf-8").lower()
        cls.dispatcher = (ROOT / "supabase" / "functions" /
                          "onboarding-dispatcher" / "index.ts").read_text(
                              encoding="utf-8")
        cls.sync_worker = (ROOT / "supabase" / "functions" /
                           "integration-sync-worker" / "index.ts").read_text(
                               encoding="utf-8")
        cls.runner = (ROOT / "scripts" /
                      "run_onboarding_workers.py").read_text(encoding="utf-8")

    def test_22_cron_schedules_exist_for_dispatch_and_reconcile(self):
        self.assertIn("cron.schedule", self.sql)
        self.assertIn("'hirelens-onboarding-dispatch'", self.sql)
        self.assertIn("'* * * * *'", self.sql)
        self.assertIn("'hirelens-onboarding-reconcile'", self.sql)
        self.assertIn("'*/5 * * * *'", self.sql)
        self.assertIn("net.http_post", self.sql)

    def test_23_cron_reads_secret_from_vault_not_inline(self):
        self.assertIn("vault.decrypted_secrets", self.sql)
        self.assertIn("'hirelens/dispatch/secret'", self.sql)
        self.assertIn("'hirelens/dispatch/url'", self.sql)
        self.assertNotRegex(self.sql, r"bearer [a-z0-9]{20,}")

    def test_24_migration_fails_closed_without_extensions(self):
        self.assertIn("pg_cron_extension_required", self.sql)
        self.assertIn("pg_net_extension_required", self.sql)
        self.assertIn("dispatch_vault_secrets_required", self.sql)

    def test_25_reconcile_rpc_is_idempotent_and_service_only(self):
        self.assertIn("hirelens_reconcile_onboarding_jobs", self.sql)
        self.assertIn("hirelens_prepare_customer_provisioning(missing.id)",
                      self.sql)
        self.assertIn("status = 'sending'", self.sql)
        self.assertIn("status = 'processing'", self.sql)
        self.assertRegex(
            self.sql,
            r"revoke all on function public\.hirelens_reconcile_onboarding_jobs"
            r"[\s\S]{0,120}from public, anon, authenticated")

    def test_26_sync_material_rpc_is_lease_bound_service_only(self):
        self.assertIn("hirelens_integration_sync_material", self.sql)
        self.assertIn("lease_token_hash is distinct from p_lease_token_hash",
                      self.sql)
        self.assertIn("hirelens_integration_sync_ready", self.sql)
        self.assertRegex(
            self.sql,
            r"revoke all on function public\.hirelens_integration_sync_material"
            r"[\s\S]{0,80}from public, anon, authenticated")

    def test_27_dispatcher_requires_worker_secret_and_calls_all_queues(self):
        self.assertIn("requireServiceCaller(request)", self.dispatcher)
        for target in ("provision-customer", "notification-worker",
                       "integration-sync-worker", "reconcileOnboarding"):
            self.assertIn(target, self.dispatcher)
        self.assertNotIn("SUPABASE_SERVICE_ROLE_KEY",
                         self.dispatcher.split("invokeWorker")[1])

    def test_28_sync_worker_claims_via_lease_and_never_logs_material(self):
        self.assertIn("requireServiceCaller(request)", self.sync_worker)
        self.assertIn("claimIntegrationSync", self.sync_worker)
        self.assertIn("integrationSyncMaterial", self.sync_worker)
        self.assertIn("completeIntegrationSync", self.sync_worker)
        self.assertIn("failIntegrationSync", self.sync_worker)
        self.assertNotIn("console.log", self.sync_worker)

    def test_29_runner_is_single_instance_and_fail_closed(self):
        self.assertIn("FileLock", self.runner)
        self.assertIn('lock.acquire() != "acquired"', self.runner)
        self.assertIn("ONBOARDING_WORKER_SECRET", self.runner)
        self.assertIn("IS_DASHBOARD_PROCESS", self.runner)

    def test_30_dashboard_process_strips_worker_secrets(self):
        config_text = (ROOT / "src" / "config.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.pop("ONBOARDING_WORKER_SECRET", None)',
                      config_text)
        self.assertIn('os.environ.pop("GOOGLE_OAUTH_CLIENT_SECRET", None)',
                      config_text)
        allowlist = config_text.split("_DASHBOARD_ENV_ALLOWLIST")[1].split("})")[0]
        self.assertNotIn("ONBOARDING_WORKER_SECRET", allowlist)
        self.assertNotIn("GOOGLE_OAUTH_CLIENT_SECRET", allowlist)


if __name__ == "__main__":
    unittest.main(verbosity=1)
