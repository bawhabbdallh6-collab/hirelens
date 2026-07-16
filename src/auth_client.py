"""Supabase Auth boundary for HireLens.

The user-scoped client always uses the public publishable/anon key. It is
created per operation and is never cached or shared between Streamlit sessions.
The service-role client remains isolated in ``service_storage.py``.
"""
from __future__ import annotations

import hmac
import re
import time
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from supabase import ClientOptions, create_client

import config
import rbac
import runtime_security


LOGIN_FAILURE_MESSAGE = "تعذر تسجيل الدخول. تحقق من البريد الإلكتروني وكلمة المرور."
INACTIVE_ACCOUNT_MESSAGE = "هذا الحساب غير مفعّل. تواصل مع مسؤول النظام."
AUTH_CONFIG_MESSAGE = "إعداد Supabase Auth غير مكتمل. أضف رابط المشروع والمفتاح العام ثم أعد المحاولة."
LEGACY_CONFIG_MESSAGE = "إعداد تسجيل الدخول المحلي المؤقت غير مكتمل."
PROFILE_ACCESS_MESSAGE = rbac.PROFILE_PERMISSIONS_UNAVAILABLE_MESSAGE

VALID_AUTH_PROVIDERS = frozenset({"supabase", "legacy"})
VALID_PROFILE_ROLES = frozenset(rbac.VALID_ROLES)
REFRESH_SKEW_SECONDS = 60
PROFILE_RECHECK_SECONDS = 300
LOGIN_COOLDOWN_SECONDS = 1.0
AUTH_SESSION_VERSION = 3
VALID_AAL_LEVELS = frozenset({"aal1", "aal2"})
MFA_CODE_PATTERN = re.compile(r"^[0-9]{6}$")

# Explicitly scoped keys: sign_out never calls session_state.clear().
AUTH_SESSION_KEYS = frozenset({
    "authenticated",
    "auth_session_version",
    "auth_session_provider",
    "auth_user_id",
    "auth_email",
    "access_token",
    "refresh_token",
    "expires_at",
    "auth_role",
    "auth_full_name",
    "auth_is_active",
    "auth_profile_status",
    "auth_profile_checked_at",
    "auth_last_refresh_at",
    "auth_last_attempt_at",
    "auth_aal",
    "mfa_required",
    "mfa_verified",
    "mfa_status",
    "pending_factor_id",
    "pending_challenge_id",
    "pending_totp_qr",
    "active_organization_id",
    "active_organization_name",
    "organization_role",
    "available_organizations",
    "tenant_context_status",
    "tenant_context_user_id",
})


@dataclass(frozen=True)
class AuthSettings:
    provider: str
    supabase_url: str
    public_key: str = field(repr=False)
    legacy_username: str = field(repr=False)
    legacy_password: str = field(repr=False)
    app_env: str = "development"


def current_settings() -> AuthSettings:
    publishable_key = str(config.SUPABASE_PUBLISHABLE_KEY or "").strip()
    anon_key = str(config.SUPABASE_ANON_KEY or "").strip()
    return AuthSettings(
        provider=(config.AUTH_PROVIDER or "supabase").strip().lower(),
        supabase_url=config.SUPABASE_URL,
        public_key=publishable_key or anon_key,
        legacy_username=config.DASHBOARD_USERNAME,
        legacy_password=config.DASHBOARD_PASSWORD,
        app_env=(getattr(config, "APP_ENV", "development") or "development").strip().lower(),
    )


def normalize_email(email: Any) -> str:
    return str(email or "").strip().lower()


def _configured(value: str) -> bool:
    return bool(value) and not any(
        marker in value for marker in ("←", "اكتب", "ضع_", "YOUR-PROJECT")
    )


def auth_config_status(settings: AuthSettings | None = None) -> dict:
    settings = settings or current_settings()
    if settings.provider not in VALID_AUTH_PROVIDERS:
        return {"ok": False, "status": "config_error", "error_code": "AUTH_PROVIDER_INVALID"}
    if settings.provider == "legacy":
        # Client Hardening: legacy ممنوع نهائيًا في production — لا sign_in ولا restore
        # ولا أي fallback، حتى لو تجاوز أحدٌ بوابة app.py (دفاع في العمق).
        if settings.app_env == "production":
            return {"ok": False, "status": "config_error",
                    "error_code": "AUTH_PROVIDER_LEGACY_FORBIDDEN"}
        if not (_configured(settings.legacy_username) and _configured(settings.legacy_password)):
            return {"ok": False, "status": "config_error", "error_code": "LEGACY_AUTH_CONFIG_MISSING"}
        return {"ok": True, "status": "configured", "provider": "legacy"}
    if not (_configured(settings.supabase_url) and _configured(settings.public_key)):
        return {"ok": False, "status": "config_error", "error_code": "SUPABASE_AUTH_CONFIG_MISSING"}
    key_class = runtime_security.classify_supabase_client_key(settings.public_key)
    if key_class == runtime_security.PRIVILEGED_KEY:
        return {"ok": False, "status": "config_error",
                "error_code": "SUPABASE_PUBLIC_KEY_PRIVILEGED"}
    if settings.app_env == "production" and key_class != runtime_security.PUBLIC_KEY:
        return {"ok": False, "status": "config_error",
                "error_code": "SUPABASE_PUBLIC_KEY_UNRECOGNIZED"}
    return {"ok": True, "status": "configured", "provider": "supabase"}


