# Automated Tenant Provisioning — Architecture (Phase 1)

**Status:** local simulation only. No Supabase Management API is contacted, no
real project is created, no Edge Function is deployed. Branch:
`feature/tenant-auto-provisioning`.

## Control plane vs tenant data plane

HireLens uses a **database-per-tenant** model. Two distinct planes:

- **Control plane** (platform-owned): the metadata that decides and tracks how
  tenants are created — customers, subscriptions, provisioning jobs/steps,
  tenant-project registry, seat invitations, audit events. It lives in
  HireLens's own Supabase project and **never** stores tenant candidate data.
  Modeled in `src/control_plane.py`; persisted by `src/tenant_registry.py`
  (SQLite in Phase 1; migrations `010–016` describe the production schema).
- **Tenant data plane** (per customer): a **dedicated Supabase project** for
  each paying customer — its own PostgreSQL database, Auth, Storage, and Edge
  Functions, with the tenant application schema + RLS. The control plane
  orchestrates its creation but does not hold its rows.

```
Paid checkout ─▶ ProvisionTenantRequest
     │  (payment confirmed by a trusted backend, never a redirect)
     ▼
Control plane (this feature)
  ├─ TenantRegistry        durable, idempotent store (payment_ref / idempotency_key)
  ├─ ProvisioningQueue     atomic claim + lease (FOR UPDATE-style, single winner)
  ├─ ProvisioningStateMachine  explicit transitions only
  ├─ TenantProvisioner     resumable orchestrator (per-step idempotency)
  ├─ SeatEnforcement       plan seat/cv limits, email dedup
  ├─ TenantSecrets         references only; redaction; no material
  └─ TenantHealth          conjunctive activation gate
        │
        ▼  SupabaseManagementClient (abstraction)
        ├─ DryRunSupabaseManagementClient   (default; local simulation)
        └─ RealSupabaseManagementClient      (DISABLED — Staging TODO)
        │
        ▼  creates + configures
   Dedicated tenant Supabase project (data plane)
```

## Why database-per-tenant (and its cost)

- **Isolation:** the strongest tenant boundary — a bug in one tenant's RLS
  cannot leak another tenant's data because they are separate databases.
- **Cost:** one Supabase project per customer carries real monthly cost and
  provisioning latency (project creation is asynchronous). This is acceptable
  for a B2B model with a per-customer subscription; the seat/cv limits bound
  usage per project.
- **Trade-off vs shared-schema RLS:** HireLens's existing multi-tenant tables
  (candidates, jobs, billing) use shared-schema RLS; this feature adds the
  option of a *fully dedicated* project for customers who require it. Both
  models coexist.

## Idempotency & resumability (exactly-once effect)

- One `payment_reference` → at most one customer/subscription/tenant/job.
- One `idempotency_key` → at most one job (unique constraint).
- Each step is recorded on completion; a re-run skips completed steps and
  resumes from the first incomplete one — so a crash, a retry, or a duplicate
  webhook never creates a second project, admin, or invitation.
- The queue claim is a single-winner atomic operation; a crashed worker's lease
  expires and the job becomes re-claimable.

## Retry / failure model

- Transient errors → `failed_retryable` with bounded exponential backoff
  (`next_retry_at`), resuming the last safe step.
- Fatal errors → `manual_review` (a human gate; no automatic destructive action).
- After `max_attempts`, the queue dead-letters the job into `manual_review`.
- `safe_cleanup` deletes only an **incomplete** tenant, never an active one.

## Disabling real provisioning / rollback

- Real provisioning is **off by default**. `RealSupabaseManagementClient`
  raises `RealProvisioningDisabledError` unless
  `ENABLE_REAL_TENANT_PROVISIONING=true`, and even then raises
  `NotImplementedError` in Phase 1.
- **Rollback plan:** the feature is additive and inert (no migration applied, no
  deploy). To disable entirely: do not set the env flag, and do not schedule the
  worker. To remove: delete the `src/*` modules and `migrations/010–016`; nothing
  else depends on them. See `TENANT-PROVISIONING-STAGING-CHECKLIST.md`.

## Remaining risks
See `TENANT-PROVISIONING-SECURITY.md` §"Residual" — chiefly that the real
Management API, the tenant-schema application, Vault-backed Gmail tokens, and the
per-project RLS can only be validated against live Staging infrastructure.
