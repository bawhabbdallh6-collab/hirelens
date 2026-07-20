"""Supabase Management API abstraction — Phase 1 is DRY-RUN ONLY.

``SupabaseManagementClient`` is the boundary the provisioner talks to. Two
implementations:

- ``DryRunSupabaseManagementClient`` — a fully local simulator (default). It
  fabricates a deterministic project ref, models pending→healthy status, and
  supports per-step error injection so recovery paths are testable. It contacts
  nothing and holds no secrets.
- ``RealSupabaseManagementClient`` — DISABLED. Every method raises unless
  ``ENABLE_REAL_TENANT_PROVISIONING=true`` in the environment, and even then it
  raises ``NotImplementedError`` (the real Management API wiring is a Staging
  task). It reads settings from the environment only and never logs headers or
  tokens.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol

import control_plane as cp


class ManagementError(RuntimeError):
    """A management-operation failure. ``retryable`` drives the state machine."""

    def __init__(self, code: str, *, retryable: bool = True):
        self.code = str(code)
        self.retryable = bool(retryable)
        super().__init__(self.code)


class RealProvisioningDisabledError(RuntimeError):
    """Raised when real provisioning is invoked without the explicit opt-in."""


class SupabaseManagementClient(Protocol):
    def create_project(self, customer_id: str, project_name: str,
                       region: str) -> str: ...
    def get_project_status(self, project_ref: str) -> dict: ...
    def apply_migrations(self, project_ref: str,
                         migrations: list[str]) -> dict: ...
    def configure_storage(self, project_ref: str) -> dict: ...
    def configure_security(self, project_ref: str) -> dict: ...
    def deploy_functions(self, project_ref: str) -> dict: ...
    def create_admin_invitation(self, project_ref: str,
                                admin_email: str) -> dict: ...
    def invite_user(self, project_ref: str, email: str, role: str) -> dict: ...
    def delete_project_if_safe(self, project_ref: str) -> bool: ...
    def health_check(self, project_ref: str) -> dict: ...


@dataclass
class FailureSpec:
    code: str
    retryable: bool = True
    times: int = 1                 # fail this many calls, then succeed
    migration_index: int | None = None  # for apply_migrations: which item fails
    _remaining: int = field(default=-1, repr=False)

    def consume(self) -> bool:
        if self._remaining < 0:
            self._remaining = self.times
        if self._remaining > 0:
            self._remaining -= 1
            return True
        return False


class DryRunSupabaseManagementClient:
    """Local, deterministic, secret-free simulation of the Management API."""

    def __init__(self, *, failures: dict[str, FailureSpec] | None = None,
                 pending_polls: int = 1):
        self._failures = failures or {}
        self._pending_polls = max(0, int(pending_polls))
        self._status_calls: dict[str, int] = {}
        self._applied: dict[str, list[str]] = {}
        self._activated: set[str] = set()
        self.events: list[str] = []   # safe event codes only, no secrets

    # -- helpers --
    def _log(self, code: str) -> None:
        self.events.append(code)

    def _maybe_fail(self, step: str) -> None:
        spec = self._failures.get(step)
        if spec is not None and spec.migration_index is None and spec.consume():
            self._log(f"inject_fail:{step}:{spec.code}")
            raise ManagementError(spec.code, retryable=spec.retryable)

    # -- deterministic project ref (predictable & idempotent) --
    @staticmethod
    def project_ref_for(customer_id: str) -> str:
        digest = hashlib.sha256(f"dryrun-project:{customer_id}".encode()).hexdigest()
        return "dryrun-" + digest[:20]

    def create_project(self, customer_id: str, project_name: str,
                       region: str) -> str:
        self._maybe_fail("create_project")
        ref = self.project_ref_for(customer_id)
        self._status_calls.setdefault(ref, 0)
        self._applied.setdefault(ref, [])
        self._log("project_create_requested")
        return ref

    def get_project_status(self, project_ref: str) -> dict:
        self._maybe_fail("get_project_status")
        count = self._status_calls.get(project_ref, 0)
        self._status_calls[project_ref] = count + 1
        healthy = count >= self._pending_polls
        component = cp.ComponentStatus.HEALTHY.value if healthy else cp.ComponentStatus.PROVISIONING.value
        self._log("project_status_healthy" if healthy else "project_status_pending")
        return {
            "status": component,
            "database_status": component,
            "auth_status": component,
            "storage_status": cp.ComponentStatus.PENDING.value,
            "functions_status": cp.ComponentStatus.PENDING.value,
        }

    def apply_migrations(self, project_ref: str, migrations: list[str]) -> dict:
        applied = self._applied.setdefault(project_ref, [])
        spec = self._failures.get("apply_migrations")
        for index, name in enumerate(migrations):
            if name in applied:
                continue
            if (spec is not None and spec.migration_index == index
                    and spec.consume()):
                self._log(f"inject_fail:apply_migrations:{name}")
                raise ManagementError(spec.code, retryable=spec.retryable)
            applied.append(name)
            self._log(f"migration_applied:{name}")
        return {"applied": list(applied)}

    def configure_storage(self, project_ref: str) -> dict:
        self._maybe_fail("configure_storage")
        self._log("storage_configured")
        return {"storage_status": cp.ComponentStatus.HEALTHY.value}

    def configure_security(self, project_ref: str) -> dict:
        self._maybe_fail("configure_security")
        self._log("security_configured")
        return {"rls_enabled": True, "policies_applied": True}

    def deploy_functions(self, project_ref: str) -> dict:
        self._maybe_fail("deploy_functions")
        self._log("functions_deployed")
        return {"functions_status": cp.ComponentStatus.HEALTHY.value}

    def create_admin_invitation(self, project_ref: str, admin_email: str) -> dict:
        self._maybe_fail("create_admin_invitation")
        email = cp.normalize_email(admin_email)
        invitation_id = hashlib.sha256(
            f"invite:{project_ref}:{email}".encode()).hexdigest()[:24]
        expires_at = (cp.now_utc() + timedelta(hours=72)).isoformat()
        self._log("admin_invitation_created")
        # NOTE: no password, no token in the URL — the admin sets their own
        # password via Supabase's invite/recovery flow at activation time.
        return {
            "admin_email": email,
            "invitation_id": invitation_id,
            "expires_at": expires_at,
            "delivery_status": "queued",
            "safe_activation_url":
                f"https://app.hirelens.sa/activate?invitation_id={invitation_id}",
        }

    def invite_user(self, project_ref: str, email: str, role: str) -> dict:
        self._maybe_fail("invite_user")
        self._log("user_invited")
        return {"email": cp.normalize_email(email), "role": role,
                "delivery_status": "queued"}

    def delete_project_if_safe(self, project_ref: str) -> bool:
        # Never delete an activated tenant; only clean up an incomplete one.
        if project_ref in self._activated:
            self._log("delete_refused_active")
            return False
        self._log("incomplete_project_deleted")
        return True

    def mark_activated(self, project_ref: str) -> None:
        self._activated.add(project_ref)

    def health_check(self, project_ref: str) -> dict:
        return {
            "database_status": cp.ComponentStatus.HEALTHY.value,
            "auth_status": cp.ComponentStatus.HEALTHY.value,
            "storage_status": cp.ComponentStatus.HEALTHY.value,
            "functions_status": cp.ComponentStatus.HEALTHY.value,
        }


def real_provisioning_enabled() -> bool:
    return os.getenv("ENABLE_REAL_TENANT_PROVISIONING", "").strip().lower() in (
        "1", "true", "yes", "on")


class RealSupabaseManagementClient:
    """Disabled placeholder for the real Supabase Management API.

    Reads configuration from the environment ONLY (never hard-coded), never logs
    headers/tokens, and refuses to run until an operator explicitly opts in.
    Even when opted in it raises ``NotImplementedError`` — the actual API wiring
    is deferred to Staging (see TENANT-PROVISIONING-STAGING-CHECKLIST.md).
    """

    def __init__(self) -> None:
        if not real_provisioning_enabled():
            raise RealProvisioningDisabledError(
                "REAL_TENANT_PROVISIONING_DISABLED — set "
                "ENABLE_REAL_TENANT_PROVISIONING=true to enable (Staging only).")
        # Settings are read from env at call time; nothing sensitive is stored
        # on the instance and nothing is logged.
        self._management_api = "https://api.supabase.com"

    def _blocked(self, operation: str):
        # TODO(staging): implement against the Supabase Management API using a
        # PAT read from the environment, with request timeouts, no token in
        # logs, and idempotency headers. Not implemented in Phase 1.
        raise NotImplementedError(
            f"REAL_PROVISIONING_NOT_IMPLEMENTED:{operation}")

    def create_project(self, customer_id, project_name, region): self._blocked("create_project")
    def get_project_status(self, project_ref): self._blocked("get_project_status")
    def apply_migrations(self, project_ref, migrations): self._blocked("apply_migrations")
    def configure_storage(self, project_ref): self._blocked("configure_storage")
    def configure_security(self, project_ref): self._blocked("configure_security")
    def deploy_functions(self, project_ref): self._blocked("deploy_functions")
    def create_admin_invitation(self, project_ref, admin_email): self._blocked("create_admin_invitation")
    def invite_user(self, project_ref, email, role): self._blocked("invite_user")
    def delete_project_if_safe(self, project_ref): self._blocked("delete_project_if_safe")
    def health_check(self, project_ref): self._blocked("health_check")


def build_management_client(dry_run: bool = True, **dry_run_kwargs
                            ) -> SupabaseManagementClient:
    """Default is the safe local simulator. Real requires an explicit opt-in."""
    if dry_run:
        return DryRunSupabaseManagementClient(**dry_run_kwargs)
    return RealSupabaseManagementClient()


__all__ = [
    "SupabaseManagementClient", "DryRunSupabaseManagementClient",
    "RealSupabaseManagementClient", "ManagementError",
    "RealProvisioningDisabledError", "FailureSpec",
    "real_provisioning_enabled", "build_management_client",
]
