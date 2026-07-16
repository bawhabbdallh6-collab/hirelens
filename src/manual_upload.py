"""معالجة سيرة ذاتية مرفوعة يدويًا من الداشبورد.

نفس مسار الـ pipeline (hash → منع تكرار → استخراج → تحليل AI → حفظ → مطابقة)
لكن بدون Gmail: source_email_id تُحفظ null في جدول resumes.
"""
from __future__ import annotations

from typing import Callable, Optional

import ai_parser
from candidate_mapping import to_candidate_row
import extract_text
import file_security
import matcher
import user_storage


def process_uploaded_cv(file_name: str, file_bytes: bytes,
                        on_step: Optional[Callable[[str], None]] = None, *,
                        repository: user_storage.UserStorage) -> dict:
    """يعالج ملف سيرة مرفوعًا يدويًا ويرجع ملخص النتيجة.

    يرجع dict:
      status: "duplicate" | "processed"
      candidate: {name, specialization, years, email, phone, confidence}
      best_match: {job_title, score, hard_filter_failed} | None
      candidate_id, resume_id, is_new, ocr_used, warning
    يرمي FileSecurityError / ExtractionError / AIParseError / أي استثناء Supabase كما هي —
    والواجهة تعرضها برسالة واضحة.
    """
    def step(msg: str):
        if on_step:
            on_step(msg)

    valid = file_security.validate_resume_file(file_name, file_bytes)
    if not valid["valid"]:
        raise file_security.FileSecurityError(valid["reason"])

    # 1) hash + منع التكرار
    if not isinstance(repository, user_storage.UserStorage):
        raise user_storage.UserStorageError("USER_STORAGE_REQUIRED")
    fhash = user_storage.file_hash(file_bytes)
    existing_resume = repository.resume_by_hash(fhash)
    if existing_resume:
        recovered = repository.ensure_matches_for_existing_resume(
            existing_resume["candidate_id"], existing_resume["id"])
        return {"status": "duplicate", "matches_created": recovered["created"]}
    step("تم رفع الملف والتحقق أنه غير مكرر")

    # 2) استخراج النص
    extracted = extract_text.extract_text(file_name, file_bytes)
    step("تم استخراج النص" + (" (عبر OCR)" if extracted["ocr_used"] else ""))

    # 3) تحليل بالذكاء الاصطناعي
    parsed = ai_parser.parse_cv_text(extracted["raw_text"])
    step("تم تحليل السيرة بالذكاء الاصطناعي")

    # 4) حفظ المرشح + السيرة (source_email_id = null لأن المصدر ليس Gmail)
    row = to_candidate_row(parsed)
    candidate_id, is_new = repository.upsert_candidate(row)
    resume_id = repository.save_resume(
        candidate_id=candidate_id, file_name=file_name, file_data=file_bytes,
        fhash=fhash, raw_text=extracted["raw_text"], extracted_json=parsed,
        email_log_id=None, ocr_used=extracted["ocr_used"],
        specialization=row["specialization"])
    step("تم حفظ المرشح ورفع الملف إلى التخزين")

    # 5) المطابقة مع كل الوظائف المفتوحة
    row["raw_text"] = extracted["raw_text"]
    matches = []
    for job in repository.open_jobs():
        reqs = repository.job_requirements(job["id"])
        m = matcher.compute_match(row, job, reqs)
        repository.save_match(candidate_id, job["id"], resume_id, m)
        matches.append({"job_title": job["job_title"], "score": m["total_score"],
                        "hard_filter_failed": m["hard_filter_failed"]})
    step(f"تم حساب المطابقة مع {len(matches)} وظيفة مفتوحة")

    best = max(matches, key=lambda x: x["score"]) if matches else None
    return {
        "status": "processed",
        "candidate_id": candidate_id,
        "resume_id": resume_id,
        "is_new": is_new,
        "ocr_used": extracted["ocr_used"],
        "warning": extracted["warning"],
        "candidate": {
            "name": row["full_name"],
            "specialization": row["specialization"],
            "years": row.get("years_of_experience"),
            "email": row.get("email"),
            "phone": row.get("phone"),
            "confidence": row.get("confidence_score"),
        },
        "best_match": best,
    }
