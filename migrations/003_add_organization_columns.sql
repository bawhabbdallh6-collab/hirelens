-- HireLens Multi-tenant migration 003: tenant columns, backfill, and relational isolation.
-- REVIEW ONLY. Apply only after tenant-aware code is deployed or writes are paused.
-- This migration is intentionally non-destructive to rows; it never drops a table.

begin;

-- 1) Expand: nullable first. There is deliberately no permanent default tenant.
alter table public.candidates add column if not exists organization_id uuid;
alter table public.resumes add column if not exists organization_id uuid;
alter table public.jobs add column if not exists organization_id uuid;
alter table public.job_requirements add column if not exists organization_id uuid;
alter table public.candidate_job_matches add column if not exists organization_id uuid;
alter table public.email_logs add column if not exists organization_id uuid;
alter table public.processing_logs add column if not exists organization_id uuid;
alter table public.tags add column if not exists organization_id uuid;
alter table public.candidate_tags add column if not exists organization_id uuid;
alter table public.candidate_status_history add column if not exists organization_id uuid;

-- Gmail mailbox provenance and derived preview objects are additive metadata.
alter table public.email_logs add column if not exists integration_id uuid;
alter table public.resumes
  add column if not exists preview_paths jsonb not null default '[]'::jsonb;

-- 2) Backfill current rows into the reviewed default organization.
update public.candidates set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.email_logs set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.resumes set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.jobs set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.job_requirements set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.candidate_job_matches set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.processing_logs set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.tags set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.candidate_tags set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;
update public.candidate_status_history set organization_id =
  '00000000-0000-4000-8000-000000000001'::uuid where organization_id is null;

-- 3) The existing status trigger must write the tenant before NOT NULL is enforced.
create or replace function public.log_candidate_status_change()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.current_status is distinct from old.current_status then
    insert into public.candidate_status_history (
      organization_id, candidate_id, old_status, new_status
    ) values (
      new.organization_id, new.id, old.current_status, new.current_status
    );
    new.last_updated_at := now();
  end if;
  return new;
end;
$$;

-- The trigger is the only writer for status history. Direct authenticated
-- inserts are not needed and are denied later by RLS.
revoke all on function public.log_candidate_status_change() from public, anon, authenticated;

-- Tenant identity is immutable. Moving data between organizations requires a
-- separately reviewed administrative migration, never a user UPDATE.
create or replace function public.hirelens_reject_organization_change()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  if new.organization_id is distinct from old.organization_id then
    raise exception using errcode = '42501', message = 'ORGANIZATION_ID_IMMUTABLE';
  end if;
  return new;
end;
$$;

do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'organization_invitations', 'organization_integrations',
    'candidates', 'resumes', 'jobs', 'job_requirements',
    'candidate_job_matches', 'email_logs', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format('drop trigger if exists hirelens_reject_org_change on public.%I', table_name);
    execute format(
      'create trigger hirelens_reject_org_change before update of organization_id '
      'on public.%I for each row execute function public.hirelens_reject_organization_change()',
      table_name
    );
  end loop;
end;
$$;

-- 4) Tenant indexes and tenant-local deduplication are created before globals go away.
create index if not exists idx_candidates_organization on public.candidates (organization_id);
create index if not exists idx_resumes_organization on public.resumes (organization_id);
create index if not exists idx_jobs_organization on public.jobs (organization_id);
create index if not exists idx_job_requirements_organization on public.job_requirements (organization_id);
create index if not exists idx_matches_organization on public.candidate_job_matches (organization_id);
create index if not exists idx_email_logs_organization on public.email_logs (organization_id);
create index if not exists idx_processing_logs_organization on public.processing_logs (organization_id);
create index if not exists idx_tags_organization on public.tags (organization_id);
create index if not exists idx_candidate_tags_organization on public.candidate_tags (organization_id);
create index if not exists idx_status_history_organization on public.candidate_status_history (organization_id);
create index if not exists idx_email_logs_integration on public.email_logs (organization_id, integration_id);

create unique index if not exists uq_candidates_org_id
  on public.candidates (organization_id, id);
create unique index if not exists uq_resumes_org_id
  on public.resumes (organization_id, id);
create unique index if not exists uq_jobs_org_id
  on public.jobs (organization_id, id);
create unique index if not exists uq_email_logs_org_id
  on public.email_logs (organization_id, id);
create unique index if not exists uq_tags_org_id
  on public.tags (organization_id, id);

create unique index if not exists uq_candidates_org_email
  on public.candidates (organization_id, lower(email)) where email is not null;
create unique index if not exists uq_candidates_org_phone
  on public.candidates (organization_id, phone) where phone is not null;
