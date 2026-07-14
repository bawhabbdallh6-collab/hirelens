"""Supabase Auth boundary for HireLens.

The user-scoped client always uses the public publishable/anon key. It is
created per operation and is never cached or shared between Streamlit sessions.
The service-role client remains isolated in ``storage.py``.
"""
from __future__ import annotations

import hmac
import time
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from supabase import ClientOptions, create_client

import config
import rbac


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
AUTH_SESSION_VERSION = 2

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
    return AuthSettings(
        provider=(config.AUTH_PROVIDER or "supabase").strip().lower(),
        supabase_url=config.SUPABASE_URL,
        public_key=config.SUPABASE_PUBLISHABLE_KEY or config.SUPABASE_ANON_KEY,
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
        return _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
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
        return _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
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
    if _profile_reload_due(state, now_value):
        factory = client_factory or _default_client_factory
        try:
            client = factory(settings.supabase_url, settings.public_key)
        except Exception:
            _clear_profile_state(state)
            _store_profile_state(
                state, status="profile_error", checked_at=now_value)
            return {
                "ok": False,
                "status": "profile_error",
                "error_code": "AUTH_PROFILE_LOAD_FAILED",
            }
        return _load_profile_for_session(
            state, client, profile_loader=profile_loader, now=now_value)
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
    return {"ok": True, "status": "loaded"}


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
