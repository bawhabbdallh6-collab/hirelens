"""Pure mapping from validated AI extraction data to the candidates schema."""
from __future__ import annotations

import config


def to_candidate_row(parsed: dict) -> dict:
    salary = parsed.get("expected_salary") or {}
    row = {
        "full_name": parsed["full_name"],
        "email": parsed.get("email"),
        "phone": parsed.get("phone"),
        "whatsapp_available": parsed.get("whatsapp_available"),
        "nationality": parsed.get("nationality"),
        "city": parsed.get("city"),
        "current_location": parsed.get("current_location"),
        "specialization": parsed.get("specialization") or "other",
        "job_title": parsed.get("job_title"),
        "years_of_experience": parsed.get("years_of_experience"),
        "education": parsed.get("education") or [],
        "certifications": parsed.get("certifications") or [],
        "skills": parsed.get("skills") or [],
        "software_skills": parsed.get("software_skills") or [],
        "languages": parsed.get("languages") or [],
        "previous_companies": parsed.get("previous_companies") or [],
        "projects": parsed.get("projects") or [],
        "expected_salary_amount": salary.get("amount"),
        "expected_salary_currency": salary.get("currency"),
        "notice_period": parsed.get("notice_period"),
        "cv_summary": parsed.get("cv_summary"),
        "strengths": parsed.get("strengths") or [],
        "weaknesses": parsed.get("weaknesses") or [],
        "recommended_roles": parsed.get("recommended_roles") or [],
        "confidence_score": parsed.get("confidence_score"),
        "missing_information": parsed.get("missing_information") or [],
    }
    if (row["confidence_score"] or 0) < config.LOW_CONFIDENCE_THRESHOLD:
        row["current_status"] = "needs_review"
    return row


__all__ = ["to_candidate_row"]
