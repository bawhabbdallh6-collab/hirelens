"""Pure normalization and validation helpers for editing jobs.

This module deliberately has no Streamlit, Supabase, or matcher imports so the
job-edit rules can be tested locally without starting any external service.
"""
from __future__ import annotations

import math
import re
from numbers import Real
from typing import Any, Iterable


JOB_STATUSES = frozenset({"open", "paused", "closed"})

# Only columns already edited by the current add-job form are writable.
ALLOWED_JOB_UPDATE_FIELDS = frozenset({
    "job_title",
    "department",
    "required_specialization",
    "minimum_years_experience",
    "maximum_years_experience",
    "location",
    "salary_min",
    "salary_max",
    "status",
    "description",
})

REQUIREMENT_INPUT_FIELDS = {
    "required_skills": "required_skill",
    "preferred_skills": "preferred_skill",
    "certifications": "certification",
    "languages": "language",
    "must_have": "must_have",
}
EDITABLE_REQUIREMENT_TYPES = frozenset(REQUIREMENT_INPUT_FIELDS.values())

# These are the editable job columns read by matcher.compute_match. Salary is
# compared as one effective range because matcher uses it only when both bounds
# are present and non-zero.
MATCHING_JOB_FIELDS = frozenset({
    "required_specialization",
    "minimum_years_experience",
    "location",
})
MATCHING_REQUIREMENT_TYPES = frozenset({
    "required_skill",
    "preferred_skill",
    "certification",
    "language",
    "must_have",
    "nice_to_have",
})

_LIST_SEPARATOR = re.compile(r"[,،;\n\r]+")


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _clean_number(value: Any, *, zero_is_empty: bool = False) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if zero_is_empty and number == 0:
        return None
    return int(number) if number.is_integer() else number


def split_comma_values(value: Any) -> list[str]:
    """Split comma/newline text, trim it, and remove simple duplicates."""
    if value is None:
        return []
    source = value if isinstance(value, (list, tuple, set)) else _LIST_SEPARATOR.split(str(value))
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in source:
        text = _clean_text(item)
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(text)
    return cleaned


def _language_rows(value: Any) -> list[dict]:
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in split_comma_values(value):
        language, separator, level = item.replace("：", ":").partition(":")
        language = language.strip()
        level = (level.strip() if separator else "") or "intermediate"
        if not language:
            continue
        key = (language.casefold(), level.casefold())
        if key in seen:
            continue
        seen.add(key)
        rows.append({"type": "language", "value": language, "level": level})
    return rows


def normalize_job_update_input(values: dict[str, Any]) -> dict:
    """Normalize UI values into a jobs patch plus replacement requirements.

    Unknown keys are retained only as safe field names in ``unknown_fields``;
    they are never copied into the database patch.
    """
    known = ALLOWED_JOB_UPDATE_FIELDS | frozenset(REQUIREMENT_INPUT_FIELDS)
    unknown_fields = tuple(sorted(str(key) for key in set(values) - known))

    job: dict[str, Any] = {}
    for field in ALLOWED_JOB_UPDATE_FIELDS:
        if field not in values:
            continue
        value = values[field]
        if field in {"minimum_years_experience", "maximum_years_experience"}:
            job[field] = _clean_number(value)
        elif field in {"salary_min", "salary_max"}:
            # The existing add-job form treats zero as an unspecified salary.
            job[field] = _clean_number(value, zero_is_empty=True)
        else:
            job[field] = _clean_text(value)

    requirements: list[dict] = []
    for input_field, requirement_type in REQUIREMENT_INPUT_FIELDS.items():
        if input_field not in values:
            continue
        if requirement_type == "language":
            requirements.extend(_language_rows(values[input_field]))
            continue
        requirements.extend(
            {"type": requirement_type, "value": item, "level": None}
            for item in split_comma_values(values[input_field])
        )

    return {
        "job": job,
        "requirements": requirements,
        "unknown_fields": unknown_fields,
    }


