-- HireLens Multi-tenant migration 004: tenant RLS, RBAC and production AAL2.
-- REVIEW ONLY. Apply after MFA enrollment and tenant-aware application cutover.

begin;

-- PostgreSQL ORs permissive policies. An unknown legacy policy could therefore
-- widen access beyond this migration. Stop for manual review instead of trying
-- to guess whether an existing policy is safe.
do $$
begin
  if exists (
    select 1
    from pg_policies as p
    where p.schemaname = 'public'
      and p.tablename = any(array[
        'organizations', 'organization_members', 'organization_invitations',
        'organization_integrations', 'candidates', 'resumes', 'jobs',
        'job_requirements', 'candidate_job_matches', 'email_logs',
        'processing_logs', 'tags', 'candidate_tags', 'candidate_status_history'
      ])
      and not (
        (p.tablename = 'organizations' and p.policyname = any(array[
          'tenant_organizations_select', 'tenant_organizations_update',
          'tenant_require_aal2'
        ]))
        or (p.tablename = 'organization_members' and p.policyname = any(array[
          'tenant_members_select', 'tenant_members_insert',
          'tenant_members_update', 'tenant_members_delete', 'tenant_require_aal2'
        ]))
        or (p.tablename = 'organization_invitations' and p.policyname = any(array[
          'tenant_invitations_select', 'tenant_invitations_insert',
          'tenant_invitations_update', 'tenant_invitations_delete',
          'tenant_require_aal2'
        ]))
        or (p.tablename = 'organization_integrations' and p.policyname = any(array[
          'tenant_integrations_select', 'tenant_integrations_insert',
          'tenant_integrations_update', 'tenant_integrations_delete',
          'tenant_require_aal2'
        ]))
        or (p.tablename = any(array[
          'candidates', 'resumes', 'jobs', 'job_requirements',
          'candidate_job_matches', 'email_logs', 'processing_logs', 'tags',
          'candidate_tags', 'candidate_status_history'
        ]) and p.policyname = any(array[
          'tenant_select', 'tenant_insert', 'tenant_update', 'tenant_delete',
          'tenant_require_aal2'
        ]))
      )
  ) then
    raise exception using errcode = '55000',
      message = 'UNKNOWN_TENANT_POLICY_REQUIRES_REVIEW';
  end if;
end;
$$;

-- Re-assert RLS before any authenticated grants. This makes schema drift fail
-- closed instead of turning a forgotten DISABLE RLS into global table access.
do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'organizations', 'organization_members', 'organization_invitations',
    'organization_integrations', 'candidates', 'resumes', 'jobs',
    'job_requirements', 'candidate_job_matches', 'email_logs',
    'processing_logs', 'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format('alter table public.%I enable row level security', table_name);
    execute format('revoke all on table public.%I from public, anon', table_name);
  end loop;
  if exists (
    select 1
    from pg_class as c
    join pg_namespace as n on n.oid = c.relnamespace
    where n.nspname = 'public'
      and c.relname = any(array[
        'organizations', 'organization_members', 'organization_invitations',
        'organization_integrations', 'candidates', 'resumes', 'jobs',
        'job_requirements', 'candidate_job_matches', 'email_logs',
        'processing_logs', 'tags', 'candidate_tags', 'candidate_status_history'
      ])
      and not c.relrowsecurity
  ) then
    raise exception using errcode = '55000', message = 'TENANT_RLS_ENABLE_FAILED';
  end if;
end;
$$;

