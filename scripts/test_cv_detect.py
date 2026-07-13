r"""اختبار محلي معزول لقواعد cv_detect — بلا Gmail أو Gemini أو قاعدة بيانات.

تشغيله اختياري يدويًا من جذر المشروع:
    venv\Scripts\python.exe scripts\test_cv_detect.py
"""
from __future__ import annotations

from pathlib import Path
import sys
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import cv_detect  # noqa: E402


class CVDetectTests(unittest.TestCase):
    def test_pdf_cv_filename_and_curriculum_vitae_text_is_possible(self):
        result = cv_detect.classify_attachment(
            "Candidate_CV.pdf",
            "Curriculum Vitae\nProfessional Experience\nEducation",
        )
        self.assertTrue(result.is_possible_cv)
        self.assertIsNone(result.skip_reason)

    def test_empty_subject_is_irrelevant_when_pdf_text_has_cv_sections(self):
        # لا تستقبل الدالة subject أصلًا؛ القرار مستقل لكل مرفق.
        result = cv_detect.classify_attachment(
            "document.pdf",
            "Experience\nEducation\nSkills",
        )
        self.assertTrue(result.is_possible_cv)
        self.assertEqual(result.reason, "cv_text_signal")

    def test_arabic_cv_text_is_possible(self):
        result = cv_detect.classify_attachment(
            "document.pdf",
            "بكالوريوس\nالخبرة العملية\nالمهارات\nالشهادات",
        )
        self.assertTrue(result.is_possible_cv)

    def test_invoice_pdf_is_skipped_with_safe_reason(self):
        result = cv_detect.classify_attachment(
            "invoice_2026.pdf",
            "Tax Invoice\nInvoice number 1024\nSubtotal VAT Total\nEmail",
        )
        self.assertFalse(result.is_possible_cv)
        self.assertEqual(result.skip_reason, "invoice_keywords")

    def test_ticket_pdf_is_skipped_with_safe_reason(self):
        result = cv_detect.classify_attachment(
            "flight_ticket.pdf",
            "Booking confirmation\nBoarding pass\nTicket number 2048",
        )
        self.assertFalse(result.is_possible_cv)
        self.assertEqual(result.skip_reason, "ticket_keywords")

    def test_image_attachment_is_unsupported(self):
        result = cv_detect.classify_attachment("scan.jpg", "")
        self.assertFalse(result.is_possible_cv)
        self.assertEqual(result.skip_reason, "unsupported_attachment")

    def test_short_pdf_with_cv_filename_is_not_skipped(self):
        result = cv_detect.classify_attachment("resume.pdf", "CV")
        self.assertTrue(result.is_possible_cv)
        self.assertIsNone(result.skip_reason)

    def test_common_compact_cv_filenames_are_not_skipped(self):
        for filename in ("C.V.pdf", "résumé.pdf", "CV2026.pdf", "AhmedCV.pdf"):
            with self.subTest(filename=filename):
                result = cv_detect.classify_attachment(filename, "")
                self.assertTrue(result.is_possible_cv)

    def test_professional_invoice_word_does_not_skip_accountant_cv(self):
        result = cv_detect.classify_attachment(
            "candidate.pdf",
            "Phone\nInvoice processing and VAT reconciliation specialist",
        )
        self.assertTrue(result.is_possible_cv)

    def test_booking_words_do_not_skip_travel_candidate(self):
        result = cv_detect.classify_attachment(
            "candidate.pdf",
            "Mobile\nBooking and reservation specialist",
        )
        self.assertTrue(result.is_possible_cv)

    def test_cv_filename_wins_over_invoice_conflict(self):
        result = cv_detect.classify_attachment(
            "Candidate_CV_invoice.pdf",
            "Invoice processing and reconciliation",
        )
        self.assertTrue(result.is_possible_cv)

    def test_cv_tokens_require_boundaries(self):
        for filename in ("cvs_report.pdf", "resumed_project.pdf"):
            with self.subTest(filename=filename):
                self.assertFalse(cv_detect.is_possible_cv_filename(filename))

    def test_arabic_filename_normalization(self):
        result = cv_detect.classify_attachment("السِّــيرة-الذاتيّة.pdf", "")
        self.assertTrue(result.is_possible_cv)

    def test_empty_image_pdf_has_specific_safe_reason(self):
        result = cv_detect.classify_attachment("scan.pdf", "")
        self.assertFalse(result.is_possible_cv)
        self.assertEqual(
            result.skip_reason,
            "text_too_short_no_cv_filename_signal",
        )

    def test_ambiguous_document_is_kept_for_conservative_review(self):
        result = cv_detect.classify_attachment(
            "document.pdf",
            "This document contains a detailed personal professional narrative "
            "without a recognizable heading or document type.",
        )
        self.assertTrue(result.is_possible_cv)
        self.assertEqual(result.reason, "conservative_possible_cv")

    def test_result_does_not_echo_filename_or_text(self):
        filename = "Private Candidate Name CV.pdf"
        text = "Curriculum Vitae private.person@example.com"
        result = cv_detect.classify_attachment(filename, text)
        serialized = repr(result)
        self.assertNotIn(filename, serialized)
        self.assertNotIn("private.person@example.com", serialized)


if __name__ == "__main__":
    unittest.main()
