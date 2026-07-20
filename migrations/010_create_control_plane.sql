-- Control-plane migration 010: customers & subscriptions.
-- REVIEW ONLY — never applied automatically by this repository, and NOT applied
-- to any tenant database. These tables live in HireLens's own *control-plane*
-- Supabase project.
--
-- ISOLATION MODEL
-- ===============
-- HireLens uses a database-per-tenant model: every paying customer receives a
-- dedicated Supabase project (its own PostgreSQL database, Auth, Storage). The
-- control plane below is platform-owned metadata that decides and tracks how
-- those tenant projects are created. It NEVER stores tenant candidate data.
-- Access is exclusively via the platform service role (bypasses RLS) or via
-- SECURITY DEFINER control-plane functions; no tenant end-user ever connects
-- here. RLS is still enabled + explicit deny policies added (defense in depth).

begin;

create extension if not exists pgcrypto;

create table if not exists public.cp_customers (
  id uuid primary key default gen_random_uuid(),
  legal_name text not null check (length(btrim(legal_name)) between 2 and 200),
  commercial_name text not null check (length(btrim(commercial_name)) between 1 and 200),
  cr_number text not null check (cr_number ~ '^[0-9]{7,15}$'),
  country text not null default 'SA' check (country ~ '^[A-Z]{2}$'),
  admin_name text not null check (length(btrim(admin_name)) between 2 and 120),
  admin_email text not null check (admin_email = lower(admin_email)
    and admin_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'),
  billing_email text not null check (billing_email = lower(billing_email)),
  -- Idempotency anchor: one payment reference -> at most one customer/tenant.
  payment_reference text not null,
  status text not null default 'pending'
    check (status in ('pending','provisioning','active','suspended','cancelled')),
  created_at timestamptz not null default now(),
  constraint cp_customers_payment_reference_key unique (payment_reference)
);
comment on table public.cp_customers is
  'Control-plane customer registry. Not tenant data. Service-role only.';

create table if not exists public.cp_subscriptions (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid not null references public.cp_customers(id) on delete restrict,
  plan_code text not null check (plan_code ~ '^[a-z0-9_]{2,40}$'),
  status text not null default 'active'
    check (status in ('trialing','active','past_due','suspended','cancelled')),
  seat_limit integer not null check (seat_limit between 1 and 10000),
  cv_limit integer not null check (cv_limit between 1 and 10000000),
  -- One paid subscription per payment reference (no duplicate subscriptions).
  payment_reference text not null,
  starts_at timestamptz,
  expires_at timestamptz,
  created_at timestamptz not null default now(),
  constraint cp_subscriptions_payment_reference_key unique (payment_reference)
);
create index if not exists ix_cp_subscriptions_customer
  on public.cp_subscriptions (customer_id);

-- RLS on, all direct grants revoked, explicit end-user deny (no USING(true)).
alter table public.cp_customers enable row level security;
alter table public.cp_subscriptions enable row level security;
revoke all on table public.cp_customers from public, anon, authenticated;
revoke all on table public.cp_subscriptions from public, anon, authenticated;

drop policy if exists cp_customers_deny_end_users on public.cp_customers;
create policy cp_customers_deny_end_users on public.cp_customers
  as restrictive for all to anon, authenticated using (false) with check (false);
drop policy if exists cp_subscriptions_deny_end_users on public.cp_subscriptions;
create policy cp_subscriptions_deny_end_users on public.cp_subscriptions
  as restrictive for all to anon, authenticated using (false) with check (false);

commit;
