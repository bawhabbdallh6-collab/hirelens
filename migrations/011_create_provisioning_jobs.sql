-- Control-plane migration 011: provisioning jobs & steps (durable worker state).
-- REVIEW ONLY. Service-role only; RLS + explicit deny for end users.

begin;

create table if not exists public.cp_provisioning_jobs (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid not null references public.cp_customers(id) on delete restrict,
  subscription_id uuid not null references public.cp_subscriptions(id) on delete restrict,
  -- One idempotency key -> at most one job (no duplicate jobs on retry/webhook).
  idempotency_key text not null,
  current_state text not null default 'queued'
    check (current_state in (
      'pending_payment','payment_confirmed','queued','validating_request',
      'creating_project','waiting_for_project','applying_migrations',
      'configuring_storage','configuring_security','deploying_functions',
      'creating_admin','sending_user_invites','waiting_for_email_connection',
      'active','failed_retryable','manual_review','suspended','cancelled')),
  attempts integer not null default 0 check (attempts between 0 and 100),
  last_error_code text check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  last_error_message text check (last_error_message is null or length(last_error_message) <= 500),
  locked_at timestamptz,
  locked_by text check (locked_by is null or length(locked_by) between 1 and 120),
  next_retry_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz,
  constraint cp_provisioning_jobs_idempotency_key unique (idempotency_key)
);
create index if not exists ix_cp_jobs_customer on public.cp_provisioning_jobs (customer_id);
create index if not exists ix_cp_jobs_subscription on public.cp_provisioning_jobs (subscription_id);
create index if not exists ix_cp_jobs_state on public.cp_provisioning_jobs (current_state);
create index if not exists ix_cp_jobs_due
  on public.cp_provisioning_jobs (next_retry_at)
  where current_state in ('queued','failed_retryable');

create table if not exists public.cp_provisioning_steps (
  id uuid primary key default gen_random_uuid(),
  job_id uuid not null references public.cp_provisioning_jobs(id) on delete cascade,
  step_name text not null check (step_name ~ '^[a-z_]{2,60}$'),
  status text not null default 'pending'
    check (status in ('pending','running','completed','failed','skipped')),
  attempts integer not null default 0 check (attempts between 0 and 100),
  started_at timestamptz,
  completed_at timestamptz,
  error_code text check (error_code is null or error_code ~ '^[A-Z0-9_]{2,64}$'),
  error_message text check (error_message is null or length(error_message) <= 500),
  -- Operational metadata only: no tokens/passwords/secrets (DB check below).
  safe_metadata jsonb not null default '{}'::jsonb
    check (jsonb_typeof(safe_metadata) = 'object'),
  -- One row per (job, step): the resume-from-last-completed-step contract.
  constraint cp_provisioning_steps_job_step_key unique (job_id, step_name)
);
create index if not exists ix_cp_steps_job on public.cp_provisioning_steps (job_id);

alter table public.cp_provisioning_jobs enable row level security;
alter table public.cp_provisioning_steps enable row level security;
revoke all on table public.cp_provisioning_jobs from public, anon, authenticated;
revoke all on table public.cp_provisioning_steps from public, anon, authenticated;

drop policy if exists cp_jobs_deny_end_users on public.cp_provisioning_jobs;
create policy cp_jobs_deny_end_users on public.cp_provisioning_jobs
  as restrictive for all to anon, authenticated using (false) with check (false);
drop policy if exists cp_steps_deny_end_users on public.cp_provisioning_steps;
create policy cp_steps_deny_end_users on public.cp_provisioning_steps
  as restrictive for all to anon, authenticated using (false) with check (false);

commit;
