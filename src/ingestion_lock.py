"""قفل ingestion موحّد — يضمن عملية سحب Gmail واحدة فقط في أي لحظة عبر النظام كله.

نقاط الدخول الثلاث تمر من هنا: scripts/watch_gmail.py (كل دورة)، src/pipeline.py main()
(التشغيل اليدوي)، وزر "سحب السير الآن" في dashboard/app.py. الملكية للمستدعي الخارجي —
pipeline.run_once() نفسها لا تأخذ القفل أبدًا (لا double-acquire ولا deadlock).

القفل على مستوى نظام التشغيل (msvcrt على Windows / fcntl على Linux وmacOS) وليس مجرد
وجود ملف: ملف قفل قديم عالق بعد crash لا يمنع التشغيل ما دام لا توجد عملية تحمل القفل
الفعلي، ونظام التشغيل يحرر القفل تلقائيًا عند موت العملية المالكة مهما كان السبب.

هذه الوحدة مستقلة تمامًا: لا تستورد config/storage، لا شبكة، لا أسرار، لا PII.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

PROJECT_ROOT = Path(__file__).resolve().parent.parent  # ثابت — لا يعتمد على CWD
RUNTIME_DIR = PROJECT_ROOT / ".runtime"
INGESTION_LOCK_PATH = RUNTIME_DIR / "gmail_ingestion.lock"
WATCHER_LOCK_PATH = RUNTIME_DIR / "gmail_watcher.lock"


def scoped_lock_path(kind: str, integration_id: str) -> Path:
    """Return a deterministic per-integration lock path or fail closed."""
    if kind not in {"gmail_ingestion", "gmail_watcher"}:
        raise ValueError("LOCK_KIND_INVALID")
    try:
        scope = str(UUID(str(integration_id)))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("INTEGRATION_ID_INVALID") from None
    return RUNTIME_DIR / f"{kind}-{scope}.lock"


@contextmanager
def scoped_ingestion_lock(integration_id: str):
    """One ingestion execution per mailbox, without blocking other tenants."""
    lock = FileLock(scoped_lock_path("gmail_ingestion", integration_id))
    acquired = lock.acquire() == "acquired"
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()


class FileLock:
    """قفل ملف OS-level يعمل بين عمليات Python منفصلة (Windows/Linux/macOS).

    - acquire() يرجع: "acquired" | "busy" | "held" (نحمله نحن أصلًا) | "error".
    - release() يفك القفل ويغلق الـ handle دائمًا؛ لا يحذف ملف قفل تحمله عملية أخرى
      (الحذف يتم فقط بعد فك قفلنا نحن، وبشكل best-effort).
    - وجود الملف وحده لا يعني شيئًا — القفل الفعلي هو حكم نظام التشغيل.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._handle = None

    def acquire(self) -> str:
        if self._handle is not None:
            return "held"  # منع double-acquire من نفس العملية عبر نفس الكائن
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
            return "busy"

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
        # حذف best-effort لملفنا نحن بعد فك القفل — فشله غير مهم، ولا يمس قفل عملية أخرى
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    @property
    def held(self) -> bool:
        return self._handle is not None


# قفل ingestion المشترك — كائن واحد لكل عملية Python
_ingestion = FileLock(INGESTION_LOCK_PATH)


def acquire_ingestion_lock(blocking: bool = False, timeout: float | None = None) -> bool:
    """يحاول أخذ قفل ingestion. يرجع True فقط عند النجاح.

    blocking=True: إعادة محاولة كل نصف ثانية حتى النجاح أو انقضاء timeout (إن حُدد).
    إعادة الطلب ونحن مالكون أصلًا → False (منع double-acquire من نفس العملية).
    """
    deadline = (time.monotonic() + timeout) if (blocking and timeout) else None
    while True:
        state = _ingestion.acquire()
        if state == "acquired":
            return True
        if state in ("held", "error"):
            return False
        if not blocking:
            return False
        if deadline is not None and time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def release_ingestion_lock() -> None:
    _ingestion.release()


@contextmanager
def ingestion_lock(blocking: bool = False, timeout: float | None = None):
    """Context manager آمن: يُرجع bool (هل أُخذ القفل؟) ويحرره في finally دائمًا —
    بما في ذلك الاستثناءات وKeyboardInterrupt وRerun/Stop في Streamlit.

        with ingestion_lock() as acquired:
            if not acquired:
                ...  # عملية أخرى تعمل — تخطَّ بأمان
            else:
                pipeline.run_once()
    """
    acquired = acquire_ingestion_lock(blocking=blocking, timeout=timeout)
    try:
        yield acquired
    finally:
        if acquired:
            release_ingestion_lock()


def is_ingestion_running() -> bool:
    """فحص استرشادي فقط: هل يحمل أحدٌ قفل ingestion الآن؟

    ⚠️ لا تبنِ قرار التشغيل على هذه الدالة (check-then-act race) — القرار الحقيقي يجب
    أن يكون بمحاولة acquire نفسها عبر ingestion_lock()/acquire_ingestion_lock().
    تستخدم مقبضًا مستقلًا وتحرره فورًا، فلا تحتجز القفل ولا تؤثر على المالك الحالي.
    """
    if _ingestion.held:
        return True  # نحن أنفسنا نحمله
    probe = FileLock(INGESTION_LOCK_PATH)
    state = probe.acquire()
    if state == "acquired":
        probe.release()
        return False
    return state == "busy"