-- SECURITY DEFINER is used only to avoid membership-policy recursion. All names
-- are schema-qualified and search_path is empty.
create or replace function public.is_organization_member(target_organization_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select target_organization_id is not null
     and auth.uid() is not null
     and exists (
       select 1
       from public.organization_members as m
       join public.organizations as o on o.id = m.organization_id
       join public.profiles as p on p.id = m.user_id
       where m.organization_id = target_organization_id
         and m.user_id = auth.uid()
         and m.is_active
         and o.status = 'active'
         and p.is_active
     );
$$;

create or replace function public.has_organization_role(
  target_organization_id uuid,
  allowed_roles text[]
)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select target_organization_id is not null
     and auth.uid() is not null
     and coalesce(array_length(allowed_roles, 1), 0) > 0
     and exists (
       select 1
       from public.organization_members as m
       join public.organizations as o on o.id = m.organization_id
       join public.profiles as p on p.id = m.user_id
       where m.organization_id = target_organization_id
         and m.user_id = auth.uid()
         and m.is_active
         and o.status = 'active'
         and p.is_active
         and m.role = any(allowed_roles)
     );
$$;

create or replace function public.hirelens_has_aal2()
returns boolean
language sql
stable
security invoker
set search_path = ''
as $$
  select coalesce(auth.jwt() ->> 'aal', '') = 'aal2';
$$;

revoke all on function public.is_organization_member(uuid) from public, anon;
revoke all on function public.has_organization_role(uuid, text[]) from public, anon;
revoke all on function public.hirelens_has_aal2() from public, anon;
grant execute on function public.is_organization_member(uuid) to authenticated;
grant execute on function public.has_organization_role(uuid, text[]) to authenticated;
grant execute on function public.hirelens_has_aal2() to authenticated;

-- Last-owner and owner-escalation invariants are enforced below RLS as well.
create or replace function public.hirelens_guard_membership_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  remaining_owners integer;
begin
  if tg_op = 'DELETE' then
    if old.role = 'owner' and auth.uid() is not null
       and not public.has_organization_role(old.organization_id, array['owner']) then
      raise exception using errcode = '42501', message = 'OWNER_ROLE_REQUIRES_OWNER';
    end if;
    if old.role = 'owner' and old.is_active then
      -- Serialize owner removals/demotions for this organization. Without the
      -- row lock, two concurrent owners could each observe the other and both
      -- remove themselves, violating the last-owner invariant.
      perform 1 from public.organizations as o
      where o.id = old.organization_id for update;
      select count(*) into remaining_owners
      from public.organization_members as m
      where m.organization_id = old.organization_id
        and m.user_id <> old.user_id
        and m.role = 'owner'
        and m.is_active;
      if remaining_owners = 0 then
        raise exception using errcode = '23514', message = 'LAST_ACTIVE_OWNER_REQUIRED';
      end if;
    end if;
    return old;
  end if;

  if tg_op = 'UPDATE' then
    if new.organization_id is distinct from old.organization_id
       or new.user_id is distinct from old.user_id then
      raise exception using errcode = '42501', message = 'MEMBERSHIP_IDENTITY_IMMUTABLE';
    end if;
    if auth.uid() is not null and (old.role = 'owner' or new.role = 'owner')
       and not public.has_organization_role(old.organization_id, array['owner']) then
      raise exception using errcode = '42501', message = 'OWNER_ROLE_REQUIRES_OWNER';
    end if;
  end if;

  if old.role = 'owner' and old.is_active
     and (
       new.role <> 'owner'
       or not new.is_active
     ) then
    perform 1 from public.organizations as o
    where o.id = old.organization_id for update;
    select count(*) into remaining_owners
    from public.organization_members as m
    where m.organization_id = old.organization_id
      and m.user_id <> old.user_id
      and m.role = 'owner'
      and m.is_active;
    if remaining_owners = 0 then
      raise exception using errcode = '23514', message = 'LAST_ACTIVE_OWNER_REQUIRED';
    end if;
  end if;

  return new;
end;
$$;

drop trigger if exists hirelens_guard_membership_change
  on public.organization_members;
create trigger hirelens_guard_membership_change
  before update or delete on public.organization_members
  for each row execute function public.hirelens_guard_membership_change();

revoke all on function public.hirelens_guard_membership_change() from public, anon, authenticated;

-- Accept an invitation without storing the raw token. Email comes from auth.users,
-- not user metadata or a caller-supplied organization/role.
create or replace function public.accept_organization_invitation(p_token text)
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
  invitation public.organization_invitations%rowtype;
  authenticated_email text;
begin
  if auth.uid() is null or not public.hirelens_has_aal2() then
    raise exception using errcode = '42501', message = 'AAL2_REQUIRED';
  end if;
  if p_token is null or length(p_token) < 32 or length(p_token) > 512 then
    raise exception using errcode = '22023', message = 'INVITATION_TOKEN_INVALID';
  end if;
  if not exists (
    select 1 from public.profiles as p
    where p.id = auth.uid() and p.is_active
  ) then
    raise exception using errcode = '42501', message = 'ACTIVE_PROFILE_REQUIRED';
  end if;

  select lower(btrim(u.email)) into authenticated_email
  from auth.users as u where u.id = auth.uid();

  select i.* into invitation
  from public.organization_invitations as i
  join public.organizations as o on o.id = i.organization_id
  where i.token_hash = extensions.digest(convert_to(p_token, 'utf8'), 'sha256')
    and i.email = authenticated_email
    and i.accepted_at is null
    and i.expires_at > now()
    and o.status = 'active'
  for update;

  if invitation.id is null then
    raise exception using errcode = '22023', message = 'INVITATION_NOT_AVAILABLE';
  end if;

  insert into public.organization_members (
    organization_id, user_id, role, is_active
  ) values (
    invitation.organization_id, auth.uid(), invitation.role, true
  )
  on conflict (organization_id, user_id) do update
  set role = case
        when public.organization_members.role = 'owner' then 'owner'
        else excluded.role
      end,
      is_active = true,
      updated_at = now();

  update public.organization_invitations
  set accepted_at = now()
  where id = invitation.id;

  return invitation.organization_id;
end;
$$;

revoke all on function public.accept_organization_invitation(text) from public, anon;
grant execute on function public.accept_organization_invitation(text) to authenticated;

-- Atomic job + requirements creation. It runs as the authenticated user (not
-- service_role), so the tenant RLS policies remain authoritative while the two
-- table writes share one PostgreSQL transaction.
create or replace function public.create_tenant_job(
  p_organization_id uuid,
  p_job jsonb,
  p_requirements jsonb default '[]'::jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
  created_job_id uuid;
  created_job public.jobs%rowtype;
  requirement jsonb;
  status_value public.job_status;
  minimum_years numeric;
  maximum_years numeric;
  minimum_salary numeric;
  maximum_salary numeric;
begin
  if not public.hirelens_has_aal2()
     or not public.has_organization_role(
       p_organization_id, array['owner','admin','recruiter']) then
    raise exception using errcode = '42501', message = 'JOB_CREATE_FORBIDDEN';
  end if;
  if jsonb_typeof(p_job) is distinct from 'object'
     or jsonb_typeof(coalesce(p_requirements, '[]'::jsonb)) is distinct from 'array' then
    raise exception using errcode = '22023', message = 'JOB_PAYLOAD_INVALID';
  end if;
  if exists (
    select 1 from jsonb_object_keys(p_job) as job_keys(key_name)
    where key_name <> all(array[
      'job_title', 'department', 'required_specialization',
      'minimum_years_experience', 'maximum_years_experience', 'location',
      'salary_min', 'salary_max', 'status', 'description'
    ])
  ) then
    raise exception using errcode = '22023', message = 'JOB_FIELD_NOT_ALLOWED';
  end if;
  if nullif(btrim(p_job ->> 'job_title'), '') is null
     or nullif(btrim(p_job ->> 'required_specialization'), '') is null then
    raise exception using errcode = '23514', message = 'JOB_REQUIRED_FIELDS_MISSING';
  end if;
  if lower(btrim(p_job ->> 'required_specialization')) <> all(array[
       'accounting', 'sales', 'marketing', 'it_software',
       'it_infrastructure', 'hr', 'engineering', 'operations',
       'customer_service', 'admin', 'other'
     ])
     or coalesce(nullif(p_job ->> 'status', ''), 'open') <> all(
       array['open','paused','closed']) then
    raise exception using errcode = '22023', message = 'JOB_ENUM_VALUE_INVALID';
  end if;

  begin
    minimum_years := coalesce(
      nullif(p_job ->> 'minimum_years_experience', '')::numeric, 0);
    maximum_years := nullif(
      p_job ->> 'maximum_years_experience', '')::numeric;
    minimum_salary := nullif(p_job ->> 'salary_min', '')::numeric;
    maximum_salary := nullif(p_job ->> 'salary_max', '')::numeric;
  exception
    when invalid_text_representation or numeric_value_out_of_range then
      raise exception using errcode = '22023', message = 'JOB_NUMERIC_VALUE_INVALID';
  end;
  if minimum_years < 0 or minimum_years > 40
     or maximum_years < 0 or maximum_years > 40
     or maximum_years < minimum_years
     or minimum_salary < 0 or maximum_salary < 0
     or maximum_salary < minimum_salary
     or minimum_years::text in ('NaN','Infinity','-Infinity')
     or coalesce(maximum_years::text in ('NaN','Infinity','-Infinity'), false)
     or coalesce(minimum_salary::text in ('NaN','Infinity','-Infinity'), false)
     or coalesce(maximum_salary::text in ('NaN','Infinity','-Infinity'), false) then
    raise exception using errcode = '23514', message = 'JOB_NUMERIC_RANGE_INVALID';
  end if;
  if char_length(btrim(p_job ->> 'job_title')) > 200
     or char_length(btrim(p_job ->> 'required_specialization')) > 120
     or char_length(coalesce(p_job ->> 'department', '')) > 160
     or char_length(coalesce(p_job ->> 'location', '')) > 160
     or char_length(coalesce(p_job ->> 'description', '')) > 10000
     or jsonb_array_length(coalesce(p_requirements, '[]'::jsonb)) > 200 then
    raise exception using errcode = '22023', message = 'JOB_PAYLOAD_LIMIT_EXCEEDED';
  end if;

  status_value := coalesce(nullif(p_job ->> 'status', '')::public.job_status, 'open');
  insert into public.jobs (
    organization_id, job_title, department, required_specialization,
    minimum_years_experience, maximum_years_experience, location,
    salary_min, salary_max, status, description, closed_at
  ) values (
    p_organization_id,
    btrim(p_job ->> 'job_title'),
    nullif(btrim(p_job ->> 'department'), ''),
    lower(btrim(p_job ->> 'required_specialization')),
    minimum_years,
    maximum_years,
    nullif(btrim(p_job ->> 'location'), ''),
    minimum_salary,
    maximum_salary,
    status_value,
    nullif(btrim(p_job ->> 'description'), ''),
    case when status_value = 'closed' then now() else null end
  ) returning * into created_job;
  created_job_id := created_job.id;

  for requirement in
    select value from jsonb_array_elements(coalesce(p_requirements, '[]'::jsonb))
  loop
    if jsonb_typeof(requirement) is distinct from 'object'
       or exists (
         select 1 from jsonb_object_keys(requirement) as requirement_keys(key_name)
         where key_name <> all(array['type','value','level'])
       )
       or not coalesce((requirement ->> 'type') = any(array[
         'required_skill', 'preferred_skill', 'certification',
         'language', 'must_have'
       ]), false)
       or nullif(btrim(requirement ->> 'value'), '') is null
       or char_length(btrim(requirement ->> 'value')) > 500
       or char_length(coalesce(requirement ->> 'level', '')) > 80 then
      raise exception using errcode = '22023', message = 'JOB_REQUIREMENT_INVALID';
    end if;
    insert into public.job_requirements (
      organization_id, job_id, type, value, level
    ) values (
      p_organization_id,
      created_job_id,
      (requirement ->> 'type')::public.requirement_type,
      btrim(requirement ->> 'value'),
      nullif(btrim(requirement ->> 'level'), '')
    );
  end loop;
  return to_jsonb(created_job);
end;
$$;

revoke all on function public.create_tenant_job(uuid, jsonb, jsonb) from public, anon;
grant execute on function public.create_tenant_job(uuid, jsonb, jsonb) to authenticated;

-- Viewer-safe resume metadata. The function deliberately omits original object
-- paths, raw_text, extracted_json, hashes, and source-email identifiers. It is a
-- narrow SECURITY DEFINER exception to the base resumes policy below.
create or replace function public.list_tenant_resume_previews(
  p_organization_id uuid,
  p_candidate_id uuid default null,
  p_latest_only boolean default false
)
returns table (
  id uuid,
  candidate_id uuid,
  file_name text,
  file_type text,
  preview_paths jsonb,
  received_date timestamptz,
  is_latest boolean
)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if not public.hirelens_has_aal2()
     or not public.is_organization_member(p_organization_id) then
    raise exception using errcode = '42501', message = 'RESUME_PREVIEW_SCOPE_DENIED';
  end if;

  return query
  select r.id, r.candidate_id, coalesce(r.file_name, ''),
         coalesce(r.file_type, ''),
         coalesce((
           select jsonb_agg(item.path order by item.ordinal)
           from jsonb_array_elements_text(
             case when jsonb_typeof(r.preview_paths) = 'array'
                  then r.preview_paths else '[]'::jsonb end
           ) with ordinality as item(path, ordinal)
           where item.path ~ (
             '^' || r.organization_id::text || '/' || r.candidate_id::text
             || '/previews/' || r.id::text || '/page_[1-9][0-9]*[.]png$'
           )
         ), '[]'::jsonb),
         r.received_date, r.is_latest
  from public.resumes as r
  where r.organization_id = p_organization_id
    and (p_candidate_id is null or r.candidate_id = p_candidate_id)
    and (not p_latest_only or r.is_latest)
  order by r.received_date desc;
end;
$$;

revoke all on function public.list_tenant_resume_previews(uuid, uuid, boolean)
  from public, anon;
grant execute on function public.list_tenant_resume_previews(uuid, uuid, boolean)
  to authenticated;

-- End users may toggle is_latest through the reviewed repository, but private
-- resume identity/content and worker-generated preview registration are
-- immutable after INSERT. The trusted service worker has no auth.uid() and can
-- still register derived previews after it creates and verifies the objects.
create or replace function public.guard_authenticated_resume_private_update()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if tg_op = 'INSERT' then
    if auth.uid() is not null
       and coalesce(new.preview_paths, '[]'::jsonb) <> '[]'::jsonb then
      raise exception using errcode = '42501',
        message = 'RESUME_PREVIEWS_WORKER_ONLY';
    end if;
    return new;
  end if;

  if auth.uid() is not null and (
       new.id is distinct from old.id
    or new.organization_id is distinct from old.organization_id
    or new.candidate_id is distinct from old.candidate_id
    or new.file_url is distinct from old.file_url
    or new.file_name is distinct from old.file_name
    or new.file_type is distinct from old.file_type
    or new.file_hash is distinct from old.file_hash
    or new.raw_text is distinct from old.raw_text
    or new.extracted_json is distinct from old.extracted_json
    or new.source_email_id is distinct from old.source_email_id
    or new.received_date is distinct from old.received_date
    or new.ocr_used is distinct from old.ocr_used
    or new.preview_paths is distinct from old.preview_paths
  ) then
    raise exception using errcode = '42501',
      message = 'RESUME_PRIVATE_FIELDS_IMMUTABLE';
  end if;
  return new;
end;
$$;

revoke all on function public.guard_authenticated_resume_private_update()
  from public, anon, authenticated;
drop trigger if exists guard_authenticated_resume_private_update on public.resumes;
create trigger guard_authenticated_resume_private_update
before insert or update on public.resumes
for each row execute function public.guard_authenticated_resume_private_update();

-- Base privileges. RLS below remains authoritative.
revoke insert, update, delete on table public.organizations from authenticated;
grant select on table public.organizations to authenticated;
revoke insert on table public.organization_members from authenticated;
grant select, update, delete on table public.organization_members to authenticated;
revoke update on table public.organization_invitations from authenticated;
grant select, insert, delete on table public.organization_invitations to authenticated;
grant select, insert, update, delete on table public.organization_integrations to authenticated;

do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'candidates', 'resumes', 'jobs', 'job_requirements',
    'candidate_job_matches', 'email_logs', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format(
      'grant select, insert, update, delete on table public.%I to authenticated',
      table_name
    );
  end loop;
end;
$$;

-- Organization and administrative metadata policies.
drop policy if exists tenant_organizations_select on public.organizations;
create policy tenant_organizations_select on public.organizations
  for select to authenticated
  using (public.is_organization_member(id));
drop policy if exists tenant_organizations_update on public.organizations;
-- Organization status/name changes use a separately reviewed administrative
-- operation. Direct UPDATE could suspend a tenant and remove its own recovery path.

drop policy if exists tenant_members_select on public.organization_members;
create policy tenant_members_select on public.organization_members
  for select to authenticated
  using (
    user_id = auth.uid()
    or public.has_organization_role(organization_id, array['owner','admin'])
  );
drop policy if exists tenant_members_insert on public.organization_members;
-- No direct INSERT policy. Memberships are created only by the reviewed
-- invitation acceptance function (or an audited administrative migration).
drop policy if exists tenant_members_update on public.organization_members;
create policy tenant_members_update on public.organization_members
  for update to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']))
  with check (
    public.has_organization_role(organization_id, array['owner','admin'])
    and (role <> 'owner' or public.has_organization_role(organization_id, array['owner']))
  );
drop policy if exists tenant_members_delete on public.organization_members;
create policy tenant_members_delete on public.organization_members
  for delete to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']));

drop policy if exists tenant_invitations_select on public.organization_invitations;
create policy tenant_invitations_select on public.organization_invitations
  for select to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']));
drop policy if exists tenant_invitations_insert on public.organization_invitations;
create policy tenant_invitations_insert on public.organization_invitations
  for insert to authenticated
  with check (
    invited_by = auth.uid()
    and role in ('admin','recruiter','viewer')
    and public.has_organization_role(organization_id, array['owner','admin'])
  );
drop policy if exists tenant_invitations_update on public.organization_invitations;
-- accepted_at and invitation identity are changed only by the SECURITY DEFINER
-- acceptance function; no direct authenticated UPDATE policy exists.
drop policy if exists tenant_invitations_delete on public.organization_invitations;
create policy tenant_invitations_delete on public.organization_invitations
  for delete to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']));

drop policy if exists tenant_integrations_select on public.organization_integrations;
create policy tenant_integrations_select on public.organization_integrations
  for select to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']));
drop policy if exists tenant_integrations_insert on public.organization_integrations;
create policy tenant_integrations_insert on public.organization_integrations
  for insert to authenticated
  with check (public.has_organization_role(organization_id, array['owner','admin']));
drop policy if exists tenant_integrations_update on public.organization_integrations;
create policy tenant_integrations_update on public.organization_integrations
  for update to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']))
  with check (public.has_organization_role(organization_id, array['owner','admin']));
drop policy if exists tenant_integrations_delete on public.organization_integrations;
create policy tenant_integrations_delete on public.organization_integrations
  for delete to authenticated
  using (public.has_organization_role(organization_id, array['owner','admin']));

-- Operational tables use the same explicit matrix. The service worker bypasses RLS,
-- so its Python repository must still apply organization_id to every operation.
do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'candidates', 'resumes', 'jobs', 'job_requirements',
    'candidate_job_matches', 'email_logs', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format('drop policy if exists tenant_select on public.%I', table_name);
    execute format(
      'create policy tenant_select on public.%I for select to authenticated '
      'using (public.is_organization_member(organization_id))', table_name);

    execute format('drop policy if exists tenant_insert on public.%I', table_name);
    execute format(
      'create policy tenant_insert on public.%I for insert to authenticated '
      'with check (public.has_organization_role('
      'organization_id, array[''owner'',''admin'',''recruiter'']))', table_name);

    execute format('drop policy if exists tenant_update on public.%I', table_name);
    execute format(
      'create policy tenant_update on public.%I for update to authenticated '
      'using (public.has_organization_role('
      'organization_id, array[''owner'',''admin'',''recruiter''])) '
      'with check (public.has_organization_role('
      'organization_id, array[''owner'',''admin'',''recruiter'']))', table_name);

    execute format('drop policy if exists tenant_delete on public.%I', table_name);
    execute format(
      'create policy tenant_delete on public.%I for delete to authenticated '
      'using (public.has_organization_role('
      'organization_id, array[''owner'',''admin'']))', table_name);
  end loop;
end;
$$;

-- A Viewer may see only the allowlisted metadata returned by
-- list_tenant_resume_previews(). Direct REST SELECT on resumes (including
-- raw_text/extracted_json) is restricted to roles that may handle originals.
drop policy if exists tenant_select on public.resumes;
create policy tenant_select on public.resumes
  for select to authenticated
  using (public.has_organization_role(
    organization_id, array['owner','admin','recruiter']
  ));

-- Email/processing logs are worker-written audit data. Dashboard users may
-- read them only when their tenant role includes the email-log permission;
-- no authenticated INSERT/UPDATE/DELETE policy is left behind.
do $$
declare
  table_name text;
begin
  foreach table_name in array array['email_logs', 'processing_logs'] loop
    execute format('drop policy if exists tenant_select on public.%I', table_name);
    execute format(
      'create policy tenant_select on public.%I for select to authenticated '
      'using (public.has_organization_role('
      'organization_id, array[''owner'',''admin'',''recruiter'']))', table_name);
    execute format('drop policy if exists tenant_insert on public.%I', table_name);
    execute format('drop policy if exists tenant_update on public.%I', table_name);
    execute format('drop policy if exists tenant_delete on public.%I', table_name);
  end loop;
end;
$$;

-- Status history is written only by the SECURITY DEFINER trigger installed in
-- migration 003. Members may read their tenant history but cannot forge or
-- delete audit entries directly.
drop policy if exists tenant_insert on public.candidate_status_history;
drop policy if exists tenant_update on public.candidate_status_history;
drop policy if exists tenant_delete on public.candidate_status_history;

-- Recruiters edit job requirements through a validated replace operation. That
-- operation necessarily deletes the old editable rows before inserting the new
-- set, so this table follows the existing EDIT_JOB permission rather than the
-- generic operational DELETE rule.
drop policy if exists tenant_delete on public.job_requirements;
create policy tenant_delete on public.job_requirements
  for delete to authenticated
  using (public.has_organization_role(
    organization_id, array['owner','admin','recruiter']
  ));

-- Production defense in depth: restrictive policies are ANDed with every permissive
-- policy above. Deploy this migration only once the TOTP gate is ready and users have
-- an enrollment path. Profile self-read remains available at AAL1 for the login flow.
do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'organizations', 'organization_members', 'organization_invitations',
    'organization_integrations', 'candidates', 'resumes', 'jobs',
    'job_requirements', 'candidate_job_matches', 'email_logs',
    'processing_logs', 'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format('drop policy if exists tenant_require_aal2 on public.%I', table_name);
    execute format(
      'create policy tenant_require_aal2 on public.%I as restrictive for all '
      'to authenticated using (public.hirelens_has_aal2()) '
      'with check (public.hirelens_has_aal2())', table_name);
  end loop;
end;
$$;

commit;