def _default_client_factory(supabase_url: str, public_key: str):
    options = ClientOptions(auto_refresh_token=False, persist_session=False)
    return create_client(supabase_url, public_key, options=options)


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _mask_email(email: Any) -> str:
    normalized = normalize_email(email)
    if "@" not in normalized:
        return (normalized[:2] + "***") if normalized else ""
    local, domain = normalized.split("@", 1)
    visible = local[:2] if len(local) > 1 else local[:1]
    return f"{visible}***@{domain}"


def clear_auth_session(state: MutableMapping[str, Any]) -> None:
    for key in AUTH_SESSION_KEYS:
        state.pop(key, None)


def profile_role_label(role: Any) -> str | None:
    """Return the Arabic UI label only for an explicitly known role."""
    return rbac.role_label_ar(role)


def _clear_profile_state(state: MutableMapping[str, Any]) -> None:
    for key in (
        "auth_role",
        "auth_full_name",
        "auth_is_active",
        "auth_profile_status",
        "auth_profile_checked_at",
    ):
        state.pop(key, None)


def _store_profile_state(state: MutableMapping[str, Any], *, status: str,
                         checked_at: float, role: str | None = None,
                         full_name: str | None = None,
                         is_active: bool | None = None) -> None:
    state.update({
        "auth_role": role,
        "auth_full_name": full_name,
        "auth_is_active": is_active,
        "auth_profile_status": status,
        "auth_profile_checked_at": checked_at,
    })


def _session_values(response: Any, now: float) -> dict | None:
    session = _read(response, "session")
    user = _read(response, "user") or _read(session, "user")
    access_token = _read(session, "access_token")
    refresh_token = _read(session, "refresh_token")
    user_id = _read(user, "id")
    if not all((session, user, access_token, refresh_token, user_id)):
        return None
    expires_at = _read(session, "expires_at")
    if not expires_at:
        expires_in = _read(session, "expires_in")
        try:
            expires_at = int(now + float(expires_in))
        except (TypeError, ValueError):
            return None
    try:
        expires_at = int(expires_at)
    except (TypeError, ValueError):
        return None
    return {
        "authenticated": True,
        "auth_session_version": AUTH_SESSION_VERSION,
        "auth_session_provider": "supabase",
        "auth_user_id": str(user_id),
        "auth_email": _mask_email(_read(user, "email")),
        "access_token": str(access_token),
        "refresh_token": str(refresh_token),
        "expires_at": expires_at,
    }


def _fetch_profile(client: Any, user_id: str,
                   profile_loader: Callable[[Any, str], Any] | None = None
                   ) -> tuple[str, dict | None]:
    missing_data = object()
    try:
        if profile_loader is not None:
            loaded = profile_loader(client, user_id)
        else:
            response = (client.table("profiles")
                        .select("id,full_name,role,is_active")
                        .eq("id", user_id).limit(1).execute())
            loaded = _read(response, "data", missing_data)
    except Exception:
        return "profile_error", None
    if loaded is missing_data:
        return "profile_error", None
    if loaded is None:
        return "profile_missing", None
    if isinstance(loaded, dict):
        return ("loaded", loaded) if loaded else ("profile_error", None)
    if isinstance(loaded, (list, tuple)):
        if not loaded:
            return "profile_missing", None
        return ("loaded", loaded[0]) if isinstance(loaded[0], dict) else (
            "profile_error", None)
    return "profile_error", None


def _bind_client_session(state: MutableMapping[str, Any], client: Any,
                         now: float) -> bool:
    """Bind the user JWT to the client before any RLS-protected query."""
    expected_user_id = str(state.get("auth_user_id") or "")
    access_token = state.get("access_token")
    refresh_token = state.get("refresh_token")
    if not all((expected_user_id, access_token, refresh_token)):
        return False
    try:
        response = client.auth.set_session(str(access_token), str(refresh_token))
        rebound_values = _session_values(response, now)
    except Exception:
        return False
    if not rebound_values or rebound_values["auth_user_id"] != expected_user_id:
        return False
    state.update(rebound_values)
    return True


