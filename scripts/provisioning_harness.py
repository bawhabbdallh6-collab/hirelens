"""Shared, offline test harness for the tenant-provisioning simulator.

Not a test module (no ``test_`` prefix) — imported by the ``test_*`` files. Uses
a real on-disk SQLite database in a tempdir (never in-memory) so idempotency and
resume-after-crash are exercised the way they behave in practice.
"""
from __future__ import annotations

import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import control_plane as cp                    # noqa: E402
import provisioning_queue                     # noqa: E402
import supabase_management                     # noqa: E402
import tenant_provisioner                      # noqa: E402
import tenant_registry                         # noqa: E402


def temp_db() -> str:
    directory = tempfile.mkdtemp(prefix="tenantprov_")
    return str(Path(directory) / "control_plane.sqlite")


def make_request(**overrides) -> cp.ProvisionTenantRequest:
    base = dict(
        company_legal_name="Test Company",
        company_display_name="TestCo",
        cr_number="1010101010",
        country="SA",
        region="eu-central-1",
        admin_name="Admin",
        admin_email="admin@test.com",
        billing_email="billing@test.com",
        plan_code="business",
        payment_reference="PAY-" + uuid.uuid4().hex[:10],
        requested_user_emails=["hr1@test.com", "hr2@test.com"],
        accepted_terms=True,
        accepted_privacy_policy=True,
    )
    base.update(overrides)
    return cp.ProvisionTenantRequest(**base)


def build(db_path: str | None = None, *, failures=None, pending_polls: int = 0,
          lease_seconds: int = 300, max_attempts: int = 5,
          worker_id: str = "worker-1"):
    """Return (db_path, registry, queue, client, provisioner) sharing one DB."""
    db = db_path or temp_db()
    registry = tenant_registry.TenantRegistry(db)
    queue = provisioning_queue.ProvisioningQueue(
        db, lease_seconds=lease_seconds, max_attempts=max_attempts)
    client = supabase_management.DryRunSupabaseManagementClient(
        failures=failures, pending_polls=pending_polls)
    provisioner = tenant_provisioner.TenantProvisioner(
        registry, queue, client, worker_id=worker_id)
    return db, registry, queue, client, provisioner


def run_to_active(provisioner, job) -> str:
    """Drive a job through run_job then confirm Gmail; return final status."""
    provisioner.run_job(job.id)
    provisioner.confirm_email_connection(job.id)
    return provisioner._registry.get_job(job.id).current_state
