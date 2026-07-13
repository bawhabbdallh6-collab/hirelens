"""اكتشاف محلي محافظ للسير الذاتية قبل استدعاء الذكاء الاصطناعي.

لا تُرجع هذه الوحدة أي نص أو اسم ملف في نتيجة القرار. الاستبعاد النهائي محصور
في أنواع مستندات واضحة أو مرفق غير مدعوم؛ أما المستند الغامض فيبقى CV محتملًا.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata


SUPPORTED_EXTENSIONS = {".pdf", ".docx"}
# النص الفارغ فقط يُعامل كصورة بلا إشارة؛ أي نص غامض غير فارغ يبقى محافظًا.
MIN_MEANINGFUL_TEXT_CHARS = 1

# إشارات صريحة من الاسم. لا تُستخدم وحدها للاستبعاد؛ النص يُفحص أولًا في pipeline.
FILENAME_CV_HINTS = (
    "cv", "c v", "resume", "curriculum vitae", "curriculum", "vitae",
    "السيرة الذاتية", "السيره الذاتيه",
)

# أي إشارة من هذه القائمة تجعل المستند CV محتملًا؛ لا يوجد عدّ قد يضاعف
# العبارات المتداخلة أو المرادفات.
STRONG_CV_TEXT_HINTS = (
    "curriculum vitae", "cv", "c v", "resume",
    "work experience", "professional experience", "employment history", "experience",
    "education", "academic qualifications", "qualifications",
    "skills", "core competencies", "technical skills",
    "certifications", "certificates", "projects", "objective",
    "bachelor", "bachelor's", "languages", "employment", "references",
    "السيرة الذاتية", "السيره الذاتيه",
    "بكالوريوس", "خبرة", "الخبرة", "خبرات", "الخبرات",
    "المهارات", "مهارات", "التعليم", "تعليم",
    "المؤهلات", "مؤهلات", "المؤهل", "المشاريع", "مشاريع",
    "الدورات", "دورات", "الشهادات", "شهادات", "اللغات", "التدريب",
)

# إشارات مفيدة لكنها شائعة أيضًا في الفواتير والتذاكر؛ لا تتغلب وحدها على نوع
# مستند سلبي صريح.
WEAK_CV_TEXT_HINTS = (
    "contact", "email", "e-mail", "phone", "mobile", "summary",
    "التواصل", "البريد الالكتروني", "الهاتف", "الجوال", "ملخص",
)

INVOICE_FILENAME_HINTS = (
    "invoice", "receipt", "quotation", "quote", "purchase order",
    "فاتورة", "الفاتورة", "ايصال", "الايصال", "عرض سعر", "امر شراء",
)

INVOICE_TYPE_TEXT_HINTS = (
    "tax invoice", "invoice", "receipt", "quotation", "purchase order",
    "فاتورة ضريبية", "فاتورة", "الفاتورة", "ايصال", "الايصال",
    "عرض سعر", "امر شراء",
)

INVOICE_DETAIL_TEXT_HINTS = (
    "invoice number", "amount due", "receipt number", "quotation number",
    "vat number", "رقم الفاتورة", "المبلغ المستحق", "رقم الايصال",
    "ضريبة القيمة المضافة",
)

TICKET_FILENAME_HINTS = (
    "ticket", "boarding pass", "booking", "reservation", "itinerary", "flight ticket",
    "تذكرة", "التذكرة", "بطاقة صعود", "حجز", "الحجز", "خط سير الرحلة",
)

TICKET_TYPE_TEXT_HINTS = (
    "boarding pass", "flight ticket", "ticket number", "booking confirmation",
    "reservation confirmation", "ticket", "تذكرة", "التذكرة",
    "بطاقة صعود", "تاكيد الحجز",
)

TICKET_DETAIL_TEXT_HINTS = (
    "ticket number", "pnr", "boarding time", "gate", "seat",
    "رقم التذكرة", "البوابة", "المقعد",
)

SKIP_REASONS = frozenset({
    "invoice_keywords",
    "ticket_keywords",
    "no_cv_signals",
    "unsupported_attachment",
    "text_too_short_no_cv_filename_signal",
})

_ARABIC_DIACRITICS_RE = re.compile(
    r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]"
)


@dataclass(frozen=True)
class CVDetectionResult:
    """قرار لا يحتوي إلا رموزًا ثابتة وآمنة للسجل."""

    is_possible_cv: bool
    reason: str
    skip_reason: str | None = None


def _norm(value: str | None) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = _ARABIC_DIACRITICS_RE.sub("", text.replace("ـ", ""))
    for source, target in (
        ("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"),
        ("ة", "ه"), ("ى", "ي"),
    ):
        text = text.replace(source, target)
    # isalnum يفصل أيضًا علامات الترقيم العربية مثل «،» مع إبقاء الحروف العربية.
    text = "".join(char if char.isalnum() else " " for char in text)
    return " ".join(text.split())


def _contains_phrase(normalized_text: str, hint: str) -> bool:
    normalized_hint = _norm(hint)
    return bool(normalized_hint) and f" {normalized_hint} " in f" {normalized_text} "


def _has_any(normalized_text: str, hints: tuple[str, ...]) -> bool:
    return any(_contains_phrase(normalized_text, hint) for hint in hints)


def _filename_has_cv(normalized_stem: str) -> bool:
    if _has_any(normalized_stem, FILENAME_CV_HINTS):
        return True
    compact = normalized_stem.replace(" ", "")
    return bool(
        compact.endswith("cv")
        or re.fullmatch(r"cv\d{2,4}", compact)
    )


def _clear_negative_document(filename_text: str, preview_text: str,
                             filename_hints: tuple[str, ...],
                             type_text_hints: tuple[str, ...],
                             detail_text_hints: tuple[str, ...]) -> bool:
    """الكلمة المهنية المنفردة لا تكفي؛ نطلب بنية مستند أو قرينتي اسم+نص."""
    filename_signal = _has_any(filename_text, filename_hints)
    if filename_signal and not preview_text:
        return True  # صورة واضحة النوع من اسمها، بلا أي نص CV مضاد
    has_type = _has_any(preview_text, type_text_hints)
    has_strong_detail = _has_any(preview_text, detail_text_hints)
    return has_strong_detail and (filename_signal or has_type)


def is_possible_cv_filename(filename: str | None) -> bool:
    """هل الاسم يحمل إشارة CV صريحة؟ لا يُستخدم منفردًا لاتخاذ قرار skip."""
    if not filename or Path(filename).suffix.lower() not in SUPPORTED_EXTENSIONS:
        return False
    return _filename_has_cv(_norm(Path(filename).stem))


def is_possible_cv_text(text: str | None) -> bool:
    """هل النص نفسه يحمل إشارة CV صريحة، من دون تطبيق قرار الاستبعاد؟"""
    normalized = _norm(text)
    return _has_any(normalized, STRONG_CV_TEXT_HINTS + WEAK_CV_TEXT_HINTS)


def classify_attachment(filename: str | None, extracted_preview: str | None) -> CVDetectionResult:
    """يصنّف مرفقًا بعد التحقق الأمني واستخراج معاينة نصية محلية.

    المستند الغامض يُقبل كمحتمل حفاظًا على عدم فقد CV حقيقية. لا يُستبعد إلا
    مستند سلبي واضح أو نص شبه فارغ بلا أي إشارة CV في الاسم/النص.
    """
    extension = Path(filename or "").suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        return CVDetectionResult(False, "unsupported_attachment", "unsupported_attachment")

    filename_text = _norm(Path(filename or "").stem)
    preview_text = _norm(extracted_preview)
    filename_has_cv = _filename_has_cv(filename_text)
    has_strong_cv_text = _has_any(preview_text, STRONG_CV_TEXT_HINTS)
    has_weak_cv_text = _has_any(preview_text, WEAK_CV_TEXT_HINTS)

    # إشارات CV الصريحة تتغلب على الكلمات السلبية؛ قد يذكر CV لمحاسب فواتير/تذاكر.
    if has_strong_cv_text:
        return CVDetectionResult(True, "cv_text_signal")
    if filename_has_cv:
        return CVDetectionResult(True, "cv_filename_signal")

    if _clear_negative_document(
            filename_text, preview_text,
            INVOICE_FILENAME_HINTS, INVOICE_TYPE_TEXT_HINTS,
            INVOICE_DETAIL_TEXT_HINTS):
        return CVDetectionResult(False, "invoice_keywords", "invoice_keywords")
    if _clear_negative_document(
            filename_text, preview_text,
            TICKET_FILENAME_HINTS, TICKET_TYPE_TEXT_HINTS,
            TICKET_DETAIL_TEXT_HINTS):
        return CVDetectionResult(False, "ticket_keywords", "ticket_keywords")

    # كلمات التواصل/الملخص وحدها تكفي للحفاظ على المستند كـCV محتمل، ما لم يكن
    # نوعه السلبي واضحًا كما في الفرعين السابقين.
    if has_weak_cv_text:
        return CVDetectionResult(True, "cv_text_signal")

    visible_chars = len(preview_text.replace(" ", ""))
    if visible_chars < MIN_MEANINGFUL_TEXT_CHARS:
        reason = "text_too_short_no_cv_filename_signal"
        return CVDetectionResult(False, reason, reason)

    # لا توجد قرينة كافية للاستبعاد: القرار المحافظ هو المتابعة إلى المراجعة الذكية.
    return CVDetectionResult(True, "conservative_possible_cv")
