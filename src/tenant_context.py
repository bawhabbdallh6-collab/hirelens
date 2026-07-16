"""Fail-closed organization context for user-scoped Dashboard operations.

This module deliberately does not create or cache a Supabase client.  Callers
must pass a client that was created with the public key and bound to the
current user's access and refresh tokens.  Membership data is always read from
``organization_members``; values held in ``session_state`` (or received from a
query parameter) are never treated as authorization evidence.

No function in this module accepts a service-role client intentionally.  The
client-session check also rejects a client that is not bound to the same Auth
user stored in the current Streamlit session.
"""
from __future__ import annotations

from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import rbac


ACTIVE_ORGANIZATION_ID_KEY = "active_organization_id"
ACTIVE_ORGANIZATION_NAME_KEY = "active_organization_name"
ORGANIZATION_ROLE_KEY = "organization_role"
AVAILABLE_ORGANIZATIONS_KEY = "available_organizations"
TENANT_CONTEXT_STATUS_KEY = "tenant_context_status"
TENANT_CONTEXT_USER_ID_KEY = "tenant_context_user_id"

TENANT_SESSION_KEYS = frozenset({
    ACTIVE_ORGANIZATION_ID_KEY,
    ACTIVE_ORGANIZATION_NAME_KEY,
    ORGANIZATION_ROLE_KEY,
    AVAILABLE_ORGANIZATIONS_KEY,
    TENANT_CONTEXT_STATUS_KEY,
    TENANT_CONTEXT_USER_ID_KEY,
})

_ACTIVE_CONTEXT_KEYS = frozenset({
    ACTIVE_ORGANIZATION_ID_KEY,
    ACTIVE_ORGANIZATION_NAME_KEY,
    ORGANIZATION_ROLE_KEY,
    TENANT_CONTEXT_USER_ID_KEY,
})

_MEMBERSHIP_SELECT = (
    "organization_id,user_id,role,is_active,"
    "organization:organizations!inner(id,name,status)"
)


@dataclass(frozen=True, slots=True)
class TenantContext:
    """An immutable, freshly verified organization authorization context."""

    organization_id: str
    organization_name: str
    role: str
    user_id: str

    def as_available_organization(self) -> dict[str, str]:
        """Return the non-sensitive fields used by the organization selector."""
        return {
            "organization_id": self.organization_id,
            "organization_name": self.organization_name,
            "role": self.role,
        }


class TenantContextUnavailable(RuntimeError):
    """Safe authorization denial; the message contains an error code only."""

    def __init__(self, error_code: str = "TENANT_CONTEXT_REQUIRED"):
        self.error_code = error_code
        super().__init__(error_code)


def normalize_uuid(value: Any) -> str | None:
    """Return a canonical, non-nil UUID string or ``None``."""
    try:
        parsed = UUID(str(value or "").strip())
    except (AttributeError, TypeError, ValueError):
        return None
    return str(parsed) if parsed.int else None


def normalize_role(value: Any) -> str | None:
    """Normalize a tenant role using the single project RBAC allow-list."""
    return rbac.normalize_role(value)


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _clear_active_context(state: MutableMapping[str, Any]) -> None:
    for key in _ACTIVE_CONTEXT_KEYS:
        state.pop(key, None)


def _had_active_context(state: MutableMapping[str, Any]) -> bool:
    return any(state.get(key) is not None for key in _ACTIVE_CONTEXT_KEYS)


def _run_transient_clearer(
        state: MutableMapping[str, Any],
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None,
) -> bool:
    if transient_clearer is None:
        return True
    try:
        transient_clearer(state)
    except Exception:
        return False
    return True


def clear_tenant_context(
        state: MutableMapping[str, Any], *,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> None:
    """Remove all organization state without clearing unrelated Auth state.

    The optional callback lets the Streamlit layer clear page selections,
    cached tenant data, download artifacts, and other UI-specific transient
    state without coupling this security module to Streamlit.
    """
    should_clear_transient = _had_active_context(state)
    for key in TENANT_SESSION_KEYS:
        state.pop(key, None)
    if should_clear_transient:
        # Cleanup is best effort during sign-out/denial.  There is no context
        # left to authorize a subsequent operation even if UI cleanup fails.
        _run_transient_clearer(state, transient_clearer)


def _authenticated_user_id(state: MutableMapping[str, Any]) -> str | None:
    if state.get("authenticated") is not True:
        return None
    if str(state.get("auth_session_provider") or "").strip().lower() != "supabase":
        return None
    return normalize_uuid(state.get("auth_user_id"))


def _bound_client_user_id(user_client: Any) -> str | None:
    """Read the local Auth session and reject unbound/service-only clients."""
    try:
        session = user_client.auth.get_session()
    except Exception:
        return None
    # Some client versions/wrappers expose ``session`` around the Session.
    session = _read(session, "session", session)
    user = _read(session, "user")
    return normalize_uuid(_read(user, "id"))


def _response_rows(response: Any) -> list[dict[str, Any]]:
    missing = object()
    data = _read(response, "data", missing)
    if data is missing or data is None:
        raise TenantContextUnavailable("TENANT_MEMBERSHIP_RESPONSE_INVALID")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, (list, tuple)):
        raise TenantContextUnavailable("TENANT_MEMBERSHIP_RESPONSE_INVALID")
    if any(not isinstance(row, dict) for row in data):
        raise TenantContextUnavailable("TENANT_MEMBERSHIP_RESPONSE_INVALID")
    return list(data)


