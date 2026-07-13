"""Local unit tests for the pure job-edit validation rules.

This script imports no Supabase, Gmail, Gemini, or Streamlit modules.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import job_validation  # noqa: E402


BASE_INPUT = {
    "job_title": "مهندس برمجيات",
    "department": "التقنية",
    "required_specialization": "computer_science",
    "minimum_years_experience": 3,
    "maximum_years_experience": 8,
    "location": "الرياض",
    "salary_min": 10000,
    "salary_max": 18000,
    "status": "open",
    "description": "وصف داخلي",
    "required_skills": "Python, SQL",
    "preferred_skills": "Docker",
    "certifications": "AWS",
    "languages": "Arabic: fluent, English: intermediate",
    "must_have": "خبرة في الأنظمة",
}


def normalized(**changes):
    values = {**BASE_INPUT, **changes}
    return job_validation.normalize_job_update_input(values)


def error_codes(result: dict) -> set[str]:
    return {error["code"] for error in result["errors"]}


class JobUpdateValidationTests(unittest.TestCase):
    def test_01_rejects_empty_title(self):
        result = job_validation.validate_job_update(normalized(job_title="   "))
        self.assertIn("JOB_TITLE_REQUIRED", error_codes(result))

    def test_02_rejects_empty_specialization(self):
        result = job_validation.validate_job_update(
            normalized(required_specialization=" "))
        self.assertIn("JOB_SPECIALIZATION_REQUIRED", error_codes(result))

    def test_03_rejects_negative_minimum_experience(self):
        result = job_validation.validate_job_update(
            normalized(minimum_years_experience=-1))
        self.assertIn("MIN_EXPERIENCE_NEGATIVE", error_codes(result))

    def test_04_accepts_empty_maximum_experience(self):
        result = job_validation.validate_job_update(
            normalized(maximum_years_experience=None))
        self.assertTrue(result["ok"], result["errors"])

    def test_05_rejects_maximum_experience_below_minimum(self):
        result = job_validation.validate_job_update(normalized(
            minimum_years_experience=5, maximum_years_experience=4))
        self.assertIn("MAX_EXPERIENCE_BELOW_MINIMUM", error_codes(result))

    def test_06_rejects_negative_minimum_salary(self):
        result = job_validation.validate_job_update(normalized(salary_min=-1))
        self.assertIn("SALARY_MIN_NEGATIVE", error_codes(result))

    def test_07_rejects_maximum_salary_below_minimum(self):
        result = job_validation.validate_job_update(normalized(
            salary_min=12000, salary_max=11000))
        self.assertIn("SALARY_MAX_BELOW_MINIMUM", error_codes(result))

    def test_08_accepts_and_nulls_optional_empty_fields(self):
        result = normalized(
            department=" ", location="", description=None,
            maximum_years_experience="", salary_min=0, salary_max="")
        self.assertIsNone(result["job"]["department"])
        self.assertIsNone(result["job"]["location"])
        self.assertIsNone(result["job"]["description"])
        self.assertIsNone(result["job"]["maximum_years_experience"])
        self.assertIsNone(result["job"]["salary_min"])
        self.assertIsNone(result["job"]["salary_max"])
        self.assertTrue(job_validation.validate_job_update(result)["ok"])

    def test_09_strips_text_fields(self):
        result = normalized(
            job_title="  مهندس بيانات  ", department="  التقنية  ",
            location="  جدة  ", description="  ملاحظة  ")
        self.assertEqual(result["job"]["job_title"], "مهندس بيانات")
        self.assertEqual(result["job"]["department"], "التقنية")
        self.assertEqual(result["job"]["location"], "جدة")
        self.assertEqual(result["job"]["description"], "ملاحظة")

    def test_10_converts_comma_text_to_requirement_rows(self):
        result = normalized(required_skills="Python, SQL\nExcel")
        values = [row["value"] for row in result["requirements"]
                  if row["type"] == "required_skill"]
        self.assertEqual(values, ["Python", "SQL", "Excel"])

    def test_11_removes_empty_and_duplicate_items(self):
        result = normalized(required_skills="Python, , python، SQL,\nSQL")
        values = [row["value"] for row in result["requirements"]
                  if row["type"] == "required_skill"]
        self.assertEqual(values, ["Python", "SQL"])

    def test_12_rejects_disallowed_update_columns(self):
        for field in ("id", "job_id", "created_at", "organization_id"):
            with self.subTest(field=field):
                result = job_validation.validate_job_update_columns({field: "x"})
                self.assertFalse(result["ok"])
                self.assertIn("UNKNOWN_JOB_FIELDS", error_codes(result))

    def test_13_incomplete_salary_range_change_does_not_need_rematch(self):
        old = {"status": "open", "salary_min": None, "salary_max": None}
        new = {**old, "salary_min": 5000}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_14_description_only_does_not_need_rematch(self):
        old = {"status": "open", "description": "قديم"}
        new = {**old, "description": "جديد"}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_15_required_skill_change_needs_rematch(self):
        old_reqs = [{"type": "required_skill", "value": "Python", "level": None}]
        new_reqs = [{"type": "required_skill", "value": "SQL", "level": None}]
        self.assertTrue(job_validation.job_update_requires_rematch(
            {"status": "open"}, {"status": "open"}, old_reqs, new_reqs))

    def test_16_minimum_experience_change_needs_rematch(self):
        old = {"status": "open", "minimum_years_experience": 2}
        new = {**old, "minimum_years_experience": 3}
        self.assertTrue(job_validation.job_update_requires_rematch(old, new))

    def test_17_location_change_needs_rematch(self):
        old = {"status": "open", "location": "الرياض"}
        new = {**old, "location": "جدة"}
        self.assertTrue(job_validation.job_update_requires_rematch(old, new))

    def test_18_closing_job_never_runs_rematch(self):
        old = {"status": "open", "location": "الرياض"}
        new = {"status": "closed", "location": "جدة"}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_19_reopening_job_allows_rematch(self):
        old = {"status": "closed", "location": "الرياض"}
        new = {"status": "open", "location": "الرياض"}
        self.assertTrue(job_validation.job_update_requires_rematch(old, new))

    def test_20_identical_values_do_not_need_rematch(self):
        job = {
            "status": "open", "minimum_years_experience": 3,
            "required_specialization": "computer_science", "location": "الرياض",
            "salary_min": 10000, "salary_max": 18000,
        }
        requirements = [{"type": "language", "value": "English", "level": "fluent"}]
        self.assertFalse(job_validation.job_update_requires_rematch(
            job, dict(job), requirements, list(requirements)))

    def test_21_complete_salary_range_change_needs_rematch(self):
        old = {"status": "open", "salary_min": 10000, "salary_max": 18000}
        new = {**old, "salary_max": 20000}
        self.assertTrue(job_validation.job_update_requires_rematch(old, new))

    def test_22_title_only_does_not_need_rematch(self):
        old = {"status": "open", "job_title": "مهندس"}
        new = {**old, "job_title": "مهندس أول"}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_23_department_only_does_not_need_rematch(self):
        old = {"status": "open", "department": "أ"}
        new = {**old, "department": "ب"}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_24_language_level_change_needs_rematch(self):
        old_reqs = [{"type": "language", "value": "English", "level": "intermediate"}]
        new_reqs = [{"type": "language", "value": "English", "level": "fluent"}]
        self.assertTrue(job_validation.job_update_requires_rematch(
            {"status": "open"}, {"status": "open"}, old_reqs, new_reqs))

    def test_25_requirement_order_and_duplicates_do_not_change_match(self):
        old_reqs = [
            {"type": "required_skill", "value": "Python", "level": None},
            {"type": "required_skill", "value": "SQL", "level": None},
        ]
        new_reqs = [old_reqs[1], old_reqs[0], dict(old_reqs[0])]
        self.assertFalse(job_validation.job_update_requires_rematch(
            {"status": "open"}, {"status": "open"}, old_reqs, new_reqs))

    def test_26_pausing_job_never_runs_rematch(self):
        self.assertFalse(job_validation.job_update_requires_rematch(
            {"status": "open"}, {"status": "paused"}, [], []))

    def test_27_maximum_experience_only_does_not_need_rematch(self):
        old = {"status": "open", "maximum_years_experience": 7}
        new = {**old, "maximum_years_experience": 10}
        self.assertFalse(job_validation.job_update_requires_rematch(old, new))

    def test_28_languages_are_cleaned_and_default_level_is_added(self):
        result = normalized(languages=" English , Arabic: fluent, english: intermediate ")
        rows = [row for row in result["requirements"] if row["type"] == "language"]
        self.assertEqual(rows, [
            {"type": "language", "value": "English", "level": "intermediate"},
            {"type": "language", "value": "Arabic", "level": "fluent"},
        ])

    def test_29_normalizer_flags_unknown_input_fields(self):
        result = normalized(created_at="2020-01-01")
        validation = job_validation.validate_job_update(result)
        self.assertIn("UNKNOWN_JOB_FIELDS", error_codes(validation))
        self.assertNotIn("created_at", result["job"])

    def test_30_invalid_requirement_owned_fields_are_rejected(self):
        result = job_validation.validate_job_requirements([
            {"type": "required_skill", "value": "Python", "job_id": "forbidden"}
        ])
        self.assertFalse(result["ok"])
        self.assertIn("JOB_REQUIREMENT_FIELDS_INVALID", error_codes(result))

    def test_31_storage_update_cleans_existing_duplicates_without_rematch(self):
        old_reqs = [
            {"type": "required_skill", "value": "Python", "level": None},
            {"type": "required_skill", "value": "Python", "level": None},
        ]
        new_reqs = [{"type": "required_skill", "value": "Python", "level": None}]
        self.assertTrue(job_validation.requirements_need_storage_update(old_reqs, new_reqs))
        self.assertFalse(job_validation.requirements_have_changed(old_reqs, new_reqs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
