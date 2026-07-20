"""Local end-to-end demo of the tenant-provisioning simulator.

Runs a full paid-customer journey entirely in a local dry-run: confirmed (fake)
payment -> queue -> create simulated project -> migrations/storage/security/
functions -> admin invitation (no password) -> HR user invites -> pause for
Gmail -> simulated Gmail confirm -> active. Prints a safe timeline. Contacts
nothing external and prints no secrets or passwords.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8")

import control_plane as cp                         # noqa: E402
import provisioning_queue                          # noqa: E402
import supabase_management                          # noqa: E402
import tenant_provisioner                           # noqa: E402
import tenant_registry                              # noqa: E402
import tenant_secrets                               # noqa: E402


def _line(label: str, value: str = "") -> None:
    print(f"  {label:<34} {value}".rstrip())


def main() -> int:
    db = str(Path(tempfile.mkdtemp(prefix="tenantprov_demo_")) / "cp.sqlite")
    registry = tenant_registry.TenantRegistry(db)
    queue = provisioning_queue.ProvisioningQueue(db)
    client = supabase_management.DryRunSupabaseManagementClient(pending_polls=0)
    provisioner = tenant_provisioner.TenantProvisioner(registry, queue, client)

    request = cp.ProvisionTenantRequest(
        company_legal_name="شركة تجربة المحدودة",
        company_display_name="Test Company",
        cr_number="1010203040", country="SA", region="eu-central-1",
        admin_name="مدير الحساب", admin_email="admin@test-company.com",
        billing_email="billing@test-company.com", plan_code="business",
        payment_reference="DEMO-PAY-0001",
        requested_user_emails=["hr1@test-company.com", "hr2@test-company.com"],
        accepted_terms=True, accepted_privacy_policy=True)

    print("HireLens — Automated Tenant Provisioning (LOCAL DRY-RUN)")
    print("=" * 62)
    _line("Real provisioning enabled:",
          str(supabase_management.real_provisioning_enabled()))
    _line("Plan:", request.plan_code)

    job = provisioner.enqueue(request, payment_confirmed=True)
    _line("Payment confirmed:", "yes (simulated)")
    _line("Job id:", job.id)
    _line("Initial state:", job.current_state)

    result = provisioner.run_job(job.id)
    project = registry.get_tenant_project(job.customer_id)
    print("\nProvisioning timeline (safe events):")
    for step in registry.completed_steps(job.id):
        _line("completed:", step)
    _line("Simulated project ref:", project.external_project_ref)
    _line("Paused at:", result["status"])
    _line("Integration state:", registry.get_integration_state(job.customer_id))

    print("\nSeat invitations (no passwords are ever sent):")
    for invitation in registry.list_invitations(job.customer_id):
        _line(f"  {invitation.role}:", f"{invitation.email} [{invitation.status}]")

    # Prove no credential leaked into the admin step metadata.
    admin_step = registry.get_step(job.id, "create_admin")
    tenant_secrets.assert_no_password_in(admin_step.safe_metadata)

    print("\nCustomer connects Gmail (simulated OAuth consent)...")
    activated = provisioner.confirm_email_connection(job.id)
    _line("Final state:", activated["status"])
    _line("Integration state:", registry.get_integration_state(job.customer_id))

    # Idempotency demonstration: duplicate webhook does not create a 2nd tenant.
    duplicate = provisioner.enqueue(request, payment_confirmed=True)
    _line("Duplicate webhook -> same job:", str(duplicate.id == job.id))

    print("\nAudit trail (safe metadata only):", len(
        registry.audit_events(job.customer_id)), "events")
    ok = registry.get_job(job.id).current_state == "active"
    registry.close(); queue.close()
    print("\nRESULT:", "LOCAL SIMULATION PASS" if ok else "SIMULATION FAILED")
    print("No real Supabase project was created. No Edge Function deployed.")
    print("No secrets, tokens, or passwords were printed.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
