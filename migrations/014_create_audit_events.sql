-- Control-plane migration 014: audit trail.
-- REVIEW ONLY. Append-only, safe-metadata-only audit of provisioning actions.
-- A database check rejects any secret-shaped content so a buggy worker can
-- never persist a token/password/PII blob into the audit trail.

begin;

-- Shared guard: reject secret-shaped keys and JWT/opaque values in jsonb.
create or replace function public.cp_is_safe_metadata(p_value jsonb)
returns boolean
language plpgsql
immutable
security invoker
set search_path = ''
as $$
declare
  item record;
  scalar_text text;
begin
  if p_value is null or jsonb_typeof(p_value) <> 'object'
     or pg_column_size(p_value) > 8192 then
    return coalesce(jsonb_typeof(p_value) = 'object', false);
  end if;
  for item in select key, value from jsonb_each(p_value) loop
    if lower(item.key) ~ '(token|secret|password|passwd|authorization|bearer|api[_-]?key|private[_-]?key|client[_-]?secret|service[_-]?role|refresh|access[_-]?key|\bpat\b)' then
      return false;
    end if;
    if jsonb_typeof(item.value) = 'string' then
      scalar_text := item.value #>> '{}';
      if length(scalar_text) > 500
         or scalar_text ~ 'eyj[a-za-z0-9_-]{8,}[.][a-za-z0-9_-]{6,}'
         or scalar_text ~ 'sbp_[a-za-z0-9]{16,}'
         or scalar_text ~ 'gocspx-' then
        return false;
      end if;
    elsif jsonb_typeof(item.value) = 'object' then
      if not public.cp_is_safe_metadata(item.value) then
        return false;
      end if;
    end if;
  end loop;
  return true;
end;
$$;
revoke all on function public.cp_is_safe_metadata(jsonb) from public, anon, authenticated;

create table if not exists public.cp_audit_events (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid references public.cp_customers(id) on delete set null,
  tenant_id uuid,
  actor_type text not null check (actor_type in ('system','platform','customer','provider')),
  event_type text not null check (event_type ~ '^[a-z0-9_.]{2,80}$'),
  severity text not null check (severity in ('info','warning','error','security')),
  correlation_id text not null check (length(correlation_id) between 1 and 120),
  safe_metadata jsonb not null default '{}'::jsonb
    check (jsonb_typeof(safe_metadata) = 'object'
           and public.cp_is_safe_metadata(safe_metadata)),
  created_at timestamptz not null default now()
);
create index if not exists ix_cp_audit_customer on public.cp_audit_events (customer_id);
create index if not exists ix_cp_audit_correlation on public.cp_audit_events (correlation_id);
create index if not exists ix_cp_audit_created on public.cp_audit_events (created_at);

alter table public.cp_audit_events enable row level security;
revoke all on table public.cp_audit_events from public, anon, authenticated;
-- Append-only: even the service path should not UPDATE/DELETE audit rows.
revoke update, delete on table public.cp_audit_events from public, anon, authenticated;
drop policy if exists cp_audit_deny_end_users on public.cp_audit_events;
create policy cp_audit_deny_end_users on public.cp_audit_events
  as restrictive for all to anon, authenticated using (false) with check (false);

commit;
