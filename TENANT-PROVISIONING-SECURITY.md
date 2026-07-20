# Tenant Provisioning — Security

## Secret handling (no material, ever)
- The control-plane models, audit events, step metadata, and logs store **only
  references** (project ref, invitation id, `vault_secret_id`) — never
  passwords, access/refresh tokens, service keys, OAuth client secrets, or PATs.
- `control_plane.assert_no_secret_fields` and the DB check `cp_is_safe_metadata`
  (migration 014) reject secret-shaped keys/values at both the application and
  database boundaries — so even a buggy worker cannot persist a token/PII blob.
- `tenant_secrets` provides `SecretReference` (rejects real material on
  construction), `redact_mapping` (scrubs logs), and `assert_no_password_in`
  (fails if any serialized artifact carries a password).
- Gmail refresh tokens are **out of scope for Phase 1**; the design stores them
  in Supabase Vault and keeps only `vault_secret_id` in
  `cp_integration_connections` (a `connected` row must reference a stored
  secret; it can never inline one).

## No password by email
The admin is **invited**, never emailed a password. `create_admin_invitation`
returns an `invitation_id` + a `safe_activation_url` (no token in the URL); the
admin sets their own password via Supabase's invite/recovery flow. Tests assert
no `password`/`temporary_password` appears in any invitation, audit event, step
metadata, or serialized result.

## Authorization & trust boundaries
- **Payment is trusted only when confirmed** by a backend, never by a redirect
  page: `enqueue(payment_confirmed=False)` raises and creates nothing.
- `organization_id`/`role`/`amount`/`price` are **never** taken from the client
  for a security decision; plan limits come from `seat_enforcement.PLAN_LIMITS`.
- Real provisioning is disabled by default (`ENABLE_REAL_TENANT_PROVISIONING`),
  and even when opted in raises `NotImplementedError` in Phase 1.
- Control-plane tables enable RLS + `force row level security`, revoke all
  grants from `anon`/`authenticated`, and add **explicit restrictive DENY**
  policies (`USING (false)`) — there is no `USING (true)` anywhere. Access is
  only via the platform service role (which bypasses RLS) or `SECURITY DEFINER`
  functions with `search_path = ''`. No tenant end-user connects to the control
  plane. Frontend code must not import the provisioner (readiness check enforces
  this).

## Concurrency & idempotency (integrity)
- Unique constraints: `payment_reference` (customer + subscription),
  `idempotency_key` (job), `(tenant_id, email)` (seat), `(job_id, step_name)`
  (step). No duplicate tenant, job, subscription, admin, or seat.
- Atomic single-winner claim + lease prevents two workers executing one job.
- Seat cap enforced in the application **and** by a DB trigger
  (`cp_enforce_seat_limit`).

## Input validation & PII
- Emails normalized (trim + lowercase); E.164-shaped phone; CR number validated
  by shape only (no claimed government verification) and **masked** in safe
  views/logs. Raw IP is never stored — only an optional hash.

## Residual (needs Staging)
- Real Supabase Management API wiring (create/status/migrate/deploy) — Phase 2.
- The tenant application schema + RLS applied *inside* each new project.
- Vault-backed Gmail token storage/rotation/revocation.
- Behavioral proof that per-project RLS denies cross-tenant access (A/B/C).
- Cost controls / quotas on project creation to prevent abuse.
These are tracked in `TENANT-PROVISIONING-STAGING-CHECKLIST.md`. Do **not** treat
the local simulation pass as production readiness.
