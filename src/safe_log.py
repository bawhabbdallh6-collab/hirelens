"""أدوات طباعة/تسجيل آمنة — تُخفي PII وتفاصيل الأخطاء الخام عن الطرفية والداشبورد وDB.

لا نص استثناء خام ولا اسم ملف/عنوان إيميل خام يُخزَّن في processing_logs/email_logs
أو يُطبع في الطرفية أو يُعرض في الداشبورد — فقط نسخ مموّهة/مرمّزة (error codes).
"""
from __future__ import annotations

import hashlib
import re

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

_ERROR_CODE_MAP = {
    "AIParseError": "AI_PARSE_ERROR",
    "FileSecurityError": "FILE_VALIDATION_ERROR",
    "ExtractionError": "TEXT_EXTRACTION_ERROR",
}

_SAFE_SKIP_REASONS = frozenset({
    "invoice_keywords",
    "ticket_keywords",
    "no_cv_signals",
    "unsupported_attachment",
    "text_too_short_no_cv_filename_signal",
})

_SAFE_CV_DECISION_REASONS = frozenset({
    "cv_text_signal",
    "cv_filename_signal",
    "conservative_possible_cv",
})

_SAFE_PROCESSING_CODES = frozenset({
    "AI_PARSE_ERROR",
    "FILE_VALIDATION_ERROR",
    "TEXT_EXTRACTION_ERROR",
    "SUPABASE_UPLOAD_ERROR",
    "GMAIL_DOWNLOAD_ERROR",
    "UNKNOWN_ERROR",
    "PROCESSING_ERROR",
    "DUPLICATE_FILE_HASH",
    "NOT_A_CV",
    "NO_SUPPORTED_ATTACHMENTS",
    "ATTACHMENT_PROCESSING_FAILED",
    "ALL_ATTACHMENTS_DUPLICATE",
    "MATCH_RECOVERY_ERROR",
}) | _SAFE_SKIP_REASONS


def mask_name(name: str | None) -> str:
    """الاسم الأول كاملًا + بقية الاسم مموّهة. مثال: 'أحمد محمد العلي' → 'أحمد ***'."""
    if not name:
        return "-"
    parts = str(name).strip().split()
    if not parts:
        return "-"
    return parts[0] + " ***" if len(parts) > 1 else parts[0][:1] + "***"


def mask_email(email: str | None) -> str:
    """مثال: 'abdullah@example.com' → 'a***@example.com'."""
    if not email:
        return "-"
    value = str(email)
    if "@" not in value:
        return "-"
    local, _, domain = value.partition("@")
    return f"{local[:1]}***@{domain}"


def mask_phone(phone: str | None) -> str:
    """يُبقي آخر 3 أرقام فقط ظاهرة."""
    if not phone:
        return "-"
    digits = str(phone)
    return "***" + digits[-3:] if len(digits) > 3 else "***"


def mask_sender(sender: str | None) -> str:
    """يقبل رأس 'From' الخام (قد يكون 'الاسم <email>') ويرجع نسخة مموّهة."""
    if not sender:
        return "-"
    m = _EMAIL_RE.search(sender)
    return mask_email(m.group(0)) if m else f"sender_{_short_hash(str(sender))}"


def _short_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()[:8]


def mask_filename(filename: str | None) -> str:
    """لا يعرض اسم الملف الخام إطلاقًا. مثال: 'Ahmed_Ali_CV.pdf' → 'file_3a1f9c02.pdf'."""
    if not filename:
        return "-"
    filename = str(filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    ext = re.sub(r"[^a-z0-9]", "", ext) or "bin"
    if ext not in {"pdf", "doc", "docx", "txt"}:
        ext = "bin"
    return f"file_{_short_hash(filename)}.{ext}"


def mask_subject(subject: str | None) -> str:
    """لا يعرض عنوان الإيميل الخام إطلاقًا. حتمي — نفس العنوان ينتج نفس المعرّف."""
    if not subject:
        return "-"
    value = str(subject)
    if re.fullmatch(r"subject_[0-9a-f]{8}", value):
        return value
    return f"subject_{_short_hash(value)}"


def short_id(value: str | None, length: int = 8) -> str:
    """اقتطاع بسيط لمعرّف غير حساس (مثل Gmail message_id) — بلا تمويه/hash."""
    if not value:
        return "-"
    return str(value)[:length]


def short_text(text: str | None, limit: int = 40) -> str:
    """يقتطع نصًا طويلًا لطباعة/عرض آمن ومختصر — طبقة حماية إضافية، وليست تمويهًا كاملًا."""
    if not text:
        return "-"
    t = str(text)
    return t if len(t) <= limit else t[:limit] + "…"


def safe_error(e: BaseException) -> str:
    """يحوّل أي استثناء إلى رمز خطأ ثابت — بلا أي نص من الاستثناء نفسه (قد يحمل PII)."""
    name = type(e).__name__
    if name in _ERROR_CODE_MAP:
        return _ERROR_CODE_MAP[name]
    if any(k in name for k in ("Storage", "Postgrest", "APIError")):
        return "SUPABASE_UPLOAD_ERROR"
    if any(k in name for k in ("Http", "Google", "google")):
        return "GMAIL_DOWNLOAD_ERROR"
    return "UNKNOWN_ERROR"


def processing_error_code(value: str | None) -> str | None:
    """Return a whitelisted diagnostic code and never raw exception/error text."""
    if not value:
        return None
    code = str(value).strip()
    return code if code in _SAFE_PROCESSING_CODES else "PROCESSING_ERROR"


def skip_reason_code(value: str | None) -> str | None:
    """يرجع سبب skip ثابتًا فقط؛ لا يعكس أي قيمة خام غير معروفة إلى السجل."""
    if isinstance(value, str) and value in _SAFE_SKIP_REASONS:
        return value
    return None


def cv_decision_reason_code(value: str | None) -> str | None:
    """يرجع سبب قبول CV ثابتًا فقط، دون عكس أي قيمة مشتقة من المحتوى."""
    if isinstance(value, str) and value in _SAFE_CV_DECISION_REASONS:
        return value
    return None
