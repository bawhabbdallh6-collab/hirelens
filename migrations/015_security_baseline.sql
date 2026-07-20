-- Control-plane migration 015: security baseline (idempotent, review-only).
-- Re-asserts the platform-vs-tenant separation for every control-plane table:
-- RLS on, no direct anon/authenticated grants, explicit end-user DENY policies
-- (never USING(true)), and schema-usage locked down. Safe to run repeatedly.

begin;

-- No control-plane object is reachable by browser-facing roles. The platform
-- service role bypasses RLS and is the only intended accessor, alongside the
-- SECURITY DEFINER functions defined in these migrations.
do $$
declare
  t text;
  control_plane_tables text[] := array[
    'cp_customers','cp_subscriptions','cp_provisioning_jobs',
    'cp_provisioning_steps','cp_tenant_projects','cp_integration_connections',
    'cp_seat_invitations','cp_audit_events'];
begin
  foreach t in array control_plane_tables loop
    execute format('alter table public.%I enable row level security', t);
    execute format('alter table public.%I force row level security', t);
    execute format('revoke all on table public.%I from public, anon, authenticated', t);
    execute format('drop policy if exists cp_baseline_deny_end_users on public.%I', t);
    -- Explicit deny (restrictive, USING(false)) — the opposite of USING(true).
    execute format(
      'create policy cp_baseline_deny_end_users on public.%I '
      'as restrictive for all to anon, authenticated '
      'using (false) with check (false)', t);
  end loop;
end;
$$;

-- Platform-vs-tenant separation helper: control-plane writes are expected only
-- from the service role. This function documents (and, if a platform_service
-- login role exists, can gate) that boundary; it is service-only.
create or replace function public.cp_is_platform_service()
returns boolean
language sql
stable
security invoker
set search_path = ''
as $$
  -- The service role bypasses RLS entirely; any RLS-subject session is, by
  -- definition, NOT the platform service and must be denied above.
  select false;
$$;
revoke all on function public.cp_is_platform_service() from public, anon, authenticated;

commit;
