-- ============================================================
-- !!! DEVELOPMENT ONLY !!!
-- !!! DESTRUCTIVE !!!
-- !!! NEVER RUN ON CLIENT OR PRODUCTION DATABASE !!!
--
-- هذا الملف يحذف كل جداول HireLens وبياناتها بلا رجعة (DROP ... CASCADE)
-- ثم يعيد إنشاءها فارغة وبدون RLS وبدون جدول profiles.
-- مخصص حصريًا لبيئة تطوير محلية يُراد تصفيرها بالكامل، وبعد مراجعة صريحة.
--
-- لقاعدة جديدة نظيفة استخدم: schema_current.sql
-- لقاعدة موجودة استخدم: MIGRATIONS-GUIDE.md
-- ============================================================

-- ============================================================
-- سكربت موحد: تنظيف + إنشاء كامل — آمن لإعادة التشغيل أي عدد من المرات
-- الصقه كاملًا في Supabase → SQL Editor → Run
-- ============================================================

-- ============ 1) تنظيف كامل ============
drop table if exists candidate_status_history cascade;
drop table if exists candidate_tags cascade;
drop table if exists tags cascade;
drop table if exists processing_logs cascade;
drop table if exists candidate_job_matches cascade;
drop table if exists job_requirements cascade;
drop table if exists jobs cascade;
drop table if exists resumes cascade;
drop table if exists email_logs cascade;
drop table if exists candidates cascade;
drop table if exists users cascade;
drop function if exists log_candidate_status_change() cascade;
drop type if exists candidate_status cascade;
drop type if exists job_status cascade;
drop type if exists email_processing_status cascade;
drop type if exists requirement_type cascade;
drop type if exists processing_step cascade;

-- ============ 2) الإنشاء ============
create type candidate_status as enum
  ('new', 'suitable', 'needs_review', 'rejected', 'contacted', 'interview', 'hired');

create type job_status as enum ('open', 'paused', 'closed');

create type email_processing_status as enum
  ('pending', 'processed', 'failed', 'skipped', 'no_attachment', 'duplicate', 'unsupported_format');

create type requirement_type as enum
  ('required_skill', 'preferred_skill', 'certification', 'language', 'must_have', 'nice_to_have');

create type processing_step as enum
  ('download', 'extract', 'ocr', 'ai_parse', 'validate', 'dedupe', 'match', 'store',
   'cv_filter', 'file_security');

create table users (
  id uuid primary key default gen_random_uuid(),
  full_name text not null,
  email text unique not null,
  role text not null default 'recruiter' check (role in ('admin','recruiter','viewer')),
  is_active boolean not null default true,
  created_at timestamptz not null default now()
);

create table candidates (
  id uuid primary key default gen_random_uuid(),
  full_name text not null,
  email text,
  phone text,
  whatsapp_available boolean,
  nationality text,
  city text,
  current_location text,
  specialization text not null default 'other',
  job_title text,
  years_of_experience numeric,
  education jsonb default '[]',
  certifications jsonb default '[]',
  skills jsonb default '[]',
  software_skills jsonb default '[]',
  languages jsonb default '[]',
  previous_companies jsonb default '[]',
  projects jsonb default '[]',
  expected_salary_amount numeric,
  expected_salary_currency text,
  notice_period text,
  cv_summary text,
  strengths jsonb default '[]',
  weaknesses jsonb default '[]',
  recommended_roles jsonb default '[]',
  confidence_score numeric,
  missing_information jsonb default '[]',
  current_status candidate_status not null default 'new',
  first_seen_at timestamptz not null default now(),
  last_updated_at timestamptz not null default now()
);
create unique index idx_candidates_email on candidates (lower(email)) where email is not null;
create unique index idx_candidates_phone on candidates (phone) where phone is not null;
create index idx_candidates_specialization on candidates (specialization);
create index idx_candidates_status on candidates (current_status);
create index idx_candidates_city on candidates (city);
create index idx_candidates_experience on candidates (years_of_experience);

create table email_logs (
  id uuid primary key default gen_random_uuid(),
  gmail_message_id text unique not null,
  sender_email text,
  subject text,
  received_at timestamptz,
  attachments_count int default 0,
  processing_status email_processing_status not null default 'pending',
  failure_reason text,
  processed_at timestamptz,
  created_at timestamptz not null default now()
);
create index idx_email_logs_status on email_logs (processing_status);

