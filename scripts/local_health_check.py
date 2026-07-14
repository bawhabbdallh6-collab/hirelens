"""فحص صحة محلي (Local Health Check) — بلا أي اتصال خارجي افتراضيًا.

    venv\\Scripts\\python.exe scripts\\local_health_check.py
    venv\\Scripts\\python.exe scripts\\local_health_check.py --port 8501

- لا يتصل بـ Supabase أو Gmail أو Gemini، ولا يقرأ أو يعرض بيانات المستخدمين.
- لا يطبع أي قيمة من .env (يستخدمها داخليًا فقط لتقييم قواعد بيئة التشغيل).
- الاتصال الوحيد: منفذ 127.0.0.1 المحلي الخاص بالداشبورد إن كان يعمل.
- خيار ‎--external محجوز لمرحلة لاحقة ولا ينفذ أي اتصال حاليًا.
"""
from __future__ import annotations

import argparse
import importlib
import os
import shutil
import socket
import subprocess
import sys
import uuid
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from ingestion_lock import (  # noqa: E402
    FileLock, INGESTION_LOCK_PATH, WATCHER_LOCK_PATH)
from runtime_security import validate_runtime_security_config  # noqa: E402

PASS, WARN, FAIL, UNKNOWN = "PASS", "WARN", "FAIL", "UNKNOWN"

DASHBOARD_PID_FILE = ".runtime/dashboard.pid"
DASHBOARD_PORT_FILE = ".runtime/dashboard.port"
DEFAULT_PORT = 8501

CORE_IMPORTS = ["streamlit", "supabase", "fitz", "openpyxl", "pandas", "dotenv"]


def _pid_alive(pid: int) -> bool | None:
    """فحص حياة PID عبر tasklist (بلا psutil). None = تعذر الفحص."""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    output = (result.stdout or "").strip()
    return output.startswith('"') and f'"{pid}"' in output


def _dir_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".health_probe_{uuid.uuid4().hex[:8]}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _lock_state(path: Path) -> str:
    """held | stale-file | free — مسبار غير حاجز (يأخذ ويحرر فورًا عند الإمكان)."""
    exists = path.exists()
    probe = FileLock(path)
    state = probe.acquire()
    if state == "acquired":
        probe.release()
        return "stale-file" if exists else "free"
    if state == "busy":
        return "held"
    return "unknown"


