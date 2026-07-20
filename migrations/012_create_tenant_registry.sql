-- Control-plane migration 012: tenant projects & integration registry.
-- REVIEW ONLY. Maps each customer to their dedicated tenant project (separate
-- Supabase project) and tracks the Gmail integration lifecycle. Stores only
-- opaque references (project ref, vault secret id) — never tokens or secrets.

begin;

create table if not exists public.cp_tenant_projects (
  id uuid primary key default gen_random_uuid(),
  -- One project per customer (database-per-tenant isolation).
  customer_id uuid not null references public.cp_customers(id) on delete restrict,
  external_project_ref text not null default '',
  external_project_name text not null,
  region text not null,
  status text not null default 'pending'
    check (status in ('pending','provisioning','healthy','error')),
  database_status text not null default 'pending',
  auth_status text not null default 'pending',
  storage_status text not null default 'pending',
  functions_status text not null default 'pending',
  created_at timestamptz not null default now(),
  activated_at timestamptz,
  constraint cp_tenant_projects_customer_key unique (customer_id)
);
create index if not exists ix_cp_projects_status on public.cp_tenant_projects (status);

create table if not exists public.cp_integration_connections (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid not null references public.cp_customers(id) on delete restrict,
  provider text not null default 'gmail' check (provider in ('gmail','microsoft365')),
  provider_email text check (provider_email is null or provider_email = lower(provider_email)),
  state text not null default 'not_started'
    check (state in ('not_started','authorization_pending','connected',
                     'token_expired','revoked','error')),
  -- Reference ONLY. Refresh tokens live in Vault; this stores its id, not value.
  vault_secret_id uuid,
  connected_at timestamptz,
  last_error_code text check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint cp_integration_customer_provider_key unique (customer_id, provider),
  -- A connected integration must reference a stored secret (never inline it).
  constraint cp_integration_connected_needs_ref
    check (state <> 'connected' or (vault_secret_id is not null and provider_email is not null))
);
create index if not exists ix_cp_integration_customer
  on public.cp_integration_connections (customer_id);

alter table public.cp_tenant_projects enable row level security;
alter table public.cp_integration_connections enable row level security;
revoke all on table public.cp_tenant_projects from public, anon, authenticated;
revoke all on table public.cp_integration_connections from public, anon, authenticated;

drop policy if exists cp_projects_deny_end_users on public.cp_tenant_projects;
create policy cp_projects_deny_end_users on public.cp_tenant_projects
  as restrictive for all to anon, authenticated using (false) with check (false);
drop policy if exists cp_integration_deny_end_users on public.cp_integration_connections;
create policy cp_integration_deny_end_users on public.cp_integration_connections
  as restrictive for all to anon, authenticated using (false) with check (false);

commit;
