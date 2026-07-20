"""Local SQLite control-plane registry — the idempotency & durability store.

Phase-1 persistence for customers, subscriptions, tenant projects, provisioning
jobs/steps, seat invitations, and audit events. Durability (not in-memory only)
is what makes provisioning resumable after a crash and idempotent under retries.

Idempotency guarantees (enforced by UNIQUE constraints + deterministic ids):
- one ``payment_reference`` -> at most one customer/subscription/tenant/job;
- one ``idempotency_key`` -> at most one job;
- one ``(tenant_id, normalized_email)`` -> at most one seat invitation;
- one ``(job_id, step_name)`` -> at most one step row (completed steps skipped).

The database file lives under ``.runtime`` (gitignored) or a tempfile in tests.
It never stores a plaintext secret.
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import control_plane as cp

# Stable namespace so re-derived ids are identical across worker restarts.
_NS = uuid.UUID("6f9d2a1e-0b4c-4e7a-9c3d-8a1f2b3c4d5e")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id TEXT PRIMARY KEY,
    legal_name TEXT NOT NULL,
    commercial_name TEXT NOT NULL,
    cr_number TEXT NOT NULL,
    country TEXT NOT NULL,
    admin_name TEXT NOT NULL,
    admin_email TEXT NOT NULL,
    billing_email TEXT NOT NULL,
    payment_reference TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    plan_code TEXT NOT NULL,
    status TEXT NOT NULL,
    seat_limit INTEGER NOT NULL,
    cv_limit INTEGER NOT NULL,
    payment_reference TEXT NOT NULL UNIQUE,
    starts_at TEXT,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_subscriptions_customer ON subscriptions(customer_id);
CREATE TABLE IF NOT EXISTS tenant_projects (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL UNIQUE REFERENCES customers(id),
    external_project_ref TEXT NOT NULL,
    external_project_name TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    database_status TEXT NOT NULL,
    auth_status TEXT NOT NULL,
    storage_status TEXT NOT NULL,
    functions_status TEXT NOT NULL,
    integration_state TEXT NOT NULL DEFAULT 'not_started',
    created_at TEXT NOT NULL,
    activated_at TEXT
);
CREATE TABLE IF NOT EXISTS provisioning_jobs (
    id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id),
    subscription_id TEXT NOT NULL REFERENCES subscriptions(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    current_state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error_code TEXT,
    last_error_message TEXT,
    locked_at TEXT,
    locked_by TEXT,
    next_retry_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_jobs_customer ON provisioning_jobs(customer_id);
CREATE INDEX IF NOT EXISTS ix_jobs_state ON provisioning_jobs(current_state);
CREATE TABLE IF NOT EXISTS provisioning_steps (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES provisioning_jobs(id),
    step_name TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    completed_at TEXT,
    error_code TEXT,
    error_message TEXT,
    safe_metadata TEXT NOT NULL DEFAULT '{}',
    UNIQUE(job_id, step_name)
);
CREATE INDEX IF NOT EXISTS ix_steps_job ON provisioning_steps(job_id);
CREATE TABLE IF NOT EXISTS seat_invitations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    invited_at TEXT,
    accepted_at TEXT,
    UNIQUE(tenant_id, email)
);
CREATE INDEX IF NOT EXISTS ix_invites_tenant ON seat_invitations(tenant_id);
CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    customer_id TEXT,
    tenant_id TEXT,
    actor_type TEXT NOT NULL,
    event_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    safe_metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_customer ON audit_events(customer_id);
CREATE INDEX IF NOT EXISTS ix_audit_correlation ON audit_events(correlation_id);
"""


def deterministic_id(*parts: str) -> str:
    return str(uuid.uuid5(_NS, "|".join(str(p) for p in parts)))


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


