"""Security regression tests for the file-handling hardening (HL-SEC-001/002/003).

All fixtures are synthetic and non-malicious:
- The "zip bomb" is a few KB of compressible bytes checked against a
  temporarily-lowered threshold — it never allocates large memory.
- The "dimension bomb" is a PDF page with large declared dimensions; the guard
  runs before any pixmap is rendered, so nothing is actually rasterized.

No network, no Supabase, no real malware.
"""
from __future__ import annotations

import io
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "dashboard"))  # excel_export lives here

import file_security  # noqa: E402


def _zip_with(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class DocxDecompressionBombTests(unittest.TestCase):
    """HL-SEC-001: DOCX zip-bomb / zip-slip rejected before python-docx parses."""

    def test_01_legit_small_docx_passes(self):
        from docx import Document  # python-docx is a project dependency
        document = Document()
        document.add_paragraph("مرشح تجريبي — سيرة ذاتية قصيرة للاختبار")
        buffer = io.BytesIO()
        document.save(buffer)
        # Must not raise, and the parser sink must extract its text.
        file_security.assert_safe_docx(buffer.getvalue())
        import extract_text
        text = extract_text.extract_text(
            "cv.docx", buffer.getvalue(), allow_short=True)["raw_text"]
        self.assertIn("مرشح", text)

    def test_02_high_ratio_entry_rejected_by_bounded_read(self):
        # 8 KB of zeros compresses to a few dozen bytes; against a lowered cap
        # the bounded reader aborts — proving it never trusts declared size.
        bomb = _zip_with({"word/document.xml": b"\x00" * 8192})
        with patch.object(file_security, "MAX_DOCX_ENTRY_UNCOMPRESSED", 1024):
            with self.assertRaises(file_security.FileSecurityError) as ctx:
                file_security.assert_safe_docx(bomb)
        self.assertEqual(ctx.exception.args[0], "DOCX_ENTRY_TOO_LARGE")

    def test_03_total_uncompressed_cap_enforced(self):
        archive = _zip_with({f"f{i}.bin": b"\x00" * 4096 for i in range(6)})
        with patch.object(file_security, "MAX_DOCX_TOTAL_UNCOMPRESSED", 10000):
            with self.assertRaises(file_security.FileSecurityError) as ctx:
                file_security.assert_safe_docx(archive)
        self.assertEqual(ctx.exception.args[0], "DOCX_TOTAL_TOO_LARGE")

    def test_04_too_many_entries_rejected(self):
        archive = _zip_with({f"e{i}.txt": b"x" for i in range(20)})
        with patch.object(file_security, "MAX_DOCX_ENTRIES", 8):
            with self.assertRaises(file_security.FileSecurityError) as ctx:
                file_security.assert_safe_docx(archive)
        self.assertEqual(ctx.exception.args[0], "DOCX_TOO_MANY_ENTRIES")

    def test_05_zip_slip_entry_name_rejected(self):
        for bad_name in ("../evil.xml", "/etc/passwd", "a/../../b.xml"):
            archive = _zip_with({bad_name: b"data"})
            with self.assertRaises(file_security.FileSecurityError) as ctx:
                file_security.assert_safe_docx(archive)
            self.assertEqual(ctx.exception.args[0], "DOCX_UNSAFE_ENTRY_NAME")

    def test_06_non_zip_docx_rejected(self):
        with self.assertRaises(file_security.FileSecurityError) as ctx:
            file_security.assert_safe_docx(b"PK\x03\x04 not really a zip")
        self.assertEqual(ctx.exception.args[0], "DOCX_NOT_A_ZIP")

    def test_07_validate_resume_file_rejects_bomb_docx(self):
        archive = _zip_with({"word/document.xml": b"\x00" * 8192})
        with patch.object(file_security, "MAX_DOCX_ENTRY_UNCOMPRESSED", 1024):
            result = file_security.validate_resume_file("cv.docx", archive)
        self.assertFalse(result["valid"])
        self.assertIn("DOCX", "".join(
            ch for ch in result["reason"] if ch.isascii()) + "قنبلة")


class UploadGateTests(unittest.TestCase):
    """Extension / MIME / magic-byte / path spoofing at the single gate."""

    def test_08_double_extension_rejected(self):
        self.assertFalse(
            file_security.validate_resume_file("resume.pdf.exe", b"%PDF-1.4")["valid"])

    def test_09_magic_byte_mismatch_rejected(self):
        # Declared .pdf but ZIP magic content — content/type disagreement.
        self.assertFalse(
            file_security.validate_resume_file("resume.pdf", b"PK\x03\x04zzz")["valid"])

    def test_10_path_traversal_and_nullbyte_names_rejected(self):
        for name in ("../../etc/passwd.pdf", "a/b.pdf", "cv\x00.pdf"):
            self.assertFalse(
                file_security.validate_resume_file(name, b"%PDF-1.4")["valid"])

    def test_11_empty_and_oversize_rejected(self):
        self.assertFalse(file_security.validate_resume_file("cv.pdf", b"")["valid"])
        big = b"%PDF-" + b"0" * (file_security.MAX_FILE_SIZE_BYTES + 1)
        self.assertFalse(file_security.validate_resume_file("cv.pdf", big)["valid"])

    def test_12_disallowed_extension_rejected(self):
        self.assertFalse(
            file_security.validate_resume_file("cv.svg", b"<svg/>")["valid"])
        self.assertFalse(
            file_security.validate_resume_file("cv.doc", b"\xd0\xcf\x11\xe0")["valid"])


class PdfRenderBombTests(unittest.TestCase):
    """HL-SEC-002: PDF dimension/page bombs are bounded before rasterizing."""

    def test_13_normal_page_area_allowed(self):
        # A4 at 2x ~ 2.8 MP — well under the 40 MP guard.
        file_security.assert_safe_render_area(595, 842, 2.0)

    def test_14_giant_page_area_rejected(self):
        with self.assertRaises(file_security.FileSecurityError) as ctx:
            file_security.assert_safe_render_area(20000, 20000, 1.5)
        self.assertEqual(ctx.exception.args[0], "PDF_RENDER_AREA_TOO_LARGE")

    def test_15_preview_skips_oversized_pages(self):
        import fitz
        document = fitz.open()
        document.new_page(width=200, height=200)      # safe
        document.new_page(width=30000, height=30000)  # dimension bomb
        pdf_bytes = document.tobytes()
        document.close()
        import resume_preview
        pages = resume_preview.pdf_preview_pages(pdf_bytes, max_pages=10)
        # The safe page renders; the giant page is skipped, never rasterized.
        self.assertEqual(len(pages), 1)

    def test_16_pdf_text_respects_hard_page_cap(self):
        import fitz
        document = fitz.open()
        for _ in range(5):
            page = document.new_page(width=300, height=300)
            page.insert_text((20, 40), "HireLens page")
        pdf_bytes = document.tobytes()
        document.close()
        import extract_text
        with patch.object(file_security, "PDF_MAX_PAGES", 2):
            text = extract_text._pdf_text(pdf_bytes)
        # With a cap of 2, only two pages' worth of text is present.
        self.assertEqual(text.count("HireLens page"), 2)


class ExcelFormulaInjectionTests(unittest.TestCase):
    """HL-SEC-003: leading =,+,-,@ AND tab/CR/LF are neutralized."""

    def test_17_formula_prefixes_neutralized(self):
        import excel_export
        for payload in ("=1+1", "+1", "-1", "@SUM(A1)",
                        "\t=cmd", "\r=cmd", "\n=cmd",
                        '=HYPERLINK("http://x","clickme")'):
            out = excel_export.safe_excel_value(payload)
            self.assertTrue(out.startswith("'"), payload.encode("unicode_escape"))

    def test_18_benign_values_unchanged(self):
        import excel_export
        for value in ("محمد الأحمد", "Riyadh", "5 سنوات", "name@company — note"):
            self.assertEqual(excel_export.safe_excel_value(value), value)
        self.assertEqual(excel_export.safe_excel_value(42), 42)
        self.assertEqual(excel_export.safe_excel_value(None), None)


if __name__ == "__main__":
    unittest.main(verbosity=1)
