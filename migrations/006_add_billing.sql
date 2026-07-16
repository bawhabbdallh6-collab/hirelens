-- HireLens Billing migration 006: Moyasar hosted-invoice subscriptions.
-- REVIEW ONLY. Apply with the ordered runbook after 001-005; this repository
-- never applies it automatically.
-- Safe properties: additive, transactional, no secret material, no card data
-- columns, RLS enabled before any grant, payment state transitions happen only
-- inside a service-role RPC (never through a user JWT).

begin;

do $$
begin
  if current_setting('server_version_num')::integer < 150000 then
    raise exception using errcode = '0A000',
      message = 'POSTGRESQL_15_OR_NEWER_REQUIRED';
  end if;
end;
$$;

-- Billing depends on the tenant foundation (001) and its RLS helpers (004).
do $$
begin
  if to_regclass('public.organizations') is null
     or to_regprocedure('public.is_organization_member(uuid)') is null
     or to_regprocedure('public.has_organization_role(uuid, text[])') is null
     or to_regprocedure('public.hirelens_has_aal2()') is null
     or to_regprocedure('public.hirelens_set_updated_at()') is null then
    raise exception using errcode = '55000',
      message = 'TENANT_MIGRATIONS_001_TO_004_REQUIRED_FIRST';
  end if;
end;
$$;

-- ============================================================
-- 1) billing_plans — كتالوج الباقات (الأسعار بالهللات، أعداد صحيحة فقط)
-- ============================================================
create table if not exists public.billing_plans (
  id uuid primary key default gen_random_uuid(),
  code text not null constraint billing_plans_code_key unique
    constraint billing_plans_code_format_check
    check (code = lower(code) and code ~ '^[a-z0-9_]{2,40}$'),
  name_ar text not null
    constraint billing_plans_name_ar_not_blank check (length(btrim(name_ar)) between 2 and 120),
  name_en text not null
    constraint billing_plans_name_en_not_blank check (length(btrim(name_en)) between 2 and 120),
  -- null = باقة غير قابلة للدفع الذاتي (Enterprise: تواصل مع المبيعات)
  price_halalas integer
    constraint billing_plans_price_positive_check
    check (price_halalas is null or price_halalas > 0),
  currency text not null default 'SAR'
    constraint billing_plans_currency_check check (currency = 'SAR'),
  billing_interval text not null default 'monthly'
    constraint billing_plans_interval_check
    check (billing_interval in ('monthly', 'yearly')),
  cv_limit integer
    constraint billing_plans_cv_limit_check check (cv_limit is null or cv_limit > 0),
  user_limit integer
    constraint billing_plans_user_limit_check check (user_limit is null or user_limit > 0),
  is_active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists hirelens_billing_plans_set_updated_at on public.billing_plans;
create trigger hirelens_billing_plans_set_updated_at
  before update on public.billing_plans
  for each row execute function public.hirelens_set_updated_at();

-- ============================================================
-- 2) organization_subscriptions — اشتراك حالي واحد لكل مؤسسة
-- ============================================================
create table if not exists public.organization_subscriptions (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    constraint organization_subscriptions_organization_id_key unique
    references public.organizations(id) on delete restrict,
  plan_id uuid not null references public.billing_plans(id) on delete restrict,
  status text not null default 'trialing'
    constraint organization_subscriptions_status_check
    check (status in ('trialing', 'active', 'past_due', 'suspended', 'canceled')),
  starts_at timestamptz not null default now(),
  current_period_start timestamptz,
  current_period_end timestamptz,
  grace_period_ends_at timestamptz,
  canceled_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint organization_subscriptions_period_check
    check (current_period_end is null or current_period_start is null
           or current_period_end > current_period_start)
);

create index if not exists organization_subscriptions_plan_id_idx
  on public.organization_subscriptions (plan_id);
create index if not exists organization_subscriptions_status_idx
  on public.organization_subscriptions (status);

drop trigger if exists hirelens_organization_subscriptions_set_updated_at
  on public.organization_subscriptions;
create trigger hirelens_organization_subscriptions_set_updated_at
  before update on public.organization_subscriptions
  for each row execute function public.hirelens_set_updated_at();

