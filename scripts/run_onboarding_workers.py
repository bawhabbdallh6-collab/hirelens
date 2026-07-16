"""مشغّل أتمتة Onboarding من مضيف موثوق — بديل/نظير جدولة pg_cron.

يشغّل دورة كاملة (مصالحة → تجهيز → إشعارات → مزامنة) مرة واحدة أو كل فترة:

    venv\\Scripts\\python.exe scripts\\run_onboarding_workers.py --once
    venv\\Scripts\\python.exe scripts\\run_onboarding_workers.py --interval 60
    venv\\Scripts\\python.exe scripts\\run_onboarding_workers.py --once --component sync

خصائص الأمان:
- نسخة واحدة فقط عبر قفل ملف OS-level (نفس نمط watcher) — نسختان متزامنتان
  لا تعملان، والقفل يتحرر تلقائيًا بموت العملية.
- يرفض العمل داخل عملية الداشبورد أو بلا SUPABASE_SERVICE_KEY أو بلا
  ONBOARDING_WORKER_SECRET (fail-closed).
- المخرجات أعداد وحالات فقط — لا PII ولا Tokens ولا أسرار.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

import config  # noqa: E402
import onboarding_workers  # noqa: E402
from ingestion_lock import FileLock  # noqa: E402

WORKER_LOCK_PATH = PROJECT_ROOT / ".runtime" / "onboarding_workers.lock"


def _fail(message: str) -> int:
    print(f"[FAIL] {message}")
    return 1


def _build_runtime(component: str) -> "onboarding_workers.OnboardingWorkerRuntime":
    from supabase import create_client

    service_client = create_client(config.SUPABASE_URL,
                                   config.SUPABASE_SERVICE_KEY)
    invoker = onboarding_workers.EdgeWorkerInvoker()
    runtime = onboarding_workers.OnboardingWorkerRuntime(
        service_client=service_client, invoker=invoker)
    if component != "all":
        # تقييد الدورة على مكوّن واحد للتشخيص — البقية تتحول لعمليات صفرية.
        class _Noop:
            @staticmethod
            def run() -> dict:
                return {"processed": 0, "last_status": "skipped"}

        if component != "reconcile":
            runtime.reconciler = type("R", (), {"run": staticmethod(
                lambda: {"skipped": True})})()
        if component != "provisioning":
            runtime.provisioning = _Noop()
        if component != "notifications":
            runtime.notifications = _Noop()
        if component != "sync":
            runtime.sync = _Noop()
    return runtime


def _print_summary(summary: dict) -> None:
    print(json.dumps(summary, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HireLens onboarding automation runner (trusted host)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true",
                      help="دورة واحدة ثم خروج (مناسب لـ cron/Task Scheduler)")
    mode.add_argument("--interval", type=int, metavar="SECONDS",
                      help="حلقة مستمرة بفاصل بالثواني (أدنى 15)")
    parser.add_argument("--component",
                        choices=["all", "reconcile", "provisioning",
                                 "notifications", "sync"],
                        default="all")
    args = parser.parse_args()

    if config.IS_DASHBOARD_PROCESS:
        return _fail("هذا المشغّل لعمليات worker الموثوقة فقط — ليس للداشبورد.")
    if not config.SUPABASE_URL or not config.SUPABASE_SERVICE_KEY:
        return _fail("SUPABASE_URL/SUPABASE_SERVICE_KEY غير مهيأة لعملية العامل.")
    if len(config.ONBOARDING_WORKER_SECRET or "") < 32:
        return _fail("ONBOARDING_WORKER_SECRET غير مهيأ (32 حرفًا فأكثر).")

    WORKER_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(WORKER_LOCK_PATH)
    if lock.acquire() != "acquired":
        return _fail("نسخة أخرى من مشغّل الأتمتة تعمل حاليًا — لن تُشغَّل ثانية.")
    try:
        runtime = _build_runtime(args.component)
        if args.once:
            _print_summary(runtime.run_cycle())
            print("[OK] اكتملت دورة أتمتة واحدة.")
            return 0
        interval = max(15, int(args.interval))
        print(f"[OK] بدء حلقة الأتمتة كل {interval} ثانية — Ctrl+C للإيقاف.")
        try:
            onboarding_workers.run_forever(
                runtime, interval_seconds=interval,
                on_summary=_print_summary)
        except KeyboardInterrupt:
            print("\n[OK] أوقف المشغّل يدويًا بنظافة.")
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
