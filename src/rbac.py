"""Pure role-based access control rules for the HireLens dashboard.

This module deliberately has no Streamlit, Supabase, environment, or network
dependencies. UI visibility and backend execution must both consult the same
permission matrix defined here.
"""
from __future__ import annotations

from collections.abc import Callable
from types import MappingProxyType
from typing import Any, TypeVar


OWNER = "owner"
ADMIN = "admin"
RECRUITER = "recruiter"
VIEWER = "viewer"

VALID_ROLES = frozenset({OWNER, ADMIN, RECRUITER, VIEWER})

VIEW_OVERVIEW = "view_overview"
VIEW_JOBS = "view_jobs"
VIEW_JOB_DETAILS = "view_job_details"
CREATE_JOB = "create_job"
EDIT_JOB = "edit_job"
CHANGE_JOB_STATUS = "change_job_status"
REMATCH_CANDIDATES = "rematch_candidates"
VIEW_CANDIDATES = "view_candidates"
VIEW_CANDIDATE_PROFILE = "view_candidate_profile"
CHANGE_CANDIDATE_STATUS = "change_candidate_status"
PREVIEW_CV = "preview_cv"
DOWNLOAD_CV = "download_cv"
UPLOAD_CV = "upload_cv"
PULL_GMAIL = "pull_gmail"
VIEW_EMAIL_LOGS = "view_email_logs"
EXPORT_EXCEL = "export_excel"
REFRESH_DATA = "refresh_data"
VIEW_SECURITY_SETTINGS = "view_security_settings"
MANAGE_ORGANIZATION = "manage_organization"
MANAGE_MEMBERS = "manage_members"

ALL_PERMISSIONS = frozenset({
    VIEW_OVERVIEW,
    VIEW_JOBS,
    VIEW_JOB_DETAILS,
    CREATE_JOB,
    EDIT_JOB,
    CHANGE_JOB_STATUS,
    REMATCH_CANDIDATES,
    VIEW_CANDIDATES,
    VIEW_CANDIDATE_PROFILE,
    CHANGE_CANDIDATE_STATUS,
    PREVIEW_CV,
    DOWNLOAD_CV,
    UPLOAD_CV,
    PULL_GMAIL,
    VIEW_EMAIL_LOGS,
    EXPORT_EXCEL,
    REFRESH_DATA,
    VIEW_SECURITY_SETTINGS,
    MANAGE_ORGANIZATION,
    MANAGE_MEMBERS,
})

# Keep this list explicit: future owner/admin security permissions must not be
# inherited by recruiters merely because they are added to ALL_PERMISSIONS.
_RECRUITER_PERMISSIONS = frozenset({
    VIEW_OVERVIEW,
    VIEW_JOBS,
    VIEW_JOB_DETAILS,
    CREATE_JOB,
    EDIT_JOB,
    CHANGE_JOB_STATUS,
    REMATCH_CANDIDATES,
    VIEW_CANDIDATES,
    VIEW_CANDIDATE_PROFILE,
    CHANGE_CANDIDATE_STATUS,
    PREVIEW_CV,
    DOWNLOAD_CV,
    UPLOAD_CV,
    PULL_GMAIL,
    VIEW_EMAIL_LOGS,
    EXPORT_EXCEL,
    REFRESH_DATA,
    VIEW_SECURITY_SETTINGS,
})
_VIEWER_PERMISSIONS = frozenset({
    VIEW_OVERVIEW,
    VIEW_JOBS,
    VIEW_JOB_DETAILS,
    VIEW_CANDIDATES,
    VIEW_CANDIDATE_PROFILE,
    PREVIEW_CV,
    REFRESH_DATA,
    VIEW_SECURITY_SETTINGS,
})

# Owner and Admin share the current organization-management surface. Database
# triggers still reserve owner-role changes and the last-owner invariant to an
# existing Owner, so this UI matrix is not the final authorization boundary.
ROLE_PERMISSIONS = MappingProxyType({
    OWNER: frozenset(ALL_PERMISSIONS),
    ADMIN: frozenset(ALL_PERMISSIONS),
    RECRUITER: _RECRUITER_PERMISSIONS,
    VIEWER: _VIEWER_PERMISSIONS,
})

PAGE_PERMISSIONS = MappingProxyType({
    "نظرة عامة": VIEW_OVERVIEW,
    "الوظائف": VIEW_JOBS,
    "تفاصيل وظيفة": VIEW_JOB_DETAILS,
    "المرشحون": VIEW_CANDIDATES,
    "ملف مرشح": VIEW_CANDIDATE_PROFILE,
    "رفع CV يدويًا": UPLOAD_CV,
    "سجل الإيميلات": VIEW_EMAIL_LOGS,
    "إعدادات الأمان": VIEW_SECURITY_SETTINGS,
    "إدارة المؤسسة": MANAGE_MEMBERS,
})

ROLE_LABELS_AR = MappingProxyType({
    OWNER: "المالك",
    ADMIN: "مدير",
    RECRUITER: "مسؤول توظيف",
    VIEWER: "مشاهد",
})

ROLE_DESCRIPTIONS_AR = MappingProxyType({
    OWNER: "صلاحية كاملة",
    ADMIN: "إدارة وتشغيل النظام",
    RECRUITER: "إدارة الوظائف والمرشحين",
    VIEWER: "عرض البيانات فقط",
})

PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE = (
    "تعذر تحميل صلاحيات الحساب. سجّل الخروج ثم حاول مجددًا أو تواصل مع مسؤول النظام."
)
PAGE_DENIED_MESSAGE = "ليس لديك صلاحية للوصول إلى هذا القسم."
ACTION_DENIED_MESSAGE = "ليس لديك صلاحية لتنفيذ هذا الإجراء."


class PermissionDenied(Exception):
    """Safe denial signal with no user data, credentials, or raw backend error."""

    def __init__(self, permission: str | None = None):
        self.permission = (permission if isinstance(permission, str)
                           and permission in ALL_PERMISSIONS else None)
        super().__init__("PERMISSION_DENIED")


def normalize_role(role: Any) -> str | None:
    if not isinstance(role, str):
        return None
    normalized = role.strip().lower()
    return normalized if normalized in VALID_ROLES else None


def has_permission(role: Any, permission: str) -> bool:
    normalized = normalize_role(role)
    return bool(
        normalized
        and isinstance(permission, str)
        and permission in ALL_PERMISSIONS
        and permission in ROLE_PERMISSIONS[normalized]
    )


def require_permission(role: Any, permission: str) -> bool:
    if not has_permission(role, permission):
        raise PermissionDenied(permission)
    return True


def allowed_pages(role: Any) -> tuple[str, ...]:
    return tuple(
        page for page, permission in PAGE_PERMISSIONS.items()
        if has_permission(role, permission)
    )


def page_permission(page: str) -> str | None:
    return PAGE_PERMISSIONS.get(page) if isinstance(page, str) else None


def role_label_ar(role: Any) -> str | None:
    return ROLE_LABELS_AR.get(normalize_role(role))


def role_description_ar(role: Any) -> str | None:
    return ROLE_DESCRIPTIONS_AR.get(normalize_role(role))


def permission_denied_message(permission: str) -> str:
    return (PAGE_DENIED_MESSAGE if isinstance(permission, str)
            and permission in PAGE_PERMISSIONS.values()
            else ACTION_DENIED_MESSAGE)


def effective_role(*, authenticated: bool, provider: Any, role: Any,
                   profile_status: Any, is_active: Any) -> str | None:
    """Resolve a role only from a complete, authenticated server-side context."""
    if authenticated is not True or is_active is not True:
        return None
    normalized_role = normalize_role(role)
    if not isinstance(provider, str) or not isinstance(profile_status, str):
        return None
    normalized_provider = provider.strip().lower()
    normalized_status = profile_status.strip().lower()
    if normalized_provider == "supabase":
        return normalized_role if normalized_status == "loaded" else None
    if normalized_provider == "legacy":
        # Temporary rollback-only fallback: owner is assigned by a successful
        # Legacy sign-in. Never promote an empty/old session during restore.
        return OWNER if normalized_role == OWNER and normalized_status == "legacy" else None
    return None


def effective_tenant_role(*, authenticated: bool, provider: Any,
                          profile_status: Any, is_active: Any,
                          auth_aal: Any, mfa_verified: Any,
                          app_env: Any, tenant_status: Any,
                          organization_role: Any) -> str | None:
    """Resolve authorization only from a verified organization membership.

    ``profiles.role`` is intentionally absent: it remains identity compatibility
    data and cannot grant tenant permissions.
    """
    if authenticated is not True or is_active is not True:
        return None
    if str(provider or "").strip().lower() != "supabase":
        return None
    if str(profile_status or "").strip().lower() != "loaded":
        return None
    if str(tenant_status or "").strip().lower() != "loaded":
        return None
    environment = str(app_env or "development").strip().lower()
    if environment == "production" and (
            str(auth_aal or "").strip().lower() != "aal2"
            or mfa_verified is not True):
        return None
    return normalize_role(organization_role)


_T = TypeVar("_T")


def authorized_call(role: Any, permission: str, callback: Callable[..., _T],
                    *args: Any, **kwargs: Any) -> _T:
    """Run a callback only after permission succeeds; denied callbacks never run."""
    require_permission(role, permission)
    return callback(*args, **kwargs)


__all__ = [
    "VALID_ROLES", "ALL_PERMISSIONS", "ROLE_PERMISSIONS", "PAGE_PERMISSIONS",
    "OWNER", "ADMIN", "RECRUITER", "VIEWER",
    "VIEW_OVERVIEW", "VIEW_JOBS", "VIEW_JOB_DETAILS", "CREATE_JOB",
    "EDIT_JOB", "CHANGE_JOB_STATUS", "REMATCH_CANDIDATES",
    "VIEW_CANDIDATES", "VIEW_CANDIDATE_PROFILE", "CHANGE_CANDIDATE_STATUS",
    "PREVIEW_CV", "DOWNLOAD_CV", "UPLOAD_CV", "PULL_GMAIL",
    "VIEW_EMAIL_LOGS", "EXPORT_EXCEL", "REFRESH_DATA",
    "VIEW_SECURITY_SETTINGS", "MANAGE_ORGANIZATION", "MANAGE_MEMBERS",
    "PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE", "PAGE_DENIED_MESSAGE",
    "ACTION_DENIED_MESSAGE", "PermissionDenied", "normalize_role",
    "has_permission", "require_permission", "allowed_pages", "page_permission",
    "role_label_ar", "role_description_ar", "permission_denied_message",
    "effective_role", "effective_tenant_role", "authorized_call",
]
