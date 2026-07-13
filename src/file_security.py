"""تحقق أمني موحّد من ملفات السير الذاتية قبل التخزين أو المعالجة.

يُستخدم في كل نقطة تدخل فيها بايتات ملف إلى النظام (رفع يدوي، مرفق Gmail)
قبل أي حفظ في Storage أو إرسال للذكاء الاصطناعي. لا يطبع أي جزء من محتوى الملف.
"""
from __future__ import annotations

import re
from pathlib import Path


class FileSecurityError(Exception):
    """ملف مرفوض بعد فحص أمني (صيغة/حجم/magic bytes/اسم مسار)."""

# PDF/DOCX فقط — .doc القديم غير مدعوم بشكل ثابت (استخراج النص منه غير موثوق)
ALLOWED_EXTENSIONS = {".pdf", ".docx"}
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15MB

_MAGIC_BYTES = {
    ".pdf": (b"%PDF",),
    ".docx": (b"PK",),  # DOCX هو zip archive
}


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

    return {"valid": True, "reason": None, "safe_filename": safe_filename}
