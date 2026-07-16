-- HireLens Multi-tenant migration 001: organization foundation.
-- REVIEW ONLY. Apply with the ordered runbook; this repository never applies it automatically.
-- Safe properties: additive, transactional, no secret material, RLS enabled before grants.

begin;

do $$
begin
  if current_setting('server_version_num')::integer < 150000 then
    raise exception using errcode = '0A000',
      message = 'POSTGRESQL_15_OR_NEWER_REQUIRED';
  end if;
end;
$$;

create schema if not exists extensions;
create extension if not exists pgcrypto with schema extensions;

-- The invitation RPC schema-qualifies digest() while running with an empty
-- search_path. Fail early if an older installation placed pgcrypto elsewhere;
-- an operator can review/move the extension before any tenant data is changed.
do $$
begin
  if not exists (
    select 1
    from pg_extension as e
    join pg_namespace as n on n.oid = e.extnamespace
    where e.extname = 'pgcrypto' and n.nspname = 'extensions'
  ) then
    raise exception using errcode = '55000',
      message = 'PGCRYPTO_EXTENSION_SCHEMA_MUST_BE_EXTENSIONS';
  end if;
end;
$$;

create table if not exists public.organizations (
  id uuid primary key default gen_random_uuid(),
  name text not null constraint organizations_name_not_blank
    check (length(btrim(name)) between 2 and 160),
  slug text not null constraint organizations_slug_key unique,
  status text not null default 'active'
    constraint organizations_status_check check (status in ('active', 'suspended')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint organizations_slug_format_check
    check (slug = lower(slug) and slug ~ '^[a-z0-9]+(?:-[a-z0-9]+)*$')
);

create table if not exists public.organization_members (
  organization_id uuid not null
    references public.organizations(id) on delete restrict,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null
    constraint organization_members_role_check
    check (role in ('owner', 'admin', 'recruiter', 'viewer')),
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  primary key (organization_id, user_id)
);

create index if not exists idx_organization_members_user_active
  on public.organization_members (user_id, organization_id)
  where is_active;

create table if not exists public.organization_invitations (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    references public.organizations(id) on delete cascade,
  email text not null,
  role text not null
    constraint organization_invitations_role_check
    -- Owner is deliberately excluded: accepting an invitation never grants owner.
    check (role in ('admin', 'recruiter', 'viewer')),
  token_hash bytea not null
    constraint organization_invitations_token_hash_length_check
    check (octet_length(token_hash) = 32),
  invited_by uuid not null references auth.users(id) on delete restrict,
  expires_at timestamptz not null,
  accepted_at timestamptz,
  created_at timestamptz not null default now(),
  constraint organization_invitations_dates_check
    check (expires_at > created_at and (accepted_at is null or accepted_at >= created_at)),
  constraint organization_invitations_email_normalized_check
    check (email = lower(btrim(email)) and position('@' in email) > 1),
  constraint organization_invitations_token_hash_key unique (token_hash)
);

create unique index if not exists uq_organization_invitations_pending_email
  on public.organization_invitations (organization_id, lower(email))
  where accepted_at is null;
create index if not exists idx_organization_invitations_expiry
  on public.organization_invitations (organization_id, expires_at)
  where accepted_at is null;

create table if not exists public.organization_integrations (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    references public.organizations(id) on delete restrict,
  provider text not null
    constraint organization_integrations_provider_check
    check (provider in ('gmail')),
  external_account_id text,
  -- A reference to Vault/Secret Manager only. OAuth credentials never belong in this table.
  secret_reference text,
  configuration jsonb not null default '{}'::jsonb,
  is_active boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint organization_integrations_active_secret_check
    check (not is_active or nullif(btrim(secret_reference), '') is not null),
  constraint organization_integrations_secret_reference_scope_check
    check (
      secret_reference is null
      or (
        length(secret_reference) between 16 and 512
        and secret_reference !~ '[[:space:]]'
        and secret_reference like
          'tenant-secret://' || organization_id::text || '/%'
      )
    ),
  constraint organization_integrations_configuration_check
    check (
      jsonb_typeof(configuration) = 'object'
      and configuration - array['notification_email'] = '{}'::jsonb
      and (
        not (configuration ? 'notification_email')
        or (
          jsonb_typeof(configuration -> 'notification_email') = 'string'
          and length(configuration ->> 'notification_email') between 3 and 254
          and position('@' in (configuration ->> 'notification_email')) > 1
        )
      )
    ),
  constraint organization_integrations_account_not_blank
    check (external_account_id is null or nullif(btrim(external_account_id), '') is not null),
  constraint organization_integrations_org_provider_account_key
    unique nulls not distinct (organization_id, provider, external_account_id)
);

create index if not exists idx_organization_integrations_active
  on public.organization_integrations (provider, organization_id)
  where is_active;

create or replace function public.hirelens_set_updated_at()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

drop trigger if exists hirelens_organizations_set_updated_at on public.organizations;
create trigger hirelens_organizations_set_updated_at
  before update on public.organizations
  for each row execute function public.hirelens_set_updated_at();

drop trigger if exists hirelens_organization_members_set_updated_at
  on public.organization_members;
create trigger hirelens_organization_members_set_updated_at
  before update on public.organization_members
  for each row execute function public.hirelens_set_updated_at();

drop trigger if exists hirelens_organization_integrations_set_updated_at
  on public.organization_integrations;
create trigger hirelens_organization_integrations_set_updated_at
  before update on public.organization_integrations
  for each row execute function public.hirelens_set_updated_at();

alter table public.organizations enable row level security;
alter table public.organization_members enable row level security;
alter table public.organization_invitations enable row level security;
alter table public.organization_integrations enable row level security;

-- Until migration 004 is reviewed and applied, authenticated/anon receive no access.
revoke all on table public.organizations from public, anon, authenticated;
revoke all on table public.organization_members from public, anon, authenticated;
revoke all on table public.organization_invitations from public, anon, authenticated;
revoke all on table public.organization_integrations from public, anon, authenticated;
revoke all on function public.hirelens_set_updated_at() from public, anon;

-- Trusted workers still need explicit metadata access. service_role bypasses
-- RLS, but PostgreSQL privileges remain a separate boundary.
grant select, insert, update, delete on table public.organizations to service_role;
grant select, insert, update, delete on table public.organization_members to service_role;
grant select, insert, update, delete on table public.organization_invitations to service_role;
grant select, insert, update, delete on table public.organization_integrations to service_role;

comment on table public.organization_integrations is
  'Tenant integration metadata. secret_reference points to an external encrypted secret store; never store OAuth tokens here.';

commit;
