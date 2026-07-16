-- HireLens Worker Automation migration 008: scheduled dispatch + reconciliation.
-- REVIEW ONLY. Apply with the ordered runbook after 007; this repository never
-- applies it automatically.
--
-- What this adds (the missing automation layer):
--   1) hirelens_reconcile_onboarding_jobs(): idempotent self-healing —
--      paid onboarding without a provisioning_job, stale processing locks,
--      stuck 'sending' notifications, stale sync-job locks.
--   2) hirelens_integration_sync_material(): lease-bound refresh-token read
--      from Vault for a CLAIMED sync job only (service_role only).
--   3) pg_cron schedules: minutely HTTP dispatch to the onboarding-dispatcher
--      Edge Function via pg_net (URL + worker secret read from Vault at run
--      time — never inlined here), plus a 5-minute SQL-only reconciliation.
--
-- Fail-closed: this migration aborts unless pg_cron, pg_net and the two Vault
-- entries exist, so a half-configured environment cannot silently skip the
-- automation it claims to have.

begin;

do $$
begin
  if to_regclass('public.provisioning_jobs') is null
     or to_regclass('public.notification_outbox') is null
     or to_regclass('public.integration_sync_jobs') is null
     or to_regprocedure(
          'public.hirelens_prepare_customer_provisioning(uuid)') is null then
    raise exception using errcode = '55000',
      message = 'MIGRATION_007_REQUIRED_FIRST';
  end if;
  if not exists (select 1 from pg_extension where extname = 'pg_cron') then
    raise exception using errcode = '55000',
      message = 'PG_CRON_EXTENSION_REQUIRED';
  end if;
  if not exists (select 1 from pg_extension where extname = 'pg_net') then
    raise exception using errcode = '55000',
      message = 'PG_NET_EXTENSION_REQUIRED';
  end if;
  -- عنوان الـ dispatcher وسر العامل يوضعان في Vault يدويًا قبل التطبيق:
  --   select vault.create_secret('<https://PROJECT.supabase.co/functions/v1/onboarding-dispatcher>',
  --                              'hirelens/dispatch/url');
  --   select vault.create_secret('<ONBOARDING_WORKER_SECRET نفسه>',
  --                              'hirelens/dispatch/secret');
  if not exists (select 1 from vault.secrets where name = 'hirelens/dispatch/url')
     or not exists (select 1 from vault.secrets where name = 'hirelens/dispatch/secret') then
    raise exception using errcode = '55000',
      message = 'DISPATCH_VAULT_SECRETS_REQUIRED';
  end if;
end;
$$;