-- ============================================================
-- 3) billing_invoices — فواتير Hosted Invoice (لا PAN، لا CVV، لا Tokens)
-- ============================================================
create table if not exists public.billing_invoices (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    references public.organizations(id) on delete restrict,
  subscription_id uuid
    references public.organization_subscriptions(id) on delete set null,
  provider text not null default 'moyasar'
    constraint billing_invoices_provider_check check (provider = 'moyasar'),
  provider_invoice_id text not null
    constraint billing_invoices_provider_invoice_id_format_check
    check (length(btrim(provider_invoice_id)) between 8 and 120),
  amount_halalas integer not null
    constraint billing_invoices_amount_positive_check check (amount_halalas > 0),
  currency text not null default 'SAR'
    constraint billing_invoices_currency_check check (currency = 'SAR'),
  status text not null default 'initiated'
    constraint billing_invoices_status_check
    check (status in ('initiated', 'paid', 'failed', 'expired', 'canceled', 'refunded')),
  hosted_payment_url text
    constraint billing_invoices_hosted_url_https_check
    check (hosted_payment_url is null or hosted_payment_url like 'https://%'),
  description text
    constraint billing_invoices_description_length_check
    check (description is null or length(description) <= 400),
  expires_at timestamptz,
  paid_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint billing_invoices_provider_invoice_key
    unique (provider, provider_invoice_id)
);

create index if not exists billing_invoices_organization_id_idx
  on public.billing_invoices (organization_id, created_at desc);
create index if not exists billing_invoices_subscription_id_idx
  on public.billing_invoices (subscription_id);
create index if not exists billing_invoices_open_status_idx
  on public.billing_invoices (organization_id, status)
  where status = 'initiated';

drop trigger if exists hirelens_billing_invoices_set_updated_at on public.billing_invoices;
create trigger hirelens_billing_invoices_set_updated_at
  before update on public.billing_invoices
  for each row execute function public.hirelens_set_updated_at();

-- ============================================================
-- 4) payment_transactions — أثر الدفع (آخر 4 أرقام فقط إن وُجدت)
-- ============================================================
create table if not exists public.payment_transactions (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    references public.organizations(id) on delete restrict,
  invoice_id uuid not null
    references public.billing_invoices(id) on delete restrict,
  provider_payment_id text not null
    constraint payment_transactions_provider_payment_id_key unique
    constraint payment_transactions_provider_payment_id_format_check
    check (length(btrim(provider_payment_id)) between 8 and 120),
  status text not null
    constraint payment_transactions_status_check
    check (status in ('paid', 'failed', 'refunded', 'voided')),
  amount_halalas integer not null
    constraint payment_transactions_amount_positive_check check (amount_halalas > 0),
  currency text not null default 'SAR'
    constraint payment_transactions_currency_check check (currency = 'SAR'),
  payment_method text
    constraint payment_transactions_method_length_check
    check (payment_method is null or length(payment_method) <= 40),
  card_network text,
  card_last_four text
    constraint payment_transactions_card_last_four_check
    check (card_last_four is null or card_last_four ~ '^[0-9]{4}$'),
  paid_at timestamptz,
  raw_payload_hash text
    constraint payment_transactions_payload_hash_check
    check (raw_payload_hash is null or raw_payload_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now()
);

create index if not exists payment_transactions_organization_id_idx
  on public.payment_transactions (organization_id, created_at desc);
create index if not exists payment_transactions_invoice_id_idx
  on public.payment_transactions (invoice_id);

-- ============================================================
-- 5) payment_webhook_events — سجل تكرار مزوّد الدفع (Service فقط)
-- ============================================================
create table if not exists public.payment_webhook_events (
  id uuid primary key default gen_random_uuid(),
  provider text not null default 'moyasar'
    constraint payment_webhook_events_provider_check check (provider = 'moyasar'),
  provider_event_key text not null
    constraint payment_webhook_events_key_format_check
    check (length(btrim(provider_event_key)) between 8 and 200),
  payload_hash text
    constraint payment_webhook_events_payload_hash_check
    check (payload_hash is null or payload_hash ~ '^[0-9a-f]{64}$'),
  status text not null default 'received'
    constraint payment_webhook_events_status_check
    check (status in ('received', 'processed', 'rejected', 'failed')),
  error_code text
    constraint payment_webhook_events_error_code_check
    check (error_code is null or error_code ~ '^[A-Z0-9_]{2,64}$'),
  received_at timestamptz not null default now(),
  processed_at timestamptz,
  constraint payment_webhook_events_provider_event_key
    unique (provider, provider_event_key)
);

-- ============================================================
-- 6) RLS — تفعيل قبل أي grant. لا سياسة كتابة للمستخدمين إطلاقًا:
--    كل انتقالات حالة الدفع تمر حصريًا عبر RPC الخدمة أدناه.
-- ============================================================
alter table public.billing_plans enable row level security;
alter table public.organization_subscriptions enable row level security;
alter table public.billing_invoices enable row level security;
alter table public.payment_transactions enable row level security;
alter table public.payment_webhook_events enable row level security;