class TenantRegistry:
    def __init__(self, db_path: str | Path):
        self._path = str(db_path)
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    # -- import kept local to avoid a hard json dependency at module top --
    @staticmethod
    def _dumps(value: dict[str, Any]) -> str:
        import json
        return json.dumps(value or {}, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _loads(value: str | None) -> dict[str, Any]:
        import json
        try:
            return json.loads(value) if value else {}
        except (ValueError, TypeError):
            return {}

    # ============================================================
    # Idempotent creation of the customer + subscription + job set
    # ============================================================
    def ensure_provisioning(self, request: cp.ProvisionTenantRequest, *,
                            seat_limit: int, cv_limit: int,
                            idempotency_key: str | None = None
                            ) -> tuple[cp.Customer, cp.Subscription, cp.ProvisioningJob]:
        """Create-or-return the control-plane records for one paid request.

        Keyed on ``payment_reference`` (customer/subscription) and
        ``idempotency_key`` (job). Re-invocation returns the same rows —
        never a second tenant.
        """
        payment_reference = str(request.payment_reference).strip()
        if not payment_reference:
            raise ValueError("PAYMENT_REFERENCE_REQUIRED")
        key = str(idempotency_key or f"provision:{payment_reference}")

        existing = self._conn.execute(
            "SELECT id FROM customers WHERE payment_reference=?",
            (payment_reference,)).fetchone()
        if existing:
            customer = self.get_customer(existing["id"])
            subscription = self.get_subscription_by_payment(payment_reference)
            job = self.get_job_by_idempotency(key)
            return customer, subscription, job

        customer_id = deterministic_id("customer", payment_reference)
        subscription_id = deterministic_id("subscription", payment_reference)
        job_id = deterministic_id("job", key)
        now = cp.now_utc()
        customer = cp.Customer(
            id=customer_id, legal_name=request.company_legal_name,
            commercial_name=request.company_display_name,
            cr_number=request.cr_number, country=request.country,
            admin_name=request.admin_name,
            admin_email=cp.normalize_email(request.admin_email),
            billing_email=cp.normalize_email(request.billing_email),
            status=cp.CustomerStatus.PROVISIONING.value, created_at=now)
        subscription = cp.Subscription(
            id=subscription_id, customer_id=customer_id,
            plan_code=request.plan_code, status="active",
            seat_limit=int(seat_limit), cv_limit=int(cv_limit),
            payment_reference=payment_reference, starts_at=now)
        job = cp.ProvisioningJob(
            id=job_id, customer_id=customer_id, subscription_id=subscription_id,
            idempotency_key=key,
            current_state=cp.ProvisioningState.QUEUED.value,
            created_at=now, updated_at=now)

        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._conn.execute(
                "INSERT INTO customers(id,legal_name,commercial_name,cr_number,"
                "country,admin_name,admin_email,billing_email,payment_reference,"
                "status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (customer.id, customer.legal_name, customer.commercial_name,
                 customer.cr_number, customer.country, customer.admin_name,
                 customer.admin_email, customer.billing_email,
                 payment_reference, customer.status, _iso(now)))
            self._conn.execute(
                "INSERT INTO subscriptions(id,customer_id,plan_code,status,"
                "seat_limit,cv_limit,payment_reference,starts_at,expires_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (subscription.id, subscription.customer_id, subscription.plan_code,
                 subscription.status, subscription.seat_limit,
                 subscription.cv_limit, payment_reference, _iso(now), None))
            self._conn.execute(
                "INSERT INTO provisioning_jobs(id,customer_id,subscription_id,"
                "idempotency_key,current_state,attempts,created_at,updated_at) "
                "VALUES(?,?,?,?,?,0,?,?)",
                (job.id, job.customer_id, job.subscription_id, job.idempotency_key,
                 job.current_state, _iso(now), _iso(now)))
            self._conn.execute("COMMIT")
        except sqlite3.IntegrityError:
            # A concurrent creator won the race; return the persisted set.
            self._conn.execute("ROLLBACK")
            return self.ensure_provisioning(
                request, seat_limit=seat_limit, cv_limit=cv_limit,
                idempotency_key=key)
        return customer, subscription, job

    # ============================================================
    # Readers
    # ============================================================
    def get_customer(self, customer_id: str) -> cp.Customer:
        row = self._conn.execute(
            "SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
        return cp.Customer(
            id=row["id"], legal_name=row["legal_name"],
            commercial_name=row["commercial_name"], cr_number=row["cr_number"],
            country=row["country"], admin_name=row["admin_name"],
            admin_email=row["admin_email"], billing_email=row["billing_email"],
            status=row["status"], created_at=row["created_at"])

    def get_subscription_by_payment(self, payment_reference: str) -> cp.Subscription:
        row = self._conn.execute(
            "SELECT * FROM subscriptions WHERE payment_reference=?",
            (payment_reference,)).fetchone()
        return cp.Subscription(
            id=row["id"], customer_id=row["customer_id"], plan_code=row["plan_code"],
            status=row["status"], seat_limit=row["seat_limit"],
            cv_limit=row["cv_limit"], payment_reference=row["payment_reference"],
            starts_at=row["starts_at"], expires_at=row["expires_at"])

    def _row_to_job(self, row: sqlite3.Row) -> cp.ProvisioningJob:
        return cp.ProvisioningJob(
            id=row["id"], customer_id=row["customer_id"],
            subscription_id=row["subscription_id"],
            idempotency_key=row["idempotency_key"],
            current_state=row["current_state"], attempts=row["attempts"],
            last_error_code=row["last_error_code"],
            last_error_message=row["last_error_message"],
            locked_at=row["locked_at"], locked_by=row["locked_by"],
            next_retry_at=row["next_retry_at"], created_at=row["created_at"],
            updated_at=row["updated_at"], completed_at=row["completed_at"])

    def get_job(self, job_id: str) -> cp.ProvisioningJob | None:
        row = self._conn.execute(
            "SELECT * FROM provisioning_jobs WHERE id=?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def get_job_by_idempotency(self, key: str) -> cp.ProvisioningJob | None:
        row = self._conn.execute(
            "SELECT * FROM provisioning_jobs WHERE idempotency_key=?",
            (key,)).fetchone()
        return self._row_to_job(row) if row else None

    def update_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = _iso(cp.now_utc())
        columns = ", ".join(f"{name}=?" for name in fields)
        values = [(_iso(v) if isinstance(v, datetime) else v)
                  for v in fields.values()]
        self._conn.execute(
            f"UPDATE provisioning_jobs SET {columns} WHERE id=?",
            (*values, job_id))

    # ---- steps ----
    def completed_steps(self, job_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT step_name FROM provisioning_steps "
            "WHERE job_id=? AND status='completed'", (job_id,)).fetchall()
        return [r["step_name"] for r in rows]

    def get_step(self, job_id: str, step_name: str) -> cp.ProvisioningStep | None:
        row = self._conn.execute(
            "SELECT * FROM provisioning_steps WHERE job_id=? AND step_name=?",
            (job_id, step_name)).fetchone()
        if not row:
            return None
        return cp.ProvisioningStep(
            id=row["id"], job_id=row["job_id"], step_name=row["step_name"],
            status=row["status"], attempts=row["attempts"],
            started_at=row["started_at"], completed_at=row["completed_at"],
            error_code=row["error_code"], error_message=row["error_message"],
            safe_metadata=self._loads(row["safe_metadata"]))

    def save_step(self, job_id: str, step_name: str, *, status: str,
                  error_code: str | None = None, error_message: str | None = None,
                  safe_metadata: dict | None = None) -> None:
        existing = self.get_step(job_id, step_name)
        attempts = (existing.attempts if existing else 0) + (
            1 if status in ("running", "failed") else 0)
        step_id = existing.id if existing else deterministic_id("step", job_id, step_name)
        now = _iso(cp.now_utc())
        started = existing.started_at if (existing and existing.started_at) else now
        completed = now if status == "completed" else None
        merged = dict(existing.safe_metadata if existing else {})
        merged.update(safe_metadata or {})
        self._conn.execute(
            "INSERT INTO provisioning_steps(id,job_id,step_name,status,attempts,"
            "started_at,completed_at,error_code,error_message,safe_metadata) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(job_id,step_name) DO UPDATE SET status=excluded.status,"
            "attempts=excluded.attempts,completed_at=excluded.completed_at,"
            "error_code=excluded.error_code,error_message=excluded.error_message,"
            "safe_metadata=excluded.safe_metadata",
            (step_id, job_id, step_name, status, attempts, started, completed,
             error_code, error_message, self._dumps(merged)))

    # ---- tenant project ----
    def upsert_tenant_project(self, project: cp.TenantProject) -> None:
        self._conn.execute(
            "INSERT INTO tenant_projects(id,customer_id,external_project_ref,"
            "external_project_name,region,status,database_status,auth_status,"
            "storage_status,functions_status,created_at,activated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(customer_id) DO UPDATE SET status=excluded.status,"
            "external_project_ref=excluded.external_project_ref,"
            "external_project_name=excluded.external_project_name,"
            "region=excluded.region,"
            "database_status=excluded.database_status,auth_status=excluded.auth_status,"
            "storage_status=excluded.storage_status,"
            "functions_status=excluded.functions_status,"
            "activated_at=excluded.activated_at",
            (project.id, project.customer_id, project.external_project_ref,
             project.external_project_name, project.region, project.status,
             project.database_status, project.auth_status, project.storage_status,
             project.functions_status, _iso(project.created_at),
             _iso(project.activated_at)))

    def get_tenant_project(self, customer_id: str) -> cp.TenantProject | None:
        row = self._conn.execute(
            "SELECT * FROM tenant_projects WHERE customer_id=?",
            (customer_id,)).fetchone()
        if not row:
            return None
        return cp.TenantProject(
            id=row["id"], customer_id=row["customer_id"],
            external_project_ref=row["external_project_ref"],
            external_project_name=row["external_project_name"],
            region=row["region"], status=row["status"],
            database_status=row["database_status"], auth_status=row["auth_status"],
            storage_status=row["storage_status"],
            functions_status=row["functions_status"],
            created_at=row["created_at"], activated_at=row["activated_at"])

    def set_integration_state(self, customer_id: str, state: str) -> None:
        self._conn.execute(
            "UPDATE tenant_projects SET integration_state=? WHERE customer_id=?",
            (state, customer_id))

    def get_integration_state(self, customer_id: str) -> str:
        row = self._conn.execute(
            "SELECT integration_state FROM tenant_projects WHERE customer_id=?",
            (customer_id,)).fetchone()
        return row["integration_state"] if row else cp.IntegrationConnectionState.NOT_STARTED.value

    # ---- invitations (idempotent per tenant+email) ----
    def add_invitation(self, tenant_id: str, email: str, role: str) -> bool:
        """Return True if newly inserted, False if the seat already existed."""
        normalized = cp.normalize_email(email)
        cursor = self._conn.execute(
            "INSERT OR IGNORE INTO seat_invitations(id,tenant_id,email,role,"
            "status,invited_at) VALUES(?,?,?,?,?,?)",
            (deterministic_id("invite", tenant_id, normalized), tenant_id,
             normalized, role, cp.InvitationStatus.SENT.value,
             _iso(cp.now_utc())))
        return cursor.rowcount > 0

    def list_invitations(self, tenant_id: str) -> list[cp.SeatInvitation]:
        rows = self._conn.execute(
            "SELECT * FROM seat_invitations WHERE tenant_id=? ORDER BY email",
            (tenant_id,)).fetchall()
        return [cp.SeatInvitation(
            id=r["id"], tenant_id=r["tenant_id"], email=r["email"], role=r["role"],
            status=r["status"], invited_at=r["invited_at"],
            accepted_at=r["accepted_at"]) for r in rows]

    def accept_invitation(self, tenant_id: str, email: str) -> None:
        self._conn.execute(
            "UPDATE seat_invitations SET status=?, accepted_at=? "
            "WHERE tenant_id=? AND email=?",
            (cp.InvitationStatus.ACCEPTED.value, _iso(cp.now_utc()),
             tenant_id, cp.normalize_email(email)))

    # ---- audit ----
    def add_audit(self, event: cp.AuditEvent) -> None:
        cp.assert_no_secret_fields(event.safe_metadata, path="audit.")
        self._conn.execute(
            "INSERT INTO audit_events(id,customer_id,tenant_id,actor_type,"
            "event_type,severity,correlation_id,safe_metadata,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (event.id, event.customer_id, event.tenant_id, event.actor_type,
             event.event_type, event.severity, event.correlation_id,
             self._dumps(event.safe_metadata), _iso(event.created_at)))

    def audit_events(self, customer_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM audit_events WHERE customer_id=? ORDER BY created_at",
            (customer_id,)).fetchall()
        return [{
            "event_type": r["event_type"], "severity": r["severity"],
            "actor_type": r["actor_type"], "correlation_id": r["correlation_id"],
            "safe_metadata": self._loads(r["safe_metadata"]),
            "created_at": r["created_at"],
        } for r in rows]


__all__ = ["TenantRegistry", "deterministic_id"]