def _fetch_membership_rows(
        user_client: Any, *, user_id: str,
        organization_id: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch only active memberships through the caller's bound JWT client."""
    bound_user_id = _bound_client_user_id(user_client)
    if bound_user_id != user_id:
        raise TenantContextUnavailable("TENANT_USER_CLIENT_NOT_BOUND")

    try:
        query = (
            user_client.table("organization_members")
            .select(_MEMBERSHIP_SELECT)
            .eq("user_id", user_id)
            .eq("is_active", True)
        )
        if organization_id is not None:
            query = query.eq("organization_id", organization_id)
        return _response_rows(query.execute())
    except TenantContextUnavailable:
        raise
    except Exception:
        # Preserve no backend detail in the exception exposed to callers.
        raise TenantContextUnavailable("TENANT_MEMBERSHIP_LOAD_FAILED") from None


def _organization_record(row: dict[str, Any]) -> dict[str, Any] | None:
    organization = row.get("organization")
    if isinstance(organization, (list, tuple)):
        if len(organization) != 1 or not isinstance(organization[0], dict):
            return None
        return organization[0]
    return organization if isinstance(organization, dict) else None


def _context_from_membership(
        row: dict[str, Any], *, expected_user_id: str,
) -> TenantContext | None:
    """Validate every authorization field returned by PostgREST."""
    if row.get("is_active") is not True:
        return None
    row_user_id = normalize_uuid(row.get("user_id"))
    organization_id = normalize_uuid(row.get("organization_id"))
    role = normalize_role(row.get("role"))
    organization = _organization_record(row)
    if not all((row_user_id, organization_id, role, organization)):
        return None
    if row_user_id != expected_user_id:
        return None

    joined_id = normalize_uuid(organization.get("id"))
    joined_status = str(organization.get("status") or "").strip().lower()
    organization_name = str(organization.get("name") or "").strip()
    if (joined_id != organization_id or joined_status != "active"
            or not organization_name):
        return None
    return TenantContext(
        organization_id=organization_id,
        organization_name=organization_name,
        role=role,
        user_id=row_user_id,
    )


def _is_valid_suspended_membership(
        row: dict[str, Any], *, expected_user_id: str,
) -> bool:
    """Identify a well-formed membership whose organization is suspended."""
    organization = _organization_record(row)
    row_user_id = normalize_uuid(row.get("user_id"))
    organization_id = normalize_uuid(row.get("organization_id"))
    role = normalize_role(row.get("role"))
    if (row.get("is_active") is not True or organization is None
            or row_user_id != expected_user_id or role is None
            or organization_id is None):
        return False
    return bool(
        normalize_uuid(organization.get("id")) == organization_id
        and str(organization.get("status") or "").strip().lower() == "suspended"
        and str(organization.get("name") or "").strip()
    )


def _validated_contexts(
        rows: list[dict[str, Any]], *, user_id: str,
) -> list[TenantContext]:
    contexts: list[TenantContext] = []
    seen: set[str] = set()
    for row in rows:
        context = _context_from_membership(row, expected_user_id=user_id)
        # A suspended organization is deliberately absent from the selector;
        # it does not prevent access to a different, active membership.
        if context is None and _is_valid_suspended_membership(
                row, expected_user_id=user_id):
            continue
        # A malformed or cross-user row is an authorization inconsistency, not
        # a membership that may be silently ignored.
        if context is None or context.organization_id in seen:
            raise TenantContextUnavailable("TENANT_MEMBERSHIP_INVALID")
        seen.add(context.organization_id)
        contexts.append(context)
    return sorted(
        contexts,
        key=lambda item: (item.organization_name.casefold(), item.organization_id),
    )


def _context_from_state(
        state: MutableMapping[str, Any], *, user_id: str,
) -> TenantContext | None:
    organization_id = normalize_uuid(state.get(ACTIVE_ORGANIZATION_ID_KEY))
    context_user_id = normalize_uuid(state.get(TENANT_CONTEXT_USER_ID_KEY))
    role = normalize_role(state.get(ORGANIZATION_ROLE_KEY))
    name = str(state.get(ACTIVE_ORGANIZATION_NAME_KEY) or "").strip()
    if (state.get(TENANT_CONTEXT_STATUS_KEY) != "loaded"
            or context_user_id != user_id
            or not all((organization_id, role, name))):
        return None
    return TenantContext(
        organization_id=organization_id,
        organization_name=name,
        role=role,
        user_id=user_id,
    )


def _store_context(
        state: MutableMapping[str, Any], context: TenantContext, *,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> bool:
    previous_user_id = normalize_uuid(state.get(TENANT_CONTEXT_USER_ID_KEY))
    previous_organization_id = normalize_uuid(
        state.get(ACTIVE_ORGANIZATION_ID_KEY))
    previous_role = normalize_role(state.get(ORGANIZATION_ROLE_KEY))
    previous_name = str(state.get(ACTIVE_ORGANIZATION_NAME_KEY) or "").strip()
    changed_existing_context = _had_active_context(state) and (
        previous_user_id != context.user_id
        or previous_organization_id != context.organization_id
        or previous_role != context.role
        or previous_name != context.organization_name
    )

    if changed_existing_context:
        _clear_active_context(state)
        if not _run_transient_clearer(state, transient_clearer):
            state[TENANT_CONTEXT_STATUS_KEY] = "switch_error"
            return False

    state.update({
        ACTIVE_ORGANIZATION_ID_KEY: context.organization_id,
        ACTIVE_ORGANIZATION_NAME_KEY: context.organization_name,
        ORGANIZATION_ROLE_KEY: context.role,
        TENANT_CONTEXT_USER_ID_KEY: context.user_id,
        TENANT_CONTEXT_STATUS_KEY: "loaded",
    })
    return True


def _deny_and_clear_active(
        state: MutableMapping[str, Any], *, status: str,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None,
) -> None:
    had_context = _had_active_context(state)
    _clear_active_context(state)
    if had_context:
        _run_transient_clearer(state, transient_clearer)
    state[TENANT_CONTEXT_STATUS_KEY] = status


def load_available_organizations(
        state: MutableMapping[str, Any], user_client: Any, *,
        auto_select_single: bool = True,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Refresh memberships through RLS and establish a safe tenant context.

    A sole active organization is selected automatically.  With multiple
    organizations an already-selected membership is refreshed; otherwise the
    caller receives ``selection_required``.  Stored organization choices are
    display data only and are never trusted by :func:`select_organization`.
    """
    user_id = _authenticated_user_id(state)
    if user_id is None:
        clear_tenant_context(state, transient_clearer=transient_clearer)
        state[TENANT_CONTEXT_STATUS_KEY] = "unauthenticated"
        return {
            "ok": False,
            "status": "unauthenticated",
            "error_code": "TENANT_AUTH_REQUIRED",
        }

    try:
        rows = _fetch_membership_rows(user_client, user_id=user_id)
        contexts = _validated_contexts(rows, user_id=user_id)
    except TenantContextUnavailable as exc:
        clear_tenant_context(state, transient_clearer=transient_clearer)
        state[TENANT_CONTEXT_STATUS_KEY] = "membership_error"
        return {
            "ok": False,
            "status": "membership_error",
            "error_code": exc.error_code,
        }

    state[AVAILABLE_ORGANIZATIONS_KEY] = [
        context.as_available_organization() for context in contexts
    ]
    by_id = {context.organization_id: context for context in contexts}
    active_id = normalize_uuid(state.get(ACTIVE_ORGANIZATION_ID_KEY))
    active_user_id = normalize_uuid(state.get(TENANT_CONTEXT_USER_ID_KEY))

    selected: TenantContext | None = None
    if active_id is not None and active_user_id == user_id:
        selected = by_id.get(active_id)
        if selected is None:
            _deny_and_clear_active(
                state,
                status="membership_revoked",
                transient_clearer=transient_clearer,
            )
    elif _had_active_context(state):
        _deny_and_clear_active(
            state,
            status="user_changed",
            transient_clearer=transient_clearer,
        )

    if selected is None and len(contexts) == 1 and auto_select_single:
        selected = contexts[0]

    if selected is not None:
        if not _store_context(
                state, selected, transient_clearer=transient_clearer):
            return {
                "ok": False,
                "status": "switch_error",
                "error_code": "TENANT_TRANSIENT_CLEAR_FAILED",
            }
        return {
            "ok": True,
            "status": "loaded",
            "context": selected,
            "organization_count": len(contexts),
        }

    _clear_active_context(state)
    if not contexts:
        state[TENANT_CONTEXT_STATUS_KEY] = "no_memberships"
        return {
            "ok": False,
            "status": "no_memberships",
            "error_code": "TENANT_MEMBERSHIP_REQUIRED",
            "organization_count": 0,
        }

    state[TENANT_CONTEXT_STATUS_KEY] = "selection_required"
    return {
        "ok": False,
        "status": "selection_required",
        "organization_count": len(contexts),
    }


def select_organization(
        state: MutableMapping[str, Any], user_client: Any,
        organization_id: Any, *,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Select an organization only after a fresh database membership check."""
    user_id = _authenticated_user_id(state)
    requested_id = normalize_uuid(organization_id)
    if user_id is None:
        clear_tenant_context(state, transient_clearer=transient_clearer)
        state[TENANT_CONTEXT_STATUS_KEY] = "unauthenticated"
        return {
            "ok": False,
            "status": "unauthenticated",
            "error_code": "TENANT_AUTH_REQUIRED",
        }
    if requested_id is None:
        _deny_and_clear_active(
            state,
            status="selection_denied",
            transient_clearer=transient_clearer,
        )
        return {
            "ok": False,
            "status": "selection_denied",
            "error_code": "TENANT_ORGANIZATION_ID_INVALID",
        }

    try:
        rows = _fetch_membership_rows(
            user_client,
            user_id=user_id,
            organization_id=requested_id,
        )
        contexts = _validated_contexts(rows, user_id=user_id)
    except TenantContextUnavailable as exc:
        _deny_and_clear_active(
            state,
            status="membership_error",
            transient_clearer=transient_clearer,
        )
        return {
            "ok": False,
            "status": "membership_error",
            "error_code": exc.error_code,
        }

    if (len(contexts) != 1
            or contexts[0].organization_id != requested_id):
        _deny_and_clear_active(
            state,
            status="selection_denied",
            transient_clearer=transient_clearer,
        )
        return {
            "ok": False,
            "status": "selection_denied",
            "error_code": "TENANT_MEMBERSHIP_NOT_FOUND",
        }

    context = contexts[0]
    if not _store_context(
            state, context, transient_clearer=transient_clearer):
        return {
            "ok": False,
            "status": "switch_error",
            "error_code": "TENANT_TRANSIENT_CLEAR_FAILED",
        }
    return {"ok": True, "status": "loaded", "context": context}


def restore_tenant_context(
        state: MutableMapping[str, Any], user_client: Any, *,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Revalidate all memberships and the active organization on each restore."""
    return load_available_organizations(
        state,
        user_client,
        auto_select_single=True,
        transient_clearer=transient_clearer,
    )


def require_tenant_context(
        state: MutableMapping[str, Any], user_client: Any | None = None, *,
        transient_clearer: Callable[[MutableMapping[str, Any]], None] | None = None,
) -> TenantContext:
    """Return a valid immutable context or fail closed.

    Pass ``user_client`` at request/rerun boundaries to force a fresh database
    membership check.  Data operations may omit it only after that restore in
    the same execution; the user-storage layer and RLS remain the final access
    controls.
    """
    if user_client is not None:
        restored = restore_tenant_context(
            state,
            user_client,
            transient_clearer=transient_clearer,
        )
        if not restored.get("ok"):
            raise TenantContextUnavailable(
                str(restored.get("error_code") or "TENANT_CONTEXT_REQUIRED"))

    user_id = _authenticated_user_id(state)
    if user_id is None:
        raise TenantContextUnavailable("TENANT_AUTH_REQUIRED")
    context = _context_from_state(state, user_id=user_id)
    if context is None:
        raise TenantContextUnavailable("TENANT_CONTEXT_REQUIRED")
    return context


__all__ = [
    "ACTIVE_ORGANIZATION_ID_KEY",
    "ACTIVE_ORGANIZATION_NAME_KEY",
    "ORGANIZATION_ROLE_KEY",
    "AVAILABLE_ORGANIZATIONS_KEY",
    "TENANT_CONTEXT_STATUS_KEY",
    "TENANT_CONTEXT_USER_ID_KEY",
    "TENANT_SESSION_KEYS",
    "TenantContext",
    "TenantContextUnavailable",
    "normalize_uuid",
    "normalize_role",
    "clear_tenant_context",
    "load_available_organizations",
    "select_organization",
    "restore_tenant_context",
    "require_tenant_context",
]
