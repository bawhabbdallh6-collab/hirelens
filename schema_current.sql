-- ============================================================
-- HireLens — Schema المرجعي الحالي (لقاعدة بيانات جديدة فارغة)
--
-- الطريقة: مشروع Supabase جديد → SQL Editor → الصق الملف كاملًا → Run
-- ثم أنشئ Storage bucket باسم (cvs) واجعله Private (خطوة يدوية — انظر النهاية).
--
-- هذا الملف يجمع الحالة الحالية الكاملة: schema الأساسي + كل migrations
-- (skipped, cv_filter/file_security, jobs.description/maximum_years_experience,
--  public.profiles مع RLS وسياساته وtriggers) + تحصينات security_hardening
-- المناسبة لقاعدة جديدة (RLS على كل الجداول + تثبيت search_path).
--
-- بلا DROP، بلا بيانات تجريبية، بلا مستخدمين، بلا مفاتيح أو روابط.
-- للقواعد الموجودة مسبقًا: لا تستخدم هذا الملف — راجع MIGRATIONS-GUIDE.md.
-- ============================================================

-- ---------- ENUMS ----------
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

-- ---------- USERS (جدول legacy معلوماتي — RBAC الفعلي عبر public.profiles أدناه) ----------
create table users (
  id uuid primary key default gen_random_uuid(),
  full_name text not null,
  email text unique not null,
  role text not null default 'recruiter' check (role in ('admin','recruiter','viewer')),
  is_active boolean not null default true,
  created_at timestamptz not null default now()
);

-- ---------- CANDIDATES ----------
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

-- ---------- EMAIL LOGS ----------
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

-- ---------- RESUMES ----------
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

-- ---------- JOBS (تشمل الحقول الاختيارية من migrations) ----------
create table jobs (
  id uuid primary key default gen_random_uuid(),
  job_title text not null,
  department text,
  required_specialization text not null,
  minimum_years_experience numeric default 0,
  maximum_years_experience numeric,
  location text,
  salary_min numeric,
  salary_max numeric,
  salary_currency text default 'SAR',
  status job_status not null default 'open',
  description text,
  created_by uuid references users(id),
  created_at timestamptz not null default now(),
  closed_at timestamptz
);
create index idx_jobs_status on jobs (status);

-- ---------- JOB REQUIREMENTS ----------
create table job_requirements (
  id uuid primary key default gen_random_uuid(),
  job_id uuid not null references jobs(id) on delete cascade,
  type requirement_type not null,
  value text not null,
  level text,                -- لمستوى اللغة: native/fluent/intermediate/basic
  weight_override numeric,   -- اختياري لتعديل وزن شرط معين
  created_at timestamptz not null default now()
);
create index idx_job_requirements_job on job_requirements (job_id, type);

-- ---------- CANDIDATE-JOB MATCHES ----------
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

-- ---------- PROCESSING LOGS ----------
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

-- ---------- TAGS ----------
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

-- ---------- STATUS HISTORY ----------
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

-- ---------- TRIGGER: تسجيل تغيير حالة المرشح (search_path مثبت من البداية) ----------
create or replace function log_candidate_status_change()
returns trigger
language plpgsql
set search_path = public
as $$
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

-- ============================================================
-- PROFILES — هوية Supabase Auth + الدور (مصدر RBAC الفعلي للتطبيق)
-- (مطابق لمحتوى migrations/add_auth_profiles.sql)
-- ============================================================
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

-- دفاع في العمق: المستخدم المصادق يقرأ صفه فقط، ولا يملك أي كتابة —
-- فلا يستطيع تغيير role أو is_active لنفسه إطلاقًا.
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
    -- لا نمنع إنشاء مستخدم Auth؛ التطبيق يعرض حالة profile_missing الآمنة.
    raise warning 'HIRELENS_PROFILE_CREATE_FAILED sqlstate=%', sqlstate;
    return new;
end;
$$;

revoke all on function public.hirelens_handle_new_auth_user()
  from public, anon, authenticated;

create trigger hirelens_on_auth_user_created
after insert on auth.users
for each row execute function public.hirelens_handle_new_auth_user();

-- backfill آمن لأي مستخدمي Auth موجودين (قاعدة جديدة = صفر صفوف عادةً).
-- الأدوار المرتفعة تُمنح يدويًا من المسؤول لاحقًا — أبدًا ليس من metadata.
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
  'Supabase Auth profiles; the effective RBAC source for the HireLens dashboard.';

-- ============================================================
-- تحصين RLS على جداول التشغيل (مكافئ security_hardening لقاعدة جديدة)
-- RLS مفعّل بلا Policies = رفض كامل لـ anon/authenticated؛
-- service_role (طبقة الخادم في storage.py) يتجاوز RLS ويعمل طبيعيًا.
-- ============================================================
alter table users enable row level security;
alter table candidates enable row level security;
alter table email_logs enable row level security;
alter table resumes enable row level security;
alter table jobs enable row level security;
alter table job_requirements enable row level security;
alter table candidate_job_matches enable row level security;
alter table processing_logs enable row level security;
alter table tags enable row level security;
alter table candidate_tags enable row level security;
alter table candidate_status_history enable row level security;

-- ---------- STORAGE BUCKET (خطوة يدوية) ----------
-- أنشئ bucket اسمه (cvs) من واجهة Supabase → Storage → New bucket
-- واجعله Private (ليس Public) لحماية بيانات المتقدمين.

-- ---------- تحقق فوري بعد التنفيذ (قراءة فقط) ----------
select tablename,
       case when rowsecurity then 'RLS OK' else 'RLS MISSING' end as rls_status
from pg_tables
where schemaname = 'public'
order by rowsecurity, tablename;

select id, name, public
from storage.buckets
where id = 'cvs';