revoke all on table public.billing_plans from public, anon;
revoke all on table public.organization_subscriptions from public, anon;
revoke all on table public.billing_invoices from public, anon;
revoke all on table public.payment_transactions from public, anon;
revoke all on table public.payment_webhook_events from public, anon;

-- المستخدمون: SELECT فقط (تحدده السياسات) — لا insert/update/delete نهائيًا.
revoke all on table public.billing_plans from authenticated;
grant select on table public.billing_plans to authenticated;
revoke all on table public.organization_subscriptions from authenticated;
grant select on table public.organization_subscriptions to authenticated;
revoke all on table public.billing_invoices from authenticated;
grant select on table public.billing_invoices to authenticated;
revoke all on table public.payment_transactions from authenticated;
grant select on table public.payment_transactions to authenticated;
-- سجل أحداث المزوّد للخدمة فقط: لا grant ولا سياسات للمستخدمين.
revoke all on table public.payment_webhook_events from authenticated;

drop policy if exists billing_plans_select on public.billing_plans;
create policy billing_plans_select on public.billing_plans
  for select to authenticated
  using (is_active);

-- كل أعضاء المؤسسة يرون حالة اشتراك مؤسستهم (لعرض الحدود والحالة).
drop policy if exists organization_subscriptions_select on public.organization_subscriptions;
create policy organization_subscriptions_select on public.organization_subscriptions
  for select to authenticated
  using (public.is_organization_member(organization_id));

-- الفواتير والحركات المالية: Owner/Admin فقط داخل المؤسسة نفسها.
drop policy if exists billing_invoices_select on public.billing_invoices;
create policy billing_invoices_select on public.billing_invoices
  for select to authenticated
  using (public.has_organization_role(
    organization_id, array['owner', 'admin']));

drop policy if exists payment_transactions_select on public.payment_transactions;
create policy payment_transactions_select on public.payment_transactions
  for select to authenticated
  using (public.has_organization_role(
    organization_id, array['owner', 'admin']));

-- نفس سياسة AAL2 المقيدة المطبقة على جداول المستأجر في 004.
do $$
declare
  table_name text;
begin
  foreach table_name in array array[
    'billing_plans', 'organization_subscriptions',
    'billing_invoices', 'payment_transactions'
  ] loop
    execute format(
      'drop policy if exists billing_require_aal2 on public.%I', table_name);
    execute format(
      'create policy billing_require_aal2 on public.%I as restrictive for all '
      'to authenticated using (public.hirelens_has_aal2()) '
      'with check (public.hirelens_has_aal2())', table_name);
  end loop;
end;
$$;

