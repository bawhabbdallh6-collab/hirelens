-- HireLens Multi-tenant migration 005: private tenant Storage policies.
-- REVIEW ONLY. Apply after originals have tenant-prefixed paths and preview strategy
-- has been reviewed. It never copies, moves, or deletes an object.

begin;

-- Any pre-existing Storage policy is part of the tenant boundary because
-- permissive policies are ORed. Require an explicit review instead of silently
-- coexisting with a policy created manually for this or another bucket.
do $$
begin
  if exists (
    select 1 from pg_policies as p
    where p.schemaname = 'storage'
      and p.tablename = 'objects'
      and p.policyname <> all(array[
        'hirelens_tenant_storage_select',
        'hirelens_tenant_storage_insert',
        'hirelens_tenant_storage_update',
        'hirelens_tenant_storage_delete',
        'hirelens_tenant_storage_require_aal2'
      ])
  ) then
    raise exception using errcode = '55000',
      message = 'UNKNOWN_STORAGE_POLICY_REQUIRES_REVIEW';
  end if;
end;
$$;

do $$
declare
  bucket_public boolean;
begin
  select b.public into bucket_public
  from storage.buckets as b where b.id = 'cvs';
  if not found then
    raise exception using errcode = '23514', message = 'CVS_BUCKET_REQUIRED';
  end if;
  if bucket_public then
    raise exception using errcode = '23514', message = 'CVS_BUCKET_MUST_BE_PRIVATE';
  end if;
end;
$$;

create or replace function public.storage_object_organization_id(object_name text)
returns uuid
language plpgsql
immutable
strict
security invoker
set search_path = ''
as $$
begin
  return split_part(object_name, '/', 1)::uuid;
exception when invalid_text_representation then
  return null;
end;
$$;

create or replace function public.storage_object_candidate_id(object_name text)
returns uuid
language plpgsql
immutable
strict
security invoker
set search_path = ''
as $$
begin
  return split_part(object_name, '/', 2)::uuid;
exception when invalid_text_representation then
  return null;
end;
$$;

create or replace function public.storage_object_resume_id(object_name text)
returns uuid
language plpgsql
immutable
strict
security invoker
set search_path = ''
as $$
begin
  return split_part(object_name, '/', 4)::uuid;
exception when invalid_text_representation then
  return null;
end;
$$;

create or replace function public.is_resume_original_path(object_name text)
returns boolean
language sql
immutable
strict
security invoker
set search_path = ''
as $$
  select cardinality(string_to_array(object_name, '/')) = 3
     and split_part(object_name, '/', 3) ~ '^[0-9a-f]{64}_[^/]+$';
$$;

create or replace function public.is_resume_preview_path(object_name text)
returns boolean
language sql
immutable
strict
security invoker
set search_path = ''
as $$
  select cardinality(string_to_array(object_name, '/')) = 5
     and split_part(object_name, '/', 3) = 'previews'
     and public.storage_object_resume_id(object_name) is not null
     and split_part(object_name, '/', 5) ~ '^page_[1-9][0-9]*[.]png$';
$$;

revoke all on function public.storage_object_organization_id(text) from public, anon;
revoke all on function public.storage_object_candidate_id(text) from public, anon;
revoke all on function public.storage_object_resume_id(text) from public, anon;
revoke all on function public.is_resume_original_path(text) from public, anon;
revoke all on function public.is_resume_preview_path(text) from public, anon;
grant execute on function public.storage_object_organization_id(text) to authenticated;
grant execute on function public.storage_object_candidate_id(text) to authenticated;
grant execute on function public.storage_object_resume_id(text) to authenticated;
grant execute on function public.is_resume_original_path(text) to authenticated;
grant execute on function public.is_resume_preview_path(text) to authenticated;

