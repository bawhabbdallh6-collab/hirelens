-- Control-plane migration 013: seat invitations & limits.
-- REVIEW ONLY. Enforces one seat per (tenant, normalized email) and a
-- per-subscription seat cap via a trigger. Service-role only.

begin;

create table if not exists public.cp_seat_invitations (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references public.cp_customers(id) on delete cascade,
  subscription_id uuid references public.cp_subscriptions(id) on delete set null,
  -- Stored already normalized (trim + lowercase) by the application.
  email text not null check (email = lower(btrim(email))
    and email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'),
  role text not null check (role in ('owner','admin','recruiter','viewer')),
  status text not null default 'pending'
    check (status in ('pending','sent','accepted','expired','revoked')),
  invited_at timestamptz,
  accepted_at timestamptz,
  -- No duplicate seat for the same email within a tenant (normalized compare).
  constraint cp_seat_tenant_email_key unique (tenant_id, email)
);
create index if not exists ix_cp_seat_tenant on public.cp_seat_invitations (tenant_id);
create index if not exists ix_cp_seat_subscription on public.cp_seat_invitations (subscription_id);

-- Enforce the plan seat cap at the database boundary (defense in depth; the
-- application also enforces it). Counts non-revoked seats per tenant.
create or replace function public.cp_enforce_seat_limit()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  seat_cap integer;
  used integer;
begin
  select s.seat_limit into seat_cap
  from public.cp_subscriptions as s
  where s.customer_id = new.tenant_id
  order by s.created_at desc limit 1;
  if seat_cap is null then
    return new;  -- no subscription yet; application layer still guards
  end if;
  select count(*) into used
  from public.cp_seat_invitations as i
  where i.tenant_id = new.tenant_id and i.status <> 'revoked';
  if tg_op = 'INSERT' and used >= seat_cap then
    raise exception using errcode = '23514', message = 'SEAT_LIMIT_EXCEEDED';
  end if;
  return new;
end;
$$;
revoke all on function public.cp_enforce_seat_limit() from public, anon, authenticated;

drop trigger if exists cp_seat_limit_guard on public.cp_seat_invitations;
create trigger cp_seat_limit_guard
  before insert on public.cp_seat_invitations
  for each row execute function public.cp_enforce_seat_limit();

alter table public.cp_seat_invitations enable row level security;
revoke all on table public.cp_seat_invitations from public, anon, authenticated;
drop policy if exists cp_seat_deny_end_users on public.cp_seat_invitations;
create policy cp_seat_deny_end_users on public.cp_seat_invitations
  as restrictive for all to anon, authenticated using (false) with check (false);

commit;