def _clear_pending_mfa(state: MutableMapping[str, Any]) -> None:
    for key in ("pending_factor_id", "pending_challenge_id", "pending_totp_qr"):
        state.pop(key, None)


def _normalize_aal(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in VALID_AAL_LEVELS else None


def _set_mfa_error(state: MutableMapping[str, Any]) -> dict:
    state.update({
        "auth_aal": None,
        "mfa_required": True,
        "mfa_verified": False,
        "mfa_status": "mfa_error",
    })
    return {"ok": False, "status": "mfa_error", "error_code": "MFA_STATE_UNAVAILABLE"}


def _apply_aal_response(state: MutableMapping[str, Any], response: Any,
                        *, app_env: str) -> dict:
    current = _normalize_aal(_read(response, "current_level"))
    next_level = _normalize_aal(_read(response, "next_level"))
    if current is None or next_level is None:
        return _set_mfa_error(state)
    if current == "aal2":
        state.update({
            "auth_aal": "aal2",
            "mfa_required": False,
            "mfa_verified": True,
            "mfa_status": "verified",
        })
        # Do not clear a pending *second* factor during a Streamlit rerun. It is
        # cleared only after that factor verifies, explicit cancellation, or logout.
        return {"ok": True, "status": "verified", "current_level": "aal2"}
    if current != "aal1":
        return _set_mfa_error(state)

    required = next_level == "aal2" or app_env == "production"
    status = ("challenge_required" if next_level == "aal2"
              else "enrollment_required" if required else "optional")
    state.update({
        "auth_aal": "aal1",
        "mfa_required": required,
        "mfa_verified": False,
        "mfa_status": status,
    })
    return {
        "ok": True,
        "status": status,
        "current_level": "aal1",
        "next_level": next_level,
    }


def _refresh_mfa_state_with_client(state: MutableMapping[str, Any], client: Any,
                                   *, app_env: str) -> dict:
    mfa_api = getattr(getattr(client, "auth", None), "mfa", None)
    if mfa_api is None and app_env != "production":
        state.update({
            "auth_aal": "aal1",
            "mfa_required": False,
            "mfa_verified": False,
            "mfa_status": "optional",
        })
        return {"ok": True, "status": "optional", "current_level": "aal1"}
    try:
        response = mfa_api.get_authenticator_assurance_level()
    except Exception:
        return _set_mfa_error(state)
    return _apply_aal_response(state, response, app_env=app_env)


def _new_bound_client(state: MutableMapping[str, Any], *,
                      settings: AuthSettings,
                      client_factory: Callable[[str, str], Any] | None,
                      now: float) -> Any | None:
    try:
        factory = client_factory or _default_client_factory
        client = factory(settings.supabase_url, settings.public_key)
    except Exception:
        return None
    return client if _bind_client_session(state, client, now) else None


def _factor_rows(response: Any) -> list[Any]:
    # ``all`` includes unverified enrollments; ``totp`` contains verified TOTP
    # factors only in supabase-py. The fallback keeps older test/client shapes.
    rows = _read(response, "all", None)
    if rows is None:
        rows = _read(response, "totp", [])
    rows = rows or []
    return list(rows) if isinstance(rows, (list, tuple)) else []


def _safe_factor(factor: Any) -> dict | None:
    factor_id = str(_read(factor, "id") or "").strip()
    status = str(_read(factor, "status") or "").strip().lower()
    factor_type = str(_read(factor, "factor_type") or "totp").strip().lower()
    if (not factor_id or factor_type != "totp"
            or status not in {"verified", "unverified"}):
        return None
    return {
        "id": factor_id,
        "status": status,
        "factor_type": "totp",
        "friendly_name": str(_read(factor, "friendly_name") or "").strip() or None,
        "created_at": str(_read(factor, "created_at") or "").strip() or None,
        "updated_at": str(_read(factor, "updated_at") or "").strip() or None,
    }


def _list_factors_with_client(client: Any) -> list[dict]:
    response = client.auth.mfa.list_factors()
    factors = [_safe_factor(item) for item in _factor_rows(response)]
    return [item for item in factors if item is not None]


def get_authenticator_assurance_level(
        state: MutableMapping[str, Any], *,
        settings: AuthSettings | None = None,
        client_factory: Callable[[str, str], Any] | None = None,
        now: float | None = None) -> dict:
    """Refresh AAL from Supabase without returning tokens or backend errors."""
    settings = settings or current_settings()
    if settings.provider != "supabase" or not auth_config_status(settings)["ok"]:
        return _set_mfa_error(state)
    now_value = float(now if now is not None else time.time())
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None:
        return _set_mfa_error(state)
    return _refresh_mfa_state_with_client(
        state, client, app_env=settings.app_env)


def list_mfa_factors(state: MutableMapping[str, Any], *,
                     settings: AuthSettings | None = None,
                     client_factory: Callable[[str, str], Any] | None = None,
                     now: float | None = None) -> dict:
    settings = settings or current_settings()
    now_value = float(now if now is not None else time.time())
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None:
        return {"ok": False, "status": "session_expired", "error_code": "AUTH_SESSION_INVALID"}
    try:
        return {"ok": True, "status": "loaded", "factors": _list_factors_with_client(client)}
    except Exception:
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_FACTORS_LOAD_FAILED"}


def enroll_totp(state: MutableMapping[str, Any], *, friendly_name: str = "HireLens",
                settings: AuthSettings | None = None,
                client_factory: Callable[[str, str], Any] | None = None,
                now: float | None = None) -> dict:
    settings = settings or current_settings()
    now_value = float(now if now is not None else time.time())
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None:
        return {"ok": False, "status": "session_expired", "error_code": "AUTH_SESSION_INVALID"}
    label = str(friendly_name or "HireLens").strip()[:64] or "HireLens"
    try:
        response = client.auth.mfa.enroll({
            "factor_type": "totp",
            "friendly_name": label,
        })
        factor_id = str(_read(response, "id") or "").strip()
        totp = _read(response, "totp")
        qr_code = str(_read(totp, "qr_code") or "").strip()
        if not factor_id or not qr_code:
            raise RuntimeError("MFA_ENROLL_RESPONSE_INVALID")
        if qr_code.lstrip().startswith("<svg"):
            qr_code = "data:image/svg+xml;utf8," + quote(qr_code)
        _clear_pending_mfa(state)
        state.update({
            "pending_factor_id": factor_id,
            "pending_totp_qr": qr_code,
            "mfa_required": True,
            "mfa_verified": False,
            "mfa_status": "enrollment_pending",
        })
        # The raw TOTP secret and URI are deliberately ignored.
        return {"ok": True, "status": "enrollment_pending",
                "factor_id": factor_id, "qr_code": qr_code}
    except Exception:
        _clear_pending_mfa(state)
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_ENROLL_FAILED"}


def challenge_totp(state: MutableMapping[str, Any], factor_id: Any, *,
                   settings: AuthSettings | None = None,
                   client_factory: Callable[[str, str], Any] | None = None,
                   now: float | None = None) -> dict:
    settings = settings or current_settings()
    now_value = float(now if now is not None else time.time())
    requested = str(factor_id or "").strip()
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None or not requested:
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_FACTOR_INVALID"}
    try:
        factors = _list_factors_with_client(client)
        verified_ids = {item["id"] for item in factors if item["status"] == "verified"}
        enrollment_id = str(state.get("pending_factor_id") or "")
        if requested not in verified_ids and requested != enrollment_id:
            return {"ok": False, "status": "mfa_error", "error_code": "MFA_FACTOR_NOT_OWNED"}
        response = client.auth.mfa.challenge({"factor_id": requested})
        challenge_id = str(_read(response, "id") or "").strip()
        if not challenge_id:
            raise RuntimeError("MFA_CHALLENGE_RESPONSE_INVALID")
        state["pending_factor_id"] = requested
        state["pending_challenge_id"] = challenge_id
        state["mfa_status"] = "verification_pending"
        return {"ok": True, "status": "verification_pending",
                "factor_id": requested, "challenge_id": challenge_id}
    except Exception:
        state.pop("pending_challenge_id", None)
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_CHALLENGE_FAILED"}


def _mfa_verify_values(response: Any, *, expected_user_id: str,
                       now: float) -> dict | None:
    access_token = _read(response, "access_token")
    refresh_token = _read(response, "refresh_token")
    user = _read(response, "user")
    if not access_token or not refresh_token or str(_read(user, "id") or "") != expected_user_id:
        return None
    expires_at = _read(response, "expires_at")
    if not expires_at:
        try:
            expires_at = int(now + float(_read(response, "expires_in")))
        except (TypeError, ValueError):
            return None
    try:
        expires_at = int(expires_at)
    except (TypeError, ValueError):
        return None
    return {"access_token": str(access_token), "refresh_token": str(refresh_token),
            "expires_at": expires_at}


def verify_totp(state: MutableMapping[str, Any], code: Any, *,
                settings: AuthSettings | None = None,
                client_factory: Callable[[str, str], Any] | None = None,
                now: float | None = None) -> dict:
    code_value = str(code or "").strip()
    if not MFA_CODE_PATTERN.fullmatch(code_value):
        return {"ok": False, "status": "validation_error", "error_code": "MFA_CODE_INVALID"}
    factor_id = str(state.get("pending_factor_id") or "")
    challenge_id = str(state.get("pending_challenge_id") or "")
    expected_user_id = str(state.get("auth_user_id") or "")
    if not factor_id or not challenge_id or not expected_user_id:
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_CHALLENGE_REQUIRED"}
    settings = settings or current_settings()
    now_value = float(now if now is not None else time.time())
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None:
        return {"ok": False, "status": "session_expired", "error_code": "AUTH_SESSION_INVALID"}
    try:
        response = client.auth.mfa.verify({
            "factor_id": factor_id,
            "challenge_id": challenge_id,
            "code": code_value,
        })
        values = _mfa_verify_values(
            response, expected_user_id=expected_user_id, now=now_value)
        if values is None:
            raise RuntimeError("MFA_VERIFY_RESPONSE_INVALID")
        state.update(values)
        if not _bind_client_session(state, client, now_value):
            raise RuntimeError("MFA_VERIFY_SESSION_BIND_FAILED")
        aal = _refresh_mfa_state_with_client(
            state, client, app_env=settings.app_env)
        if not aal.get("ok") or state.get("auth_aal") != "aal2":
            return _set_mfa_error(state)
        _clear_pending_mfa(state)
        return {"ok": True, "status": "verified"}
    except Exception:
        # Keep the pending challenge for a normal wrong-code retry, but expose no code/error.
        return {"ok": False, "status": "verification_failed", "error_code": "MFA_VERIFY_FAILED"}


def unenroll_totp(state: MutableMapping[str, Any], factor_id: Any, *,
                  settings: AuthSettings | None = None,
                  client_factory: Callable[[str, str], Any] | None = None,
                  now: float | None = None) -> dict:
    settings = settings or current_settings()
    if state.get("auth_aal") != "aal2" or state.get("mfa_verified") is not True:
        return {"ok": False, "status": "forbidden", "error_code": "AAL2_REQUIRED"}
    requested = str(factor_id or "").strip()
    now_value = float(now if now is not None else time.time())
    client = _new_bound_client(
        state, settings=settings, client_factory=client_factory, now=now_value)
    if client is None or not requested:
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_FACTOR_INVALID"}
    try:
        verified = [item for item in _list_factors_with_client(client)
                    if item["status"] == "verified"]
        if requested not in {item["id"] for item in verified}:
            return {"ok": False, "status": "mfa_error", "error_code": "MFA_FACTOR_NOT_OWNED"}
        if settings.app_env == "production" and len(verified) <= 1:
            return {"ok": False, "status": "forbidden", "error_code": "MFA_LAST_FACTOR_REQUIRED"}
        client.auth.mfa.unenroll({"factor_id": requested})
        refresh = client.auth.refresh_session(str(state.get("refresh_token") or ""))
        values = _session_values(refresh, now_value)
        if not values or values["auth_user_id"] != str(state.get("auth_user_id")):
            raise RuntimeError("MFA_UNENROLL_REFRESH_FAILED")
        state.update(values)
        if not _bind_client_session(state, client, now_value):
            raise RuntimeError("MFA_UNENROLL_BIND_FAILED")
        return _refresh_mfa_state_with_client(
            state, client, app_env=settings.app_env)
    except Exception:
        return {"ok": False, "status": "mfa_error", "error_code": "MFA_UNENROLL_FAILED"}


def cancel_totp_enrollment(state: MutableMapping[str, Any], *,
                           settings: AuthSettings | None = None,
                           client_factory: Callable[[str, str], Any] | None = None,
                           now: float | None = None) -> dict:
    """Best-effort removal of this session's unverified factor and QR material."""
    factor_id = str(state.get("pending_factor_id") or "")
    settings = settings or current_settings()
    now_value = float(now if now is not None else time.time())
    remote_ok = True
    try:
        if factor_id:
            client = _new_bound_client(
                state, settings=settings, client_factory=client_factory, now=now_value)
            if client is None:
                remote_ok = False
            else:
                factors = _list_factors_with_client(client)
                unverified = {
                    item["id"] for item in factors
                    if item.get("status") == "unverified"
                }
                if factor_id in unverified:
                    client.auth.mfa.unenroll({"factor_id": factor_id})
                else:
                    remote_ok = False
    except Exception:
        remote_ok = False
    finally:
        _clear_pending_mfa(state)
        if state.get("auth_aal") == "aal1":
            state["mfa_status"] = "enrollment_required"
            state["mfa_required"] = True
            state["mfa_verified"] = False
    return {"ok": True, "status": "cancelled", "remote_ok": remote_ok}


def mfa_access_allowed(state: MutableMapping[str, Any], *,
                       settings: AuthSettings | None = None) -> bool:
    settings = settings or current_settings()
    if settings.provider == "legacy":
        return settings.app_env != "production"
    if state.get("auth_aal") == "aal2" and state.get("mfa_verified") is True:
        return True
    # Tenant policies are AAL2-restrictive once migrations are applied. Keeping
    # a development-only AAL1 UI bypass would produce a misleading successful
    # login followed by RLS failures, so Supabase sessions always stop here.
    return False


def _apply_profile(state: MutableMapping[str, Any], client: Any, user_id: str,
                   profile_loader: Callable[[Any, str], Any] | None = None,
                   checked_at: float = 0) -> dict:
    fetch_status, profile = _fetch_profile(client, user_id, profile_loader)
    if fetch_status == "profile_error":
        _store_profile_state(
            state, status="profile_error", checked_at=checked_at)
        return {
            "ok": False,
            "status": "profile_error",
            "error_code": "AUTH_PROFILE_LOAD_FAILED",
        }
    if fetch_status == "profile_missing" or profile is None:
        _store_profile_state(
            state, status="profile_missing", checked_at=checked_at)
        return {
            "ok": False,
            "status": "profile_missing",
            "error_code": "AUTH_PROFILE_MISSING",
        }

    if profile.get("is_active") is False:
        try:
            client.auth.sign_out()
        except Exception:
            pass
        clear_auth_session(state)
        state["auth_is_active"] = False
        state["auth_profile_status"] = "inactive"
        return {"ok": False, "status": "inactive", "error_code": "AUTH_ACCOUNT_INACTIVE"}

    role = str(profile.get("role") or "").strip().lower()
    full_name = str(profile.get("full_name") or "").strip() or None
    if profile.get("is_active") is not True or role not in VALID_PROFILE_ROLES:
        _store_profile_state(
            state,
            status="profile_error",
            checked_at=checked_at,
            full_name=full_name,
            is_active=True if profile.get("is_active") is True else None,
        )
        return {
            "ok": False,
            "status": "profile_error",
            "error_code": "AUTH_PROFILE_INVALID",
        }

    _store_profile_state(
        state,
        status="loaded",
        checked_at=checked_at,
        role=role,
        full_name=full_name,
        is_active=True,
    )
    return {"ok": True, "status": "loaded"}


def _load_profile_for_session(
        state: MutableMapping[str, Any], client: Any, *,
        profile_loader: Callable[[Any, str], Any] | None = None,
        now: float) -> dict:
    # Never let a role from an earlier login survive a fresh profile lookup.
    _clear_profile_state(state)
    if not _bind_client_session(state, client, now):
        clear_auth_session(state)
        return {
            "ok": False,
            "status": "session_expired",
            "error_code": "AUTH_SESSION_INVALID",
        }
    return _apply_profile(
        state,
        client,
        str(state["auth_user_id"]),
        profile_loader,
        checked_at=now,
    )


def _profile_reload_due(state: MutableMapping[str, Any], now: float) -> bool:
    status = state.get("auth_profile_status")
    if status not in {"loaded", "profile_missing", "profile_error"}:
        return True
    if status == "loaded" and (
            state.get("auth_role") not in VALID_PROFILE_ROLES
            or state.get("auth_is_active") is not True):
        return True
    try:
        checked_at = float(state.get("auth_profile_checked_at"))
    except (TypeError, ValueError):
        return True
    return now - checked_at >= PROFILE_RECHECK_SECONDS


def sign_in(email: Any, password: Any, state: MutableMapping[str, Any], *,
            settings: AuthSettings | None = None,
            client_factory: Callable[[str, str], Any] | None = None,
            profile_loader: Callable[[Any, str], Any] | None = None,
            now: float | None = None) -> dict:
    """Authenticate without ever returning or logging credentials/tokens."""
    settings = settings or current_settings()
    config_status = auth_config_status(settings)
    if not config_status["ok"]:
        return config_status

    identifier = str(email or "").strip()
    password_value = str(password or "")
    if not identifier or not password_value:
        return {"ok": False, "status": "validation_error", "error_code": "AUTH_CREDENTIALS_REQUIRED"}

    now_value = float(now if now is not None else time.time())
    try:
        last_attempt = float(state.get("auth_last_attempt_at") or 0)
    except (TypeError, ValueError):
        last_attempt = 0
    if last_attempt and now_value - last_attempt < LOGIN_COOLDOWN_SECONDS:
        return {"ok": False, "status": "rate_limited", "error_code": "AUTH_RETRY_LATER"}
    state["auth_last_attempt_at"] = now_value

    if settings.provider == "legacy":
        # Temporary development fallback. Remove after Supabase Auth acceptance.
        valid = (hmac.compare_digest(identifier, settings.legacy_username)
                 and hmac.compare_digest(password_value, settings.legacy_password))
        if not valid:
            return {"ok": False, "status": "invalid_credentials", "error_code": "AUTH_LOGIN_FAILED"}
        clear_auth_session(state)
        state.update({
            "authenticated": True,
            "auth_session_version": AUTH_SESSION_VERSION,
            "auth_session_provider": "legacy",
            "auth_user_id": None,
            "auth_email": _mask_email(identifier),
            # Temporary rollback-only fallback: owner is assigned only after
            # the configured Legacy credentials have succeeded above.
            "auth_role": "owner",
            "auth_full_name": None,
            "auth_is_active": True,
            "auth_profile_status": "legacy",
        })
        return {"ok": True, "status": "success", "provider": "legacy"}

    normalized = normalize_email(identifier)
    factory = client_factory or _default_client_factory
    try:
        client = factory(settings.supabase_url, settings.public_key)
        response = client.auth.sign_in_with_password({
            "email": normalized,
            "password": password_value,
        })
        session_values = _session_values(response, now_value)
        if not session_values:
            raise RuntimeError("AUTH_SESSION_INVALID")
        clear_auth_session(state)
        state.update(session_values)
        profile_result = _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
        if not profile_result.get("ok"):
            return profile_result
        mfa_result = _refresh_mfa_state_with_client(
            state, client, app_env=settings.app_env)
        if not mfa_result.get("ok"):
            return mfa_result
        return {**profile_result, "mfa_status": mfa_result["status"]}
    except Exception:
        last_attempt = state.get("auth_last_attempt_at")
        clear_auth_session(state)
        if last_attempt is not None:
            state["auth_last_attempt_at"] = last_attempt
        return {"ok": False, "status": "invalid_credentials", "error_code": "AUTH_LOGIN_FAILED"}


def refresh_auth_session(state: MutableMapping[str, Any], *,
                         settings: AuthSettings | None = None,
                         client_factory: Callable[[str, str], Any] | None = None,
                         profile_loader: Callable[[Any, str], Any] | None = None,
                         now: float | None = None) -> dict:
    settings = settings or current_settings()
    if not auth_config_status(settings)["ok"] or settings.provider != "supabase":
        clear_auth_session(state)
        return {"ok": False, "status": "config_error", "error_code": "SUPABASE_AUTH_CONFIG_MISSING"}
    refresh_token = state.get("refresh_token")
    if not refresh_token:
        clear_auth_session(state)
        return {"ok": False, "status": "session_expired", "error_code": "AUTH_SESSION_EXPIRED"}

    now_value = float(now if now is not None else time.time())
    factory = client_factory or _default_client_factory
    try:
        client = factory(settings.supabase_url, settings.public_key)
        response = client.auth.refresh_session(str(refresh_token))
        session_values = _session_values(response, now_value)
        if not session_values:
            raise RuntimeError("AUTH_REFRESH_INVALID")
        clear_auth_session(state)
        state.update(session_values)
        state["auth_last_refresh_at"] = now_value
        profile_result = _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
        if not profile_result.get("ok"):
            return profile_result
        mfa_result = _refresh_mfa_state_with_client(
            state, client, app_env=settings.app_env)
        if not mfa_result.get("ok"):
            return mfa_result
        return {**profile_result, "mfa_status": mfa_result["status"]}
    except Exception:
        clear_auth_session(state)
        return {"ok": False, "status": "session_expired", "error_code": "AUTH_SESSION_EXPIRED"}


def restore_session(state: MutableMapping[str, Any], *,
                    settings: AuthSettings | None = None,
                    client_factory: Callable[[str, str], Any] | None = None,
                    profile_loader: Callable[[Any, str], Any] | None = None,
                    now: float | None = None) -> dict:
    """Validate the local session and refresh only near expiration."""
    settings = settings or current_settings()
    config_status = auth_config_status(settings)
    if not config_status["ok"]:
        clear_auth_session(state)
        return config_status
    if not state.get("authenticated"):
        return {"ok": False, "status": "unauthenticated"}
    if state.get("auth_session_version") != AUTH_SESSION_VERSION:
        clear_auth_session(state)
        return {"ok": False, "status": "unauthenticated"}
    if state.get("auth_session_provider") != settings.provider:
        clear_auth_session(state)
        return {"ok": False, "status": "unauthenticated"}
    if state.get("auth_is_active") is False:
        clear_auth_session(state)
        return {"ok": False, "status": "inactive", "error_code": "AUTH_ACCOUNT_INACTIVE"}
    if settings.provider == "legacy":
        role = rbac.effective_role(
            authenticated=state.get("authenticated") is True,
            provider=state.get("auth_session_provider"),
            role=state.get("auth_role"),
            profile_status=state.get("auth_profile_status"),
            is_active=state.get("auth_is_active"),
        )
        if role != rbac.OWNER:
            clear_auth_session(state)
            return {"ok": False, "status": "unauthenticated"}
        return {"ok": True, "status": "success", "provider": "legacy"}

    required = ("auth_user_id", "access_token", "refresh_token", "expires_at")
    if any(not state.get(key) for key in required):
        clear_auth_session(state)
        return {"ok": False, "status": "unauthenticated"}
    try:
        expires_at = int(state["expires_at"])
    except (TypeError, ValueError):
        clear_auth_session(state)
        return {"ok": False, "status": "unauthenticated"}
    now_value = float(now if now is not None else time.time())
    if expires_at <= now_value + REFRESH_SKEW_SECONDS:
        return refresh_auth_session(
            state,
            settings=settings,
            client_factory=client_factory,
            profile_loader=profile_loader,
            now=now_value,
        )
    factory = client_factory or _default_client_factory
    try:
        client = factory(settings.supabase_url, settings.public_key)
    except Exception:
        _clear_profile_state(state)
        _store_profile_state(state, status="profile_error", checked_at=now_value)
        return {"ok": False, "status": "profile_error",
                "error_code": "AUTH_PROFILE_LOAD_FAILED"}
    if _profile_reload_due(state, now_value):
        profile_result = _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
        if not profile_result.get("ok"):
            return profile_result
    elif not _bind_client_session(state, client, now_value):
        clear_auth_session(state)
        return {"ok": False, "status": "session_expired",
                "error_code": "AUTH_SESSION_INVALID"}
    role = rbac.effective_role(
        authenticated=state.get("authenticated") is True,
        provider=state.get("auth_session_provider"),
        role=state.get("auth_role"),
        profile_status=state.get("auth_profile_status"),
        is_active=state.get("auth_is_active"),
    )
    if role is None:
        status = state.get("auth_profile_status") or "profile_error"
        return {
            "ok": False,
            "status": status if status in {"profile_missing", "profile_error"}
            else "profile_error",
            "error_code": "AUTH_PROFILE_UNAVAILABLE",
        }
    mfa_result = _refresh_mfa_state_with_client(
        state, client, app_env=settings.app_env)
    if not mfa_result.get("ok"):
        return mfa_result
    return {"ok": True, "status": "loaded", "mfa_status": mfa_result["status"]}


def is_authenticated(state: MutableMapping[str, Any], *,
                     settings: AuthSettings | None = None,
                     now: float | None = None) -> bool:
    settings = settings or current_settings()
    if not auth_config_status(settings)["ok"]:
        return False
    if (not state.get("authenticated")
            or state.get("auth_session_version") != AUTH_SESSION_VERSION
            or state.get("auth_session_provider") != settings.provider):
        return False
    if settings.provider == "legacy":
        return rbac.effective_role(
            authenticated=True,
            provider=state.get("auth_session_provider"),
            role=state.get("auth_role"),
            profile_status=state.get("auth_profile_status"),
            is_active=state.get("auth_is_active"),
        ) == rbac.OWNER
    try:
        expires_at = int(state.get("expires_at") or 0)
    except (TypeError, ValueError):
        return False
    now_value = float(now if now is not None else time.time())
    role = rbac.effective_role(
        authenticated=True,
        provider=state.get("auth_session_provider"),
        role=state.get("auth_role"),
        profile_status=state.get("auth_profile_status"),
        is_active=state.get("auth_is_active"),
    )
    return bool(role and state.get("auth_user_id") and state.get("access_token")
                and state.get("refresh_token") and expires_at > now_value)


def get_current_user(state: MutableMapping[str, Any]) -> dict | None:
    role = rbac.effective_role(
        authenticated=state.get("authenticated") is True,
        provider=state.get("auth_session_provider"),
        role=state.get("auth_role"),
        profile_status=state.get("auth_profile_status"),
        is_active=state.get("auth_is_active"),
    )
    if (state.get("auth_session_version") != AUTH_SESSION_VERSION
            or role is None):
        return None
    return {
        "id": state.get("auth_user_id"),
        "email": state.get("auth_email"),
        "role": role,
        "full_name": state.get("auth_full_name"),
        "is_active": state.get("auth_is_active"),
        "profile_status": state.get("auth_profile_status"),
        "provider": state.get("auth_session_provider"),
    }


def sign_out(state: MutableMapping[str, Any], *,
             settings: AuthSettings | None = None,
             client_factory: Callable[[str, str], Any] | None = None) -> dict:
    """Best-effort remote logout with guaranteed local auth cleanup."""
    settings = settings or current_settings()
    remote_ok = True
    try:
        if (state.get("auth_session_provider") == "supabase"
                and state.get("access_token") and state.get("refresh_token")
                and auth_config_status(settings)["ok"]):
            factory = client_factory or _default_client_factory
            client = factory(settings.supabase_url, settings.public_key)
            client.auth.set_session(str(state["access_token"]), str(state["refresh_token"]))
            client.auth.sign_out()
    except Exception:
        remote_ok = False
    finally:
        clear_auth_session(state)
    return {"ok": True, "status": "signed_out", "remote_ok": remote_ok}