create unique index if not exists uq_resumes_org_file_hash
  on public.resumes (organization_id, file_hash);
create unique index if not exists uq_email_logs_org_integration_message
  on public.email_logs (organization_id, integration_id, gmail_message_id);
-- Preserve tenant-local deduplication for historical rows that cannot be
-- mapped to a reviewed mailbox yet. New worker writes require integration_id.
create unique index if not exists uq_email_logs_org_unmapped_message
  on public.email_logs (organization_id, gmail_message_id)
  where integration_id is null;
create unique index if not exists uq_tags_org_name
  on public.tags (organization_id, lower(name));
create unique index if not exists uq_matches_org_candidate_job
  on public.candidate_job_matches (organization_id, candidate_id, job_id);
create unique index if not exists uq_candidate_tags_org_candidate_tag
  on public.candidate_tags (organization_id, candidate_id, tag_id);

-- 5) Add organization FKs without taking a long validation lock immediately.
do $$
declare
  table_name text;
  constraint_name text;
begin
  foreach table_name in array array[
    'candidates', 'resumes', 'jobs', 'job_requirements',
    'candidate_job_matches', 'email_logs', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    constraint_name := table_name || '_organization_id_fkey';
    if not exists (
      select 1 from pg_constraint
      where conname = constraint_name
        and conrelid = format('public.%I', table_name)::regclass
    ) then
      execute format(
        'alter table public.%I add constraint %I foreign key (organization_id) '
        'references public.organizations(id) on delete restrict not valid',
        table_name, constraint_name
      );
    end if;
  end loop;
end;
$$;

alter table public.email_logs
  drop constraint if exists email_logs_integration_id_fkey;
alter table public.email_logs
  add constraint email_logs_integration_id_fkey
  foreign key (integration_id) references public.organization_integrations(id)
  on delete restrict not valid;

-- Composite FKs are the database-level guard against cross-tenant relationships.
alter table public.resumes drop constraint if exists resumes_org_candidate_fkey;
alter table public.resumes add constraint resumes_org_candidate_fkey
  foreign key (organization_id, candidate_id)
  references public.candidates (organization_id, id) on delete cascade not valid;
alter table public.resumes drop constraint if exists resumes_org_email_fkey;
alter table public.resumes add constraint resumes_org_email_fkey
  foreign key (organization_id, source_email_id)
  references public.email_logs (organization_id, id)
  on delete set null (source_email_id) not valid;

alter table public.job_requirements drop constraint if exists requirements_org_job_fkey;
alter table public.job_requirements add constraint requirements_org_job_fkey
  foreign key (organization_id, job_id)
  references public.jobs (organization_id, id) on delete cascade not valid;

alter table public.candidate_job_matches drop constraint if exists matches_org_candidate_fkey;
alter table public.candidate_job_matches add constraint matches_org_candidate_fkey
  foreign key (organization_id, candidate_id)
  references public.candidates (organization_id, id) on delete cascade not valid;
alter table public.candidate_job_matches drop constraint if exists matches_org_job_fkey;
alter table public.candidate_job_matches add constraint matches_org_job_fkey
  foreign key (organization_id, job_id)
  references public.jobs (organization_id, id) on delete cascade not valid;
alter table public.candidate_job_matches drop constraint if exists matches_org_resume_fkey;
alter table public.candidate_job_matches add constraint matches_org_resume_fkey
  foreign key (organization_id, resume_id)
  references public.resumes (organization_id, id)
  on delete set null (resume_id) not valid;

alter table public.processing_logs drop constraint if exists processing_org_email_fkey;
alter table public.processing_logs add constraint processing_org_email_fkey
  foreign key (organization_id, email_log_id)
  references public.email_logs (organization_id, id) on delete cascade not valid;
alter table public.processing_logs drop constraint if exists processing_org_resume_fkey;
alter table public.processing_logs add constraint processing_org_resume_fkey
  foreign key (organization_id, resume_id)
  references public.resumes (organization_id, id)
  on delete set null (resume_id) not valid;

alter table public.candidate_tags drop constraint if exists candidate_tags_org_candidate_fkey;
alter table public.candidate_tags add constraint candidate_tags_org_candidate_fkey
  foreign key (organization_id, candidate_id)
  references public.candidates (organization_id, id) on delete cascade not valid;
alter table public.candidate_tags drop constraint if exists candidate_tags_org_tag_fkey;
alter table public.candidate_tags add constraint candidate_tags_org_tag_fkey
  foreign key (organization_id, tag_id)
  references public.tags (organization_id, id) on delete cascade not valid;

alter table public.candidate_status_history drop constraint if exists history_org_candidate_fkey;
alter table public.candidate_status_history add constraint history_org_candidate_fkey
  foreign key (organization_id, candidate_id)
  references public.candidates (organization_id, id) on delete cascade not valid;

-- Integration and email must belong to the same tenant when integration_id is present.
create unique index if not exists uq_integrations_org_id
  on public.organization_integrations (organization_id, id);
alter table public.email_logs drop constraint if exists email_logs_org_integration_fkey;
alter table public.email_logs add constraint email_logs_org_integration_fkey
  foreign key (organization_id, integration_id)
  references public.organization_integrations (organization_id, id)
  on delete restrict not valid;

-- 6) Verify the backfill before enforcing NOT NULL.
do $$
declare
  table_name text;
  missing_count bigint;
