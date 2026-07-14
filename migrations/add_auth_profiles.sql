-- Stage 3A: public profile data linked to Supabase Auth.
--
-- This table is intentionally independent from the legacy public.users table.
-- It adds identity metadata only; page-level RBAC and multi-tenancy are outside
-- this migration. Run manually in Supabase SQL Editor after review.

begin;

create table public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  email text,
  full_name text,
  role text not null default 'viewer'
    constraint profiles_role_check
    check (role in ('owner', 'admin', 'recruiter', 'viewer')),
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.profiles enable row level security;

-- Defense in depth: authenticated users receive SELECT only, then RLS limits
-- that SELECT to their own row. No client INSERT/UPDATE/DELETE grants or
-- policies exist, so a user cannot change role or is_active for themselves.
revoke all on table public.profiles from public, anon, authenticated;
grant select on table public.profiles to authenticated;
grant all on table public.profiles to service_role;

create policy profiles_select_own
  on public.profiles
  for select
  to authenticated
  using ((select auth.uid()) = id);

create or replace function public.hirelens_set_profile_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := pg_catalog.now();
  return new;
end;
$$;

revoke all on function public.hirelens_set_profile_updated_at()
  from public, anon, authenticated;

create trigger hirelens_profiles_set_updated_at
before update on public.profiles
for each row execute function public.hirelens_set_profile_updated_at();

create or replace function public.hirelens_handle_new_auth_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  insert into public.profiles (id, email, full_name, role, is_active)
  values (
    new.id,
    pg_catalog.lower(new.email),
    pg_catalog.left(
      nullif(pg_catalog.btrim(new.raw_user_meta_data ->> 'full_name'), ''),
      200
    ),
    'viewer',
    true
  )
  on conflict (id) do nothing;
  return new;
exception
  when others then
    -- Do not block creation of the Auth user. The application reports the
    -- safe profile_missing state; server logs receive SQLSTATE only, no PII.
    raise warning 'HIRELENS_PROFILE_CREATE_FAILED sqlstate=%', sqlstate;
    return new;
end;
$$;

revoke all on function public.hirelens_handle_new_auth_user()
  from public, anon, authenticated;

create trigger hirelens_on_auth_user_created
after insert on auth.users
for each row execute function public.hirelens_handle_new_auth_user();

-- Existing Auth users are backfilled with least privilege. owner/admin are
-- assigned manually by an administrator after the migration, never metadata.
insert into public.profiles (id, email, full_name, role, is_active)
select
  user_row.id,
  pg_catalog.lower(user_row.email),
  pg_catalog.left(
    nullif(pg_catalog.btrim(user_row.raw_user_meta_data ->> 'full_name'), ''),
    200
  ),
  'viewer',
  true
from auth.users as user_row
on conflict (id) do nothing;

comment on table public.profiles is
  'Supabase Auth profiles; independent from legacy public.users during Stage 3A.';

commit;

-- MANUAL ROLLBACK (destructive to public.profiles rows only; never touches
-- auth.users or the legacy public.users table):
-- begin;
-- drop trigger if exists hirelens_on_auth_user_created on auth.users;
-- drop trigger if exists hirelens_profiles_set_updated_at on public.profiles;
-- drop function if exists public.hirelens_handle_new_auth_user();
-- drop function if exists public.hirelens_set_profile_updated_at();
-- drop table if exists public.profiles;
-- commit;
