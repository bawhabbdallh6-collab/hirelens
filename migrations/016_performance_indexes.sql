-- Control-plane migration 016: performance indexes (idempotent, review-only).
-- Foreign-key and hot-path indexes for the control-plane tables. All
-- `create index if not exists`, safe to run repeatedly.

begin;

-- Foreign-key indexes (avoid seq scans on joins / cascade checks).
create index if not exists ix_cp_subscriptions_customer_fk
  on public.cp_subscriptions (customer_id);
create index if not exists ix_cp_jobs_customer_fk
  on public.cp_provisioning_jobs (customer_id);
create index if not exists ix_cp_jobs_subscription_fk
  on public.cp_provisioning_jobs (subscription_id);
create index if not exists ix_cp_steps_job_fk
  on public.cp_provisioning_steps (job_id);
create index if not exists ix_cp_projects_customer_fk
  on public.cp_tenant_projects (customer_id);
create index if not exists ix_cp_integration_customer_fk
  on public.cp_integration_connections (customer_id);
create index if not exists ix_cp_seat_tenant_fk
  on public.cp_seat_invitations (tenant_id);
create index if not exists ix_cp_seat_subscription_fk
  on public.cp_seat_invitations (subscription_id);
create index if not exists ix_cp_audit_customer_fk
  on public.cp_audit_events (customer_id);

-- Worker claim hot path: due, unlocked jobs ordered by creation.
create index if not exists ix_cp_jobs_claim
  on public.cp_provisioning_jobs (created_at)
  where current_state in ('queued','failed_retryable');

-- Step resume lookups.
create index if not exists ix_cp_steps_completed
  on public.cp_provisioning_steps (job_id, status);

commit;