def _error(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _is_number(value: Any) -> bool:
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def validate_job_update(normalized: dict) -> dict:
    """Return structured Arabic validation errors for normalized job data."""
    job = normalized.get("job") or {}
    errors: list[dict[str, str]] = []

    if normalized.get("unknown_fields"):
        errors.append(_error("UNKNOWN_JOB_FIELDS", "توجد حقول غير مسموح بتعديلها."))
    if not _clean_text(job.get("job_title")):
        errors.append(_error("JOB_TITLE_REQUIRED", "المسمى الوظيفي مطلوب."))
    if not _clean_text(job.get("required_specialization")):
        errors.append(_error("JOB_SPECIALIZATION_REQUIRED", "التخصص المطلوب مطلوب."))

    minimum = job.get("minimum_years_experience")
    maximum = job.get("maximum_years_experience")
    if not _is_number(minimum):
        errors.append(_error("MIN_EXPERIENCE_INVALID", "الحد الأدنى للخبرة يجب أن يكون رقمًا."))
    elif minimum < 0:
        errors.append(_error("MIN_EXPERIENCE_NEGATIVE", "الحد الأدنى للخبرة لا يمكن أن يقل عن صفر."))
    if maximum is not None:
        if not _is_number(maximum):
            errors.append(_error("MAX_EXPERIENCE_INVALID", "الحد الأعلى للخبرة يجب أن يكون رقمًا."))
        elif maximum < 0:
            errors.append(_error("MAX_EXPERIENCE_NEGATIVE", "الحد الأعلى للخبرة لا يمكن أن يقل عن صفر."))
        elif _is_number(minimum) and maximum < minimum:
            errors.append(_error(
                "MAX_EXPERIENCE_BELOW_MINIMUM",
                "الحد الأعلى للخبرة يجب أن يكون أكبر من أو يساوي الحد الأدنى.",
            ))

    salary_min = job.get("salary_min")
    salary_max = job.get("salary_max")
    if salary_min is not None:
        if not _is_number(salary_min):
            errors.append(_error("SALARY_MIN_INVALID", "الراتب الأدنى يجب أن يكون رقمًا."))
        elif salary_min < 0:
            errors.append(_error("SALARY_MIN_NEGATIVE", "الراتب الأدنى لا يمكن أن يقل عن صفر."))
    if salary_max is not None:
        if not _is_number(salary_max):
            errors.append(_error("SALARY_MAX_INVALID", "الراتب الأعلى يجب أن يكون رقمًا."))
        elif salary_max < 0:
            errors.append(_error("SALARY_MAX_NEGATIVE", "الراتب الأعلى لا يمكن أن يقل عن صفر."))
        elif _is_number(salary_min) and salary_max < salary_min:
            errors.append(_error(
                "SALARY_MAX_BELOW_MINIMUM",
                "الراتب الأعلى يجب أن يكون أكبر من أو يساوي الراتب الأدنى.",
            ))

    status = job.get("status")
    if status not in JOB_STATUSES:
        errors.append(_error("JOB_STATUS_INVALID", "حالة الوظيفة غير صالحة."))

    requirement_result = validate_job_requirements(normalized.get("requirements") or [])
    errors.extend(requirement_result["errors"])
    return {"ok": not errors, "errors": errors}


def validate_job_update_columns(updates: Any) -> dict:
    """Validate a partial jobs-table patch against the strict allowlist."""
    if not isinstance(updates, dict) or not updates:
        return {
            "ok": False,
            "errors": [_error("JOB_UPDATE_EMPTY", "لا توجد تغييرات صالحة للحفظ.")],
        }
    unknown = set(updates) - ALLOWED_JOB_UPDATE_FIELDS
    if unknown:
        return {
            "ok": False,
            "errors": [_error("UNKNOWN_JOB_FIELDS", "توجد حقول غير مسموح بتعديلها.")],
        }
    return {"ok": True, "errors": []}


def validate_job_requirements(requirements: Any) -> dict:
    """Validate normalized replacement rows without accepting DB-owned keys."""
    errors: list[dict[str, str]] = []
    if not isinstance(requirements, list):
        return {
            "ok": False,
            "errors": [_error("JOB_REQUIREMENTS_INVALID", "صيغة متطلبات الوظيفة غير صالحة.")],
        }
    allowed_keys = {"type", "value", "level"}
    for row in requirements:
        if not isinstance(row, dict) or set(row) - allowed_keys:
            errors.append(_error("JOB_REQUIREMENT_FIELDS_INVALID", "حقول متطلبات الوظيفة غير صالحة."))
            continue
        if row.get("type") not in EDITABLE_REQUIREMENT_TYPES:
            errors.append(_error("JOB_REQUIREMENT_TYPE_INVALID", "نوع متطلب الوظيفة غير صالح."))
        if not _clean_text(row.get("value")):
            errors.append(_error("JOB_REQUIREMENT_VALUE_REQUIRED", "قيمة متطلب الوظيفة لا يمكن أن تكون فارغة."))
    return {"ok": not errors, "errors": errors}


def requirements_to_form_input(requirements: Iterable[dict] | None) -> dict[str, str]:
    """Convert stored requirement rows back to editable comma-separated text."""
    grouped = {field: [] for field in REQUIREMENT_INPUT_FIELDS}
    type_to_input = {value: key for key, value in REQUIREMENT_INPUT_FIELDS.items()}
    seen = {field: set() for field in REQUIREMENT_INPUT_FIELDS}
    for row in requirements or []:
        input_field = type_to_input.get(row.get("type"))
        value = _clean_text(row.get("value"))
        if not input_field or not value:
            continue
        display = value
        if row.get("type") == "language":
            display = f"{value}: {_clean_text(row.get('level')) or 'intermediate'}"
        key = display.casefold()
        if key not in seen[input_field]:
            seen[input_field].add(key)
            grouped[input_field].append(display)
    return {field: ", ".join(items) for field, items in grouped.items()}


def changed_job_fields(old_job: dict, new_job: dict) -> dict:
    """Return only editable fields whose normalized values actually changed."""
    changed: dict[str, Any] = {}
    for field, new_value in new_job.items():
        if field not in ALLOWED_JOB_UPDATE_FIELDS:
            continue
        old_value = old_job.get(field)
        if field in {"department", "location", "description", "job_title", "required_specialization", "status"}:
            old_value = _clean_text(old_value)
        elif field in {"salary_min", "salary_max"}:
            old_value = _clean_number(old_value, zero_is_empty=True)
        else:
            old_value = _clean_number(old_value)
        if old_value != new_value:
            changed[field] = new_value
    return changed


def _canonical_requirements(requirements: Iterable[dict] | None) -> frozenset[tuple[str, str, str]]:
    rows: set[tuple[str, str, str]] = set()
    for row in requirements or []:
        requirement_type = row.get("type")
        if requirement_type not in EDITABLE_REQUIREMENT_TYPES:
            continue
        value = _clean_text(row.get("value"))
        if not value:
            continue
        level = _clean_text(row.get("level")) if requirement_type == "language" else None
        rows.add((requirement_type, value.casefold(), (level or "intermediate").casefold()
                  if requirement_type == "language" else ""))
    return frozenset(rows)


def requirements_have_changed(old_requirements: Iterable[dict] | None,
                              new_requirements: Iterable[dict] | None) -> bool:
    """Compare the matcher-visible meaning, ignoring case/order/duplicates."""
    return _canonical_requirements(old_requirements) != _canonical_requirements(new_requirements)


def requirements_need_storage_update(old_requirements: Iterable[dict] | None,
                                     new_requirements: Iterable[dict] | None) -> bool:
    """Detect editable-row changes, including casing and stored duplicates."""
    def rows(requirements: Iterable[dict] | None) -> list[tuple[str, str, str]]:
        result: list[tuple[str, str, str]] = []
        for row in requirements or []:
            requirement_type = row.get("type")
            value = _clean_text(row.get("value"))
            if requirement_type not in EDITABLE_REQUIREMENT_TYPES or not value:
                continue
            level = ((_clean_text(row.get("level")) or "intermediate")
                     if requirement_type == "language" else "")
            result.append((requirement_type, value, level))
        return sorted(result)

    return rows(old_requirements) != rows(new_requirements)


def _effective_salary_range(job: dict) -> tuple[Any, Any] | None:
    minimum = _clean_number(job.get("salary_min"), zero_is_empty=True)
    maximum = _clean_number(job.get("salary_max"), zero_is_empty=True)
    return (minimum, maximum) if minimum is not None and maximum is not None else None


def job_update_requires_rematch(old_job: dict, new_job: dict,
                                old_requirements: Iterable[dict] | None = None,
                                new_requirements: Iterable[dict] | None = None) -> bool:
    """Decide whether the current rule-based matcher could produce new scores."""
    old_status = old_job.get("status") or "open"
    new_status = new_job.get("status", old_status) or "open"
    if new_status != "open":
        return False
    if old_status != "open":
        return True

    for field in MATCHING_JOB_FIELDS:
        old_value = old_job.get(field)
        new_value = new_job.get(field, old_value)
        if field == "minimum_years_experience":
            old_value = _clean_number(old_value) or 0
            new_value = _clean_number(new_value) or 0
        else:
            old_value = (_clean_text(old_value) or "").casefold()
            new_value = (_clean_text(new_value) or "").casefold()
        if old_value != new_value:
            return True

    if _effective_salary_range(old_job) != _effective_salary_range({**old_job, **new_job}):
        return True
    return requirements_have_changed(old_requirements, new_requirements)