-- ============================================================
-- 7) RPC ذرّي idempotent لتطبيق فاتورة مدفوعة — Service Role فقط.
--    المدخلات تأتي من Backend موثوق «بعد» جلب الفاتورة من Moyasar
--    بالمفتاح السري والتحقق منها. المؤسسة تُقرأ من السجل الداخلي
--    (billing_invoices) وليس من أي payload خارجي.
-- ============================================================
create or replace function public.hirelens_apply_paid_invoice(
  p_provider_invoice_id text,
  p_provider_payment_id text,
  p_verified_amount_halalas integer,
  p_verified_currency text,
  p_payment_method text default null,
  p_card_network text default null,
  p_card_last_four text default null,
  p_paid_at timestamptz default null,
  p_raw_payload_hash text default null,
  p_event_key text default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  invoice public.billing_invoices%rowtype;
  plan public.billing_plans%rowtype;
  subscription public.organization_subscriptions%rowtype;
  period_start timestamptz;
  period_end timestamptz;
  event_id uuid;
begin
  if p_provider_invoice_id is null or length(btrim(p_provider_invoice_id)) < 8 then
    raise exception using errcode = '22023', message = 'PROVIDER_INVOICE_ID_INVALID';
  end if;
  if p_provider_payment_id is null or length(btrim(p_provider_payment_id)) < 8 then
    raise exception using errcode = '22023', message = 'PROVIDER_PAYMENT_ID_INVALID';
  end if;

  -- تكرار الأحداث: مفتاح الحدث يُسجَّل مرة واحدة فقط.
  if p_event_key is not null then
    insert into public.payment_webhook_events
      (provider, provider_event_key, payload_hash, status)
    values ('moyasar', p_event_key, p_raw_payload_hash, 'received')
    on conflict (provider, provider_event_key) do nothing
    returning id into event_id;
    if event_id is null then
      return jsonb_build_object('status', 'duplicate_event');
    end if;
  end if;

  select * into invoice
  from public.billing_invoices
  where provider = 'moyasar'
    and provider_invoice_id = p_provider_invoice_id
  for update;

  if invoice.id is null then
    if event_id is not null then
      update public.payment_webhook_events
        set status = 'rejected', error_code = 'UNKNOWN_PROVIDER_INVOICE',
            processed_at = now()
        where id = event_id;
    end if;
    return jsonb_build_object(
      'status', 'rejected', 'error_code', 'UNKNOWN_PROVIDER_INVOICE');
  end if;

  -- إعادة التحقق داخل المعاملة: القيم الموثقة من Moyasar تُطابق سجلنا الداخلي.
  if p_verified_amount_halalas is distinct from invoice.amount_halalas
     or upper(coalesce(p_verified_currency, '')) is distinct from invoice.currency then
    if event_id is not null then
      update public.payment_webhook_events
        set status = 'rejected', error_code = 'INVOICE_VERIFICATION_MISMATCH',
            processed_at = now()
        where id = event_id;
    end if;
    return jsonb_build_object(
      'status', 'rejected', 'error_code', 'INVOICE_VERIFICATION_MISMATCH');
  end if;

  -- Idempotency على مستوى الفاتورة: الدفع يُطبَّق مرة واحدة فقط.
  if invoice.status = 'paid' then
    if event_id is not null then
      update public.payment_webhook_events
        set status = 'processed', processed_at = now()
        where id = event_id;
    end if;
    return jsonb_build_object(
      'status', 'already_processed',
      'organization_id', invoice.organization_id);
  end if;

  if invoice.status <> 'initiated' then
    if event_id is not null then
      update public.payment_webhook_events
        set status = 'rejected', error_code = 'INVOICE_STATE_INVALID',
            processed_at = now()
        where id = event_id;
    end if;
    return jsonb_build_object(
      'status', 'rejected', 'error_code', 'INVOICE_STATE_INVALID');
  end if;

  update public.billing_invoices
    set status = 'paid', paid_at = coalesce(p_paid_at, now())
    where id = invoice.id and status = 'initiated';

  insert into public.payment_transactions
    (organization_id, invoice_id, provider_payment_id, status,
     amount_halalas, currency, payment_method, card_network,
     card_last_four, paid_at, raw_payload_hash)
  values
    (invoice.organization_id, invoice.id, btrim(p_provider_payment_id), 'paid',
     invoice.amount_halalas, invoice.currency,
     nullif(btrim(coalesce(p_payment_method, '')), ''),
     nullif(btrim(coalesce(p_card_network, '')), ''),
     nullif(btrim(coalesce(p_card_last_four, '')), ''),
     coalesce(p_paid_at, now()), p_raw_payload_hash)
  on conflict (provider_payment_id) do nothing;

  -- تمديد الاشتراك: من نهاية الفترة الحالية إن كانت مستقبلية، وإلا من الآن.
  select * into subscription
  from public.organization_subscriptions
  where organization_id = invoice.organization_id
  for update;

  select * into plan from public.billing_plans
  where id = coalesce(subscription.plan_id,
                      (select s.plan_id from public.organization_subscriptions s
                       where s.id = invoice.subscription_id));

  period_start := case
    when subscription.id is not null
         and subscription.status = 'active'
         and subscription.current_period_end is not null
         and subscription.current_period_end > now()
      then subscription.current_period_end
    else now()
  end;
  period_end := period_start + case
    when plan.billing_interval = 'yearly' then interval '1 year'
    else interval '1 month'
  end;

  if subscription.id is null then
    raise exception using errcode = '23503',
      message = 'SUBSCRIPTION_ROW_REQUIRED_BEFORE_PAYMENT';
  end if;

  update public.organization_subscriptions
    set status = 'active',
        current_period_start = period_start,
        current_period_end = period_end,
        grace_period_ends_at = null,
        canceled_at = null
    where id = subscription.id;

  if event_id is not null then
    update public.payment_webhook_events
      set status = 'processed', processed_at = now()
      where id = event_id;
  end if;

  return jsonb_build_object(
    'status', 'applied',
    'organization_id', invoice.organization_id,
    'invoice_id', invoice.id,
    'period_end', period_end);
end;
$$;

-- Service Role فقط — المستخدمون لا يمكنهم تفعيل اشتراك عبر هذا المسار.
revoke all on function public.hirelens_apply_paid_invoice(
  text, text, integer, text, text, text, text, timestamptz, text, text)
  from public, anon, authenticated;

-- ============================================================
-- 8) RPC خدمة لإنشاء/إرجاع فاتورة مفتوحة — السعر من الكتالوج حصريًا.
--    يمنع تكرار فواتير initiated غير منتهية لنفس المؤسسة والباقة، وينشئ
--    صف الاشتراك (trialing) إن لم يوجد حتى يرتبط الدفع بمؤسسة صحيحة.
-- ============================================================
create or replace function public.hirelens_open_billing_invoice(
  p_organization_id uuid,
  p_plan_code text,
  p_provider_invoice_id text,
  p_hosted_payment_url text,
  p_expires_at timestamptz default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  plan public.billing_plans%rowtype;
  subscription_id uuid;
  existing public.billing_invoices%rowtype;
  created public.billing_invoices%rowtype;
begin
  if p_organization_id is null then
    raise exception using errcode = '22023', message = 'TENANT_CONTEXT_REQUIRED';
  end if;
  if not exists (select 1 from public.organizations o
                 where o.id = p_organization_id and o.status = 'active') then
    raise exception using errcode = '22023', message = 'ORGANIZATION_NOT_ACTIVE';
  end if;

  select * into plan from public.billing_plans
  where code = lower(btrim(coalesce(p_plan_code, ''))) and is_active;
  if plan.id is null then
    raise exception using errcode = '22023', message = 'PLAN_NOT_FOUND';
  end if;
  if plan.price_halalas is null then
    raise exception using errcode = '22023', message = 'ENTERPRISE_CONTACT_SALES';
  end if;

  insert into public.organization_subscriptions (organization_id, plan_id, status)
  values (p_organization_id, plan.id, 'trialing')
  on conflict (organization_id) do update set plan_id = excluded.plan_id
    where public.organization_subscriptions.status in ('trialing', 'canceled', 'suspended', 'past_due')
  returning id into subscription_id;
  if subscription_id is null then
    select s.id into subscription_id from public.organization_subscriptions s
    where s.organization_id = p_organization_id;
  end if;

  -- Idempotency: فاتورة مفتوحة غير منتهية لنفس المؤسسة/الباقة تُعاد كما هي.
  select * into existing from public.billing_invoices
  where organization_id = p_organization_id
    and status = 'initiated'
    and amount_halalas = plan.price_halalas
    and (expires_at is null or expires_at > now())
  order by created_at desc limit 1
  for update;
  if existing.id is not null then
    return jsonb_build_object(
      'status', 'existing',
      'invoice_id', existing.id,
      'provider_invoice_id', existing.provider_invoice_id,
      'hosted_payment_url', existing.hosted_payment_url,
      'amount_halalas', existing.amount_halalas,
      'currency', existing.currency);
  end if;

  if p_provider_invoice_id is null or length(btrim(p_provider_invoice_id)) < 8
     or p_hosted_payment_url is null
     or p_hosted_payment_url not like 'https://%' then
    raise exception using errcode = '22023', message = 'PROVIDER_INVOICE_REQUIRED';
  end if;

  insert into public.billing_invoices
    (organization_id, subscription_id, provider, provider_invoice_id,
     amount_halalas, currency, status, hosted_payment_url, description, expires_at)
  values
    (p_organization_id, subscription_id, 'moyasar', btrim(p_provider_invoice_id),
     plan.price_halalas, plan.currency, 'initiated',
     p_hosted_payment_url,
     'HireLens ' || plan.name_en || ' (' || plan.billing_interval || ')',
     p_expires_at)
  returning * into created;

  return jsonb_build_object(
    'status', 'created',
    'invoice_id', created.id,
    'provider_invoice_id', created.provider_invoice_id,
    'hosted_payment_url', created.hosted_payment_url,
    'amount_halalas', created.amount_halalas,
    'currency', created.currency);
end;
$$;

revoke all on function public.hirelens_open_billing_invoice(
  uuid, text, text, text, timestamptz)
  from public, anon, authenticated;

-- ============================================================
-- 9) بذور الباقات — أسعار الموقع الحالية بالهللات (تُعدَّل من لوحة الخدمة فقط)
-- ============================================================
insert into public.billing_plans
  (code, name_ar, name_en, price_halalas, currency, billing_interval,
   cv_limit, user_limit, is_active)
values
  ('starter', 'الأساسي', 'Starter', 120000, 'SAR', 'monthly', 200, 2, true),
  ('business', 'الأعمال', 'Business', 250000, 'SAR', 'monthly', 1000, 5, true),
  ('enterprise', 'المؤسسات', 'Enterprise', null, 'SAR', 'monthly', null, null, true)
on conflict (code) do nothing;

commit;