begin
  foreach table_name in array array[
    'candidates', 'resumes', 'jobs', 'job_requirements',
    'candidate_job_matches', 'email_logs', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ] loop
    execute format('select count(*) from public.%I where organization_id is null', table_name)
      into missing_count;
    if missing_count <> 0 then
      raise exception using errcode = '23502',
        message = format('TENANT_BACKFILL_INCOMPLETE:%s:%s', table_name, missing_count);
    end if;
  end loop;
end;
$$;

alter table public.candidates alter column organization_id set not null;
alter table public.resumes alter column organization_id set not null;
alter table public.jobs alter column organization_id set not null;
alter table public.job_requirements alter column organization_id set not null;
alter table public.candidate_job_matches alter column organization_id set not null;
alter table public.email_logs alter column organization_id set not null;
alter table public.processing_logs alter column organization_id set not null;
alter table public.tags alter column organization_id set not null;
alter table public.candidate_tags alter column organization_id set not null;
alter table public.candidate_status_history alter column organization_id set not null;

-- Explicit worker privileges; service_role bypasses RLS but still requires
-- PostgreSQL table grants in projects with non-default privilege settings.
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
      'grant select, insert, update, delete on table public.%I to service_role',
      table_name
    );
  end loop;
end;
$$;

-- Validate after the deterministic backfill. Any cross-tenant link stops the migration.
alter table public.candidates validate constraint candidates_organization_id_fkey;
alter table public.resumes validate constraint resumes_organization_id_fkey;
alter table public.jobs validate constraint jobs_organization_id_fkey;
alter table public.job_requirements validate constraint job_requirements_organization_id_fkey;
alter table public.candidate_job_matches validate constraint candidate_job_matches_organization_id_fkey;
alter table public.email_logs validate constraint email_logs_organization_id_fkey;
alter table public.processing_logs validate constraint processing_logs_organization_id_fkey;
alter table public.tags validate constraint tags_organization_id_fkey;
alter table public.candidate_tags validate constraint candidate_tags_organization_id_fkey;
alter table public.candidate_status_history validate constraint candidate_status_history_organization_id_fkey;
alter table public.email_logs validate constraint email_logs_integration_id_fkey;
alter table public.email_logs validate constraint email_logs_org_integration_fkey;
alter table public.resumes validate constraint resumes_org_candidate_fkey;
alter table public.resumes validate constraint resumes_org_email_fkey;
alter table public.job_requirements validate constraint requirements_org_job_fkey;
alter table public.candidate_job_matches validate constraint matches_org_candidate_fkey;
alter table public.candidate_job_matches validate constraint matches_org_job_fkey;
alter table public.candidate_job_matches validate constraint matches_org_resume_fkey;
alter table public.processing_logs validate constraint processing_org_email_fkey;
alter table public.processing_logs validate constraint processing_org_resume_fkey;
alter table public.candidate_tags validate constraint candidate_tags_org_candidate_fkey;
alter table public.candidate_tags validate constraint candidate_tags_org_tag_fkey;
alter table public.candidate_status_history validate constraint history_org_candidate_fkey;

-- 7) Cut over global uniqueness only after application upserts use tenant keys.
drop index if exists public.idx_candidates_email;
drop index if exists public.idx_candidates_phone;
drop index if exists public.uq_email_logs_org_gmail_message;
alter table public.email_logs drop constraint if exists email_logs_gmail_message_id_key;
alter table public.resumes drop constraint if exists resumes_file_hash_key;
alter table public.tags drop constraint if exists tags_name_key;
alter table public.candidate_job_matches
  drop constraint if exists candidate_job_matches_candidate_id_job_id_key;

comment on column public.resumes.preview_paths is
  'Derived preview object paths only; never a copy of an original signed URL.';

commit;

-- Rollback note: do not drop organization_id after data is tenant-scoped. Roll back
-- application code while retaining additive columns. Recreating global unique indexes
-- is possible only while no cross-tenant duplicate exists; see the migration guide.
