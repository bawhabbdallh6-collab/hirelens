"""Tenant provisioning orchestrator (Phase 1, dry-run).

Drives a paid request through the provisioning state machine using the
(simulated) management client. Every step is **idempotent** and the whole job is
**resumable**: completed steps are recorded and skipped, so a re-run — after a
crash, a retry, or a duplicate webhook — never creates a second project, admin,
or invitation. Activation is gated (see ``tenant_health``): no tenant reaches
``active`` before the project is healthy, migrations applied, security
configured, admin invited, and Gmail connected.
"""
from __future__ import annotations

import uuid
from typing import Any

import control_plane as cp
import provisioning_state_machine as sm
import seat_enforcement
import tenant_health
import tenant_secrets
from control_plane import ProvisioningState as S
from supabase_management import ManagementError

# Ordered pipeline: (step_name, worker state, handler attribute).
STEP_SEQUENCE = (
    ("validate_request", S.VALIDATING_REQUEST),
    ("create_project", S.CREATING_PROJECT),
    ("await_project", S.WAITING_FOR_PROJECT),
    ("apply_migrations", S.APPLYING_MIGRATIONS),
    ("configure_storage", S.CONFIGURING_STORAGE),
    ("configure_security", S.CONFIGURING_SECURITY),
    ("deploy_functions", S.DEPLOYING_FUNCTIONS),
    ("create_admin", S.CREATING_ADMIN),
    ("send_user_invites", S.SENDING_USER_INVITES),
)

# The migration bundle applied to each new tenant database (names only).
TENANT_MIGRATIONS = (
    "010_create_control_plane", "011_create_provisioning_jobs",
    "012_create_tenant_registry", "013_create_seat_limits",
    "014_create_audit_events", "015_security_baseline",
    "016_performance_indexes",
)

ADMIN_ROLE = "admin"
MEMBER_ROLE = "recruiter"


class PaymentNotConfirmedError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("PAYMENT_NOT_CONFIRMED")


class ProvisioningValidationError(RuntimeError):
    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("PROVISION_REQUEST_INVALID")


