-- ============================================================
-- HireLens — Security Hardening
-- آمن لإعادة التشغيل أي عدد من المرات · بدون DROP · بدون تغيير منطق
-- ينفَّذ في: Supabase → SQL Editor → Run
--
-- ماذا يفعل:
--   1) يفعّل RLS على الجداول المكشوفة (إن وُجدت) بدون أي Policies
--      → النتيجة: مفتاح anon/authenticated لا يستطيع قراءة أو كتابة شيء،
--        بينما service_role (الذي يستخدمه النظام) يتجاوز RLS ويعمل طبيعيًا.
--   2) يثبّت search_path للدوال المعلَّمة بـ "Function Search Path Mutable"
--      بدون إعادة كتابة منطقها (ALTER فقط).
-- ============================================================

-- ============ 1) تفعيل RLS (فحص وجود لكل جدول — لا يفشل إن غاب) ============
do $$
declare
  t text;
begin
  foreach t in array array[
    -- الجداول التي ظهرت في الـ Errors (ليست من مخطط HireLens — غالبًا بقايا سابقة):
    'applicants', 'applications', 'system_config',
    -- جداول HireLens الأساسية (تحصين وقائي بنفس المبدأ):
    'users', 'candidates', 'email_logs', 'resumes', 'jobs',
    'job_requirements', 'candidate_job_matches', 'processing_logs',
    'tags', 'candidate_tags', 'candidate_status_history'
  ]
  loop
    if exists (select 1 from pg_tables
               where schemaname = 'public' and tablename = t) then
      execute format('alter table public.%I enable row level security', t);
      raise notice 'RLS مفعّل على: public.%', t;
    else
      raise notice 'جدول غير موجود — تخطٍّ: public.%', t;
    end if;
  end loop;
end $$;

-- ملاحظة مقصودة: لا نضيف أي CREATE POLICY.
-- RLS مفعّل بلا Policies = رفض كامل لأي وصول عبر anon/authenticated.
-- service_role يحمل صلاحية BYPASSRLS فلا يتأثر إطلاقًا.

-- ============ 2) تثبيت search_path للدوال ============
-- ALTER FUNCTION لا يغيّر جسم الدالة ولا منطقها — فقط يثبّت بيئة التنفيذ
-- فيغلق ثغرة انتحال الجداول عبر search_path.
do $$
declare
  f record;
begin
  for f in
    select p.oid::regprocedure as sig
    from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and p.proname in (
        'set_updated_at',
        'update_updated_at',
        'log_candidate_status_change'
      )
  loop
    execute format('alter function %s set search_path = public', f.sig);
    raise notice 'search_path ثُبّت على: %', f.sig;
  end loop;
end $$;

-- ============ 3) تقرير تحقق فوري (اختياري للقراءة بعد التنفيذ) ============
-- حالة RLS على كل جداول public:
select tablename,
       case when rowsecurity then 'RLS ✅' else 'RLS ❌ (مكشوف)' end as rls_status
from pg_tables
where schemaname = 'public'
order by rowsecurity, tablename;

-- الدوال التي ما زال search_path فيها غير مثبت:
select p.proname as function_name,
       coalesce(array_to_string(p.proconfig, ', '), '⚠️ search_path غير مثبت') as config
from pg_proc p
join pg_namespace n on n.oid = p.pronamespace
where n.nspname = 'public'
order by (p.proconfig is null) desc, p.proname;

-- ============ 4) تحقق من خصوصية bucket السير الذاتية (cvs) ============
-- يجب أن تكون public = false. إن ظهر true أو لم يظهر صف على الإطلاق (bucket غير موجود)
-- فهذا خطر حرج — راجعه فورًا من Supabase → Storage.
select id, name, public
from storage.buckets
where id = 'cvs';
