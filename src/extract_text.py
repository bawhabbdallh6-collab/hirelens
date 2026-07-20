"""استخراج النص من ملفات السير الذاتية: PDF / DOCX / TXT (+ OCR اختياري للسير المصورة)."""
from __future__ import annotations

import io
from pathlib import Path

import fitz  # PyMuPDF

import config
import file_security


class ExtractionError(Exception):
    """فشل استخراج نص صالح من الملف."""


def _ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _pdf_text(data: bytes, max_pages: int | None = None) -> str:
    with fitz.open(stream=data, filetype="pdf") as doc:
        # سقف صلب لعدد الصفحات مهما بلغ حجم المستند (مقاومة استنزاف).
        hard_cap = file_security.PDF_MAX_PAGES
        page_count = min(len(doc), hard_cap) if max_pages is None else min(
            len(doc), max_pages, hard_cap)
        return "\n".join(doc[page_number].get_text() for page_number in range(page_count))


def _pdf_ocr(data: bytes, max_pages: int = 5) -> str:
    """OCR بسيط وآمن: يُستخدم فقط إذا كان Tesseract مثبتًا والنص العادي شبه فارغ.

    يتخطى أي صفحة تتجاوز حد مساحة الرسم (قنبلة أبعاد) بدل إسقاط الاستخراج كله.
    """
    import pytesseract
    from PIL import Image

    dpi = 200
    scale = dpi / 72.0
    parts = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in list(doc)[:max_pages]:
            try:
                rect = page.rect
                file_security.assert_safe_render_area(rect.width, rect.height, scale)
            except file_security.FileSecurityError:
                continue  # تخطِّ الصفحة العملاقة بأمان
            pix = page.get_pixmap(dpi=dpi)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            parts.append(pytesseract.image_to_string(img, lang="ara+eng"))
    return "\n".join(parts)


def _docx_text(data: bytes) -> str:
    # فحص بنية الأرشيف ضد قنابل فك الضغط قبل تسليمه لـ python-docx.
    file_security.assert_safe_docx(data)
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)


def extract_preview_text(file_name: str, data: bytes, *, max_pdf_pages: int = 3,
                         max_chars: int = 12000) -> str:
    """يستخرج نصًا محليًا محدودًا من بداية PDF/DOCX لأغراض كشف CV فقط.

    بخلاف :func:`extract_text` لا يرفض النص القصير؛ طبقة الكشف تحتاج رؤيته كي
    تميّز CV قصيرة/ممسوحة من مستند غير CV. لا يُرجع أي رسالة خطأ من مكتبات
    التحليل، ولا يستدعي أي خدمة خارجية.
    """
    ext = Path(file_name).suffix.lower()
    try:
        if ext == ".pdf":
            text = _pdf_text(data, max_pages=max_pdf_pages)
            if len(text.strip()) < config.MIN_EXTRACT_CHARS and _ocr_available():
                text = _pdf_ocr(data, max_pages=max_pdf_pages)
        elif ext == ".docx":
            # DOCX لا يوفّر مفهوم الصفحات دون محرّك تنسيق؛ نقرأ بداية المحتوى.
            text = _docx_text(data)
        else:
            raise ExtractionError("صيغة مرفق غير مدعومة للمعاينة")
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("تعذّر استخراج معاينة نصية آمنة من المرفق") from exc
    return text.strip()[:max_chars]


def extract_text(file_name: str, data: bytes, *, allow_short: bool = False) -> dict:
    """يستخرج النص من الملف.

    يرجع: {"raw_text": str, "ocr_used": bool, "warning": str|None}
    يرمي ExtractionError إذا كان الملف غير مدعوم أو النص فارغًا. وعند
    allow_short=False يرفض أيضًا النص الأقصر من الحد المكوّن.
    """
    ext = Path(file_name).suffix.lower()
    ocr_used = False
    warning = None

    try:
        if ext == ".pdf":
            text = _pdf_text(data)
            if len(text.strip()) < config.MIN_EXTRACT_CHARS and _ocr_available():
                text = _pdf_ocr(data)
                ocr_used = True
        elif ext == ".docx":
            text = _docx_text(data)
        elif ext == ".doc":
            # صيغة doc القديمة غير مدعومة مباشرة — نحاول قراءتها كـ docx ثم نفشل بوضوح
            try:
                text = _docx_text(data)
            except Exception as exc:
                raise ExtractionError(
                    "صيغة .doc القديمة غير مدعومة — اطلب من المتقدم إرسال PDF أو DOCX"
                ) from exc
        elif ext == ".txt":
            text = data.decode("utf-8", errors="replace")
        else:
            raise ExtractionError(
                "صيغة مرفق غير مدعومة لاستخراج النص")
    except ExtractionError:
        raise
    except Exception as exc:
        raise ExtractionError("تعذّر استخراج نص صالح من المرفق") from exc

    text = text.strip()
    if not text or (len(text) < config.MIN_EXTRACT_CHARS and not allow_short):
        raise ExtractionError(
            "النص المستخرج شبه فارغ — الملف غالبًا سيرة مصورة (سكان) ويحتاج OCR. "
            "ثبّت Tesseract لتفعيل OCR التلقائي أو اطلب نسخة نصية.")
    if len(text) < config.SHORT_TEXT_WARN_CHARS:
        warning = "النص المستخرج قصير جدًا — قد يكون الملف ناقصًا أو يحتاج OCR."

    return {"raw_text": text, "ocr_used": ocr_used, "warning": warning}
