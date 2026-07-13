"""اختبار قفل ingestion بين عمليات Python فعلية — محلي بالكامل.

    python scripts/test_ingestion_lock.py

لا يتصل بـ Gmail ولا Supabase ولا Gemini إطلاقًا (يستورد ingestion_lock فقط).
يستخدم subprocess لعمليات حقيقية منفصلة. أوضاع الطفل الداخلية:
    --hold N     يحاول القفل، يطبع ACQUIRED/BUSY، وإن نجح ينام N ثانية ثم يحرر
    --try-once   يحاول القفل، يطبع ACQUIRED/BUSY، يحرر فورًا ويخرج
    --hold-exit  يحجز القفل ثم يخرج فورًا بلا تحرير صريح (اختبار تحرير OS عند الموت)
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# كونسول Windows الافتراضي cp1252 يكسر طباعة العربية — نفرض UTF-8
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from ingestion_lock import (  # noqa: E402
    INGESTION_LOCK_PATH,
    acquire_ingestion_lock,
    ingestion_lock,
    is_ingestion_running,
    release_ingestion_lock,
)

SCRIPT = str(Path(__file__).resolve())
PY = sys.executable


# ==================== أوضاع الطفل ====================
def child_hold(seconds: float) -> int:
    ok = acquire_ingestion_lock()
    print("ACQUIRED" if ok else "BUSY", flush=True)
    if not ok:
        return 1
    try:
        time.sleep(seconds)
    finally:
        release_ingestion_lock()
    print("RELEASED", flush=True)
    return 0


def child_try_once() -> int:
    ok = acquire_ingestion_lock()
    print("ACQUIRED" if ok else "BUSY", flush=True)
    if ok:
        release_ingestion_lock()
    return 0


def child_hold_exit() -> int:
    ok = acquire_ingestion_lock()
    print("ACQUIRED" if ok else "BUSY", flush=True)
    return 0 if ok else 1  # خروج بلا release صريح — OS يحرر القفل


# ==================== أدوات الاختبار (الأب) ====================
def _spawn(args: list[str], cwd: str | None = None) -> subprocess.Popen:
    return subprocess.Popen([PY, SCRIPT, *args], cwd=cwd,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8")


def _wait_line(proc: subprocess.Popen, timeout: float = 15.0) -> str:
    """يقرأ أول سطر من stdout الطفل (ACQUIRED/BUSY) بمهلة."""
    deadline = time.monotonic() + timeout
    line = ""
    while time.monotonic() < deadline:
        line = proc.stdout.readline().strip()
        if line:
            return line
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    return line


class Runner:
    def __init__(self):
        self.passed = 0
        self.failed = 0

    def check(self, num: int, name: str, ok: bool, detail: str = ""):
        mark = "PASS" if ok else "FAIL"
        self.passed += ok
        self.failed += (not ok)
        print(f"[{num}] {mark}: {name}" + (f" — {detail}" if detail else ""))


def run_tests() -> int:
    r = Runner()

    # 1) العملية الأولى (نحن) تحصل على القفل
    ok = acquire_ingestion_lock()
    r.check(1, "العملية الأولى تحصل على القفل", ok)

    # 2) عملية ثانية لا تستطيع الحصول عليه أثناء احتجازه
    p = _spawn(["--try-once"])
    line = _wait_line(p)
    p.wait(timeout=15)
    r.check(2, "عملية ثانية تُرفض أثناء الاحتجاز", line == "BUSY", f"got={line!r}")

    # 3) بعد التحرير، عملية جديدة تستطيع الحصول عليه
    release_ingestion_lock()
    p = _spawn(["--try-once"])
    line = _wait_line(p)
    p.wait(timeout=15)
    r.check(3, "عملية جديدة تنجح بعد التحرير", line == "ACQUIRED", f"got={line!r}")

    # 4) ملف قفل قديم (بايتات بلا قفل فعلي) لا يمنع التشغيل
    INGESTION_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    INGESTION_LOCK_PATH.write_bytes(b"99999\n")  # يحاكي بقايا crash
    ok = acquire_ingestion_lock()
    r.check(4, "ملف قفل قديم بعد crash لا يمنع acquire", ok)
    if ok:
        release_ingestion_lock()

    # 5) القفل يتحرر بعد Exception داخل context manager
    try:
        with ingestion_lock() as acquired:
            assert acquired
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    ok = acquire_ingestion_lock()
    r.check(5, "القفل متحرر بعد استثناء داخل ingestion_lock()", ok)
    if ok:
        release_ingestion_lock()

    # 6) القفل يتحرر بعد خروج العملية المالكة (بلا release صريح)
    p = _spawn(["--hold-exit"])
    line = _wait_line(p)
    p.wait(timeout=15)
    ok = (line == "ACQUIRED") and acquire_ingestion_lock()
    r.check(6, "OS يحرر القفل عند موت العملية المالكة", ok, f"child={line!r}")
    if ok:
        release_ingestion_lock()

    # 7) is_ingestion_running() صحيحة ولا تحتجز القفل
    free_before = not is_ingestion_running()
    p = _spawn(["--hold", "4"])
    line = _wait_line(p)
    busy_during = (line == "ACQUIRED") and is_ingestion_running()
    p.wait(timeout=20)
    free_after = not is_ingestion_running()
    can_acquire_after = acquire_ingestion_lock()
    if can_acquire_after:
        release_ingestion_lock()
    r.check(7, "is_ingestion_running() دقيقة ولا تحتجز القفل",
            free_before and busy_during and free_after and can_acquire_after,
            f"before={free_before} during={busy_during} after={free_after}")

    # 8) عمليتان بنفس اللحظة — واحدة فقط تنجح
    p1 = _spawn(["--hold", "3"])
    p2 = _spawn(["--hold", "3"])
    l1, l2 = _wait_line(p1), _wait_line(p2)
    p1.wait(timeout=20)
    p2.wait(timeout=20)
    results = sorted([l1, l2])
    r.check(8, "عمليتان متزامنتان: واحدة ACQUIRED وواحدة BUSY",
            results == ["ACQUIRED", "BUSY"], f"got={results}")

    # 9) المسار مثبت على جذر المشروع لا على CWD:
    #    الأب يحجز، وطفل يعمل من مجلد مؤقت مختلف يجب أن يرى نفس القفل (BUSY)
    ok = acquire_ingestion_lock()
    with tempfile.TemporaryDirectory() as tmp:
        p = _spawn(["--try-once"], cwd=tmp)
        line = _wait_line(p)
        p.wait(timeout=15)
    release_ingestion_lock()
    r.check(9, "طفل من CWD مختلف يرى نفس القفل (مسار مثبت على جذر المشروع)",
            ok and line == "BUSY", f"got={line!r}")

    print(f"\nالنتيجة: {r.passed}/9 passed" + (f" — {r.failed} FAILED" if r.failed else ""))
    return 0 if r.failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hold", type=float, default=None)
    parser.add_argument("--try-once", action="store_true")
    parser.add_argument("--hold-exit", action="store_true")
    args = parser.parse_args()
    if args.hold is not None:
        return child_hold(args.hold)
    if args.try_once:
        return child_try_once()
    if args.hold_exit:
        return child_hold_exit()
    return run_tests()


if __name__ == "__main__":
    raise SystemExit(main())
