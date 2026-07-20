# Tenant Provisioning — Staging Checklist (before real provisioning)

Phase 1 is a **local simulation**. None of the below has been validated against
live infrastructure. Do not enable real provisioning until every item is done on
a **Staging** project (never production data).

## Gate to enabling real provisioning
- [ ] Implement `RealSupabaseManagementClient` against the Supabase Management
      API (create project / status / apply migrations / configure storage /
      configure security / deploy functions / admin invite / invite user /
      delete-if-safe / health). Read the PAT from the environment only; set
      request timeouts; never log headers or tokens; send idempotency headers.
- [ ] Provide the tenant **application schema** (the existing HireLens tenant
      migrations) that `apply_migrations` installs into each new project, with
      RLS enabled and explicit policies.
- [ ] Store Gmail refresh tokens in **Supabase Vault**; keep only
      `vault_secret_id`; implement rotation + revocation on disconnect.
- [ ] Set `ENABLE_REAL_TENANT_PROVISIONING=true` **only** in Staging env.

## Behavioral validation (Staging)
- [ ] Full happy path creates a real Staging project and reaches `active` only
      after Gmail OAuth consent.
- [ ] Duplicate payment webhook (×10) creates exactly one project.
- [ ] Kill the worker mid-run; a fresh worker resumes without duplicating the
      project/admin/invites.
- [ ] Two concurrent workers never process the same job (lease).
- [ ] Retryable failure recovers; fatal failure lands in `manual_review`;
      dead-letter after max attempts.
- [ ] Seat cap enforced at the DB (trigger) and app; over-limit invites rejected.
- [ ] Per-project RLS: a user in tenant A cannot read tenant B (separate DBs).
- [ ] Admin receives an **invitation** (sets own password); no password emailed.
- [ ] No token/secret/PAT appears in logs, audit events, or Management responses.
- [ ] `safe_cleanup` deletes an incomplete project but refuses an active one.

## Operational
- [ ] Cost controls / quotas on project creation (abuse prevention, budget).
- [ ] Alerting on `manual_review` and on jobs stuck past their lease.
- [ ] Secret rotation runbook (PAT, service role, OAuth client secret).
- [ ] Backup/restore and incident response for the control-plane database.
- [ ] Apply `migrations/010–016` to the **control-plane** project (reviewed);
      confirm RLS + policies + indexes with a live introspection query.

## Rollback
- [ ] Real provisioning can be disabled instantly (unset the env flag; stop the
      worker). Existing tenants are never auto-deleted; incomplete ones are
      cleaned via `safe_cleanup` only. The feature is otherwise additive and
      inert (no applied migration, no deployed function in Phase 1).

**Verdict for Phase 1:** LOCAL SIMULATION PASS · STAGING VALIDATION REQUIRED ·
PRODUCTION NOT ENABLED.