-- ============================================================
-- 1) المصالحة الذاتية — idempotent بالكامل، Service فقط.
--    كل تصحيح يعيد الصف إلى الحالة الصحيحة دون تكرار عمل منجز.
-- ============================================================
create or replace function public.hirelens_reconcile_onboarding_jobs(
  p_stale_lock_minutes integer default 10,
  p_sending_lock_minutes integer default 15,
  p_missing_jobs_limit integer default 20
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  missing record;
  prepared_count integer := 0;
  released_provisioning integer := 0;
  released_notifications integer := 0;
  released_sync integer := 0;
  lock_ttl interval;
  sending_ttl interval;
begin
  lock_ttl := make_interval(
    mins => greatest(2, least(coalesce(p_stale_lock_minutes, 10), 120)));
  sending_ttl := make_interval(
    mins => greatest(2, least(coalesce(p_sending_lock_minutes, 15), 120)));

  -- (أ) طلب مدفوع بلا provisioning_job (ضاع callback بعد الدفع مثلًا):
  --     التحضير عبر نفس RPC الرسمي — idempotent ويرفض ما ليس مدفوعًا فعلًا.
  for missing in
    select o.id
    from public.customer_onboarding as o
    join public.billing_invoices as i on i.id = o.payment_invoice_id
    left join public.provisioning_jobs as j on j.onboarding_id = o.id
    where j.id is null
      and i.status = 'paid'
      and o.status in ('invoice_created', 'paid')
    order by o.created_at
    limit greatest(1, least(coalesce(p_missing_jobs_limit, 20), 100))
  loop
    perform public.hirelens_prepare_customer_provisioning(missing.id);
    prepared_count := prepared_count + 1;
  end loop;

  -- (ب) مهام تجهيز عالقة: قفل تجاوز مهلته → تعود queued للالتقاط فورًا.
  --     لا تُلمس المهام المكتملة أو الفاشلة نهائيًا، ولا تُكرر خطوات منجزة
  --     لأن current_step محفوظ والخطوات نفسها idempotent.
  update public.provisioning_jobs
    set status = 'queued',
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = now()
    where status = 'processing'
      and locked_at is not null
      and locked_at < now() - lock_ttl;
  get diagnostics released_provisioning = row_count;

  -- (ج) رسائل علقت sending (سقط العامل بعد الالتقاط وقبل الإكمال):
  --     تعود pending مع احترام سقف المحاولات؛ dedupe_key يمنع أي ازدواج إدراج،
  --     وworker الإرسال يمنع الإرسال المزدوج عبر lease + provider_message_id.
  update public.notification_outbox
    set status = case when attempts >= 10 then 'failed' else 'pending' end,
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = now()
    where status = 'sending'
      and locked_at is not null
      and locked_at < now() - sending_ttl;
  get diagnostics released_notifications = row_count;

  -- (د) مهام مزامنة عالقة: نفس منطق (ب).
  update public.integration_sync_jobs
    set status = 'queued',
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = now()
    where status = 'processing'
      and locked_at is not null
      and locked_at < now() - lock_ttl;
  get diagnostics released_sync = row_count;

  return jsonb_build_object(
    'status', 'ok',
    'prepared_missing_jobs', prepared_count,
    'released_provisioning_jobs', released_provisioning,
    'released_notifications', released_notifications,
    'released_sync_jobs', released_sync,
    'ran_at', now());
end;
$$;

revoke all on function public.hirelens_reconcile_onboarding_jobs(integer, integer, integer)
  from public, anon, authenticated;

-- ============================================================
-- 2) مادة المزامنة — قراءة Refresh Token من Vault لمهمة «مُلتقطة» فقط.
--    Lease-bound: لا يكفي معرف المهمة؛ يجب إثبات حيازة قفلها الحالي.
--    Service Role فقط، ولا يُسجَّل التوكن في أي حدث أو جدول عام.
-- ============================================================
create or replace function public.hirelens_integration_sync_material(
  p_job_id uuid,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.integration_sync_jobs%rowtype;
  integration public.organization_integrations%rowtype;
  refresh_value text;
  import_days integer;
begin
  if p_job_id is null or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'SYNC_LEASE_INVALID';
  end if;

  select * into job from public.integration_sync_jobs
  where id = p_job_id
  for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_MISMATCH');
  end if;

  select * into integration from public.organization_integrations
  where id = job.integration_id
    and organization_id = job.organization_id;
  if integration.id is null or integration.status <> 'connected'
     or integration.vault_secret_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INTEGRATION_NOT_CONNECTED');
  end if;
  if not public.hirelens_integration_sync_ready(integration.id) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_NOT_ALLOWED');
  end if;

  select s.decrypted_secret into refresh_value
  from vault.decrypted_secrets as s
  where s.id = integration.vault_secret_id;
  if refresh_value is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'VAULT_SECRET_MISSING');
  end if;

  select coalesce(os.historical_import_days, 30) into import_days
  from public.organization_settings as os
  where os.organization_id = job.organization_id;

  return jsonb_build_object(
    'status', 'ok',
    'organization_id', job.organization_id,
    'integration_id', integration.id,
    'provider', integration.provider,
    'provider_email', integration.provider_email,
    'historical_import_days', coalesce(import_days, 30),
    'secret_material', refresh_value);
end;
$$;

revoke all on function public.hirelens_integration_sync_material(uuid, bytea)
  from public, anon, authenticated;

-- ============================================================
-- 3) الجدولة — pg_cron. أسماء المهام ثابتة والتسجيل idempotent:
--    أي نسخة سابقة بنفس الاسم تُلغى أولًا ثم يعاد إنشاؤها.
-- ============================================================
do $$
declare
  existing_job integer;
begin
  select jobid into existing_job from cron.job
  where jobname = 'hirelens-onboarding-dispatch';
  if existing_job is not null then
    perform cron.unschedule(existing_job);
  end if;
  select jobid into existing_job from cron.job
  where jobname = 'hirelens-onboarding-reconcile';
  if existing_job is not null then
    perform cron.unschedule(existing_job);
  end if;
end;
$$;

-- كل دقيقة: نداء HTTP للمُرسل (يلتقط التجهيز + الإشعارات + المزامنة).
-- الرابط والسر يُقرآن من Vault وقت التنفيذ — لا يُخزنان في تعريف الجدولة.
select cron.schedule(
  'hirelens-onboarding-dispatch',
  '* * * * *',
  $$
  select net.http_post(
    url := (select decrypted_secret from vault.decrypted_secrets
            where name = 'hirelens/dispatch/url'),
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Authorization', 'Bearer ' || (
        select decrypted_secret from vault.decrypted_secrets
        where name = 'hirelens/dispatch/secret')),
    body := '{"source":"pg_cron"}'::jsonb,
    timeout_milliseconds := 55000);
  $$
);

-- كل 5 دقائق: مصالحة SQL خالصة (تعمل حتى لو تعطلت طبقة Edge بالكامل).
select cron.schedule(
  'hirelens-onboarding-reconcile',
  '*/5 * * * *',
  $$ select public.hirelens_reconcile_onboarding_jobs(); $$
);

commit;
