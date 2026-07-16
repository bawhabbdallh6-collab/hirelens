-- HireLens Multi-tenant migration 002: preserve current users in one reviewed tenant.
-- REVIEW ONLY. No user is promoted to owner automatically.

begin;

-- A deterministic ID makes the data backfill and Storage migration reproducible.
insert into public.organizations (id, name, slug, status)
values (
  '00000000-0000-4000-8000-000000000001'::uuid,
  'HireLens Default Organization',
  'hirelens-default',
  'active'
)
on conflict (id) do nothing;

do $$
begin
  if not exists (
    select 1
    from public.organizations
    where id = '00000000-0000-4000-8000-000000000001'::uuid
      and slug = 'hirelens-default'
  ) then
    raise exception using
      errcode = '23505',
      message = 'DEFAULT_ORGANIZATION_ID_CONFLICT';
  end if;
end;
$$;

-- Preserve only a validated profile role. Missing/invalid profiles fail closed as
-- inactive viewers; an administrator must review them before enabling access.
insert into public.organization_members (
  organization_id,
  user_id,
  role,
  is_active
)
select
  '00000000-0000-4000-8000-000000000001'::uuid,
  u.id,
  case
    when lower(btrim(coalesce(p.role, ''))) in ('owner', 'admin', 'recruiter', 'viewer')
      then lower(btrim(p.role))
    else 'viewer'
  end,
  case
    when lower(btrim(coalesce(p.role, ''))) in ('owner', 'admin', 'recruiter', 'viewer')
      then coalesce(p.is_active, false)
    else false
  end
from auth.users as u
left join public.profiles as p on p.id = u.id
on conflict (organization_id, user_id) do nothing;

-- Never invent an owner. If current data has users but no reviewed active owner,
-- stop here and have an operator explicitly correct profiles/ownership first.
do $$
begin
  if exists (select 1 from auth.users)
     and not exists (
       select 1
       from public.organization_members
       where organization_id = '00000000-0000-4000-8000-000000000001'::uuid
         and role = 'owner'
         and is_active
     ) then
    raise exception using
      errcode = '23514',
      message = 'DEFAULT_ORGANIZATION_ACTIVE_OWNER_REQUIRED';
  end if;
end;
$$;

comment on column public.profiles.role is
  'DEPRECATED compatibility field. Authorization must use organization_members.role after the tenant cutover.';

commit;

-- Operator verification (must return zero before continuing):
-- select count(*) as auth_users_without_membership
-- from auth.users u
-- left join public.organization_members m
--   on m.user_id = u.id
--  and m.organization_id = '00000000-0000-4000-8000-000000000001'::uuid
-- where m.user_id is null;