class TenantProvisioner:
    def __init__(self, registry, queue, management_client, *,
                 worker_id: str = "provisioner-1"):
        self._registry = registry
        self._queue = queue
        self._client = management_client
        self._worker_id = str(worker_id)

    # ============================================================
    # Enqueue (idempotent on payment_reference)
    # ============================================================
    def enqueue(self, request: cp.ProvisionTenantRequest, *,
                payment_confirmed: bool,
                seat_limit: int | None = None,
                cv_limit: int | None = None) -> cp.ProvisioningJob:
        if payment_confirmed is not True:
            # A redirect/success page NEVER provisions; only a confirmed payment.
            raise PaymentNotConfirmedError()
        validation = request.validate()
        if not validation["ok"]:
            raise ProvisioningValidationError(validation["errors"])

        limits = seat_enforcement.plan_limits(
            request.plan_code, seat_limit=seat_limit, cv_limit=cv_limit)
        invite_list = seat_enforcement.build_invite_list(
            request.admin_email, request.requested_user_emails,
            limits["seat_limit"])

        customer, subscription, job = self._registry.ensure_provisioning(
            request, seat_limit=limits["seat_limit"], cv_limit=limits["cv_limit"])

        # Pre-stage the tenant project (pending) and the seat invitations so the
        # worker is fully self-contained and resumable from the registry alone.
        self._prestage(customer, request, invite_list)
        self._audit(job, customer, "provisioning.enqueued", "info",
                    {"plan_code": request.plan_code,
                     "seat_limit": limits["seat_limit"],
                     "invited_count": len(invite_list)})
        return job

    def _prestage(self, customer: cp.Customer,
                  request: cp.ProvisionTenantRequest,
                  invite_list: list[str]) -> None:
        existing = self._registry.get_tenant_project(customer.id)
        if existing is None:
            project_name = f"hirelens-{customer.id[:8]}"
            self._registry.upsert_tenant_project(cp.TenantProject(
                id=f"tp-{customer.id[:12]}",
                customer_id=customer.id, external_project_ref="",
                external_project_name=project_name,
                region=request.region or "eu-central-1",
                status=cp.ComponentStatus.PENDING.value))
        for email in invite_list:
            role = ADMIN_ROLE if email == cp.normalize_email(
                customer.admin_email) else MEMBER_ROLE
            self._registry.add_invitation(customer.id, email, role)

    # ============================================================
    # Run one job to the next pause/terminal point (resumable)
    # ============================================================
    def run_job(self, job_id: str) -> dict[str, Any]:
        job = self._registry.get_job(job_id)
        if job is None:
            return {"status": "not_found"}
        state = S(job.current_state)
        if state in (S.ACTIVE, S.CANCELLED):
            return {"status": state.value}          # idempotent no-op
        if state == S.WAITING_FOR_EMAIL_CONNECTION:
            return {"status": state.value, "job_id": job_id}
        if state == S.MANUAL_REVIEW:
            return {"status": S.MANUAL_REVIEW.value, "job_id": job_id}

        customer = self._registry.get_customer(job.customer_id)
        completed = set(self._registry.completed_steps(job_id))

        for step_name, step_state in STEP_SEQUENCE:
            if step_name in completed:
                continue
            self._set_state(job, step_state)
            self._registry.save_step(job_id, step_name, status="running")
            try:
                metadata = self._run_step(step_name, job, customer) or {}
            except ManagementError as exc:
                return self._handle_failure(job, customer, step_name, exc)
            self._registry.save_step(job_id, step_name, status="completed",
                                     safe_metadata=metadata)
            completed.add(step_name)
            self._audit(job, customer, f"step.{step_name}.completed", "info",
                        tenant_secrets.redact_mapping(metadata))

        # All operational steps done → pause for the customer to connect Gmail.
        self._set_state(job, S.WAITING_FOR_EMAIL_CONNECTION)
        self._registry.set_integration_state(
            customer.id, cp.IntegrationConnectionState.AUTHORIZATION_PENDING.value)
        self._queue.release(job_id, self._worker_id)
        return {"status": S.WAITING_FOR_EMAIL_CONNECTION.value, "job_id": job_id}

    # ============================================================
    # Gmail connection → activation gate
    # ============================================================
    def confirm_email_connection(self, job_id: str) -> dict[str, Any]:
        job = self._registry.get_job(job_id)
        if job is None:
            return {"status": "not_found"}
        if job.current_state == S.ACTIVE.value:
            return {"status": S.ACTIVE.value}       # idempotent
        if job.current_state != S.WAITING_FOR_EMAIL_CONNECTION.value:
            return {"status": "not_ready",
                    "error_code": "NOT_WAITING_FOR_EMAIL"}
        customer = self._registry.get_customer(job.customer_id)
        self._registry.set_integration_state(
            customer.id, cp.IntegrationConnectionState.CONNECTED.value)

        gate = tenant_health.evaluate_activation(
            project=self._registry.get_tenant_project(customer.id),
            completed_steps=self._registry.completed_steps(job_id),
            integration_state=self._registry.get_integration_state(customer.id))
        if not gate.can_activate():
            return {"status": "blocked", "reasons": gate.unmet()}

        self._set_state(job, S.ACTIVE)
        self._registry.update_job(job_id, completed_at=cp.now_utc())
        project = self._registry.get_tenant_project(customer.id)
        if project is not None:
            project.status = cp.ComponentStatus.HEALTHY.value
            project.activated_at = cp.now_utc()
            self._registry.upsert_tenant_project(project)
            marker = getattr(self._client, "mark_activated", None)
            if callable(marker):
                marker(project.external_project_ref)
        self._audit(job, customer, "tenant.activated", "info", {})
        return {"status": S.ACTIVE.value, "job_id": job_id}

    # ============================================================
    # Step handlers
    # ============================================================
    def _run_step(self, step_name: str, job: cp.ProvisioningJob,
                  customer: cp.Customer) -> dict[str, Any]:
        handler = getattr(self, f"_step_{step_name}")
        return handler(job, customer)

    def _step_validate_request(self, job, customer) -> dict:
        if not cp.valid_email(customer.admin_email):
            raise ManagementError("ADMIN_EMAIL_INVALID", retryable=False)
        return {"validated": True}

    def _step_create_project(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        ref = self._client.create_project(
            customer.id, project.external_project_name, project.region)
        project.external_project_ref = ref
        project.status = cp.ComponentStatus.PROVISIONING.value
        self._registry.upsert_tenant_project(project)
        return {"project_ref": ref}

    def _step_await_project(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        status = self._client.get_project_status(project.external_project_ref)
        healthy = cp.ComponentStatus.HEALTHY.value
        if status.get("status") != healthy:
            raise ManagementError("PROJECT_NOT_READY", retryable=True)
        project.database_status = status.get("database_status", healthy)
        project.auth_status = status.get("auth_status", healthy)
        self._registry.upsert_tenant_project(project)
        return {"project_status": healthy}

    def _step_apply_migrations(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        result = self._client.apply_migrations(
            project.external_project_ref, list(TENANT_MIGRATIONS))
        return {"migrations_applied": len(result.get("applied", []))}

    def _step_configure_storage(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        self._client.configure_storage(project.external_project_ref)
        project.storage_status = cp.ComponentStatus.HEALTHY.value
        self._registry.upsert_tenant_project(project)
        return {"storage": "configured"}

    def _step_configure_security(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        self._client.configure_security(project.external_project_ref)
        return {"rls": "enabled"}

    def _step_deploy_functions(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        self._client.deploy_functions(project.external_project_ref)
        project.functions_status = cp.ComponentStatus.HEALTHY.value
        self._registry.upsert_tenant_project(project)
        return {"functions": "deployed"}

    def _step_create_admin(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        invitation = self._client.create_admin_invitation(
            project.external_project_ref, customer.admin_email)
        # Guarantee no credential ever appears in a stored/serialized artifact.
        tenant_secrets.assert_no_password_in(invitation)
        self._registry.add_invitation(customer.id, customer.admin_email, ADMIN_ROLE)
        # Store only the non-sensitive invitation id (never a token/URL secret).
        return {"admin_invitation_id": invitation.get("invitation_id"),
                "delivery_status": invitation.get("delivery_status")}

    def _step_send_user_invites(self, job, customer) -> dict:
        project = self._registry.get_tenant_project(customer.id)
        admin = cp.normalize_email(customer.admin_email)
        sent = 0
        for invitation in self._registry.list_invitations(customer.id):
            if invitation.email == admin:
                continue
            self._client.invite_user(
                project.external_project_ref, invitation.email, invitation.role)
            sent += 1
        return {"user_invites_sent": sent}

    # ============================================================
    # State + failure helpers
    # ============================================================
    def _set_state(self, job: cp.ProvisioningJob, target: S) -> None:
        if job.current_state == target.value:
            return                                   # idempotent self-resume
        sm.assert_transition(job.current_state, target)
        self._registry.update_job(job.id, current_state=target.value)
        job.current_state = target.value

    def _handle_failure(self, job, customer, step_name: str,
                        exc: ManagementError) -> dict[str, Any]:
        self._registry.save_step(job.id, step_name, status="failed",
                                 error_code=exc.code)
        if not exc.retryable:
            self._set_state(job, S.MANUAL_REVIEW)
            self._registry.update_job(
                job.id, last_error_code=exc.code,
                last_error_message="fatal error — manual review required")
            self._audit(job, customer, f"step.{step_name}.fatal", "error",
                        {"error_code": exc.code})
            return {"status": S.MANUAL_REVIEW.value, "error_code": exc.code}
        refreshed = self._registry.get_job(job.id)
        attempts = (refreshed.attempts if refreshed else job.attempts)
        delay = self._queue.backoff_seconds(attempts + 1)
        self._registry.update_job(job.id, current_state=S.FAILED_RETRYABLE.value,
                                  last_error_code=exc.code,
                                  attempts=attempts + 1)
        self._queue.schedule_retry(job.id, self._worker_id, delay_seconds=delay)
        self._audit(job, customer, f"step.{step_name}.retryable", "warning",
                    {"error_code": exc.code})
        return {"status": S.FAILED_RETRYABLE.value, "error_code": exc.code,
                "retry_in_seconds": delay}

    def safe_cleanup(self, job_id: str) -> dict[str, Any]:
        """Delete an INCOMPLETE tenant only; never an active one."""
        job = self._registry.get_job(job_id)
        if job is None:
            return {"status": "not_found"}
        if job.current_state == S.ACTIVE.value:
            return {"status": "refused", "error_code": "TENANT_ACTIVE"}
        project = self._registry.get_tenant_project(job.customer_id)
        if project is None or not project.external_project_ref:
            return {"status": "nothing_to_clean"}
        deleted = self._client.delete_project_if_safe(project.external_project_ref)
        return {"status": "deleted" if deleted else "refused"}

    def _audit(self, job, customer, event_type: str, severity: str,
               metadata: dict) -> None:
        self._registry.add_audit(cp.AuditEvent(
            id=str(uuid.uuid4()),
            customer_id=job.customer_id, tenant_id=job.customer_id,
            actor_type="system", event_type=event_type, severity=severity,
            correlation_id=job.id,
            safe_metadata=tenant_secrets.redact_mapping(metadata or {})))


__all__ = [
    "TenantProvisioner", "STEP_SEQUENCE", "TENANT_MIGRATIONS",
    "PaymentNotConfirmedError", "ProvisioningValidationError",
    "ADMIN_ROLE", "MEMBER_ROLE",
]