-- SECURITY DEFINER is intentionally narrow: it returns one boolean and performs
-- its own AAL2, active-membership, tenant, candidate, resume, and registration
-- checks. This keeps Viewer access to derived objects working while the resumes
-- table itself denies Viewer SELECT.
create or replace function public.is_registered_resume_preview(object_name text)
returns boolean
language sql
stable
strict
security definer
set search_path = ''
as $$
  select public.hirelens_has_aal2()
     and public.is_resume_preview_path(object_name)
     and public.is_organization_member(
       public.storage_object_organization_id(object_name)
     )
     and exists (
       select 1
       from public.resumes as r
       where r.organization_id = public.storage_object_organization_id(object_name)
         and r.candidate_id = public.storage_object_candidate_id(object_name)
         and r.id = public.storage_object_resume_id(object_name)
         and r.preview_paths @> jsonb_build_array(object_name)
     );
$$;

revoke all on function public.is_registered_resume_preview(text) from public, anon;
grant execute on function public.is_registered_resume_preview(text) to authenticated;

revoke update on table storage.objects from authenticated;
grant select, insert, delete on table storage.objects to authenticated;

drop policy if exists hirelens_tenant_storage_select on storage.objects;
create policy hirelens_tenant_storage_select
on storage.objects
for select
to authenticated
using (
  bucket_id = 'cvs'
  and public.storage_object_organization_id(name) is not null
  and (
    (
      public.is_resume_original_path(name)
      and public.has_organization_role(
        public.storage_object_organization_id(name),
        array['owner','admin','recruiter']
      )
      and exists (
        select 1 from public.resumes as r
        where r.organization_id = public.storage_object_organization_id(name)
          and r.candidate_id = public.storage_object_candidate_id(name)
          and r.file_url = name
      )
    )
    or (
      public.is_resume_preview_path(name)
      and public.is_registered_resume_preview(name)
    )
  )
);

drop policy if exists hirelens_tenant_storage_insert on storage.objects;
create policy hirelens_tenant_storage_insert
on storage.objects
for insert
to authenticated
with check (
  bucket_id = 'cvs'
  and public.storage_object_organization_id(name) is not null
  and public.storage_object_candidate_id(name) is not null
  and name !~ '(^|/)\.\.?(/|$)'
  and public.has_organization_role(
    public.storage_object_organization_id(name),
    array['owner','admin','recruiter']
  )
  and exists (
    select 1 from public.candidates as c
    where c.organization_id = public.storage_object_organization_id(name)
      and c.id = public.storage_object_candidate_id(name)
  )
  -- Derived previews are server-generated only. An authenticated recruiter
  -- cannot disguise an original CV as a preview that a Viewer may download.
  and public.is_resume_original_path(name)
);

drop policy if exists hirelens_tenant_storage_update on storage.objects;
-- Renaming/updating objects is intentionally unavailable to authenticated
-- users: USING on Tenant A plus WITH CHECK on Tenant B could otherwise move an
-- object between two organizations of which the same user is a member.

drop policy if exists hirelens_tenant_storage_delete on storage.objects;
create policy hirelens_tenant_storage_delete
on storage.objects
for delete
to authenticated
using (
  bucket_id = 'cvs'
  and public.has_organization_role(
    public.storage_object_organization_id(name),
    array['owner','admin']
  )
);

-- Restrictive means this AAL2 expression is ANDed with all policies above.
drop policy if exists hirelens_tenant_storage_require_aal2 on storage.objects;
create policy hirelens_tenant_storage_require_aal2
on storage.objects
as restrictive
for all
to authenticated
using (bucket_id is distinct from 'cvs' or public.hirelens_has_aal2())
with check (bucket_id is distinct from 'cvs' or public.hirelens_has_aal2());

commit;

-- Originals: {organization_id}/{candidate_id}/{hash}_{safe_filename}
-- Previews : {organization_id}/{candidate_id}/previews/{resume_id}/page_N.png
-- A Viewer can SELECT derived previews only. Granting SELECT on an original would
-- also permit downloading it, so UI-only hiding is deliberately not used as control.