create table resumes (
  id uuid primary key default gen_random_uuid(),
  candidate_id uuid not null references candidates(id) on delete cascade,
  file_url text,
  file_name text,
  file_type text,
  file_hash text unique not null,
  raw_text text,
  extracted_json jsonb,
  source_email_id uuid references email_logs(id),
  received_date timestamptz not null default now(),
  is_latest boolean not null default true,
  ocr_used boolean not null default false
);
create index idx_resumes_candidate on resumes (candidate_id);

create table jobs (
  id uuid primary key default gen_random_uuid(),
  job_title text not null,
  department text,
  required_specialization text not null,
  minimum_years_experience numeric default 0,
  location text,
  salary_min numeric,
  salary_max numeric,
  salary_currency text default 'SAR',
  status job_status not null default 'open',
  created_by uuid references users(id),
  created_at timestamptz not null default now(),
  closed_at timestamptz
);
create index idx_jobs_status on jobs (status);

create table job_requirements (
  id uuid primary key default gen_random_uuid(),
  job_id uuid not null references jobs(id) on delete cascade,
  type requirement_type not null,
  value text not null,
  level text,
  weight_override numeric,
  created_at timestamptz not null default now()
);
create index idx_job_requirements_job on job_requirements (job_id, type);

create table candidate_job_matches (
  id uuid primary key default gen_random_uuid(),
  candidate_id uuid not null references candidates(id) on delete cascade,
  job_id uuid not null references jobs(id) on delete cascade,
  resume_id uuid references resumes(id),
  total_score numeric not null,
  score_breakdown jsonb not null default '{}',
  match_reasons jsonb not null default '[]',
  exclusion_reasons jsonb not null default '[]',
  hard_filter_failed boolean not null default false,
  explanation_ar text,
  computed_at timestamptz not null default now(),
  unique (candidate_id, job_id)
);
create index idx_matches_job_score on candidate_job_matches (job_id, total_score desc);

create table processing_logs (
  id uuid primary key default gen_random_uuid(),
  email_log_id uuid references email_logs(id) on delete cascade,
  resume_id uuid references resumes(id) on delete set null,
  step processing_step not null,
  status text not null check (status in ('success','failed','skipped')),
  error_message text,
  duration_ms int,
  created_at timestamptz not null default now()
);
create index idx_processing_logs_email on processing_logs (email_log_id);

create table tags (
  id uuid primary key default gen_random_uuid(),
  name text unique not null,
  color text default '#888888'
);

create table candidate_tags (
  candidate_id uuid not null references candidates(id) on delete cascade,
  tag_id uuid not null references tags(id) on delete cascade,
  added_by uuid references users(id),
  added_at timestamptz not null default now(),
  primary key (candidate_id, tag_id)
);

create table candidate_status_history (
  id uuid primary key default gen_random_uuid(),
  candidate_id uuid not null references candidates(id) on delete cascade,
  old_status candidate_status,
  new_status candidate_status not null,
  changed_by uuid references users(id),
  note text,
  changed_at timestamptz not null default now()
);
create index idx_status_history_candidate on candidate_status_history (candidate_id);

create or replace function log_candidate_status_change()
returns trigger language plpgsql as $$
begin
  if new.current_status is distinct from old.current_status then
    insert into candidate_status_history (candidate_id, old_status, new_status)
    values (new.id, old.current_status, new.current_status);
    new.last_updated_at = now();
  end if;
  return new;
end $$;

create trigger trg_candidate_status
  before update on candidates
  for each row execute function log_candidate_status_change();

insert into jobs (job_title, department, required_specialization, minimum_years_experience, location)
values ('محاسب عام', 'المالية', 'accounting', 3, 'الرياض');

insert into job_requirements (job_id, type, value)
select id, 'required_skill', s from jobs, unnest(array['Excel','القيود اليومية','التسويات البنكية']) s
where job_title = 'محاسب عام';

insert into job_requirements (job_id, type, value, level)
select id, 'language', 'العربية', 'fluent' from jobs where job_title = 'محاسب عام';
