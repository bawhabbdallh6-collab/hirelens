"""Offline unit tests for HireLens role-based access control.

The suite imports only the pure ``src/rbac.py`` module. It performs no
Supabase, Gmail, Gemini, Streamlit-server, database, or filesystem operations.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import rbac  # noqa: E402


class CallbackSpy:
    def __init__(self, result="called"):
        self.calls = 0
        self.result = result

    def __call__(self):
        self.calls += 1
        return self.result


def guarded_page_call(role, page, callback):
    permission = rbac.page_permission(page)
    if permission is None:
        raise rbac.PermissionDenied()
    return rbac.authorized_call(role, permission, callback)


class RbacTests(unittest.TestCase):
    def test_01_owner_has_every_permission(self):
        self.assertTrue(all(
            rbac.has_permission("owner", permission)
            for permission in rbac.ALL_PERMISSIONS))

    def test_02_admin_has_every_operational_permission(self):
        self.assertTrue(all(
            rbac.has_permission("admin", permission)
            for permission in rbac.ALL_PERMISSIONS))

    def test_03_recruiter_can_create_job(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.CREATE_JOB))

    def test_04_recruiter_can_edit_job(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.EDIT_JOB))

    def test_05_recruiter_can_upload_cv(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.UPLOAD_CV))

    def test_06_recruiter_can_pull_gmail(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.PULL_GMAIL))

    def test_07_recruiter_can_export_excel(self):
        self.assertTrue(rbac.has_permission("recruiter", rbac.EXPORT_EXCEL))

    def test_08_viewer_can_view_overview(self):
        self.assertTrue(rbac.has_permission("viewer", rbac.VIEW_OVERVIEW))

    def test_09_viewer_can_view_jobs(self):
        self.assertTrue(rbac.has_permission("viewer", rbac.VIEW_JOBS))

    def test_10_viewer_can_view_candidates(self):
        self.assertTrue(rbac.has_permission("viewer", rbac.VIEW_CANDIDATES))

    def test_11_viewer_can_preview_cv(self):
        self.assertTrue(rbac.has_permission("viewer", rbac.PREVIEW_CV))

    def test_12_viewer_cannot_download_cv(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.DOWNLOAD_CV))

    def test_13_viewer_cannot_export_excel(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.EXPORT_EXCEL))

    def test_14_viewer_cannot_create_job(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.CREATE_JOB))

    def test_15_viewer_cannot_edit_job(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.EDIT_JOB))

    def test_16_viewer_cannot_change_job_status(self):
        self.assertFalse(
            rbac.has_permission("viewer", rbac.CHANGE_JOB_STATUS))

    def test_17_viewer_cannot_rematch_candidates(self):
        self.assertFalse(
            rbac.has_permission("viewer", rbac.REMATCH_CANDIDATES))

    def test_18_viewer_cannot_upload_cv(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.UPLOAD_CV))

    def test_19_viewer_cannot_pull_gmail(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.PULL_GMAIL))

    def test_20_viewer_cannot_view_email_logs(self):
        self.assertFalse(rbac.has_permission("viewer", rbac.VIEW_EMAIL_LOGS))

    def test_21_none_role_has_no_permissions(self):
        self.assertTrue(all(
            not rbac.has_permission(None, permission)
            for permission in rbac.ALL_PERMISSIONS))

    def test_22_empty_role_has_no_permissions(self):
        self.assertTrue(all(
            not rbac.has_permission("", permission)
            for permission in rbac.ALL_PERMISSIONS))

    def test_23_invalid_role_has_no_permissions(self):
        self.assertTrue(all(
            not rbac.has_permission("superuser", permission)
            for permission in rbac.ALL_PERMISSIONS))

    def test_24_uppercase_owner_normalizes(self):
        self.assertEqual(rbac.normalize_role("OWNER"), "owner")

    def test_25_role_whitespace_is_removed(self):
        self.assertEqual(rbac.normalize_role("  recruiter  "), "recruiter")

    def test_26_viewer_pages_exclude_manual_upload(self):
        self.assertNotIn("رفع CV يدويًا", rbac.allowed_pages("viewer"))

    def test_27_viewer_pages_exclude_email_logs(self):
        self.assertNotIn("سجل الإيميلات", rbac.allowed_pages("viewer"))

    def test_28_recruiter_pages_include_operational_pages(self):
        pages = set(rbac.allowed_pages("recruiter"))
        self.assertEqual(pages, set(rbac.PAGE_PERMISSIONS) - {"إدارة المؤسسة"})

    def test_29_unknown_permission_is_rejected(self):
        self.assertFalse(rbac.has_permission("owner", "unknown_permission"))
        with self.assertRaises(rbac.PermissionDenied):
            rbac.require_permission("owner", "unknown_permission")

    def test_30_permission_denied_is_safe(self):
        secret = "candidate@example.com api-secret-value"
        error = rbac.PermissionDenied(secret)
        self.assertEqual(str(error), "PERMISSION_DENIED")
        self.assertIsNone(error.permission)
        self.assertNotIn(secret, repr(error))

    def test_31_valid_legacy_context_resolves_owner(self):
        role = rbac.effective_role(
            authenticated=True,
            provider="legacy",
            role="owner",
            profile_status="legacy",
            is_active=True,
        )
        self.assertEqual(role, "owner")

    def test_32_unauthenticated_legacy_context_has_no_role(self):
        role = rbac.effective_role(
            authenticated=False,
            provider="legacy",
            role="owner",
            profile_status="legacy",
            is_active=True,
        )
        self.assertIsNone(role)

    def test_33_page_guard_does_not_load_denied_callback(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            guarded_page_call("viewer", "سجل الإيميلات", callback)
        self.assertEqual(callback.calls, 0)

    def test_34_action_guard_does_not_run_denied_callback(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            rbac.authorized_call("viewer", rbac.CREATE_JOB, callback)
        self.assertEqual(callback.calls, 0)

    def test_35_signed_url_callback_not_called_for_viewer(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            rbac.authorized_call("viewer", rbac.DOWNLOAD_CV, callback)
        self.assertEqual(callback.calls, 0)

    def test_36_excel_builder_callback_not_called_for_viewer(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            rbac.authorized_call("viewer", rbac.EXPORT_EXCEL, callback)
        self.assertEqual(callback.calls, 0)

    def test_37_gmail_callback_not_called_for_viewer(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            rbac.authorized_call("viewer", rbac.PULL_GMAIL, callback)
        self.assertEqual(callback.calls, 0)

    def test_38_upload_callback_not_called_for_viewer(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            rbac.authorized_call("viewer", rbac.UPLOAD_CV, callback)
        self.assertEqual(callback.calls, 0)

    def test_39_owner_label_is_arabic_owner(self):
        self.assertEqual(rbac.role_label_ar("owner"), "المالك")

    def test_40_viewer_description_is_read_only(self):
        self.assertEqual(rbac.role_description_ar("viewer"), "عرض البيانات فقط")

    def test_41_viewer_can_view_job_details(self):
        self.assertTrue(
            rbac.has_permission("viewer", rbac.VIEW_JOB_DETAILS))

    def test_42_viewer_can_view_candidate_profile(self):
        self.assertTrue(
            rbac.has_permission("viewer", rbac.VIEW_CANDIDATE_PROFILE))

    def test_43_viewer_can_refresh_data(self):
        self.assertTrue(rbac.has_permission("viewer", rbac.REFRESH_DATA))

    def test_44_viewer_cannot_change_candidate_status(self):
        self.assertFalse(
            rbac.has_permission("viewer", rbac.CHANGE_CANDIDATE_STATUS))

    def test_45_recruiter_can_change_candidate_status(self):
        self.assertTrue(
            rbac.has_permission("recruiter", rbac.CHANGE_CANDIDATE_STATUS))

    def test_46_supabase_loaded_profile_resolves_normalized_role(self):
        role = rbac.effective_role(
            authenticated=True,
            provider=" Supabase ",
            role=" ADMIN ",
            profile_status=" Loaded ",
            is_active=True,
        )
        self.assertEqual(role, "admin")

    def test_47_profile_missing_has_no_effective_role(self):
        role = rbac.effective_role(
            authenticated=True, provider="supabase", role="viewer",
            profile_status="profile_missing", is_active=True)
        self.assertIsNone(role)

    def test_48_profile_error_has_no_effective_role(self):
        role = rbac.effective_role(
            authenticated=True, provider="supabase", role="owner",
            profile_status="profile_error", is_active=True)
        self.assertIsNone(role)

    def test_49_inactive_profile_has_no_effective_role(self):
        role = rbac.effective_role(
            authenticated=True, provider="supabase", role="owner",
            profile_status="loaded", is_active=False)
        self.assertIsNone(role)

    def test_50_unknown_page_does_not_run_callback(self):
        callback = CallbackSpy()
        with self.assertRaises(rbac.PermissionDenied):
            guarded_page_call("owner", "صفحة غير معروفة", callback)
        self.assertEqual(callback.calls, 0)

    def test_51_viewer_allowed_pages_are_exact(self):
        self.assertEqual(rbac.allowed_pages("viewer"), (
            "نظرة عامة",
            "الوظائف",
            "تفاصيل وظيفة",
            "المرشحون",
            "ملف مرشح",
            "إعدادات الأمان",
        ))

    def test_52_authorized_owner_callback_runs_once(self):
        callback = CallbackSpy(result="ok")
        result = rbac.authorized_call(
            "owner", rbac.EXPORT_EXCEL, callback)
        self.assertEqual(result, "ok")
        self.assertEqual(callback.calls, 1)

    def test_53_legacy_empty_role_is_not_promoted(self):
        role = rbac.effective_role(
            authenticated=True, provider="legacy", role=None,
            profile_status="legacy", is_active=True)
        self.assertIsNone(role)

    def test_54_non_string_role_is_rejected(self):
        self.assertIsNone(rbac.normalize_role(123))
        self.assertFalse(rbac.has_permission(123, rbac.VIEW_OVERVIEW))

    def test_55_permission_maps_are_immutable(self):
        with self.assertRaises(TypeError):
            rbac.ROLE_PERMISSIONS["viewer"] = rbac.ALL_PERMISSIONS
        with self.assertRaises(TypeError):
            rbac.PAGE_PERMISSIONS["hidden"] = rbac.VIEW_OVERVIEW

    def test_56_recruiter_permissions_match_current_operational_set(self):
        expected = frozenset({
            rbac.VIEW_OVERVIEW, rbac.VIEW_JOBS, rbac.VIEW_JOB_DETAILS,
            rbac.CREATE_JOB, rbac.EDIT_JOB, rbac.CHANGE_JOB_STATUS,
            rbac.REMATCH_CANDIDATES, rbac.VIEW_CANDIDATES,
            rbac.VIEW_CANDIDATE_PROFILE, rbac.CHANGE_CANDIDATE_STATUS,
            rbac.PREVIEW_CV, rbac.DOWNLOAD_CV, rbac.UPLOAD_CV,
            rbac.PULL_GMAIL, rbac.VIEW_EMAIL_LOGS, rbac.EXPORT_EXCEL,
            rbac.REFRESH_DATA, rbac.VIEW_SECURITY_SETTINGS,
        })
        self.assertEqual(rbac.ROLE_PERMISSIONS["recruiter"], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
