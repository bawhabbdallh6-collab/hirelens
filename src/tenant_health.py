"""Tenant health + activation gate.

A tenant may only reach ``active`` when **all** of the following hold:
- the project is healthy (database + auth + storage + functions),
- migrations were applied,
- security (RLS/policies) was configured,
- the admin invitation was created,
- Gmail integration is ``connected``.

The gate is deliberately conjunctive and fail-closed: a missing signal keeps the
tenant in ``waiting_for_email_connection`` (or an earlier state), never active.
"""
from __future__ import annotations

from dataclasses import dataclass

import control_plane as cp
from control_plane import ComponentStatus, IntegrationConnectionState


@dataclass(frozen=True)
class ActivationGate:
    project_healthy: bool
    migrations_applied: bool
    security_configured: bool
    admin_invitation_created: bool
    gmail_connected: bool

    def unmet(self) -> list[str]:
        reasons: list[str] = []
        if not self.project_healthy:
            reasons.append("PROJECT_NOT_HEALTHY")
        if not self.migrations_applied:
            reasons.append("MIGRATIONS_NOT_APPLIED")
        if not self.security_configured:
            reasons.append("SECURITY_NOT_CONFIGURED")
        if not self.admin_invitation_created:
            reasons.append("ADMIN_INVITATION_MISSING")
        if not self.gmail_connected:
            reasons.append("GMAIL_NOT_CONNECTED")
        return reasons

    def can_activate(self) -> bool:
        return not self.unmet()


def project_is_healthy(project: cp.TenantProject) -> bool:
    healthy = ComponentStatus.HEALTHY.value
    return (project is not None
            and project.database_status == healthy
            and project.auth_status == healthy
            and project.storage_status == healthy
            and project.functions_status == healthy)


def evaluate_activation(*, project: cp.TenantProject | None,
                        completed_steps: list[str],
                        integration_state: str) -> ActivationGate:
    steps = set(completed_steps or [])
    return ActivationGate(
        project_healthy=project_is_healthy(project) if project else False,
        migrations_applied="apply_migrations" in steps,
        security_configured="configure_security" in steps,
        admin_invitation_created="create_admin" in steps,
        gmail_connected=str(integration_state)
        == IntegrationConnectionState.CONNECTED.value,
    )


__all__ = ["ActivationGate", "project_is_healthy", "evaluate_activation"]
