"""تحقق أمني موحّد من ملفات السير الذاتية قبل التخزين أو المعالجة.

يُستخدم في كل نقطة تدخل فيها بايتات ملف إلى النظام (رفع يدوي، مرفق Gmail)
قبل أي حفظ في Storage أو إرسال للذكاء الاصطناعي. لا يطبع أي جزء من محتوى الملف.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path


class FileSecurityError(Exception):
    """ملف مرفوض بعد فحص أمني (صيغة/حجم/magic bytes/اسم مسار/قنبلة ضغط)."""

# PDF/DOCX فقط — .doc القديم غير مدعوم بشكل ثابت (استخراج النص منه غير موثوق)
ALLOWED_EXTENSIONS = {".pdf", ".docx"}
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15MB

_MAGIC_BYTES = {
    ".pdf": (b"%PDF",),
    ".docx": (b"PK",),  # DOCX هو zip archive
}

# ===== حدود مقاومة قنابل فك الضغط (Zip bomb / decompression bomb) =====
# DOCX هو أرشيف ZIP؛ ملف 15MB مضغوط قد يتمدد إلى غيغابايتات ويستنزف الذاكرة.
# نفرض حدودًا صريحة على البنية والحجم المفكوك «فعليًا» (لا نثق في الحجم المعلن).
MAX_DOCX_ENTRIES = 512
MAX_DOCX_ENTRY_UNCOMPRESSED = 100 * 1024 * 1024   # 100MB لأي عنصر واحد
MAX_DOCX_TOTAL_UNCOMPRESSED = 200 * 1024 * 1024   # 200MB لكامل الأرشيف
_DOCX_READ_CHUNK = 65536

# ===== حدود مساحة رسم PDF (dimension bomb) =====
# صفحة بأبعاد MediaBox ضخمة تُنتج pixmap عملاقًا عند get_pixmap → قنبلة ذاكرة.
# نرفض/نتخطى أي صفحة تتجاوز هذا الحد بعد ضرب عامل التكبير.
PDF_MAX_RENDER_MEGAPIXELS = 40
PDF_MAX_PAGES = 300   # سقف صلب لعدد الصفحات المعالَجة (استخراج نص/معاينة)


def assert_safe_docx(content: bytes) -> None:
    """يرفض DOCX الذي يمثل قنبلة فك ضغط أو يحوي أسماء مسارات غير آمنة.

    لا يفك الأرشيف إلى القرص إطلاقًا؛ يفك كل عنصر في الذاكرة بقراءة «محدودة»
    (لا يثق في الحجم المعلن في الفهرس) ويجهض فور تجاوز أي سقف. يُستدعى قبل أي
    تسليم للبايتات إلى python-docx.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise FileSecurityError("DOCX_TOO_MANY_ENTRIES")
            total = 0
            for info in infos:
                parts = info.filename.replace("\\", "/").split("/")
                if (info.filename.startswith("/") or ".." in parts
                        or "\x00" in info.filename):
                    # دفاع في العمق ضد Zip Slip حتى وإن لم نفك على القرص.
                    raise FileSecurityError("DOCX_UNSAFE_ENTRY_NAME")
                entry_total = 0
                with archive.open(info) as stream:
                    while True:
                        chunk = stream.read(_DOCX_READ_CHUNK)
                        if not chunk:
                            break
                        entry_total += len(chunk)
                        total += len(chunk)
                        if entry_total > MAX_DOCX_ENTRY_UNCOMPRESSED:
                            raise FileSecurityError("DOCX_ENTRY_TOO_LARGE")
                        if total > MAX_DOCX_TOTAL_UNCOMPRESSED:
                            raise FileSecurityError("DOCX_TOTAL_TOO_LARGE")
    except FileSecurityError:
        raise
    except zipfile.BadZipFile:
        raise FileSecurityError("DOCX_NOT_A_ZIP") from None
    except Exception:
        raise FileSecurityError("DOCX_ARCHIVE_INVALID") from None


def assert_safe_render_area(width_pt: float, height_pt: float,
                            scale: float) -> None:
    """يرفض رسم صفحة PDF تتجاوز مساحتها الحد (قنبلة أبعاد) قبل get_pixmap."""
    try:
        megapixels = (float(width_pt) * float(scale)
                      * float(height_pt) * float(scale)) / 1_000_000.0
    except (TypeError, ValueError):
        raise FileSecurityError("PDF_RENDER_DIMENSIONS_INVALID") from None
    if megapixels <= 0 or megapixels > PDF_MAX_RENDER_MEGAPIXELS:
        raise FileSecurityError("PDF_RENDER_AREA_TOO_LARGE")


def _sanitize_filename(filename: str) -> str:
    name = Path(filename).name  # يُسقط أي مسار (path traversal)
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._\-]", "_", name))


def validate_resume_file(filename: str, content: bytes) -> dict:
    """يتحقق من صيغة/حجم/محتوى ملف سيرة ذاتية قبل قبوله.

    يرجع: {"valid": bool, "reason": str|None, "safe_filename": str}
    """
    if not filename or "\x00" in filename:
        return {"valid": False, "reason": "اسم ملف غير صالح", "safe_filename": ""}

    if ".." in filename or "/" in filename or "\\" in filename:
        return {"valid": False, "reason": "اسم الملف يحتوي مسارًا غير مسموح",
                "safe_filename": _sanitize_filename(filename)}

    safe_filename = _sanitize_filename(filename)
    ext = Path(filename).suffix.lower()

    if ext == ".doc":
        return {"valid": False,
                "reason": "الصيغة القديمة .doc غير مدعومة مؤقتًا — أرسل PDF أو DOCX",
                "safe_filename": safe_filename}
    if ext not in ALLOWED_EXTENSIONS:
        return {"valid": False, "reason": f"صيغة غير مسموحة: {ext} — المسموح: PDF / DOCX",
                "safe_filename": safe_filename}

    if len(content) == 0:
        return {"valid": False, "reason": "الملف فارغ", "safe_filename": safe_filename}
    if len(content) > MAX_FILE_SIZE_BYTES:
        return {"valid": False,
                "reason": f"حجم الملف يتجاوز الحد المسموح ({MAX_FILE_SIZE_BYTES // (1024*1024)}MB)",
                "safe_filename": safe_filename}

    if not any(content.startswith(sig) for sig in _MAGIC_BYTES[ext]):
        return {"valid": False,
                "reason": "محتوى الملف لا يطابق نوعه المعلن (فشل فحص magic bytes)",
                "safe_filename": safe_filename}

    # DOCX: افحص بنية الأرشيف ضد قنابل فك الضغط قبل قبوله.
    if ext == ".docx":
        try:
            assert_safe_docx(content)
        except FileSecurityError:
            return {"valid": False,
                    "reason": "ملف DOCX غير آمن (أرشيف مشبوه أو قنبلة فك ضغط)",
                    "safe_filename": safe_filename}

    return {"valid": True, "reason": None, "safe_filename": safe_filename}