def run_health(project_root: Path, env_values: dict,
               port: int | None = None) -> list[tuple[str, str, str]]:
    """يرجع [(status, name, note)] — بلا أي قيمة سرية أو بيانات مستخدمين."""
    checks: list[tuple[str, str, str]] = []

    def add(status: str, name: str, note: str = "") -> None:
        checks.append((status, name, note))

    # 1) عملية الداشبورد (فقط إذا كان PID file موجودًا)
    pid_path = project_root / DASHBOARD_PID_FILE
    dashboard_pid: int | None = None
    if pid_path.exists():
        try:
            dashboard_pid = int(pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            add(WARN, "ملف PID الداشبورد", "محتوى غير صالح — احذفه وأعد التشغيل")
        if dashboard_pid is not None:
            alive = _pid_alive(dashboard_pid)
            if alive is True:
                add(PASS, "عملية الداشبورد", f"PID {dashboard_pid} حي")
            elif alive is False:
                add(WARN, "عملية الداشبورد",
                    f"PID {dashboard_pid} غير موجود — ملف PID قديم (stale)")
                dashboard_pid = None
            else:
                add(UNKNOWN, "عملية الداشبورد", "تعذر فحص العملية")
    else:
        add(PASS, "عملية الداشبورد", "غير مشغّلة (لا ملف PID) — تخطٍّ")

    # 2) منفذ localhost
    if port is None:
        port_path = project_root / DASHBOARD_PORT_FILE
        try:
            port = int(port_path.read_text(encoding="utf-8").strip()) \
                if port_path.exists() else DEFAULT_PORT
        except (OSError, ValueError):
            port = DEFAULT_PORT
    if dashboard_pid is not None:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=3):
                add(PASS, "منفذ الداشبورد المحلي", f"127.0.0.1:{port} يستجيب")
        except OSError:
            add(FAIL, "منفذ الداشبورد المحلي",
                f"127.0.0.1:{port} لا يستجيب رغم أن العملية حية")
    else:
        add(PASS, "منفذ الداشبورد المحلي", "تخطٍّ — الداشبورد غير مشغّل")

    # 3) الكتابة في .runtime و.runtime/logs
    add(PASS if _dir_writable(project_root / ".runtime") else FAIL,
        ".runtime قابلة للكتابة")
    add(PASS if _dir_writable(project_root / ".runtime" / "logs") else FAIL,
        ".runtime/logs قابلة للكتابة")

    # 4) مساحة القرص
    try:
        free_mb = shutil.disk_usage(project_root).free / (1024 * 1024)
        if free_mb < 200:
            add(FAIL, "مساحة القرص", f"{free_mb:.0f}MB متاحة فقط")
        elif free_mb < 1024:
            add(WARN, "مساحة القرص", f"{free_mb:.0f}MB متاحة")
        else:
            add(PASS, "مساحة القرص", f"{free_mb / 1024:.1f}GB متاحة")
    except OSError:
        add(UNKNOWN, "مساحة القرص")

    # 5) الأقفال (ملف قديم بلا قفل فعلي لا يمنع شيئًا — معلومة فقط)
    for lock_path, label in ((INGESTION_LOCK_PATH, "قفل ingestion"),
                             (WATCHER_LOCK_PATH, "قفل watcher")):
        state = _lock_state(lock_path)
        if state == "held":
            add(PASS, label, "محجوز الآن (عملية سحب/مراقبة نشطة)")
        elif state == "stale-file":
            add(WARN, label, "ملف قفل قديم بلا قفل فعلي — غير مانع، يمكن حذفه")
        elif state == "free":
            add(PASS, label, "حر")
        else:
            add(UNKNOWN, label)

    # 6) استيراد المتطلبات الأساسية (استيراد فقط)
    failures = []
    for module_name in CORE_IMPORTS:
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            failures.append(f"{module_name}[{type(exc).__name__}]")
    add(FAIL if failures else PASS, "استيراد المتطلبات الأساسية",
        "، ".join(failures) if failures else f"{len(CORE_IMPORTS)} حزمة")

    # 7) قواعد أمان بيئة التشغيل (أسماء ورموز فقط)
    app_env = str(env_values.get("APP_ENV") or "development").strip().lower()
    report = validate_runtime_security_config(
        app_env=app_env,
        auth_provider=env_values.get("AUTH_PROVIDER"),
        supabase_url=env_values.get("SUPABASE_URL"),
        supabase_publishable_key=env_values.get("SUPABASE_PUBLISHABLE_KEY"),
        supabase_anon_key=env_values.get("SUPABASE_ANON_KEY"),
        debug_dashboard=env_values.get("DEBUG_DASHBOARD"),
        dashboard_username=env_values.get("DASHBOARD_USERNAME"),
        dashboard_password=env_values.get("DASHBOARD_PASSWORD"),
    )
    if report["ok"]:
        add(PASS, f"قواعد أمان البيئة ({app_env})")
    else:
        for code in report["errors"]:
            add(FAIL, f"قاعدة أمان ({app_env})", code)

    return checks


def _read_env_values() -> dict:
    try:
        from dotenv import dotenv_values
        return {k: (v or "") for k, v in
                dotenv_values(PROJECT_ROOT / ".env").items()}
    except Exception:
        return dict(os.environ)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HireLens local health check — محلي فقط")
    parser.add_argument("--port", type=int, default=None,
                        help="منفذ الداشبورد (الافتراضي من .runtime/dashboard.port أو 8501)")
    parser.add_argument("--external", action="store_true",
                        help="فحص الخدمات الخارجية — غير مفعّل في هذه المرحلة")
    args = parser.parse_args()

    if args.external:
        print("فحص الخدمات الخارجية غير مفعّل في هذه المرحلة — لم يتم أي اتصال.")
        return 0

    checks = run_health(PROJECT_ROOT, _read_env_values(), port=args.port)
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
    return 1 if counts[FAIL] else 0


if __name__ == "__main__":
    raise SystemExit(main())
