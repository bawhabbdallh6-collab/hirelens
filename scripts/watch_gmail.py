"""مراقب Gmail التلقائي — يشغّل دورة pipeline كاملة كل POLL_INTERVAL_MINUTES دقيقة.

    python scripts/watch_gmail.py

- نفس منطق pipeline تمامًا (فلترة CV محلية قبل Gemini، منع التكرار، وظائف مفتوحة فقط).
- سكربت منفصل عمدًا عن الداشبورد حتى لا يعلق Streamlit.
- أي خطأ في دورة يُسجَّل وتستمر الدورة القادمة. الإيقاف: Ctrl+C.
- لا يطبع أي أسرار.
"""
from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path

# كونسول Windows الافتراضي cp1252 يكسر طباعة العربية — نفرض UTF-8
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import config  # noqa: E402
import pipeline  # noqa: E402
import safe_log  # noqa: E402


class _WatcherLock:
    """Cross-platform OS lock; a stale file alone never blocks a new watcher."""

    def __init__(self, path: Path):
        self.path = path
        self._handle = None

    def acquire(self) -> str:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = self.path.open("a+b", buffering=0)
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b"\0")
            handle.seek(0)
        except OSError:
            return "error"

        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return "running"

        self._handle = handle
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()}\n".encode("ascii"))
            handle.flush()
        except OSError:
            self.release()
            return "error"
        return "acquired"

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        try:
            handle.seek(0)
            handle.truncate(0)
            handle.write(b"\0")
            handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def _print_cycle_summary(cycle: int, started: str, interval_min: float, s: dict) -> None:
    skipped = s["skipped_not_cv"] + s["duplicates"] + s["already"]
    print()
    print("Email Watcher:")
    print(f"  - Cycle            : {cycle}")
    print(f"  - Started at       : {started}")
    print(f"  - Interval         : {interval_min:g} min")
    print(f"  - Query mode       : {s.get('query_mode', 'configured_query')}")
    print(f"  - Messages checked : {s['messages_checked']}")
    print(f"  - Possible CVs     : {s['possible_cvs']}")
    print(f"  - Gemini calls     : {s['gemini_calls']}")
    print(f"  - Saved candidates : {s['saved']}")
    print(f"  - Matches created  : {s['matches']}")
    print(f"  - Skipped          : {skipped}")
    print(f"  - Failed           : {s['failed']}")
    print(f"  - Next run in {interval_min:g} minutes")
    print()


def _run_watcher() -> int:
    config.check_required("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
    config.require_ai_key()

    if not config.GMAIL_AUTO_POLL:
        print("⏸️ GMAIL_AUTO_POLL=false في .env — المراقبة التلقائية معطلة.")
        print("   فعّلها بـ GMAIL_AUTO_POLL=true ثم أعد تشغيل السكربت.")
        return 1

    interval_min = max(1.0, config.POLL_INTERVAL_MINUTES)
    print(f"♻️ Email Watcher يعمل — دورة كل {interval_min:g} دقيقة (Ctrl+C للإيقاف)")

    cycle = 0
    while True:
        cycle += 1
        started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            summary = pipeline.run_once()
            _print_cycle_summary(cycle, started, interval_min, summary)
        except KeyboardInterrupt:
            print("\n👋 توقف المراقب.")
            return 0
        except Exception as e:
            # خطأ عابر (شبكة/مزوّد) لا يوقف المراقبة — يُسجَّل وتستمر الدورة القادمة
            print(f"❌ خطأ [{safe_log.safe_error(e)}] في الدورة {cycle} (بدأت {started}) "
                  f"— ستُعاد المحاولة في الدورة القادمة")
        try:
            time.sleep(interval_min * 60)
        except KeyboardInterrupt:
            print("\n👋 توقف المراقب.")
            return 0


def main() -> int:
    watcher_lock = _WatcherLock(PROJECT_ROOT / ".runtime" / "gmail_watcher.lock")
    lock_state = watcher_lock.acquire()
    if lock_state == "running":
        print("Watcher already running")
        return 0
    if lock_state != "acquired":
        print("Watcher lock unavailable")
        return 1
    try:
        return _run_watcher()
    finally:
        watcher_lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
