-- HireLens Onboarding migration 007: self-service customer onboarding.
-- REVIEW ONLY. Apply with the ordered runbook after 001-006; this repository
-- never applies it automatically.
-- Safe properties: additive (extends organization_integrations, no drops of
-- data), transactional, no secret material, no raw token columns, RLS enabled
-- before grants, provisioning transitions happen only via service RPCs.

begin;

do $$
begin
  if current_setting('server_version_num')::integer < 150000 then
    raise exception using errcode = '0A000',
      message = 'POSTGRESQL_15_OR_NEWER_REQUIRED';
  end if;
  if to_regclass('public.billing_invoices') is null
     or to_regclass('public.organization_integrations') is null
     or to_regprocedure('public.has_organization_role(uuid, text[])') is null
     or to_regprocedure('public.hirelens_set_updated_at()') is null
     or to_regprocedure('vault.create_secret(text,text,text)') is null then
    raise exception using errcode = '55000',
      message = 'MIGRATIONS_001_TO_006_REQUIRED_FIRST';
  end if;
end;
$$;

-- A plan controls document requirements.  The browser may submit only a plan
-- code; price, currency and limits always come from this internal catalogue.
alter table public.billing_plans
  add column if not exists requires_cr_document boolean not null default false;

-- Shared database guard for audit/outbox JSON.  It is intentionally stricter
-- than application sanitizers: PII and credential-shaped keys/values cannot be
-- persisted even when a trusted worker has a bug.
create or replace function public.hirelens_is_safe_operational_json(
  p_value jsonb,
  p_depth integer default 0
)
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
  if p_value is null or p_depth > 6 or pg_column_size(p_value) > 8192 then
    return false;
  end if;

  if jsonb_typeof(p_value) = 'object' then
    if (select count(*) from jsonb_each(p_value)) > 50 then
      return false;
    end if;
    for item in select key, value from jsonb_each(p_value) loop
      if lower(item.key) ~
         '(token|secret|password|authorization|cookie|session|refresh|access[_-]?key|api[_-]?key|card|cvv|pan|raw[_-]?payload|email|phone|mobile|full[_-]?name|address|document[_-]?path|signed[_-]?url)' then
        return false;
      end if;
      if not public.hirelens_is_safe_operational_json(item.value, p_depth + 1) then
        return false;
      end if;
    end loop;
    return true;
  elsif jsonb_typeof(p_value) = 'array' then
    if jsonb_array_length(p_value) > 50 then
      return false;
    end if;
    for item in select value from jsonb_array_elements(p_value) loop
      if not public.hirelens_is_safe_operational_json(item.value, p_depth + 1) then
        return false;
      end if;
    end loop;
    return true;
  elsif jsonb_typeof(p_value) = 'string' then
    scalar_text := p_value #>> '{}';
    if length(scalar_text) > 500
       or scalar_text ~ 'eyJ[A-Za-z0-9_-]{10,}[.][A-Za-z0-9_-]{5,}'
       or scalar_text ~ '(^|[^0-9])[0-9]{13,19}([^0-9]|$)'
       or scalar_text ~ '^[A-Za-z0-9+/_=-]{64,}$' then
      return false;
    end if;
    return true;
  end if;

  return jsonb_typeof(p_value) in ('number', 'boolean', 'null');
end;
$$;

revoke all on function public.hirelens_is_safe_operational_json(jsonb, integer)
  from public, anon, authenticated;
grant execute on function public.hirelens_is_safe_operational_json(jsonb, integer)
  to service_role;

-- ============================================================
-- 1) customer_onboarding — طلب اشتراك ذاتي (قبل وجود مؤسسة)
--    لا سعر من العميل: السعر يُقرأ دائمًا من billing_plans عبر plan_id.
-- ============================================================
create table if not exists public.customer_onboarding (
  id uuid primary key default gen_random_uuid(),
  -- مرجع عام عشوائي غير قابل للتخمين (token_urlsafe(24) = 32 حرفًا)
  public_reference text not null
    constraint customer_onboarding_public_reference_key unique
    constraint customer_onboarding_public_reference_format_check
    check (public_reference ~ '^[A-Za-z0-9_-]{32,64}$'),
  -- public_reference is an identifier, not an authenticator.  Every public
  -- status/invoice call must also prove possession of the independent token.
  status_token_hash bytea not null
    constraint customer_onboarding_status_token_hash_check
    check (octet_length(status_token_hash) = 32),
  submission_idempotency_hash bytea not null
    constraint customer_onboarding_idempotency_hash_key unique
    constraint customer_onboarding_idempotency_hash_check
    check (octet_length(submission_idempotency_hash) = 32),
  submission_payload_hash bytea not null
    constraint customer_onboarding_payload_hash_check
    check (octet_length(submission_payload_hash) = 32),
  plan_id uuid not null references public.billing_plans(id) on delete restrict,
  status text not null default 'email_verification_pending'
    constraint customer_onboarding_status_check
    check (status in (
      'email_verification_pending', 'email_verified', 'invoice_created',
      'paid', 'provisioning', 'account_created', 'waiting_integration',
      'active', 'failed', 'expired', 'canceled')),
  -- بيانات المنشأة (حدود أطوال صريحة — لا PII غير ضروري)
  legal_name_ar text not null
    constraint customer_onboarding_legal_name_ar_check
    check (length(btrim(legal_name_ar)) between 2 and 160),
  legal_name_en text
    constraint customer_onboarding_legal_name_en_check
    check (legal_name_en is null or length(btrim(legal_name_en)) between 2 and 160),
  commercial_registration_number text not null
    constraint customer_onboarding_cr_check
    check (commercial_registration_number ~ '^[0-9]{7,15}$'),
  vat_number text
    constraint customer_onboarding_vat_check
    check (vat_number is null or vat_number ~ '^[0-9]{10,15}$'),
  industry text not null
    constraint customer_onboarding_industry_check
    check (length(btrim(industry)) between 2 and 80),
  company_size text not null
    constraint customer_onboarding_company_size_check
    check (company_size in ('1-10', '11-50', '51-200', '201-500', '500+')),
  country_code text not null default 'SA'
    constraint customer_onboarding_country_check check (country_code ~ '^[A-Z]{2}$'),
  city text not null
    constraint customer_onboarding_city_check
    check (length(btrim(city)) between 2 and 80),
  billing_address text not null
    constraint customer_onboarding_billing_address_check
    check (length(btrim(billing_address)) between 5 and 400),
  website text
    constraint customer_onboarding_website_check
    check (website is null
           or (website like 'https://%' and length(website) <= 200)),
  expected_monthly_cv_volume integer not null
    constraint customer_onboarding_cv_volume_check
    check (expected_monthly_cv_volume between 1 and 100000),
  -- مسؤول الحساب
  owner_full_name text not null
    constraint customer_onboarding_owner_name_check
    check (length(btrim(owner_full_name)) between 2 and 120),
  owner_job_title text not null
    constraint customer_onboarding_owner_title_check
    check (length(btrim(owner_job_title)) between 2 and 120),
  owner_email text not null
    constraint customer_onboarding_owner_email_check
    check (owner_email = lower(owner_email)
           and owner_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
           and length(owner_email) between 6 and 254),
  owner_mobile_e164 text not null
    constraint customer_onboarding_owner_mobile_check
    check (owner_mobile_e164 ~ '^\+[1-9][0-9]{7,14}$'),
  billing_email text not null
    constraint customer_onboarding_billing_email_check
    check (billing_email = lower(billing_email)
           and billing_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
           and length(billing_email) between 6 and 254),
  backup_email text
    constraint customer_onboarding_backup_email_check
    check (backup_email is null
           or (backup_email = lower(backup_email)
               and backup_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
               and length(backup_email) between 6 and 254)),
  -- ربط البريد
  integration_provider text not null default 'gmail'
    constraint customer_onboarding_integration_provider_check
    check (integration_provider in ('gmail', 'microsoft365')),
  integration_email text not null
    constraint customer_onboarding_integration_email_check
    check (integration_email = lower(integration_email)
           and integration_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
           and length(integration_email) between 6 and 254),
  inbox_label text
    constraint customer_onboarding_inbox_label_check
    check (inbox_label is null or length(btrim(inbox_label)) between 1 and 80),
  historical_import_days integer not null default 30
    constraint customer_onboarding_import_days_check
    check (historical_import_days between 0 and 365),
  -- مستند السجل التجاري (مسار في bucket خاص + بصمة فقط — لا محتوى)
  cr_document_path text
    constraint customer_onboarding_cr_path_check
    check (cr_document_path is null
           or (cr_document_path ~ '^onboarding/[0-9a-f-]{36}/cr/[0-9a-f-]{36}[.](pdf|jpg|jpeg|png)$'
               or cr_document_path ~ '^organizations/[0-9a-f-]{36}/onboarding/cr/[0-9a-f-]{36}[.](pdf|jpg|jpeg|png)$')),
  cr_document_sha256 text
    constraint customer_onboarding_cr_sha_check
    check (cr_document_sha256 is null or cr_document_sha256 ~ '^[0-9a-f]{64}$'),
  cr_document_mime text
    constraint customer_onboarding_cr_mime_check
    check (cr_document_mime is null or cr_document_mime in
           ('application/pdf', 'image/jpeg', 'image/png')),
  cr_document_size_bytes integer
    constraint customer_onboarding_cr_size_check
    check (cr_document_size_bytes is null
           or cr_document_size_bytes between 1 and 10485760),
  cr_document_uploaded_at timestamptz,
  -- الموافقات القانونية (نسخة + وقت لكل وثيقة)
  terms_version text not null
    constraint customer_onboarding_terms_version_check
    check (length(terms_version) between 1 and 40),
  terms_accepted_at timestamptz not null,
  privacy_version text not null
    constraint customer_onboarding_privacy_version_check
    check (length(privacy_version) between 1 and 40),
  privacy_accepted_at timestamptz not null,
  dpa_version text not null
    constraint customer_onboarding_dpa_version_check
    check (length(dpa_version) between 1 and 40),
  dpa_accepted_at timestamptz not null,
  authorized_signer_confirmed boolean not null default false,
  -- تقدم الرحلة
  email_verified_at timestamptz,
  payment_invoice_id uuid references public.billing_invoices(id) on delete set null,
  organization_id uuid references public.organizations(id) on delete set null,
  owner_user_id uuid references auth.users(id) on delete set null,
  -- مراجعة لاحقة (تمييز AI منخفض الثقة — لا يوقف عميلًا مدفوعًا)
  needs_manual_review boolean not null default false,
  review_reason_code text
    constraint customer_onboarding_review_reason_check
    check (review_reason_code is null or review_reason_code ~ '^[A-Z0-9_]{2,64}$'),
  last_error_code text
    constraint customer_onboarding_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  -- طلب مدفوع لا يُعاد استخدامه: مؤسسة واحدة كحد أقصى لكل طلب.
  constraint customer_onboarding_org_once unique (organization_id),
  constraint customer_onboarding_invoice_once unique (payment_invoice_id),
  constraint customer_onboarding_document_complete_check check (
    (cr_document_path is null and cr_document_sha256 is null
     and cr_document_mime is null and cr_document_size_bytes is null)
    or
    (cr_document_path is not null and cr_document_sha256 is not null
     and cr_document_mime is not null and cr_document_size_bytes is not null)
  ),
  constraint customer_onboarding_authorized_signer_check
    check (authorized_signer_confirmed)
);

create index if not exists customer_onboarding_status_idx
  on public.customer_onboarding (status, created_at desc);
create index if not exists customer_onboarding_owner_email_idx
  on public.customer_onboarding (owner_email);
create index if not exists customer_onboarding_invoice_idx
  on public.customer_onboarding (payment_invoice_id);
create unique index if not exists customer_onboarding_id_organization_key
  on public.customer_onboarding (id, organization_id);
create unique index if not exists customer_onboarding_id_plan_key
  on public.customer_onboarding (id, plan_id);

drop trigger if exists hirelens_customer_onboarding_set_updated_at
  on public.customer_onboarding;
create trigger hirelens_customer_onboarding_set_updated_at
  before update on public.customer_onboarding
  for each row execute function public.hirelens_set_updated_at();

-- Billing 006 was organization-first.  Self-service onboarding is deliberately
-- pre-tenant, so an invoice starts with an onboarding target and gains its
-- organization target after paid provisioning. Existing organization invoices
-- continue to satisfy the target-required invariant unchanged.
alter table public.billing_invoices
  add column if not exists onboarding_id uuid
    references public.customer_onboarding(id) on delete restrict,
  add column if not exists plan_id uuid
    references public.billing_plans(id) on delete restrict;
alter table public.billing_invoices alter column organization_id drop not null;
alter table public.billing_invoices
  drop constraint if exists billing_invoices_exactly_one_target_check;
alter table public.billing_invoices
  drop constraint if exists billing_invoices_target_required_check;
alter table public.billing_invoices
  add constraint billing_invoices_target_required_check
  check (num_nonnulls(organization_id, onboarding_id) >= 1) not valid;
alter table public.billing_invoices
  validate constraint billing_invoices_target_required_check;
alter table public.billing_invoices
  drop constraint if exists billing_invoices_onboarding_plan_check;
alter table public.billing_invoices
  add constraint billing_invoices_onboarding_plan_check
  check (onboarding_id is null or plan_id is not null) not valid;
alter table public.billing_invoices
  validate constraint billing_invoices_onboarding_plan_check;
alter table public.billing_invoices
  drop constraint if exists billing_invoices_onboarding_org_fkey;
alter table public.billing_invoices
  add constraint billing_invoices_onboarding_org_fkey
  foreign key (onboarding_id, organization_id)
  references public.customer_onboarding (id, organization_id)
  on delete restrict;
alter table public.billing_invoices
  drop constraint if exists billing_invoices_onboarding_plan_fkey;
alter table public.billing_invoices
  add constraint billing_invoices_onboarding_plan_fkey
  foreign key (onboarding_id, plan_id)
  references public.customer_onboarding (id, plan_id)
  on delete restrict;
create unique index if not exists billing_invoices_onboarding_id_key
  on public.billing_invoices (onboarding_id) where onboarding_id is not null;
create unique index if not exists billing_invoices_id_onboarding_key
  on public.billing_invoices (id, onboarding_id);

alter table public.payment_transactions
  add column if not exists onboarding_id uuid
    references public.customer_onboarding(id) on delete restrict;
alter table public.payment_transactions alter column organization_id drop not null;
alter table public.payment_transactions
  drop constraint if exists payment_transactions_exactly_one_target_check;
alter table public.payment_transactions
  drop constraint if exists payment_transactions_target_required_check;
alter table public.payment_transactions
  add constraint payment_transactions_target_required_check
  check (num_nonnulls(organization_id, onboarding_id) >= 1) not valid;
alter table public.payment_transactions
  validate constraint payment_transactions_target_required_check;
alter table public.payment_transactions
  drop constraint if exists payment_transactions_onboarding_org_fkey;
alter table public.payment_transactions
  add constraint payment_transactions_onboarding_org_fkey
  foreign key (onboarding_id, organization_id)
  references public.customer_onboarding (id, organization_id)
  on delete restrict;
alter table public.payment_transactions
  drop constraint if exists payment_transactions_invoice_onboarding_fkey;
alter table public.payment_transactions
  add constraint payment_transactions_invoice_onboarding_fkey
  foreign key (invoice_id, onboarding_id)
  references public.billing_invoices (id, onboarding_id)
  on delete restrict;

alter table public.payment_webhook_events
  add column if not exists invoice_id uuid
    references public.billing_invoices(id) on delete set null,
  add column if not exists onboarding_id uuid
    references public.customer_onboarding(id) on delete set null;

-- A stable provider idempotency key closes the external-call/DB-write gap.  A
-- retry reuses the same reservation; it never creates a second hosted invoice.
create table if not exists public.onboarding_invoice_reservations (
  id uuid primary key default gen_random_uuid(),
  onboarding_id uuid not null
    constraint onboarding_invoice_reservations_onboarding_key unique
    references public.customer_onboarding(id) on delete restrict,
  plan_id uuid not null references public.billing_plans(id) on delete restrict,
  amount_halalas integer not null check (amount_halalas > 0),
  currency text not null check (currency = 'SAR'),
  provider_idempotency_key text not null
    constraint onboarding_invoice_reservations_provider_key unique
    constraint onboarding_invoice_reservations_provider_key_format_check
    check (provider_idempotency_key ~ '^onboarding:[0-9a-f-]{36}$'),
  status text not null default 'reserved'
    constraint onboarding_invoice_reservations_status_check
    check (status in ('reserved', 'finalized', 'failed')),
  attempts integer not null default 0
    constraint onboarding_invoice_reservations_attempts_check
    check (attempts between 0 and 10),
  next_retry_at timestamptz,
  provider_invoice_id text
    constraint onboarding_invoice_reservations_provider_invoice_key unique,
  invoice_id uuid unique references public.billing_invoices(id) on delete restrict,
  last_error_code text
    constraint onboarding_invoice_reservations_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  finalized_at timestamptz,
  constraint onboarding_invoice_reservations_finalized_check check (
    (status <> 'finalized')
    or (provider_invoice_id is not null and invoice_id is not null
        and finalized_at is not null)
  )
);

drop trigger if exists hirelens_onboarding_invoice_reservations_set_updated_at
  on public.onboarding_invoice_reservations;
create trigger hirelens_onboarding_invoice_reservations_set_updated_at
  before update on public.onboarding_invoice_reservations
  for each row execute function public.hirelens_set_updated_at();

-- ============================================================
-- 2) onboarding_email_tokens — تحقق بريد أحادي الاستخدام (Hash فقط)
-- ============================================================
create table if not exists public.onboarding_email_tokens (
  id uuid primary key default gen_random_uuid(),
  onboarding_id uuid not null
    references public.customer_onboarding(id) on delete cascade,
  token_hash bytea not null
    constraint onboarding_email_tokens_hash_key unique
    constraint onboarding_email_tokens_hash_length_check
    check (octet_length(token_hash) = 32),
  expires_at timestamptz not null,
  used_at timestamptz,
  created_at timestamptz not null default now(),
  constraint onboarding_email_tokens_dates_check
    check (expires_at > created_at and (used_at is null or used_at >= created_at))
);

create index if not exists onboarding_email_tokens_onboarding_idx
  on public.onboarding_email_tokens (onboarding_id);
create unique index if not exists onboarding_email_tokens_one_active_key
  on public.onboarding_email_tokens (onboarding_id) where used_at is null;

-- ============================================================
-- 3) oauth_states — حالة OAuth أحادية الاستخدام (Hash فقط)
-- ============================================================
-- Composite uniqueness makes the OAuth state foreign key tenant-bound.
create unique index if not exists organization_integrations_org_id_id_key
  on public.organization_integrations (organization_id, id);

create table if not exists public.oauth_states (
  id uuid primary key default gen_random_uuid(),
  state_hash bytea not null constraint oauth_states_hash_key unique
    constraint oauth_states_hash_length_check check (octet_length(state_hash) = 32),
  organization_id uuid not null
    references public.organizations(id) on delete cascade,
  integration_id uuid not null
    references public.organization_integrations(id) on delete cascade,
  requested_by uuid not null references auth.users(id) on delete cascade,
  provider text not null
    constraint oauth_states_provider_check
    check (provider in ('gmail', 'microsoft365')),
  requested_scopes text[] not null default '{}'::text[],
  expires_at timestamptz not null,
  used_at timestamptz,
  completed_at timestamptz,
  -- Optional: deployments may derive the PKCE verifier from state using a
  -- server-only HMAC instead of persisting it.  Raw verifier is never stored.
  pkce_verifier_vault_secret_id uuid,
  refresh_secret_vault_id uuid,
  failure_error_code text
    constraint oauth_states_failure_error_code_check
    check (failure_error_code is null or failure_error_code ~ '^[A-Z0-9_]{2,64}$'),
  return_path text not null default '/connect-email'
    constraint oauth_states_return_path_check
    check (return_path ~ '^/[A-Za-z0-9/_-]{0,160}$'),
  created_at timestamptz not null default now(),
  constraint oauth_states_dates_check check (
    expires_at > created_at
    and (used_at is null or used_at >= created_at)
    and (completed_at is null or (used_at is not null and completed_at >= used_at))
  ),
  constraint oauth_states_org_integration_fkey
    foreign key (organization_id, integration_id)
    references public.organization_integrations (organization_id, id)
    on delete cascade
);

-- ============================================================
-- 4) organization_profiles — بيانات المنشأة بعد الإنشاء
-- ============================================================
create table if not exists public.organization_profiles (
  organization_id uuid primary key
    references public.organizations(id) on delete cascade,
  legal_name_ar text not null
    constraint organization_profiles_name_ar_check
    check (length(btrim(legal_name_ar)) between 2 and 160),
  legal_name_en text
    constraint organization_profiles_name_en_check
    check (legal_name_en is null or length(btrim(legal_name_en)) between 2 and 160),
  commercial_registration_number text not null
    constraint organization_profiles_cr_check
    check (commercial_registration_number ~ '^[0-9]{7,15}$'),
  vat_number text
    constraint organization_profiles_vat_check
    check (vat_number is null or vat_number ~ '^[0-9]{10,15}$'),
  industry text not null
    constraint organization_profiles_industry_check
    check (length(btrim(industry)) between 2 and 80),
  company_size text not null
    constraint organization_profiles_company_size_check
    check (company_size in ('1-10', '11-50', '51-200', '201-500', '500+')),
  country_code text not null default 'SA'
    constraint organization_profiles_country_check check (country_code ~ '^[A-Z]{2}$'),
  city text not null
    constraint organization_profiles_city_check
    check (length(btrim(city)) between 2 and 80),
  billing_address text not null
    constraint organization_profiles_billing_address_check
    check (length(btrim(billing_address)) between 5 and 400),
  website text
    constraint organization_profiles_website_check
    check (website is null or (website like 'https://%' and length(website) <= 200)),
  expected_monthly_cv_volume integer not null default 100
    constraint organization_profiles_cv_volume_check
    check (expected_monthly_cv_volume between 1 and 100000),
  billing_email text not null
    constraint organization_profiles_billing_email_check
    check (billing_email = lower(billing_email)
           and billing_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists hirelens_organization_profiles_set_updated_at
  on public.organization_profiles;
create trigger hirelens_organization_profiles_set_updated_at
  before update on public.organization_profiles
  for each row execute function public.hirelens_set_updated_at();

create table if not exists public.organization_settings (
  organization_id uuid primary key
    references public.organizations(id) on delete cascade,
  cv_limit integer check (cv_limit is null or cv_limit > 0),
  user_limit integer check (user_limit is null or user_limit > 0),
  storage_prefix text not null
    constraint organization_settings_storage_prefix_check
    check (storage_prefix = organization_id::text || '/'),
  inbox_label text
    constraint organization_settings_inbox_label_check
    check (inbox_label is null or length(btrim(inbox_label)) between 1 and 80),
  historical_import_days integer not null default 30
    constraint organization_settings_import_days_check
    check (historical_import_days between 0 and 365),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

drop trigger if exists hirelens_organization_settings_set_updated_at
  on public.organization_settings;
create trigger hirelens_organization_settings_set_updated_at
  before update on public.organization_settings
  for each row execute function public.hirelens_set_updated_at();

-- Fixed-window counters contain only a server-side HMAC of the IP/email key.
-- Raw addresses are never stored, and updates are atomic through the RPC below.
create table if not exists public.onboarding_rate_limits (
  action text not null
    constraint onboarding_rate_limits_action_check
    check (action ~ '^[a-z0-9_]{2,60}$'),
  bucket_hash bytea not null
    constraint onboarding_rate_limits_bucket_hash_check
    check (octet_length(bucket_hash) = 32),
  window_started_at timestamptz not null,
  hit_count integer not null default 0
    constraint onboarding_rate_limits_hit_count_check check (hit_count > 0),
  expires_at timestamptz not null,
  primary key (action, bucket_hash, window_started_at),
  constraint onboarding_rate_limits_expiry_check
    check (expires_at > window_started_at)
);
create index if not exists onboarding_rate_limits_expiry_idx
  on public.onboarding_rate_limits (expires_at);

-- ============================================================
-- 5) organization_integrations — توسيع الجدول القائم من 001 (بلا هدم)
--    ممنوع نهائيًا إضافة أعمدة access_token / refresh_token هنا.
-- ============================================================
alter table public.organization_integrations
  add column if not exists provider_email text
    constraint organization_integrations_provider_email_check
    check (provider_email is null
           or (provider_email = lower(provider_email)
               and provider_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$')),
  add column if not exists status text not null default 'pending'
    constraint organization_integrations_status_check
    check (status in ('pending', 'connected', 'error', 'revoked')),
  add column if not exists granted_scopes text[] not null default '{}'::text[],
  add column if not exists vault_secret_id uuid,
  add column if not exists connected_at timestamptz,
  add column if not exists token_refreshed_at timestamptz,
  add column if not exists last_sync_at timestamptz,
  add column if not exists last_error_code text
    constraint organization_integrations_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$');

-- microsoft365 يصبح مزوّدًا مسموحًا (كان gmail فقط في 001)
alter table public.organization_integrations
  drop constraint if exists organization_integrations_provider_check;
alter table public.organization_integrations
  add constraint organization_integrations_provider_check
  check (provider in ('gmail', 'microsoft365'));

-- اتصال connected يشترط مرجع سر (Vault) وبريدًا مصرحًا به
alter table public.organization_integrations
  drop constraint if exists organization_integrations_connected_check;
alter table public.organization_integrations
  add constraint organization_integrations_connected_check
  check (status <> 'connected'
         or (
           vault_secret_id is not null
           and provider_email is not null
           and (
             provider <> 'gmail'
             or granted_scopes = array[
               'https://www.googleapis.com/auth/gmail.modify'
             ]::text[]
           )
         ));

-- Preserve legacy secret_reference rows while making Vault authoritative for
-- every newly connected OAuth integration.
alter table public.organization_integrations
  drop constraint if exists organization_integrations_active_secret_check;
alter table public.organization_integrations
  add constraint organization_integrations_active_secret_check
  check (not is_active
         or vault_secret_id is not null
         or nullif(btrim(secret_reference), '') is not null);

create unique index if not exists organization_integrations_org_provider_email_key
  on public.organization_integrations (organization_id, provider, provider_email)
  where provider_email is not null;

-- حجب مراجع الأسرار عن عملاء المستخدمين: أعمدة صريحة فقط في SELECT.
revoke all on table public.organization_integrations from authenticated;

-- Owner/Admin metadata projection. Direct table access stays revoked so the
-- opaque Vault UUID can never be selected by a browser, even with `select *`.
create or replace function public.hirelens_my_gmail_integrations(
  p_organization_id uuid
)
returns table (
  id uuid,
  organization_id uuid,
  provider text,
  provider_email text,
  status text,
  granted_scopes text[],
  connected_at timestamptz,
  last_sync_at timestamptz,
  last_error_code text,
  created_at timestamptz
)
language sql
stable
security definer
set search_path = ''
as $$
  select i.id, i.organization_id, i.provider, i.provider_email, i.status,
         i.granted_scopes, i.connected_at, i.last_sync_at,
         i.last_error_code, i.created_at
  from public.organization_integrations as i
  where i.organization_id = p_organization_id
    and i.provider = 'gmail'
    and public.hirelens_has_aal2()
    and public.has_organization_role(
      p_organization_id, array['owner','admin']::text[])
  order by i.created_at desc
  limit 25;
$$;
revoke all on function public.hirelens_my_gmail_integrations(uuid)
  from public, anon;
grant execute on function public.hirelens_my_gmail_integrations(uuid)
  to authenticated;
-- ============================================================
-- 6) provisioning_jobs — عامل التجهيز (خدمة فقط)
-- ============================================================
create table if not exists public.provisioning_jobs (
  id uuid primary key default gen_random_uuid(),
  onboarding_id uuid not null
    constraint provisioning_jobs_onboarding_key unique
    references public.customer_onboarding(id) on delete restrict,
  organization_id uuid references public.organizations(id) on delete set null,
  status text not null default 'queued'
    constraint provisioning_jobs_status_check
    check (status in ('queued', 'processing', 'waiting_integration',
                      'completed', 'failed')),
  attempts integer not null default 0
    constraint provisioning_jobs_attempts_check check (attempts between 0 and 5),
  locked_at timestamptz,
  locked_by text
    constraint provisioning_jobs_locked_by_check
    check (locked_by is null or length(locked_by) between 1 and 120),
  lease_token_hash bytea
    constraint provisioning_jobs_lease_token_hash_check
    check (lease_token_hash is null or octet_length(lease_token_hash) = 32),
  next_retry_at timestamptz,
  idempotency_key text not null
    constraint provisioning_jobs_idempotency_key unique
    constraint provisioning_jobs_idempotency_format_check
    check (idempotency_key ~ '^[A-Za-z0-9:_-]{8,120}$'),
  current_step text not null default 'start'
    constraint provisioning_jobs_step_check
    check (current_step in (
      'start', 'organization', 'profile', 'owner_user',
      'membership', 'subscription', 'plan_limits', 'settings',
      'storage_prefix', 'integration_stub', 'welcome_email',
      'internal_email', 'waiting_integration', 'done')),
  last_error_code text
    constraint provisioning_jobs_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz,
  constraint provisioning_jobs_processing_lease_check check (
    status <> 'processing'
    or (locked_at is not null and locked_by is not null
        and lease_token_hash is not null)
  )
);

create index if not exists provisioning_jobs_status_idx
  on public.provisioning_jobs (status, next_retry_at);

drop trigger if exists hirelens_provisioning_jobs_set_updated_at
  on public.provisioning_jobs;
create trigger hirelens_provisioning_jobs_set_updated_at
  before update on public.provisioning_jobs
  for each row execute function public.hirelens_set_updated_at();

-- ============================================================
-- 7) onboarding_events — أثر تدقيق آمن (بلا Tokens/Passwords/بطاقات)
-- ============================================================
create table if not exists public.onboarding_events (
  id uuid primary key default gen_random_uuid(),
  onboarding_id uuid not null
    references public.customer_onboarding(id) on delete cascade,
  organization_id uuid references public.organizations(id) on delete set null,
  event_type text not null
    constraint onboarding_events_type_check
    check (event_type ~ '^[a-z0-9_.]{2,80}$'),
  actor_type text not null
    constraint onboarding_events_actor_check
    check (actor_type in ('system', 'customer', 'admin', 'provider')),
  safe_payload jsonb not null default '{}'::jsonb
    -- forbidden content (tokens/passwords/cards/PII) is rejected at the
    -- database boundary too, not only in application sanitizers.
    constraint onboarding_events_payload_forbidden_content_check
    check (jsonb_typeof(safe_payload) = 'object'
           and public.hirelens_is_safe_operational_json(safe_payload)),
  event_key text
    constraint onboarding_events_event_key_format_check
    check (event_key is null or event_key ~ '^[a-z0-9:_-]{8,160}$'),
  created_at timestamptz not null default now()
);

create index if not exists onboarding_events_onboarding_idx
  on public.onboarding_events (onboarding_id, created_at);
create unique index if not exists onboarding_events_event_key_key
  on public.onboarding_events (event_key) where event_key is not null;

-- ============================================================
-- 8) notification_outbox — بريد صادر idempotent (خدمة فقط)
-- ============================================================
create table if not exists public.notification_outbox (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid references public.organizations(id) on delete set null,
  onboarding_id uuid references public.customer_onboarding(id) on delete set null,
  template_code text not null
    constraint notification_outbox_template_check
    check (template_code ~ '^[a-z0-9_]{2,60}$'),
  recipient_email text not null
    constraint notification_outbox_recipient_check
    check (recipient_email = lower(recipient_email)
           and recipient_email ~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'),
  safe_template_data jsonb not null default '{}'::jsonb
    constraint notification_outbox_data_forbidden_content_check
    check (jsonb_typeof(safe_template_data) = 'object'
           and public.hirelens_is_safe_operational_json(safe_template_data)),
  status text not null default 'pending'
    constraint notification_outbox_status_check
    check (status in ('pending', 'sending', 'sent', 'failed')),
  attempts integer not null default 0
    constraint notification_outbox_attempts_check check (attempts between 0 and 10),
  next_retry_at timestamptz,
  provider_message_id text,
  locked_at timestamptz,
  locked_by text,
  lease_token_hash bytea
    constraint notification_outbox_lease_hash_check
    check (lease_token_hash is null or octet_length(lease_token_hash) = 32),
  last_error_code text
    constraint notification_outbox_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  -- مفتاح منع التكرار: نفس القالب لنفس الطلب/المستلم لا يُدرج مرتين.
  dedupe_key bytea not null
    constraint notification_outbox_dedupe_key unique
    constraint notification_outbox_dedupe_format_check
    check (octet_length(dedupe_key) = 32),
  created_at timestamptz not null default now(),
  sent_at timestamptz,
  constraint notification_outbox_sending_lease_check check (
    status <> 'sending'
    or (locked_at is not null and locked_by is not null
        and lease_token_hash is not null)
  )
);

create index if not exists notification_outbox_status_idx
  on public.notification_outbox (status, next_retry_at);

alter table public.provisioning_jobs
  drop constraint if exists provisioning_jobs_onboarding_org_fkey;
alter table public.provisioning_jobs
  add constraint provisioning_jobs_onboarding_org_fkey
  foreign key (onboarding_id, organization_id)
  references public.customer_onboarding (id, organization_id)
  on delete restrict;
alter table public.onboarding_events
  drop constraint if exists onboarding_events_onboarding_org_fkey;
alter table public.onboarding_events
  add constraint onboarding_events_onboarding_org_fkey
  foreign key (onboarding_id, organization_id)
  references public.customer_onboarding (id, organization_id)
  on delete cascade;
alter table public.notification_outbox
  drop constraint if exists notification_outbox_onboarding_org_fkey;
alter table public.notification_outbox
  add constraint notification_outbox_onboarding_org_fkey
  foreign key (onboarding_id, organization_id)
  references public.customer_onboarding (id, organization_id)
  on delete set null;

-- Commercial-registration documents are never public.  The Edge Function
-- uploads with service_role after validating extension, MIME, magic bytes,
-- size and SHA-256.  Browser roles receive an explicit restrictive denial.
insert into storage.buckets (id, name, public)
values ('hirelens-onboarding-private', 'hirelens-onboarding-private', false)
on conflict (id) do update set public = false;

drop policy if exists hirelens_onboarding_documents_service_only
  on storage.objects;
create policy hirelens_onboarding_documents_service_only
  on storage.objects
  as restrictive
  for all
  to anon, authenticated
  using (bucket_id <> 'hirelens-onboarding-private')
  with check (bucket_id <> 'hirelens-onboarding-private');

-- ============================================================
-- 9) RLS — كل جداول الرحلة خدمة فقط؛ لا وصول مباشر من anon/authenticated.
-- ============================================================
alter table public.customer_onboarding enable row level security;
alter table public.onboarding_invoice_reservations enable row level security;
alter table public.onboarding_email_tokens enable row level security;
alter table public.oauth_states enable row level security;
alter table public.organization_profiles enable row level security;
alter table public.organization_settings enable row level security;
alter table public.onboarding_rate_limits enable row level security;
alter table public.provisioning_jobs enable row level security;
alter table public.onboarding_events enable row level security;
alter table public.notification_outbox enable row level security;

revoke all on table public.customer_onboarding from public, anon, authenticated;
revoke all on table public.onboarding_invoice_reservations from public, anon, authenticated;
revoke all on table public.onboarding_email_tokens from public, anon, authenticated;
revoke all on table public.oauth_states from public, anon, authenticated;
revoke all on table public.organization_profiles from public, anon, authenticated;
revoke all on table public.organization_settings from public, anon, authenticated;
revoke all on table public.onboarding_rate_limits from public, anon, authenticated;
revoke all on table public.provisioning_jobs from public, anon, authenticated;
revoke all on table public.onboarding_events from public, anon, authenticated;
revoke all on table public.notification_outbox from public, anon, authenticated;

-- organization_profiles: قراءة Owner/Admin لمؤسستهم فقط (+AAL2 المقيدة)
grant select on table public.organization_profiles to authenticated;
drop policy if exists organization_profiles_select on public.organization_profiles;
create policy organization_profiles_select on public.organization_profiles
  for select to authenticated
  using (public.has_organization_role(organization_id, array['owner', 'admin']));
drop policy if exists organization_profiles_require_aal2 on public.organization_profiles;
create policy organization_profiles_require_aal2 on public.organization_profiles
  as restrictive for all to authenticated
  using (public.hirelens_has_aal2())
  with check (public.hirelens_has_aal2());

grant select on table public.organization_settings to authenticated;
drop policy if exists organization_settings_select on public.organization_settings;
create policy organization_settings_select on public.organization_settings
  for select to authenticated
  using (public.is_organization_member(organization_id));
drop policy if exists organization_settings_require_aal2 on public.organization_settings;
create policy organization_settings_require_aal2 on public.organization_settings
  as restrictive for all to authenticated
  using (public.hirelens_has_aal2())
  with check (public.hirelens_has_aal2());

-- Explicit service privileges avoid relying on project-specific default
-- privileges.  RLS still blocks browser roles and no secret-bearing column is
-- granted to authenticated users.
grant select, insert, update, delete on table public.customer_onboarding to service_role;
grant select, insert, update, delete on table public.onboarding_invoice_reservations to service_role;
grant select, insert, update, delete on table public.onboarding_email_tokens to service_role;
grant select, insert, update, delete on table public.oauth_states to service_role;
grant select, insert, update, delete on table public.organization_profiles to service_role;
grant select, insert, update, delete on table public.organization_settings to service_role;
grant select, insert, update, delete on table public.onboarding_rate_limits to service_role;
grant select, insert, update, delete on table public.provisioning_jobs to service_role;
grant select, insert, update, delete on table public.onboarding_events to service_role;
grant select, insert, update, delete on table public.notification_outbox to service_role;
grant select, insert, update, delete on table public.organization_integrations to service_role;
grant select, insert, update, delete on table public.billing_invoices to service_role;
grant select, insert, update, delete on table public.payment_transactions to service_role;
grant select, insert, update, delete on table public.payment_webhook_events to service_role;

-- Database-enforced state machine and immutable customer facts.  Service role
-- bypasses RLS but never bypasses these triggers.
create or replace function public.hirelens_guard_onboarding_update()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  if new.id is distinct from old.id
     or new.public_reference is distinct from old.public_reference
     or new.submission_idempotency_hash is distinct from old.submission_idempotency_hash
     or new.submission_payload_hash is distinct from old.submission_payload_hash then
    raise exception using errcode = '42501', message = 'ONBOARDING_IDENTITY_IMMUTABLE';
  end if;

  if old.status <> 'email_verification_pending' and (
       new.plan_id is distinct from old.plan_id
       or new.legal_name_ar is distinct from old.legal_name_ar
       or new.legal_name_en is distinct from old.legal_name_en
       or new.commercial_registration_number is distinct from old.commercial_registration_number
       or new.vat_number is distinct from old.vat_number
       or new.industry is distinct from old.industry
       or new.company_size is distinct from old.company_size
       or new.country_code is distinct from old.country_code
       or new.city is distinct from old.city
       or new.billing_address is distinct from old.billing_address
       or new.website is distinct from old.website
       or new.expected_monthly_cv_volume is distinct from old.expected_monthly_cv_volume
       or new.owner_full_name is distinct from old.owner_full_name
       or new.owner_job_title is distinct from old.owner_job_title
       or new.owner_email is distinct from old.owner_email
       or new.owner_mobile_e164 is distinct from old.owner_mobile_e164
       or new.billing_email is distinct from old.billing_email
       or new.backup_email is distinct from old.backup_email
       or new.integration_provider is distinct from old.integration_provider
       or new.integration_email is distinct from old.integration_email
       or new.inbox_label is distinct from old.inbox_label
       or new.historical_import_days is distinct from old.historical_import_days
       or new.terms_version is distinct from old.terms_version
       or new.terms_accepted_at is distinct from old.terms_accepted_at
       or new.privacy_version is distinct from old.privacy_version
       or new.privacy_accepted_at is distinct from old.privacy_accepted_at
       or new.dpa_version is distinct from old.dpa_version
       or new.dpa_accepted_at is distinct from old.dpa_accepted_at
       or new.authorized_signer_confirmed is distinct from old.authorized_signer_confirmed
     ) then
    raise exception using errcode = '42501', message = 'ONBOARDING_FACTS_IMMUTABLE';
  end if;

  if old.status not in ('email_verification_pending', 'email_verified') and (
       new.cr_document_sha256 is distinct from old.cr_document_sha256
       or new.cr_document_mime is distinct from old.cr_document_mime
       or new.cr_document_size_bytes is distinct from old.cr_document_size_bytes
       or new.cr_document_uploaded_at is distinct from old.cr_document_uploaded_at
     ) then
    raise exception using errcode = '42501', message = 'ONBOARDING_DOCUMENT_IMMUTABLE';
  end if;
  if old.payment_invoice_id is not null
     and new.payment_invoice_id is distinct from old.payment_invoice_id then
    raise exception using errcode = '42501', message = 'ONBOARDING_INVOICE_IMMUTABLE';
  end if;
  if old.organization_id is not null
     and new.organization_id is distinct from old.organization_id then
    raise exception using errcode = '42501', message = 'ONBOARDING_ORGANIZATION_IMMUTABLE';
  end if;
  if old.owner_user_id is not null
     and new.owner_user_id is distinct from old.owner_user_id then
    raise exception using errcode = '42501', message = 'ONBOARDING_OWNER_IMMUTABLE';
  end if;

  if new.status is distinct from old.status and not (
    (old.status = 'email_verification_pending' and new.status in ('email_verified','expired','canceled'))
    or (old.status = 'email_verified' and new.status in ('invoice_created','expired','canceled'))
    or (old.status = 'invoice_created' and new.status in ('paid','expired','canceled'))
    or (old.status = 'paid' and new.status in ('provisioning','failed'))
    or (old.status = 'provisioning' and new.status in ('account_created','failed'))
    or (old.status = 'account_created' and new.status in ('waiting_integration','failed'))
    or (old.status = 'waiting_integration' and new.status in ('active','failed'))
    or (old.status = 'failed' and new.status = 'provisioning')
  ) then
    raise exception using errcode = '23514', message = 'ONBOARDING_TRANSITION_INVALID';
  end if;
  return new;
end;
$$;

drop trigger if exists hirelens_guard_onboarding_update
  on public.customer_onboarding;
create trigger hirelens_guard_onboarding_update
  before update on public.customer_onboarding
  for each row execute function public.hirelens_guard_onboarding_update();

revoke all on function public.hirelens_guard_onboarding_update()
  from public, anon, authenticated;
grant execute on function public.hirelens_guard_onboarding_update()
  to service_role;

-- ============================================================
-- 10) RPC: تجهيز التزويد بعد الدفع — ذرّي، idempotent، Service فقط.
--     لا ينشئ مستخدمًا/مؤسسة داخل المعاملة — ينشئ «مهمة» فقط.
-- Legacy reference-only status and organization-first invoice drafts were
-- removed. Only proof-bound and service-role contracts survive migration 007.
-- ============================================================
-- Public catalogue (allowlisted fields only) and service rate limiter.
-- ============================================================
create or replace function public.hirelens_public_onboarding_plans()
returns table (
  code text,
  name_ar text,
  name_en text,
  price_halalas integer,
  currency text,
  billing_interval text,
  cv_limit integer,
  user_limit integer,
  requires_cr_document boolean
)
language sql
stable
security definer
set search_path = ''
as $$
  select p.code, p.name_ar, p.name_en, p.price_halalas, p.currency,
         p.billing_interval, p.cv_limit, p.user_limit,
         p.requires_cr_document
  from public.billing_plans as p
  where p.is_active
  order by p.price_halalas, p.code;
$$;
revoke all on function public.hirelens_public_onboarding_plans()
  from public;
grant execute on function public.hirelens_public_onboarding_plans()
  to anon, authenticated, service_role;

create or replace function public.hirelens_consume_onboarding_rate_limit(
  p_action text,
  p_bucket_hash bytea,
  p_limit integer,
  p_window_seconds integer
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  started_at timestamptz;
  current_hits integer;
begin
  if p_action is null or p_action !~ '^[a-z0-9_]{2,60}$'
     or p_bucket_hash is null or octet_length(p_bucket_hash) <> 32
     or p_limit not between 1 and 1000
     or p_window_seconds not between 10 and 86400 then
    raise exception using errcode = '22023', message = 'RATE_LIMIT_INPUT_INVALID';
  end if;
  started_at := to_timestamp(
    floor(extract(epoch from clock_timestamp()) / p_window_seconds)
    * p_window_seconds);
  insert into public.onboarding_rate_limits
    (action, bucket_hash, window_started_at, hit_count, expires_at)
  values
    (p_action, p_bucket_hash, started_at, 1,
     started_at + make_interval(secs => p_window_seconds * 2))
  on conflict (action, bucket_hash, window_started_at)
  do update set hit_count = public.onboarding_rate_limits.hit_count + 1
  returning hit_count into current_hits;
  return jsonb_build_object(
    'allowed', current_hits <= p_limit,
    'remaining', greatest(p_limit - current_hits, 0),
    'retry_after_seconds', p_window_seconds);
end;
$$;
revoke all on function public.hirelens_consume_onboarding_rate_limit(
  text, bytea, integer, integer) from public, anon, authenticated;
grant execute on function public.hirelens_consume_onboarding_rate_limit(
  text, bytea, integer, integer) to service_role;

-- ============================================================
-- Create and verify a pre-tenant request.  The client never supplies price,
-- organization_id, role, legal-version timestamps or subscription state.
-- ============================================================
create or replace function public.hirelens_create_customer_onboarding(
  p_plan_code text,
  p_form jsonb,
  p_public_reference text,
  p_status_token_hash bytea,
  p_email_token_hash bytea,
  p_idempotency_hash bytea,
  p_request_payload_hash bytea,
  p_cr_document_sha256 text default null,
  p_cr_document_mime text default null,
  p_cr_document_size integer default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  selected_plan public.billing_plans%rowtype;
  onboarding public.customer_onboarding%rowtype;
  verification_notification_id uuid;
  generated_onboarding_id uuid := gen_random_uuid();
  generated_document_path text;
  document_extension text;
  allowed_keys text[] := array[
    'legal_name_ar','legal_name_en','commercial_registration_number',
    'vat_number','industry','company_size','country_code','city',
    'billing_address','website','expected_monthly_cv_volume',
    'owner_full_name','owner_job_title','owner_email','owner_mobile_e164',
    'billing_email','backup_email','integration_provider',
    'integration_email','inbox_label','historical_import_days',
    'accept_terms','accept_privacy','accept_dpa','authorized_signer_confirmed',
    'terms_version','privacy_version','dpa_version',
    'terms_accepted_at','privacy_accepted_at','dpa_accepted_at'
  ];
begin
  if p_form is null or jsonb_typeof(p_form) <> 'object'
     or p_form - allowed_keys <> '{}'::jsonb
     or p_public_reference is null
     or p_public_reference !~ '^[A-Za-z0-9_-]{32,64}$'
     or p_status_token_hash is null or octet_length(p_status_token_hash) <> 32
     or p_email_token_hash is null or octet_length(p_email_token_hash) <> 32
     or p_idempotency_hash is null or octet_length(p_idempotency_hash) <> 32
     or p_request_payload_hash is null or octet_length(p_request_payload_hash) <> 32 then
    raise exception using errcode = '22023', message = 'ONBOARDING_REQUEST_INVALID';
  end if;
  if coalesce(p_form ->> 'accept_terms', '') <> 'true'
     or coalesce(p_form ->> 'accept_privacy', '') <> 'true'
     or coalesce(p_form ->> 'accept_dpa', '') <> 'true'
     or coalesce(p_form ->> 'authorized_signer_confirmed', '') <> 'true' then
    raise exception using errcode = '22023', message = 'LEGAL_ACCEPTANCE_REQUIRED';
  end if;
  if coalesce(p_form ->> 'terms_version', '') !~ '^[A-Za-z0-9._-]{1,40}$'
     or coalesce(p_form ->> 'privacy_version', '') !~ '^[A-Za-z0-9._-]{1,40}$'
     or coalesce(p_form ->> 'dpa_version', '') !~ '^[A-Za-z0-9._-]{1,40}$' then
    raise exception using errcode = '22023', message = 'LEGAL_VERSION_INVALID';
  end if;
  if coalesce(p_form ->> 'expected_monthly_cv_volume', '') !~ '^[0-9]{1,6}$'
     or coalesce(p_form ->> 'historical_import_days', '30') !~ '^[0-9]{1,3}$' then
    raise exception using errcode = '22023', message = 'ONBOARDING_NUMERIC_FIELD_INVALID';
  end if;

  select * into selected_plan from public.billing_plans
  where code = lower(btrim(coalesce(p_plan_code, '')))
    and is_active and price_halalas is not null;
  if selected_plan.id is null then
    raise exception using errcode = '22023', message = 'PLAN_NOT_AVAILABLE';
  end if;

  if (p_cr_document_sha256 is null) <> (p_cr_document_mime is null)
     or (p_cr_document_sha256 is null) <> (p_cr_document_size is null)
     or (p_cr_document_sha256 is not null and (
       p_cr_document_sha256 !~ '^[0-9a-f]{64}$'
       or p_cr_document_mime not in
          ('application/pdf','image/jpeg','image/png')
       or p_cr_document_size not between 1 and 10485760
     )) then
    raise exception using errcode = '22023', message = 'DOCUMENT_METADATA_INVALID';
  end if;
  if selected_plan.requires_cr_document and p_cr_document_sha256 is null then
    raise exception using errcode = '22023', message = 'CR_DOCUMENT_REQUIRED';
  end if;
  if p_cr_document_sha256 is not null then
    document_extension := case p_cr_document_mime
      when 'application/pdf' then 'pdf'
      when 'image/png' then 'png'
      else 'jpg'
    end;
    generated_document_path :=
      'onboarding/' || generated_onboarding_id::text || '/cr/'
      || gen_random_uuid()::text || '.' || document_extension;
  end if;

  select * into onboarding from public.customer_onboarding
  where submission_idempotency_hash = p_idempotency_hash;
  if onboarding.id is not null then
    if onboarding.submission_payload_hash <> p_request_payload_hash then
      raise exception using errcode = '23505', message = 'IDEMPOTENCY_KEY_CONFLICT';
    end if;
    -- Never rotate the proof during a create retry.  Edge reconstructs the
    -- deterministic proof from the persisted public_reference; the proposed
    -- reference in this retried request is deliberately ignored.
    select id into verification_notification_id
    from public.notification_outbox
    where onboarding_id = onboarding.id and template_code = 'verify_owner_email';
    return jsonb_build_object(
      'status', 'existing', 'onboarding_id', onboarding.id,
      'onboarding_status', onboarding.status,
      'email_verified', onboarding.email_verified_at is not null,
      'public_reference', onboarding.public_reference,
      'verification_notification_id', verification_notification_id,
      'cr_document_path', onboarding.cr_document_path,
      'cr_document_sha256', onboarding.cr_document_sha256,
      'cr_document_uploaded_at', onboarding.cr_document_uploaded_at);
  end if;

  insert into public.customer_onboarding (
    id, public_reference, status_token_hash, submission_idempotency_hash,
    submission_payload_hash, plan_id, legal_name_ar, legal_name_en,
    commercial_registration_number, vat_number, industry, company_size,
    country_code, city, billing_address, website,
    expected_monthly_cv_volume, owner_full_name, owner_job_title,
    owner_email, owner_mobile_e164, billing_email, backup_email,
    integration_provider, integration_email, inbox_label,
    historical_import_days, terms_version, terms_accepted_at,
    privacy_version, privacy_accepted_at, dpa_version, dpa_accepted_at,
    authorized_signer_confirmed, cr_document_path, cr_document_sha256,
    cr_document_mime, cr_document_size_bytes
  ) values (
    generated_onboarding_id, p_public_reference, p_status_token_hash,
    p_idempotency_hash,
    p_request_payload_hash, selected_plan.id,
    btrim(p_form ->> 'legal_name_ar'),
    nullif(btrim(coalesce(p_form ->> 'legal_name_en', '')), ''),
    btrim(p_form ->> 'commercial_registration_number'),
    nullif(btrim(coalesce(p_form ->> 'vat_number', '')), ''),
    btrim(p_form ->> 'industry'), btrim(p_form ->> 'company_size'),
    upper(btrim(coalesce(p_form ->> 'country_code', 'SA'))),
    btrim(p_form ->> 'city'), btrim(p_form ->> 'billing_address'),
    nullif(btrim(coalesce(p_form ->> 'website', '')), ''),
    (p_form ->> 'expected_monthly_cv_volume')::integer,
    btrim(p_form ->> 'owner_full_name'),
    btrim(p_form ->> 'owner_job_title'),
    lower(btrim(p_form ->> 'owner_email')),
    btrim(p_form ->> 'owner_mobile_e164'),
    lower(btrim(p_form ->> 'billing_email')),
    nullif(lower(btrim(coalesce(p_form ->> 'backup_email', ''))), ''),
    lower(btrim(coalesce(p_form ->> 'integration_provider', 'gmail'))),
    lower(btrim(p_form ->> 'integration_email')),
    nullif(btrim(coalesce(p_form ->> 'inbox_label', '')), ''),
    coalesce((p_form ->> 'historical_import_days')::integer, 30),
    p_form ->> 'terms_version', now(),
    p_form ->> 'privacy_version', now(),
    p_form ->> 'dpa_version', now(), true,
    generated_document_path, p_cr_document_sha256,
    p_cr_document_mime, p_cr_document_size
  ) returning * into onboarding;

  insert into public.onboarding_email_tokens
    (onboarding_id, token_hash, expires_at)
  values (onboarding.id, p_email_token_hash, now() + interval '60 minutes');

  insert into public.notification_outbox
    (onboarding_id, template_code, recipient_email, safe_template_data,
     dedupe_key)
  values
    (onboarding.id, 'verify_owner_email', onboarding.owner_email,
     jsonb_build_object('public_reference', onboarding.public_reference),
     extensions.digest(
       convert_to('verify_owner_email:' || onboarding.id::text, 'UTF8'),
       'sha256'))
  returning id into verification_notification_id;

  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'onboarding.created', 'customer',
     'onboarding:' || onboarding.id::text || ':created',
     jsonb_build_object('plan_code', selected_plan.code,
                        'status', onboarding.status));

  return jsonb_build_object(
    'status', 'created', 'onboarding_id', onboarding.id,
    'onboarding_status', onboarding.status,
    'email_verified', false,
    'public_reference', onboarding.public_reference,
    'verification_notification_id', verification_notification_id,
    'cr_document_path', onboarding.cr_document_path,
    'cr_document_sha256', onboarding.cr_document_sha256,
    'cr_document_uploaded_at', onboarding.cr_document_uploaded_at);
end;
$$;
revoke all on function public.hirelens_create_customer_onboarding(
  text, jsonb, text, bytea, bytea, bytea, bytea, text, text, integer)
  from public, anon, authenticated;
grant execute on function public.hirelens_create_customer_onboarding(
  text, jsonb, text, bytea, bytea, bytea, bytea, text, text, integer)
  to service_role;

create or replace function public.hirelens_verify_onboarding_email(
  p_token_hash bytea,
  p_new_status_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  consumed public.onboarding_email_tokens%rowtype;
  onboarding public.customer_onboarding%rowtype;
begin
  if p_token_hash is null or octet_length(p_token_hash) <> 32
     or p_new_status_token_hash is null
     or octet_length(p_new_status_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'VERIFICATION_TOKEN_INVALID';
  end if;

  update public.onboarding_email_tokens
  set used_at = now()
  where token_hash = p_token_hash and used_at is null and expires_at > now()
  returning * into consumed;
  if consumed.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'VERIFICATION_TOKEN_INVALID');
  end if;

  select * into onboarding from public.customer_onboarding
  where id = consumed.onboarding_id for update;
  if onboarding.status <> 'email_verification_pending' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_STATE_INVALID');
  end if;

  update public.customer_onboarding
  set status = 'email_verified', email_verified_at = now(),
      status_token_hash = p_new_status_token_hash, last_error_code = null
  where id = onboarding.id
  returning * into onboarding;
  update public.onboarding_email_tokens
  set used_at = coalesce(used_at, now())
  where onboarding_id = onboarding.id and used_at is null;

  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'email.verified', 'customer',
     'onboarding:' || onboarding.id::text || ':email_verified',
     jsonb_build_object('status', onboarding.status));
  return jsonb_build_object('status', 'verified',
                            'onboarding_id', onboarding.id,
                            'public_reference', onboarding.public_reference);
end;
$$;
revoke all on function public.hirelens_verify_onboarding_email(bytea, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_verify_onboarding_email(bytea, bytea)
  to service_role;

create or replace function public.hirelens_attach_onboarding_document(
  p_onboarding_id uuid,
  p_status_token_hash bytea,
  p_path text,
  p_sha256 text,
  p_mime text,
  p_size integer
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  onboarding public.customer_onboarding%rowtype;
  extension text;
begin
  if p_status_token_hash is null or octet_length(p_status_token_hash) <> 32
     or p_path is null or p_path <> lower(p_path)
     or p_path !~ '^onboarding/[0-9a-f-]{36}/cr/[0-9a-f-]{36}[.](pdf|jpg|png)$'
     or p_sha256 is null or p_sha256 !~ '^[0-9a-f]{64}$'
     or p_mime not in ('application/pdf','image/jpeg','image/png')
     or p_size not between 1 and 10485760 then
    raise exception using errcode = '22023', message = 'DOCUMENT_METADATA_INVALID';
  end if;
  select * into onboarding from public.customer_onboarding
  where id = p_onboarding_id for update;
  if onboarding.id is null
     or onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  if onboarding.cr_document_uploaded_at is not null
     and onboarding.cr_document_path = p_path
     and onboarding.cr_document_sha256 = p_sha256
     and onboarding.cr_document_mime = p_mime
     and onboarding.cr_document_size_bytes = p_size then
    return jsonb_build_object('status', 'already_attached',
                              'onboarding_id', onboarding.id,
                              'cr_document_sha256', p_sha256);
  end if;
  if onboarding.status not in ('email_verification_pending','email_verified')
     or p_path not like 'onboarding/' || onboarding.id::text || '/cr/%' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'DOCUMENT_STATE_INVALID');
  end if;
  extension := lower(split_part(p_path, '.', 2));
  if (extension = 'pdf' and p_mime <> 'application/pdf')
     or (extension = 'png' and p_mime <> 'image/png')
     or (extension = 'jpg' and p_mime <> 'image/jpeg') then
    raise exception using errcode = '22023', message = 'DOCUMENT_TYPE_MISMATCH';
  end if;
  if onboarding.cr_document_sha256 is not null
     and (onboarding.cr_document_sha256 <> p_sha256
          or onboarding.cr_document_path <> p_path
          or onboarding.cr_document_mime <> p_mime
          or onboarding.cr_document_size_bytes <> p_size) then
    raise exception using errcode = '23505', message = 'DOCUMENT_ALREADY_ATTACHED';
  end if;

  update public.customer_onboarding
  set cr_document_path = p_path, cr_document_sha256 = p_sha256,
      cr_document_mime = p_mime, cr_document_size_bytes = p_size,
      cr_document_uploaded_at = coalesce(cr_document_uploaded_at, now()),
      last_error_code = null
  where id = onboarding.id;
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'document.attached', 'customer',
     'onboarding:' || onboarding.id::text || ':document_attached',
     jsonb_build_object('mime_code', replace(p_mime, '/', '_'),
                        'size_bytes', p_size))
  on conflict (event_key) do nothing;
  return jsonb_build_object('status', 'attached',
                            'onboarding_id', onboarding.id,
                            'cr_document_sha256', p_sha256);
end;
$$;
revoke all on function public.hirelens_attach_onboarding_document(
  uuid, bytea, text, text, text, integer)
  from public, anon, authenticated;
grant execute on function public.hirelens_attach_onboarding_document(
  uuid, bytea, text, text, text, integer) to service_role;

create or replace function public.hirelens_fail_onboarding_document(
  p_onboarding_id uuid,
  p_error_code text
)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  update public.customer_onboarding
  set last_error_code = p_error_code
  where id = p_onboarding_id
    and status in ('email_verification_pending','email_verified');
end;
$$;
revoke all on function public.hirelens_fail_onboarding_document(uuid, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_fail_onboarding_document(uuid, text)
  to service_role;

create or replace function public.hirelens_onboarding_public_status(
  p_public_reference text,
  p_status_token_hash bytea
)
returns jsonb
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  result jsonb;
begin
  if p_public_reference is null
     or p_public_reference !~ '^[A-Za-z0-9_-]{32,64}$'
     or p_status_token_hash is null
     or octet_length(p_status_token_hash) <> 32 then
    return null;
  end if;
  select jsonb_build_object(
           'status', o.status,
           'plan_code', p.code,
           'plan_name_ar', p.name_ar,
           'integration_provider', o.integration_provider,
           'integration_status', coalesce(i.status, 'pending'),
           'email_verified', o.email_verified_at is not null,
           'needs_manual_review', o.needs_manual_review,
           'review', case when o.email_verified_at is not null then
             jsonb_build_object(
               'legal_name_ar', o.legal_name_ar,
               'commercial_registration_masked',
                 '***' || right(o.commercial_registration_number, 4),
               'industry', o.industry,
               'company_size', o.company_size,
               'city', o.city,
               'owner_full_name', o.owner_full_name,
               'owner_email_masked',
                 left(split_part(o.owner_email, '@', 1), 1)
                 || '***@' || split_part(o.owner_email, '@', 2),
               'integration_email_masked',
                 left(split_part(o.integration_email, '@', 1), 1)
                 || '***@' || split_part(o.integration_email, '@', 2),
               'terms_version', o.terms_version,
               'privacy_version', o.privacy_version,
               'dpa_version', o.dpa_version)
           else null end)
    into result
  from public.customer_onboarding as o
  join public.billing_plans as p on p.id = o.plan_id
  left join public.organization_integrations as i
    on i.organization_id = o.organization_id
   and i.provider = o.integration_provider
   and i.provider_email = o.integration_email
  where o.public_reference = p_public_reference
    and o.status_token_hash = p_status_token_hash;
  return result;
end;
$$;
revoke all on function public.hirelens_onboarding_public_status(text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_onboarding_public_status(text, bytea)
  to service_role;

-- Remove the earlier reference-only helper and the legacy pre-tenant invoice
-- signature.  Neither survives COMMIT.
drop function if exists public.hirelens_onboarding_public_status(text);
drop function if exists public.hirelens_open_onboarding_invoice(
  uuid, text, text, timestamptz);

-- ============================================================
-- Hosted-invoice reservation/finalization.  No organization or subscription
-- exists at this stage.  Redirect success is never consulted.
-- ============================================================
create or replace function public.hirelens_reserve_onboarding_invoice(
  p_public_reference text,
  p_status_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  onboarding public.customer_onboarding%rowtype;
  selected_plan public.billing_plans%rowtype;
  reservation public.onboarding_invoice_reservations%rowtype;
  invoice public.billing_invoices%rowtype;
begin
  if p_public_reference is null
     or p_public_reference !~ '^[A-Za-z0-9_-]{32,64}$'
     or p_status_token_hash is null
     or octet_length(p_status_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where public_reference = p_public_reference for update;
  if onboarding.id is null
     or onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  if onboarding.email_verified_at is null
     or onboarding.status not in ('email_verified','invoice_created') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'EMAIL_VERIFICATION_REQUIRED');
  end if;

  select * into selected_plan from public.billing_plans
  where id = onboarding.plan_id and is_active;
  if selected_plan.id is null or selected_plan.price_halalas is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PLAN_NOT_AVAILABLE');
  end if;
  if selected_plan.requires_cr_document
     and (onboarding.cr_document_path is null
          or onboarding.cr_document_sha256 is null
          or onboarding.cr_document_uploaded_at is null) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'CR_DOCUMENT_REQUIRED');
  end if;

  if onboarding.payment_invoice_id is not null then
    select * into invoice from public.billing_invoices
    where id = onboarding.payment_invoice_id
      and onboarding_id = onboarding.id;
    if invoice.id is not null then
      return jsonb_build_object(
        'status', 'existing', 'onboarding_id', onboarding.id,
        'invoice_id', invoice.id, 'plan_code', selected_plan.code,
        'amount_halalas', invoice.amount_halalas,
        'currency', invoice.currency,
        'hosted_payment_url', invoice.hosted_payment_url);
    end if;
  end if;

  select * into reservation from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id for update;
  if reservation.id is not null and reservation.status = 'finalized' then
    select * into invoice from public.billing_invoices
    where id = reservation.invoice_id;
    return jsonb_build_object(
      'status', 'existing', 'onboarding_id', onboarding.id,
      'reservation_id', reservation.id, 'invoice_id', invoice.id,
      'plan_code', selected_plan.code,
      'amount_halalas', reservation.amount_halalas,
      'currency', reservation.currency,
      'hosted_payment_url', invoice.hosted_payment_url);
  elsif reservation.id is not null and reservation.status = 'reserved' then
    -- A short lease prevents two provider calls.  After an interrupted Edge
    -- invocation, a retry reuses the exact provider idempotency key instead of
    -- remaining stuck forever or creating another invoice.
    if reservation.updated_at > now() - interval '2 minutes' then
      return jsonb_build_object(
        'status', 'in_progress', 'onboarding_id', onboarding.id,
        'reservation_id', reservation.id, 'plan_code', selected_plan.code,
        'amount_halalas', reservation.amount_halalas,
        'currency', reservation.currency);
    end if;
    if reservation.attempts >= 10 then
      return jsonb_build_object('status', 'in_progress',
                                'error_code', 'INVOICE_RETRY_LIMIT');
    end if;
    update public.onboarding_invoice_reservations
    set attempts = attempts + 1, next_retry_at = null,
        last_error_code = null
    where id = reservation.id returning * into reservation;
  elsif reservation.id is not null then
    if reservation.attempts >= 10
       or (reservation.next_retry_at is not null
           and reservation.next_retry_at > now()) then
      return jsonb_build_object('status', 'in_progress',
                                'error_code', 'INVOICE_RETRY_PENDING');
    end if;
    update public.onboarding_invoice_reservations
    set status = 'reserved', attempts = attempts + 1,
        next_retry_at = null, last_error_code = null
    where id = reservation.id returning * into reservation;
  else
    insert into public.onboarding_invoice_reservations
      (onboarding_id, plan_id, amount_halalas, currency,
       provider_idempotency_key, status, attempts)
    values
      (onboarding.id, selected_plan.id, selected_plan.price_halalas,
       selected_plan.currency, 'onboarding:' || onboarding.id::text,
       'reserved', 1)
    returning * into reservation;
  end if;

  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'invoice.reserved', 'system',
     'onboarding:' || onboarding.id::text || ':invoice_reserved',
     jsonb_build_object('plan_code', selected_plan.code,
                        'amount_halalas', reservation.amount_halalas,
                        'currency', reservation.currency))
  on conflict (event_key) do nothing;
  return jsonb_build_object(
    'status', 'reserved', 'onboarding_id', onboarding.id,
    'reservation_id', reservation.id, 'plan_code', selected_plan.code,
    'amount_halalas', reservation.amount_halalas,
    'currency', reservation.currency,
    'provider_idempotency_key', reservation.provider_idempotency_key);
end;
$$;
revoke all on function public.hirelens_reserve_onboarding_invoice(text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_reserve_onboarding_invoice(text, bytea)
  to service_role;

create or replace function public.hirelens_finalize_onboarding_invoice(
  p_reservation_id uuid,
  p_status_token_hash bytea,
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
  reservation public.onboarding_invoice_reservations%rowtype;
  onboarding public.customer_onboarding%rowtype;
  invoice public.billing_invoices%rowtype;
begin
  if p_status_token_hash is null or octet_length(p_status_token_hash) <> 32
     or p_provider_invoice_id is null
     or btrim(p_provider_invoice_id) !~ '^[A-Za-z0-9_-]{8,120}$'
     or p_hosted_payment_url is null
     or p_hosted_payment_url not like 'https://%'
     or length(p_hosted_payment_url) > 2048
     or (p_expires_at is not null
         and (p_expires_at <= now()
              or p_expires_at > now() + interval '30 days')) then
    raise exception using errcode = '22023', message = 'PROVIDER_INVOICE_INVALID';
  end if;
  select * into reservation from public.onboarding_invoice_reservations
  where id = p_reservation_id for update;
  if reservation.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_NOT_FOUND');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = reservation.onboarding_id for update;
  if onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  if reservation.status = 'finalized' then
    select * into invoice from public.billing_invoices
    where id = reservation.invoice_id;
    return jsonb_build_object(
      'status', 'existing', 'onboarding_id', onboarding.id,
      'reservation_id', reservation.id, 'invoice_id', invoice.id,
      'provider_invoice_id', invoice.provider_invoice_id,
      'hosted_payment_url', invoice.hosted_payment_url,
      'amount_halalas', invoice.amount_halalas,
      'currency', invoice.currency);
  end if;
  if reservation.status <> 'reserved'
     or onboarding.status <> 'email_verified'
     or onboarding.payment_invoice_id is not null
     or onboarding.plan_id <> reservation.plan_id then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_STATE_INVALID');
  end if;
  if exists (
    select 1 from public.billing_invoices as conflicting
    where conflicting.provider = 'moyasar'
      and conflicting.provider_invoice_id = btrim(p_provider_invoice_id)
      and conflicting.onboarding_id is distinct from onboarding.id
  ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVIDER_INVOICE_REPLAY');
  end if;

  insert into public.billing_invoices
    (organization_id, onboarding_id, plan_id, subscription_id, provider,
     provider_invoice_id, amount_halalas, currency, status,
     hosted_payment_url, description, expires_at)
  values
    (null, onboarding.id, reservation.plan_id, null, 'moyasar',
     btrim(p_provider_invoice_id), reservation.amount_halalas,
     reservation.currency, 'initiated', p_hosted_payment_url,
     'HireLens self-service onboarding', p_expires_at)
  returning * into invoice;

  update public.onboarding_invoice_reservations
  set status = 'finalized', provider_invoice_id = invoice.provider_invoice_id,
      invoice_id = invoice.id, finalized_at = now(), last_error_code = null
  where id = reservation.id;
  update public.customer_onboarding
  set payment_invoice_id = invoice.id, status = 'invoice_created',
      last_error_code = null
  where id = onboarding.id;
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'invoice.created', 'system',
     'onboarding:' || onboarding.id::text || ':invoice_created',
     jsonb_build_object('invoice_id', invoice.id,
                        'amount_halalas', invoice.amount_halalas,
                        'currency', invoice.currency));
  return jsonb_build_object(
    'status', 'created', 'onboarding_id', onboarding.id,
    'reservation_id', reservation.id, 'invoice_id', invoice.id,
    'provider_invoice_id', invoice.provider_invoice_id,
    'hosted_payment_url', invoice.hosted_payment_url,
    'amount_halalas', invoice.amount_halalas,
    'currency', invoice.currency);
end;
$$;
revoke all on function public.hirelens_finalize_onboarding_invoice(
  uuid, bytea, text, text, timestamptz)
  from public, anon, authenticated;
grant execute on function public.hirelens_finalize_onboarding_invoice(
  uuid, bytea, text, text, timestamptz) to service_role;

create or replace function public.hirelens_fail_onboarding_invoice(
  p_reservation_id uuid,
  p_error_code text
)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  update public.onboarding_invoice_reservations
  set status = 'failed', last_error_code = p_error_code,
      next_retry_at = now() + make_interval(
        mins => least(greatest(attempts, 1) * 2, 30))
  where id = p_reservation_id and status <> 'finalized';
end;
$$;
revoke all on function public.hirelens_fail_onboarding_invoice(uuid, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_fail_onboarding_invoice(uuid, text)
  to service_role;

-- Minimal trusted lookup used before the callback fetches the provider invoice.
-- It exposes no customer data and only returns an internally bound, finalized
-- onboarding invoice.  Unknown/unbound ids are indistinguishable from absent.
create or replace function public.hirelens_onboarding_invoice_for_callback(
  p_provider_invoice_id text
)
returns jsonb
language sql
stable
security definer
set search_path = ''
as $$
  select jsonb_build_object(
    'invoice_id', i.id,
    'onboarding_id', o.id,
    'reservation_id', r.id,
    'amount_halalas', i.amount_halalas,
    'currency', i.currency,
    'invoice_status', i.status)
  from public.billing_invoices as i
  join public.customer_onboarding as o
    on o.id = i.onboarding_id and o.payment_invoice_id = i.id
  join public.onboarding_invoice_reservations as r
    on r.onboarding_id = o.id and r.invoice_id = i.id
   and r.status = 'finalized' and r.plan_id = o.plan_id
   and r.amount_halalas = i.amount_halalas and r.currency = i.currency
  where p_provider_invoice_id ~ '^[A-Za-z0-9_-]{8,120}$'
    and i.provider = 'moyasar'
    and i.provider_invoice_id = p_provider_invoice_id
    and (
      (i.organization_id is null and i.subscription_id is null)
      or
      (i.organization_id = o.organization_id
       and i.subscription_id is not null
       and exists (
         select 1 from public.organization_subscriptions as s
         where s.id = i.subscription_id
           and s.organization_id = i.organization_id
           and s.plan_id = i.plan_id))
    );
$$;
revoke all on function public.hirelens_onboarding_invoice_for_callback(text)
  from public, anon, authenticated;
grant execute on function public.hirelens_onboarding_invoice_for_callback(text)
  to service_role;

-- Trusted callback application for onboarding invoices only.  The caller must
-- first fetch and verify the payment with Moyasar's secret server credential.
create or replace function public.hirelens_apply_paid_onboarding_invoice(
  p_provider_invoice_id text,
  p_provider_payment_id text,
  p_verified_onboarding_id uuid,
  p_verified_amount_halalas integer,
  p_verified_currency text,
  p_provider_status text,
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
  onboarding public.customer_onboarding%rowtype;
  webhook public.payment_webhook_events%rowtype;
  existing_transaction public.payment_transactions%rowtype;
  transaction_id uuid;
begin
  if p_provider_invoice_id is null
     or length(btrim(p_provider_invoice_id)) not between 8 and 120
     or p_provider_payment_id is null
     or length(btrim(p_provider_payment_id)) not between 8 and 120
     or p_event_key is null or length(btrim(p_event_key)) not between 8 and 200
     or (p_raw_payload_hash is not null
         and p_raw_payload_hash !~ '^[0-9a-f]{64}$')
     or (p_card_last_four is not null
         and p_card_last_four !~ '^[0-9]{4}$')
     or length(coalesce(p_payment_method, '')) > 40
     or length(coalesce(p_card_network, '')) > 40 then
    raise exception using errcode = '22023', message = 'VERIFIED_PAYMENT_INPUT_INVALID';
  end if;

  select * into invoice from public.billing_invoices
  where provider = 'moyasar'
    and provider_invoice_id = btrim(p_provider_invoice_id)
    and onboarding_id is not null
  for update;
  if invoice.id is null then
    insert into public.payment_webhook_events
      (provider, provider_event_key, payload_hash, status,
       error_code, processed_at)
    values
      ('moyasar', btrim(p_event_key), p_raw_payload_hash, 'rejected',
       'UNKNOWN_ONBOARDING_INVOICE', now())
    on conflict (provider, provider_event_key) do nothing;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'UNKNOWN_ONBOARDING_INVOICE');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = invoice.onboarding_id for update;

  insert into public.payment_webhook_events
    (provider, provider_event_key, payload_hash, status,
     invoice_id, onboarding_id)
  values
    ('moyasar', btrim(p_event_key), p_raw_payload_hash, 'received',
     invoice.id, onboarding.id)
  on conflict (provider, provider_event_key) do nothing
  returning * into webhook;
  if webhook.id is null then
    select * into webhook from public.payment_webhook_events
    where provider = 'moyasar' and provider_event_key = btrim(p_event_key);
    if webhook.invoice_id is distinct from invoice.id
       or webhook.onboarding_id is distinct from onboarding.id
       or (webhook.payload_hash is not null and p_raw_payload_hash is not null
           and webhook.payload_hash <> p_raw_payload_hash) then
      return jsonb_build_object('status', 'rejected',
                                'error_code', 'PAYMENT_EVENT_REPLAY_MISMATCH');
    end if;
    if invoice.status = 'paid' then
      return jsonb_build_object('status', 'already_processed',
                                'onboarding_id', onboarding.id,
                                'invoice_id', invoice.id);
    end if;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAYMENT_EVENT_ALREADY_SEEN',
                              'onboarding_id', onboarding.id);
  end if;

  select * into existing_transaction from public.payment_transactions
  where provider_payment_id = btrim(p_provider_payment_id);
  if existing_transaction.id is not null
     and existing_transaction.invoice_id <> invoice.id then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'PAYMENT_ID_REPLAY',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAYMENT_ID_REPLAY');
  end if;
  if existing_transaction.id is not null and invoice.status <> 'paid' then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'PAYMENT_STATE_INCONSISTENT',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAYMENT_STATE_INCONSISTENT');
  end if;

  if lower(btrim(coalesce(p_provider_status, ''))) <> 'paid' then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'PROVIDER_PAYMENT_NOT_PAID',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVIDER_PAYMENT_NOT_PAID');
  end if;
  if p_verified_onboarding_id is distinct from onboarding.id
     or onboarding.payment_invoice_id <> invoice.id then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'INVOICE_ONBOARDING_MISMATCH',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INVOICE_ONBOARDING_MISMATCH');
  end if;

  if p_verified_amount_halalas is distinct from invoice.amount_halalas
     or upper(coalesce(p_verified_currency, '')) <> invoice.currency then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'INVOICE_VERIFICATION_MISMATCH',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INVOICE_VERIFICATION_MISMATCH');
  end if;
  if invoice.status = 'paid' then
    update public.payment_webhook_events
    set status = 'processed', processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'already_processed',
                              'onboarding_id', onboarding.id,
                              'invoice_id', invoice.id);
  end if;
  if invoice.status <> 'initiated'
     or onboarding.status <> 'invoice_created' then
    update public.payment_webhook_events
    set status = 'rejected', error_code = 'INVOICE_STATE_INVALID',
        processed_at = now()
    where id = webhook.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INVOICE_STATE_INVALID');
  end if;

  insert into public.payment_transactions
    (organization_id, onboarding_id, invoice_id, provider_payment_id,
     status, amount_halalas, currency, payment_method, card_network,
     card_last_four, paid_at, raw_payload_hash)
  values
    (null, onboarding.id, invoice.id, btrim(p_provider_payment_id),
     'paid', invoice.amount_halalas, invoice.currency,
     nullif(btrim(coalesce(p_payment_method, '')), ''),
     nullif(btrim(coalesce(p_card_network, '')), ''),
     nullif(btrim(coalesce(p_card_last_four, '')), ''),
     coalesce(p_paid_at, now()), p_raw_payload_hash)
  returning id into transaction_id;
  update public.billing_invoices
  set status = 'paid', paid_at = coalesce(p_paid_at, now())
  where id = invoice.id and status = 'initiated';
  update public.customer_onboarding
  set status = 'paid', last_error_code = null
  where id = onboarding.id and status = 'invoice_created';
  update public.payment_webhook_events
  set status = 'processed', processed_at = now()
  where id = webhook.id;
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'payment.verified', 'provider',
     'onboarding:' || onboarding.id::text || ':payment_verified',
     jsonb_build_object('invoice_id', invoice.id,
                        'transaction_id', transaction_id,
                        'amount_halalas', invoice.amount_halalas,
                        'currency', invoice.currency));
  insert into public.notification_outbox
    (onboarding_id, template_code, recipient_email,
     safe_template_data, dedupe_key)
  values
    (onboarding.id, 'customer_payment_confirmed', onboarding.owner_email,
     '{}'::jsonb,
     extensions.digest(convert_to(
       'customer_payment_confirmed:' || onboarding.id::text, 'UTF8'),
       'sha256'))
  on conflict (dedupe_key) do nothing;
  return jsonb_build_object('status', 'applied',
                            'onboarding_id', onboarding.id,
                            'invoice_id', invoice.id);
end;
$$;
revoke all on function public.hirelens_apply_paid_onboarding_invoice(
  text, text, uuid, integer, text, text, text, text, text,
  timestamptz, text, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_apply_paid_onboarding_invoice(
  text, text, uuid, integer, text, text, text, text, text,
  timestamptz, text, text)
  to service_role;

-- Secure replacement of the earlier draft: it validates the internal paid
-- invoice, reservation snapshot and payment transaction before creating one
-- queued job.  It never creates an auth user, organization or subscription.
create or replace function public.hirelens_prepare_customer_provisioning(
  p_onboarding_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  onboarding public.customer_onboarding%rowtype;
  invoice public.billing_invoices%rowtype;
  reservation public.onboarding_invoice_reservations%rowtype;
  selected_plan public.billing_plans%rowtype;
  job public.provisioning_jobs%rowtype;
begin
  if p_onboarding_id is null then
    raise exception using errcode = '22023', message = 'ONBOARDING_ID_REQUIRED';
  end if;
  select * into onboarding from public.customer_onboarding
  where id = p_onboarding_id for update;
  if onboarding.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_NOT_FOUND');
  end if;
  select * into invoice from public.billing_invoices
  where id = onboarding.payment_invoice_id
    and onboarding_id = onboarding.id for update;
  select * into reservation from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id;
  select * into selected_plan from public.billing_plans
  where id = onboarding.plan_id;
  if invoice.id is null or invoice.status <> 'paid'
     or invoice.plan_id <> onboarding.plan_id
     or reservation.id is null or reservation.status <> 'finalized'
     or reservation.invoice_id <> invoice.id
     or reservation.plan_id <> onboarding.plan_id
     or reservation.amount_halalas <> invoice.amount_halalas
     or reservation.currency <> invoice.currency
     or selected_plan.id is null
     or selected_plan.price_halalas is null
     or selected_plan.price_halalas <> invoice.amount_halalas
     or selected_plan.currency <> invoice.currency
     or not exists (
       select 1 from public.payment_transactions as t
       where t.invoice_id = invoice.id and t.onboarding_id = onboarding.id
         and t.status = 'paid'
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAID_INVOICE_PROOF_INVALID');
  end if;

  select * into job from public.provisioning_jobs
  where onboarding_id = onboarding.id;
  if job.id is not null then
    return jsonb_build_object('status', 'already_prepared',
                              'job_id', job.id,
                              'job_status', job.status,
                              'current_step', job.current_step);
  end if;
  if onboarding.status <> 'paid'
     or onboarding.organization_id is not null
     or onboarding.owner_user_id is not null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_ALREADY_USED');
  end if;

  insert into public.provisioning_jobs
    (onboarding_id, status, idempotency_key, current_step)
  values
    (onboarding.id, 'queued', 'provision:' || onboarding.id::text, 'start')
  returning * into job;
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'provisioning.prepared', 'system',
     'onboarding:' || onboarding.id::text || ':provisioning_prepared',
     jsonb_build_object('job_id', job.id, 'invoice_id', invoice.id,
                        'plan_code', selected_plan.code));
  return jsonb_build_object('status', 'prepared', 'job_id', job.id,
                            'job_status', job.status,
                            'current_step', job.current_step);
end;
$$;
revoke all on function public.hirelens_prepare_customer_provisioning(uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_prepare_customer_provisioning(uuid)
  to service_role;

-- ============================================================
-- Provisioning lease and deterministic tenant materialization.
-- ============================================================
create or replace function public.hirelens_claim_provisioning_job(
  p_onboarding_id uuid,
  p_worker_id text,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
begin
  if p_worker_id is null or length(btrim(p_worker_id)) not between 1 and 120
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'PROVISIONING_LEASE_INVALID';
  end if;
  if p_onboarding_id is null then
    select * into job from public.provisioning_jobs
    where status in ('queued','failed','processing')
      and (next_retry_at is null or next_retry_at <= now())
      and (status <> 'processing' or locked_at is null
           or locked_at <= now() - interval '5 minutes')
    order by created_at
    limit 1
    for update skip locked;
  else
    select * into job from public.provisioning_jobs
    where onboarding_id = p_onboarding_id for update;
  end if;
  if job.id is null then
    return jsonb_build_object('status', 'none', 'job_status', 'none');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id for update;

  if job.status = 'processing'
     and job.lease_token_hash = p_lease_token_hash then
    return jsonb_build_object(
      'status', 'claimed', 'job_id', job.id,
      'job_status', job.status, 'current_step', job.current_step,
      'onboarding_id', onboarding.id,
      'organization_id', onboarding.organization_id,
      'owner_user_id', onboarding.owner_user_id,
      'document_path', onboarding.cr_document_path,
      'document_sha256', onboarding.cr_document_sha256,
      'document_mime', onboarding.cr_document_mime,
      'document_size_bytes', onboarding.cr_document_size_bytes);
  end if;
  if job.status in ('completed','waiting_integration') then
    return jsonb_build_object('status', job.status, 'job_id', job.id,
                              'current_step', job.current_step,
                              'onboarding_id', onboarding.id,
                              'organization_id', onboarding.organization_id);
  end if;
  if job.status = 'processing'
     and job.locked_at is not null
     and job.locked_at > now() - interval '5 minutes' then
    return jsonb_build_object('status', 'busy');
  end if;
  if job.attempts >= 5
     or (job.next_retry_at is not null and job.next_retry_at > now()) then
    return jsonb_build_object('status', 'retry_pending');
  end if;
  if job.status not in ('queued','processing','failed')
     or onboarding.status not in ('paid','provisioning','failed') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_STATE_INVALID');
  end if;

  if onboarding.status in ('paid','failed') then
    update public.customer_onboarding
    set status = 'provisioning', last_error_code = null
    where id = onboarding.id;
  end if;
  update public.provisioning_jobs
  set status = 'processing', attempts = attempts + 1,
      locked_at = now(), locked_by = btrim(p_worker_id),
      lease_token_hash = p_lease_token_hash,
      next_retry_at = null, last_error_code = null
  where id = job.id returning * into job;
  return jsonb_build_object(
    'status', 'claimed', 'job_id', job.id,
    'job_status', job.status, 'current_step', job.current_step,
    'onboarding_id', onboarding.id,
    'organization_id', onboarding.organization_id,
    'owner_user_id', onboarding.owner_user_id,
    'document_path', onboarding.cr_document_path,
    'document_sha256', onboarding.cr_document_sha256,
    'document_mime', onboarding.cr_document_mime,
    'document_size_bytes', onboarding.cr_document_size_bytes);
end;
$$;
revoke all on function public.hirelens_claim_provisioning_job(
  uuid, text, bytea) from public, anon, authenticated;
grant execute on function public.hirelens_claim_provisioning_job(
  uuid, text, bytea) to service_role;

create or replace function public.hirelens_materialize_customer_account(
  p_job_id uuid,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
  invoice public.billing_invoices%rowtype;
  selected_plan public.billing_plans%rowtype;
  org_id uuid;
  org_slug text;
  integration public.organization_integrations%rowtype;
  created_subscription_id uuid;
  period_start timestamptz;
  period_end timestamptz;
begin
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id for update;
  select * into invoice from public.billing_invoices
  where id = onboarding.payment_invoice_id
    and onboarding_id = onboarding.id and status = 'paid';
  select * into selected_plan from public.billing_plans
  where id = onboarding.plan_id;
  if onboarding.status <> 'provisioning'
     or invoice.id is null or selected_plan.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAID_ONBOARDING_REQUIRED');
  end if;

  -- A retry after the materialization transaction committed must recover the
  -- payload without rewriting tenant rows or moving the durable step backward.
  if job.current_step in ('owner_user', 'membership') then
    org_id := onboarding.organization_id;
    select s.id into created_subscription_id
    from public.organization_subscriptions as s
    where s.organization_id = org_id
      and s.plan_id = selected_plan.id and s.status = 'active';
    select * into integration from public.organization_integrations
    where organization_id = org_id
      and provider = onboarding.integration_provider
      and provider_email = onboarding.integration_email
    order by created_at
    limit 1;
    if org_id is null or integration.id is null
       or job.organization_id is distinct from org_id
       or created_subscription_id is null
       or invoice.organization_id is distinct from org_id
       or invoice.subscription_id is distinct from created_subscription_id
       or not exists (
         select 1 from public.organization_profiles as op
         where op.organization_id = org_id)
       or not exists (
         select 1 from public.organization_settings as os
         where os.organization_id = org_id)
       or exists (
         select 1 from public.payment_transactions as payment
         where payment.invoice_id = invoice.id
           and payment.organization_id is distinct from org_id) then
      return jsonb_build_object(
        'status', 'rejected',
        'error_code', 'PROVISIONING_MATERIALIZATION_INCOMPLETE');
    end if;
    return jsonb_build_object(
      'status', 'materialized', 'job_id', job.id,
      'job_status', job.status, 'current_step', job.current_step,
      'onboarding_id', onboarding.id, 'organization_id', org_id,
      'integration_id', integration.id, 'plan_code', selected_plan.code,
      'owner_email', onboarding.owner_email,
      'owner_full_name', onboarding.owner_full_name,
      'document_path', onboarding.cr_document_path,
      'document_sha256', onboarding.cr_document_sha256,
      'document_mime', onboarding.cr_document_mime,
      'document_size_bytes', onboarding.cr_document_size_bytes);
  elsif job.current_step <> 'start' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_STEP_INVALID');
  end if;

  org_id := onboarding.organization_id;
  if org_id is null then
    org_slug := 'org-' || replace(onboarding.id::text, '-', '');
    begin
      insert into public.organizations (name, slug, status)
      values (btrim(onboarding.legal_name_ar), org_slug, 'suspended')
      returning id into org_id;
    exception when unique_violation then
      raise exception using errcode = '23505',
        message = 'ORGANIZATION_SLUG_COLLISION';
    end;
    update public.customer_onboarding
    set organization_id = org_id where id = onboarding.id;
  elsif job.organization_id is not null
        and job.organization_id <> org_id then
    raise exception using errcode = '23514',
      message = 'PROVISIONING_TENANT_MISMATCH';
  end if;

  insert into public.organization_profiles (
    organization_id, legal_name_ar, legal_name_en,
    commercial_registration_number, vat_number, industry, company_size,
    country_code, city, billing_address, website,
    expected_monthly_cv_volume, billing_email)
  values (
    org_id, onboarding.legal_name_ar, onboarding.legal_name_en,
    onboarding.commercial_registration_number, onboarding.vat_number,
    onboarding.industry, onboarding.company_size, onboarding.country_code,
    onboarding.city, onboarding.billing_address, onboarding.website,
    onboarding.expected_monthly_cv_volume, onboarding.billing_email)
  on conflict (organization_id) do nothing;

  period_start := coalesce(invoice.paid_at, now());
  period_end := period_start + case
    when selected_plan.billing_interval = 'yearly' then interval '1 year'
    else interval '1 month'
  end;
  insert into public.organization_subscriptions (
    organization_id, plan_id, status, starts_at,
    current_period_start, current_period_end)
  values (
    org_id, selected_plan.id, 'active', period_start,
    period_start, period_end)
  on conflict (organization_id) do update
  set plan_id = excluded.plan_id,
      status = 'active',
      current_period_start = excluded.current_period_start,
      current_period_end = excluded.current_period_end,
      grace_period_ends_at = null,
      canceled_at = null
  where public.organization_subscriptions.plan_id = excluded.plan_id
    and public.organization_subscriptions.status in ('trialing','active');

  if not exists (
    select 1 from public.organization_subscriptions as s
    where s.organization_id = org_id and s.plan_id = selected_plan.id
      and s.status = 'active'
  ) then
    raise exception using errcode = '23514',
      message = 'SUBSCRIPTION_IDEMPOTENCY_CONFLICT';
  end if;
  select s.id into created_subscription_id
  from public.organization_subscriptions as s
  where s.organization_id = org_id
    and s.plan_id = selected_plan.id and s.status = 'active';
  if created_subscription_id is null
     or (invoice.organization_id is not null
         and invoice.organization_id <> org_id)
     or (invoice.subscription_id is not null
         and invoice.subscription_id <> created_subscription_id) then
    raise exception using errcode = '23514',
      message = 'BILLING_TENANT_BINDING_CONFLICT';
  end if;

  update public.billing_invoices
  set organization_id = org_id,
      subscription_id = created_subscription_id
  where id = invoice.id and onboarding_id = onboarding.id;
  update public.payment_transactions
  set organization_id = org_id
  where invoice_id = invoice.id and onboarding_id = onboarding.id
    and (organization_id is null or organization_id = org_id);
  if exists (
    select 1 from public.payment_transactions as payment
    where payment.invoice_id = invoice.id
      and payment.organization_id is distinct from org_id
  ) then
    raise exception using errcode = '23514',
      message = 'PAYMENT_TENANT_BINDING_CONFLICT';
  end if;

  insert into public.organization_settings (
    organization_id, cv_limit, user_limit, storage_prefix,
    inbox_label, historical_import_days)
  values (
    org_id, selected_plan.cv_limit, selected_plan.user_limit,
    org_id::text || '/', onboarding.inbox_label,
    onboarding.historical_import_days)
  on conflict (organization_id) do nothing;

  insert into public.organization_integrations (
    organization_id, provider, external_account_id, secret_reference,
    configuration, is_active, provider_email, status, granted_scopes)
  values (
    org_id, onboarding.integration_provider, null, null,
    '{}'::jsonb, false, onboarding.integration_email, 'pending', '{}'::text[])
  on conflict on constraint organization_integrations_org_provider_account_key
  do nothing
  returning * into integration;
  if integration.id is null then
    select * into integration from public.organization_integrations
    where organization_id = org_id
      and provider = onboarding.integration_provider
      and external_account_id is null;
    if integration.id is null
       or integration.provider_email is distinct from onboarding.integration_email then
      raise exception using errcode = '23505',
        message = 'INTEGRATION_IDEMPOTENCY_CONFLICT';
    end if;
  end if;

  update public.provisioning_jobs
  set organization_id = org_id, current_step = 'owner_user'
  where id = job.id returning * into job;
  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  values
    (onboarding.id, org_id, 'tenant.materialized', 'system',
     'onboarding:' || onboarding.id::text || ':tenant_materialized',
     jsonb_build_object('organization_id', org_id,
                        'plan_code', selected_plan.code,
                        'integration_id', integration.id))
  on conflict (event_key) do nothing;
  return jsonb_build_object(
    'status', 'materialized', 'job_id', job.id,
    'job_status', job.status, 'current_step', job.current_step,
    'onboarding_id', onboarding.id, 'organization_id', org_id,
    'integration_id', integration.id, 'plan_code', selected_plan.code,
    'owner_email', onboarding.owner_email,
    'owner_full_name', onboarding.owner_full_name,
    'document_path', onboarding.cr_document_path,
    'document_sha256', onboarding.cr_document_sha256,
    'document_mime', onboarding.cr_document_mime,
    'document_size_bytes', onboarding.cr_document_size_bytes);
end;
$$;
revoke all on function public.hirelens_materialize_customer_account(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_materialize_customer_account(uuid, bytea)
  to service_role;

create or replace function public.hirelens_resolve_provisioning_owner(
  p_job_id uuid,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
  owner_id uuid;
begin
  select * into job from public.provisioning_jobs where id = p_job_id;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id;
  select u.id into owner_id from auth.users as u
  where lower(u.email) = onboarding.owner_email
  order by u.created_at limit 1;
  if owner_id is null then
    return jsonb_build_object('status', 'not_found',
                              'job_id', job.id,
                              'current_step', job.current_step);
  end if;
  return jsonb_build_object('status', 'found', 'job_id', job.id,
                            'current_step', job.current_step,
                            'owner_user_id', owner_id);
end;
$$;
revoke all on function public.hirelens_resolve_provisioning_owner(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_resolve_provisioning_owner(uuid, bytea)
  to service_role;

create or replace function public.hirelens_advance_provisioning_job(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_expected_step text,
  p_next_step text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
begin
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  if job.current_step = p_next_step then
    return jsonb_build_object('status', 'advanced', 'job_id', job.id,
                              'job_status', job.status,
                              'current_step', job.current_step,
                              'onboarding_id', job.onboarding_id,
                              'organization_id', job.organization_id);
  end if;
  if job.current_step <> p_expected_step
     or not (p_expected_step = 'owner_user' and p_next_step = 'membership') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_STEP_INVALID');
  end if;
  update public.provisioning_jobs set current_step = p_next_step
  where id = job.id returning * into job;
  return jsonb_build_object('status', 'advanced', 'job_id', job.id,
                            'job_status', job.status,
                            'current_step', job.current_step,
                            'onboarding_id', job.onboarding_id,
                            'organization_id', job.organization_id);
end;
$$;
revoke all on function public.hirelens_advance_provisioning_job(
  uuid, bytea, text, text) from public, anon, authenticated;
grant execute on function public.hirelens_advance_provisioning_job(
  uuid, bytea, text, text) to service_role;

create or replace function public.hirelens_finalize_onboarding_document_move(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_final_path text,
  p_sha256 text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
begin
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash
     or job.organization_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id for update;
  if onboarding.cr_document_path is null then
    return jsonb_build_object('status', 'not_required');
  end if;
  if p_sha256 is distinct from onboarding.cr_document_sha256
     or p_final_path is null or p_final_path <> lower(p_final_path)
     or p_final_path !~ '^organizations/[0-9a-f-]{36}/onboarding/cr/[0-9a-f-]{36}[.](pdf|jpg|png)$'
     or p_final_path not like
          'organizations/' || job.organization_id::text || '/onboarding/cr/%' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'DOCUMENT_MOVE_INVALID');
  end if;
  if onboarding.cr_document_path = p_final_path then
    return jsonb_build_object('status', 'moved',
                              'document_path', p_final_path);
  end if;
  update public.customer_onboarding
  set cr_document_path = p_final_path
  where id = onboarding.id;
  return jsonb_build_object('status', 'moved',
                            'document_path', p_final_path);
end;
$$;
revoke all on function public.hirelens_finalize_onboarding_document_move(
  uuid, bytea, text, text) from public, anon, authenticated;
grant execute on function public.hirelens_finalize_onboarding_document_move(
  uuid, bytea, text, text) to service_role;

create or replace function public.hirelens_finalize_customer_account(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_owner_user_id uuid,
  p_internal_admin_email text default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
  selected_plan public.billing_plans%rowtype;
  auth_email text;
  profile_active boolean;
begin
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash
     or job.current_step <> 'membership'
     or job.organization_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id for update;
  if onboarding.status <> 'provisioning'
     or onboarding.organization_id is distinct from job.organization_id
     or not exists (
       select 1 from public.billing_invoices as paid_invoice
       where paid_invoice.id = onboarding.payment_invoice_id
         and paid_invoice.onboarding_id = onboarding.id
         and paid_invoice.organization_id = job.organization_id
         and paid_invoice.status = 'paid')
     or not exists (
       select 1 from public.organization_subscriptions as active_subscription
       where active_subscription.organization_id = job.organization_id
         and active_subscription.plan_id = onboarding.plan_id
         and active_subscription.status = 'active'
         and (active_subscription.current_period_end is null
              or active_subscription.current_period_end > now())) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ACCOUNT_CONTEXT_INVALID');
  end if;
  select lower(u.email) into auth_email from auth.users as u
  where u.id = p_owner_user_id;
  if auth_email is null or auth_email <> onboarding.owner_email then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OWNER_AUTH_IDENTITY_MISMATCH');
  end if;

  select p.is_active into profile_active from public.profiles as p
  where p.id = p_owner_user_id;
  if not found then
    insert into public.profiles (id, email, full_name, role, is_active)
    values (p_owner_user_id, onboarding.owner_email,
            onboarding.owner_full_name, 'owner', true);
    profile_active := true;
  end if;
  if not coalesce(profile_active, false) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OWNER_PROFILE_INACTIVE');
  end if;
  update public.profiles
  set role = 'owner',
      full_name = coalesce(nullif(btrim(full_name), ''),
                           onboarding.owner_full_name)
  where id = p_owner_user_id and is_active;

  insert into public.organization_members
    (organization_id, user_id, role, is_active)
  values (job.organization_id, p_owner_user_id, 'owner', true)
  on conflict (organization_id, user_id) do update
  set role = 'owner', is_active = true;
  update public.organizations set status = 'active'
  where id = job.organization_id and status = 'suspended';
  update public.customer_onboarding
  set owner_user_id = p_owner_user_id, status = 'account_created'
  where id = onboarding.id and status = 'provisioning';
  update public.customer_onboarding
  set status = 'waiting_integration'
  where id = onboarding.id and status = 'account_created';
  update public.provisioning_jobs
  set status = 'waiting_integration', current_step = 'waiting_integration',
      locked_at = null, locked_by = null, lease_token_hash = null,
      last_error_code = null
  where id = job.id returning * into job;

  select * into selected_plan from public.billing_plans
  where id = onboarding.plan_id;
  insert into public.notification_outbox
    (organization_id, onboarding_id, template_code, recipient_email,
     safe_template_data, dedupe_key)
  values
    (job.organization_id, onboarding.id, 'customer_welcome',
     onboarding.owner_email,
     '{}'::jsonb,
     extensions.digest(convert_to(
       'customer_welcome:' || onboarding.id::text, 'UTF8'),
       'sha256'))
  on conflict (dedupe_key) do nothing;
  if p_internal_admin_email is not null then
    if lower(btrim(p_internal_admin_email)) !~
       '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
       or length(p_internal_admin_email) > 254 then
      raise exception using errcode = '22023',
        message = 'INTERNAL_NOTIFICATION_EMAIL_INVALID';
    end if;
    insert into public.notification_outbox
      (organization_id, onboarding_id, template_code, recipient_email,
       safe_template_data, dedupe_key)
    values
      (job.organization_id, onboarding.id, 'internal_new_paid_subscription',
       lower(btrim(p_internal_admin_email)),
       '{}'::jsonb,
       extensions.digest(convert_to(
         'internal_new_paid_subscription:' || onboarding.id::text, 'UTF8'),
         'sha256'))
    on conflict (dedupe_key) do nothing;
  end if;

  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  values
    (onboarding.id, job.organization_id, 'account.created', 'system',
     'onboarding:' || onboarding.id::text || ':account_created',
     jsonb_build_object('organization_id', job.organization_id,
                        'owner_user_id', p_owner_user_id,
                        'status', 'waiting_integration'))
  on conflict (event_key) do nothing;
  return jsonb_build_object(
    'status', 'waiting_integration', 'job_id', job.id,
    'job_status', job.status, 'current_step', job.current_step,
    'onboarding_id', onboarding.id,
    'organization_id', job.organization_id,
    'owner_user_id', p_owner_user_id);
end;
$$;
revoke all on function public.hirelens_finalize_customer_account(
  uuid, bytea, uuid, text) from public, anon, authenticated;
grant execute on function public.hirelens_finalize_customer_account(
  uuid, bytea, uuid, text) to service_role;

create or replace function public.hirelens_fail_provisioning_job(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_error_code text,
  p_internal_admin_email text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  if p_internal_admin_email is null
     or lower(btrim(p_internal_admin_email)) !~
          '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
     or length(p_internal_admin_email) > 254 then
    raise exception using errcode = '22023',
      message = 'INTERNAL_NOTIFICATION_EMAIL_INVALID';
  end if;
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  update public.provisioning_jobs
  set status = 'failed', last_error_code = p_error_code,
      next_retry_at = case
        when attempts >= 5 then null
        else now() + make_interval(
          mins => least((power(2, least(greatest(attempts, 1), 5)))::integer, 30))
      end,
      locked_at = null, locked_by = null, lease_token_hash = null
  where id = job.id returning * into job;
  update public.customer_onboarding
  set status = 'failed', last_error_code = p_error_code
  where id = job.onboarding_id and status = 'provisioning'
  returning * into onboarding;
  if job.attempts >= 5 then
    if onboarding.id is null then
      select * into onboarding from public.customer_onboarding
      where id = job.onboarding_id;
    end if;
    insert into public.notification_outbox
      (organization_id, onboarding_id, template_code, recipient_email,
       safe_template_data, dedupe_key)
    values
      (job.organization_id, job.onboarding_id, 'provisioning_failed',
       lower(btrim(p_internal_admin_email)), '{}'::jsonb,
       extensions.digest(convert_to(
         'provisioning_failed:' || job.onboarding_id::text, 'UTF8'),
         'sha256'))
    on conflict (dedupe_key) do nothing;
  end if;
  return jsonb_build_object(
                            'status', case when job.attempts >= 5
                                           then 'failed'
                                           else 'retry_scheduled' end,
                            'job_id', job.id,
                            'job_status', job.status,
                            'current_step', job.current_step,
                            'onboarding_id', job.onboarding_id,
                            'organization_id', job.organization_id);
end;
$$;
revoke all on function public.hirelens_fail_provisioning_job(
  uuid, bytea, text, text) from public, anon, authenticated;
grant execute on function public.hirelens_fail_provisioning_job(
  uuid, bytea, text, text) to service_role;

-- ============================================================
-- Notification outbox: lease-bound delivery, bounded retries and dynamic
-- delivery payloads. PII needed by a message is assembled transiently by a
-- service-only RPC; it is never copied into safe_template_data or events.
-- ============================================================
create or replace function public.hirelens_claim_notification(
  p_notification_id uuid,
  p_worker_id text,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  outbox_row public.notification_outbox%rowtype;
begin
  if p_worker_id is null or length(btrim(p_worker_id)) not between 1 and 120
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'NOTIFICATION_LEASE_INVALID';
  end if;

  select n.* into outbox_row
  from public.notification_outbox as n
  where (p_notification_id is null or n.id = p_notification_id)
    and n.attempts < 10
    and (
      (n.status in ('pending', 'failed')
       and (n.next_retry_at is null or n.next_retry_at <= now()))
      or
      (n.status = 'sending'
       and (n.locked_at is null
            or n.locked_at <= now() - interval '5 minutes'))
    )
  order by n.created_at, n.id
  limit 1
  for update skip locked;

  if outbox_row.id is null then
    return jsonb_build_object('status', 'none');
  end if;

  update public.notification_outbox
  set status = 'sending',
      attempts = attempts + 1,
      locked_at = now(),
      locked_by = btrim(p_worker_id),
      lease_token_hash = p_lease_token_hash,
      next_retry_at = null,
      last_error_code = null
  where id = outbox_row.id
  returning * into outbox_row;

  return jsonb_build_object(
    'status', 'sending',
    'id', outbox_row.id,
    'template_code', outbox_row.template_code,
    'recipient_email', outbox_row.recipient_email,
    'attempts', outbox_row.attempts);
end;
$$;
revoke all on function public.hirelens_claim_notification(uuid, text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_claim_notification(uuid, text, bytea)
  to service_role;

create or replace function public.hirelens_notification_delivery_payload(
  p_notification_id uuid,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  outbox_row public.notification_outbox%rowtype;
  onboarding public.customer_onboarding%rowtype;
  selected_plan public.billing_plans%rowtype;
  invoice public.billing_invoices%rowtype;
  integration public.organization_integrations%rowtype;
  account_created_at timestamptz;
  activated_at timestamptz;
  payload jsonb;
begin
  select * into outbox_row
  from public.notification_outbox
  where id = p_notification_id;
  if outbox_row.id is null
     or outbox_row.status <> 'sending'
     or outbox_row.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32
     or outbox_row.locked_at is null
     or outbox_row.locked_at <= now() - interval '10 minutes' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'NOTIFICATION_LEASE_INVALID');
  end if;

  if outbox_row.onboarding_id is not null then
    select * into onboarding from public.customer_onboarding
    where id = outbox_row.onboarding_id;
    select * into selected_plan from public.billing_plans
    where id = onboarding.plan_id;
    if onboarding.payment_invoice_id is not null then
      select * into invoice from public.billing_invoices
      where id = onboarding.payment_invoice_id;
    end if;
    if onboarding.organization_id is not null then
      select * into integration from public.organization_integrations
      where organization_id = onboarding.organization_id
        and provider = onboarding.integration_provider
        and provider_email = onboarding.integration_email
      order by created_at
      limit 1;
    end if;
    select min(e.created_at) into account_created_at
    from public.onboarding_events as e
    where e.onboarding_id = onboarding.id
      and e.event_type = 'account.created';
    select min(e.created_at) into activated_at
    from public.onboarding_events as e
    where e.onboarding_id = onboarding.id
      and e.event_type = 'integration.connected';
  end if;

  payload := case outbox_row.template_code
    when 'verify_owner_email' then
      jsonb_build_object(
        'public_reference', onboarding.public_reference)
    when 'customer_payment_confirmed' then
      jsonb_build_object(
        'public_reference', onboarding.public_reference,
        'plan_name_ar', selected_plan.name_ar)
    when 'customer_welcome' then
      jsonb_build_object(
        'public_reference', onboarding.public_reference,
        'plan_name_ar', selected_plan.name_ar,
        'support_email', '')
    when 'internal_new_paid_subscription' then
      jsonb_build_object(
        'legal_name_ar', onboarding.legal_name_ar,
        'commercial_registration_number',
          onboarding.commercial_registration_number,
        'vat_number', onboarding.vat_number,
        'plan_name_ar', selected_plan.name_ar,
        'amount_halalas', invoice.amount_halalas,
        'currency', invoice.currency,
        'invoice_id', invoice.id,
        'paid_at', invoice.paid_at,
        'owner_full_name', onboarding.owner_full_name,
        'owner_email', onboarding.owner_email,
        'owner_mobile_e164', onboarding.owner_mobile_e164,
        'integration_email', onboarding.integration_email,
        'integration_status', coalesce(integration.status, 'pending'),
        'organization_id', onboarding.organization_id,
        'account_created_at', account_created_at,
        'activated_at', activated_at)
    when 'provisioning_failed' then
      jsonb_build_object(
        'error_code', onboarding.last_error_code,
        'onboarding_reference', onboarding.public_reference)
    else null
  end;

  if onboarding.id is null or selected_plan.id is null or payload is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'NOTIFICATION_PAYLOAD_UNAVAILABLE');
  end if;
  return jsonb_build_object('status', 'ready', 'payload', payload);
end;
$$;
revoke all on function public.hirelens_notification_delivery_payload(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_notification_delivery_payload(uuid, bytea)
  to service_role;

create or replace function public.hirelens_complete_notification(
  p_notification_id uuid,
  p_lease_token_hash bytea,
  p_provider_message_id text default null
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  outbox_row public.notification_outbox%rowtype;
begin
  if p_provider_message_id is not null
     and (length(p_provider_message_id) not between 1 and 200
          or p_provider_message_id ~ '[[:cntrl:]]') then
    raise exception using errcode = '22023', message = 'PROVIDER_MESSAGE_ID_INVALID';
  end if;
  update public.notification_outbox
  set status = 'sent',
      provider_message_id = p_provider_message_id,
      sent_at = coalesce(sent_at, now()),
      next_retry_at = null,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      last_error_code = null
  where id = p_notification_id
    and status = 'sending'
    and lease_token_hash = p_lease_token_hash
    and p_lease_token_hash is not null
    and octet_length(p_lease_token_hash) = 32
  returning * into outbox_row;
  if outbox_row.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'NOTIFICATION_LEASE_INVALID');
  end if;
  return jsonb_build_object('status', 'sent', 'id', outbox_row.id);
end;
$$;
revoke all on function public.hirelens_complete_notification(uuid, bytea, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_complete_notification(uuid, bytea, text)
  to service_role;

create or replace function public.hirelens_fail_notification(
  p_notification_id uuid,
  p_lease_token_hash bytea,
  p_error_code text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  outbox_row public.notification_outbox%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  select * into outbox_row from public.notification_outbox
  where id = p_notification_id for update;
  if outbox_row.id is null or outbox_row.status <> 'sending'
     or outbox_row.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'NOTIFICATION_LEASE_INVALID');
  end if;
  update public.notification_outbox
  set status = 'failed',
      last_error_code = p_error_code,
      next_retry_at = case
        when attempts >= 10 then null
        else now() + make_interval(
          mins => least(
            (power(2, least(greatest(attempts, 1), 5)))::integer,
            30))
      end,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null
  where id = outbox_row.id
  returning * into outbox_row;
  return jsonb_build_object(
    'status', case when outbox_row.attempts >= 10
                   then 'failed' else 'retry_scheduled' end,
    'id', outbox_row.id,
    'attempts', outbox_row.attempts);
end;
$$;
revoke all on function public.hirelens_fail_notification(uuid, bytea, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_fail_notification(uuid, bytea, text)
  to service_role;

-- ============================================================
-- Durable initial Gmail synchronization queue. OAuth only enqueues; it never
-- reads Gmail in the callback transaction.
-- ============================================================
create table if not exists public.integration_sync_jobs (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null
    references public.organizations(id) on delete restrict,
  integration_id uuid not null
    references public.organization_integrations(id) on delete restrict,
  job_type text not null default 'initial'
    constraint integration_sync_jobs_type_check check (job_type = 'initial'),
  status text not null default 'queued'
    constraint integration_sync_jobs_status_check
    check (status in ('queued', 'processing', 'completed', 'failed')),
  attempts integer not null default 0
    constraint integration_sync_jobs_attempts_check
    check (attempts between 0 and 20),
  locked_at timestamptz,
  locked_by text
    constraint integration_sync_jobs_locked_by_check
    check (locked_by is null or length(locked_by) between 1 and 120),
  lease_token_hash bytea
    constraint integration_sync_jobs_lease_hash_check
    check (lease_token_hash is null or octet_length(lease_token_hash) = 32),
  next_retry_at timestamptz,
  last_error_code text
    constraint integration_sync_jobs_error_code_check
    check (last_error_code is null or last_error_code ~ '^[A-Z0-9_]{2,64}$'),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz,
  constraint integration_sync_jobs_dedupe_key unique (integration_id, job_type),
  constraint integration_sync_jobs_processing_lease_check check (
    status <> 'processing'
    or (locked_at is not null and locked_by is not null
        and lease_token_hash is not null)
  ),
  constraint integration_sync_jobs_org_integration_fkey
    foreign key (organization_id, integration_id)
    references public.organization_integrations (organization_id, id)
    on delete restrict
);
create index if not exists integration_sync_jobs_claim_idx
  on public.integration_sync_jobs (status, next_retry_at, created_at);
drop trigger if exists hirelens_integration_sync_jobs_set_updated_at
  on public.integration_sync_jobs;
create trigger hirelens_integration_sync_jobs_set_updated_at
  before update on public.integration_sync_jobs
  for each row execute function public.hirelens_set_updated_at();
alter table public.integration_sync_jobs enable row level security;
revoke all on table public.integration_sync_jobs
  from public, anon, authenticated;
grant select, insert, update, delete on table public.integration_sync_jobs
  to service_role;

-- ============================================================
-- OAuth state: one-use, hash-only, tenant-bound and exact-scope.
-- ============================================================
create or replace function public.hirelens_create_oauth_state(
  p_integration_id uuid,
  p_requested_by uuid,
  p_state_hash bytea,
  p_expires_at timestamptz,
  p_granted_scopes text[]
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  integration public.organization_integrations%rowtype;
  created public.oauth_states%rowtype;
begin
  if p_state_hash is null or octet_length(p_state_hash) <> 32
     or p_expires_at is null
     or p_expires_at <= now() + interval '1 minute'
     or p_expires_at > now() + interval '15 minutes'
     or p_granted_scopes is distinct from array[
       'https://www.googleapis.com/auth/gmail.modify'
     ]::text[] then
    raise exception using errcode = '22023', message = 'OAUTH_STATE_INPUT_INVALID';
  end if;

  select * into integration from public.organization_integrations
  where id = p_integration_id for update;
  if integration.id is null or integration.provider <> 'gmail'
     or integration.status not in ('pending', 'error', 'revoked') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'GMAIL_INTEGRATION_REQUIRED');
  end if;
  if not exists (
    select 1
    from public.organization_members as m
    join public.organizations as o on o.id = m.organization_id
    join public.profiles as p on p.id = m.user_id
    join public.organization_subscriptions as s
      on s.organization_id = m.organization_id
    where m.organization_id = integration.organization_id
      and m.user_id = p_requested_by
      and m.is_active and m.role in ('owner', 'admin')
      and p.is_active and o.status = 'active'
      and s.status = 'active'
      and (s.current_period_end is null or s.current_period_end > now())
  ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_ROLE_OR_SUBSCRIPTION_REQUIRED');
  end if;

  update public.oauth_states
  set used_at = coalesce(used_at, now()),
      completed_at = coalesce(completed_at, now()),
      failure_error_code = coalesce(failure_error_code, 'OAUTH_STATE_SUPERSEDED')
  where integration_id = integration.id
    and requested_by = p_requested_by
    and completed_at is null;
  -- Clean a secret left by a crashed pre-finalization callback before issuing
  -- a fresh state. Connected integrations never enter this branch.
  if integration.vault_secret_id is not null then
    delete from vault.secrets where id = integration.vault_secret_id;
    update public.organization_integrations
    set vault_secret_id = null,
        secret_reference = null,
        granted_scopes = '{}'::text[],
        is_active = false
    where id = integration.id;
  end if;

  insert into public.oauth_states (
    state_hash, organization_id, integration_id, requested_by, provider,
    requested_scopes, expires_at, return_path)
  values (
    p_state_hash, integration.organization_id, integration.id,
    p_requested_by, 'gmail', p_granted_scopes, p_expires_at,
    '/connect-email')
  returning * into created;

  return jsonb_build_object('status', 'created',
                            'state_id', created.id,
                            'expires_at', created.expires_at);
end;
$$;
revoke all on function public.hirelens_create_oauth_state(
  uuid, uuid, bytea, timestamptz, text[])
  from public, anon, authenticated;
grant execute on function public.hirelens_create_oauth_state(
  uuid, uuid, bytea, timestamptz, text[]) to service_role;

create or replace function public.hirelens_claim_oauth_state(
  p_state_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  claimed public.oauth_states%rowtype;
  integration public.organization_integrations%rowtype;
begin
  if p_state_hash is null or octet_length(p_state_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_STATE_INVALID');
  end if;
  update public.oauth_states
  set used_at = now()
  where state_hash = p_state_hash
    and used_at is null and completed_at is null and expires_at > now()
  returning * into claimed;
  if claimed.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_STATE_INVALID');
  end if;

  select * into integration from public.organization_integrations
  where id = claimed.integration_id
    and organization_id = claimed.organization_id
  for update;
  if integration.id is null or integration.provider <> 'gmail'
     or integration.status not in ('pending', 'error', 'revoked')
     or claimed.provider <> 'gmail'
     or claimed.requested_scopes is distinct from array[
       'https://www.googleapis.com/auth/gmail.modify'
     ]::text[]
     or not exists (
       select 1
       from public.organizations as o
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       join public.organization_members as m
         on m.organization_id = o.id
        and m.user_id = claimed.requested_by
       join public.profiles as profile
         on profile.id = m.user_id
       where o.id = claimed.organization_id
         and o.status = 'active' and s.status = 'active'
         and m.is_active and m.role in ('owner', 'admin')
         and profile.is_active
         and (s.current_period_end is null or s.current_period_end > now())
     ) then
    update public.oauth_states
    set completed_at = now(), failure_error_code = 'OAUTH_CONTEXT_INVALID'
    where id = claimed.id;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_CONTEXT_INVALID');
  end if;

  return jsonb_build_object(
    'status', 'claimed',
    'state_id', claimed.id,
    'organization_id', claimed.organization_id,
    'integration_id', claimed.integration_id,
    'integration_email', integration.provider_email,
    'requested_by', claimed.requested_by);
end;
$$;
revoke all on function public.hirelens_claim_oauth_state(bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_claim_oauth_state(bytea)
  to service_role;

-- The raw refresh token is accepted only by this service-role function and is
-- written directly to Supabase Vault. Public tables keep UUID/URI references.
create or replace function public.hirelens_store_integration_refresh_secret(
  p_integration_id uuid,
  p_refresh_token text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  integration public.organization_integrations%rowtype;
  old_secret_id uuid;
  created_secret_id uuid;
begin
  if p_refresh_token is null
     or length(p_refresh_token) not between 20 and 8192
     or p_refresh_token ~ '[[:cntrl:]]' then
    raise exception using errcode = '22023', message = 'REFRESH_TOKEN_INVALID';
  end if;
  select * into integration from public.organization_integrations
  where id = p_integration_id for update;
  if integration.id is null or integration.provider <> 'gmail'
     or integration.status not in ('pending', 'error', 'revoked')
     or not exists (
       select 1 from public.oauth_states as claimed_state
       where claimed_state.integration_id = integration.id
         and claimed_state.organization_id = integration.organization_id
         and claimed_state.provider = 'gmail'
         and claimed_state.used_at is not null
         and claimed_state.completed_at is null
         and claimed_state.failure_error_code is null
         and claimed_state.expires_at + interval '5 minutes' > now()
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'GMAIL_INTEGRATION_REQUIRED');
  end if;

  select vault.create_secret(
    jsonb_build_object(
      'refresh_token', p_refresh_token,
      'token_uri', 'https://oauth2.googleapis.com/token')::text,
    'hirelens/oauth/' || integration.organization_id::text || '/'
      || integration.id::text || '/' || gen_random_uuid()::text,
    'HireLens Gmail OAuth refresh token')
  into created_secret_id;
  if created_secret_id is null then
    raise exception using errcode = '55000', message = 'VAULT_SECRET_STORE_FAILED';
  end if;

  old_secret_id := integration.vault_secret_id;
  update public.organization_integrations
  set vault_secret_id = created_secret_id,
      secret_reference = 'tenant-secret://' || organization_id::text
                         || '/oauth/' || created_secret_id::text,
      status = 'pending',
      is_active = false,
      last_error_code = null
  where id = integration.id;
  if old_secret_id is not null and old_secret_id <> created_secret_id then
    delete from vault.secrets where id = old_secret_id;
  end if;

  return jsonb_build_object('status', 'stored',
                            'vault_secret_id', created_secret_id);
end;
$$;
revoke all on function public.hirelens_store_integration_refresh_secret(uuid, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_store_integration_refresh_secret(uuid, text)
  to service_role;

create or replace function public.hirelens_finalize_google_integration(
  p_state_id uuid,
  p_integration_id uuid,
  p_provider_email text,
  p_granted_scopes text[],
  p_vault_secret_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  oauth_state public.oauth_states%rowtype;
  integration public.organization_integrations%rowtype;
  onboarding public.customer_onboarding%rowtype;
  sync_job_id uuid;
  sync_job_status text;
begin
  if p_provider_email is null
     or lower(btrim(p_provider_email)) !~
          '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
     or length(p_provider_email) > 254
     or p_granted_scopes is distinct from array[
       'https://www.googleapis.com/auth/gmail.modify'
     ]::text[]
     or p_vault_secret_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_GRANT_INVALID');
  end if;

  select * into oauth_state from public.oauth_states
  where id = p_state_id for update;
  select * into integration from public.organization_integrations
  where id = p_integration_id for update;
  if oauth_state.id is null or integration.id is null
     or oauth_state.integration_id <> integration.id
     or oauth_state.organization_id <> integration.organization_id
     or oauth_state.provider <> 'gmail'
     or integration.provider <> 'gmail' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_STATE_INVALID');
  end if;
  if oauth_state.completed_at is not null
     and integration.status = 'connected'
     and integration.is_active
     and integration.vault_secret_id = p_vault_secret_id then
    select j.id, j.status into sync_job_id, sync_job_status
    from public.integration_sync_jobs as j
    where j.integration_id = integration.id and j.job_type = 'initial';
    return jsonb_build_object('status', 'already_connected',
                              'organization_id', integration.organization_id,
                              'integration_id', integration.id,
                              'initial_sync_status', sync_job_status,
                              'sync_job_id', sync_job_id);
  end if;
  if oauth_state.used_at is null or oauth_state.completed_at is not null
     or oauth_state.failure_error_code is not null
     or oauth_state.expires_at + interval '5 minutes' <= now()
     or oauth_state.requested_scopes is distinct from p_granted_scopes
     or integration.vault_secret_id <> p_vault_secret_id
     or integration.provider_email <> lower(btrim(p_provider_email))
     or not exists (
       select 1 from vault.secrets as secret_row
       where secret_row.id = p_vault_secret_id
     )
     or not exists (
       select 1
       from public.organizations as o
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       join public.organization_members as m
         on m.organization_id = o.id
        and m.user_id = oauth_state.requested_by
       join public.profiles as profile
         on profile.id = m.user_id
       where o.id = integration.organization_id
         and o.status = 'active' and s.status = 'active'
         and m.is_active and m.role in ('owner', 'admin')
         and profile.is_active
         and (s.current_period_end is null or s.current_period_end > now())
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_CONTEXT_INVALID');
  end if;

  update public.organization_integrations
  set provider_email = lower(btrim(p_provider_email)),
      external_account_id = lower(btrim(p_provider_email)),
      granted_scopes = p_granted_scopes,
      vault_secret_id = p_vault_secret_id,
      secret_reference = 'tenant-secret://' || organization_id::text
                         || '/oauth/' || p_vault_secret_id::text,
      status = 'connected',
      is_active = true,
      connected_at = coalesce(connected_at, now()),
      token_refreshed_at = now(),
      last_error_code = null
  where id = integration.id
  returning * into integration;

  update public.oauth_states
  set completed_at = now(),
      refresh_secret_vault_id = p_vault_secret_id,
      failure_error_code = null
  where id = oauth_state.id;

  insert into public.integration_sync_jobs
    (organization_id, integration_id, job_type, status)
  values
    (integration.organization_id, integration.id, 'initial', 'queued')
  on conflict (integration_id, job_type) do nothing
  returning id into sync_job_id;
  if sync_job_id is null then
    select j.id, j.status into sync_job_id, sync_job_status
    from public.integration_sync_jobs as j
    where j.integration_id = integration.id and j.job_type = 'initial';
  else
    sync_job_status := 'queued';
  end if;

  select * into onboarding from public.customer_onboarding
  where organization_id = integration.organization_id for update;
  if onboarding.id is not null
     and onboarding.status = 'waiting_integration' then
    update public.customer_onboarding
    set status = 'active', last_error_code = null
    where id = onboarding.id;
    update public.provisioning_jobs
    set status = 'completed',
        current_step = 'done',
        completed_at = coalesce(completed_at, now()),
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = null,
        last_error_code = null
    where onboarding_id = onboarding.id
      and status = 'waiting_integration';
    insert into public.onboarding_events
      (onboarding_id, organization_id, event_type, actor_type,
       event_key, safe_payload)
    values
      (onboarding.id, integration.organization_id,
       'integration.connected', 'customer',
       'onboarding:' || onboarding.id::text || ':integration_connected',
       jsonb_build_object(
         'integration_id', integration.id,
         'provider_code', 'gmail',
         'scope_code', 'gmail_modify',
         'initial_sync_status', sync_job_status,
         'sync_job_id', sync_job_id))
    on conflict (event_key) do nothing;
  end if;

  return jsonb_build_object('status', 'connected',
                            'organization_id', integration.organization_id,
                            'integration_id', integration.id,
                            'initial_sync_status', sync_job_status,
                            'sync_job_id', sync_job_id);
end;
$$;
revoke all on function public.hirelens_finalize_google_integration(
  uuid, uuid, text, text[], uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_finalize_google_integration(
  uuid, uuid, text, text[], uuid) to service_role;

create or replace function public.hirelens_fail_google_integration(
  p_state_id uuid,
  p_integration_id uuid,
  p_error_code text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  oauth_state public.oauth_states%rowtype;
  integration public.organization_integrations%rowtype;
  onboarding_id uuid;
  pending_secret_id uuid;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  select * into oauth_state from public.oauth_states
  where id = p_state_id for update;
  select * into integration from public.organization_integrations
  where id = p_integration_id for update;
  if oauth_state.id is null or integration.id is null
     or oauth_state.integration_id <> integration.id
     or oauth_state.organization_id <> integration.organization_id
     or oauth_state.used_at is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OAUTH_STATE_INVALID');
  end if;
  if integration.status = 'connected' and integration.is_active then
    return jsonb_build_object('status', 'already_connected',
                              'integration_id', integration.id);
  end if;

  pending_secret_id := integration.vault_secret_id;
  update public.oauth_states
  set completed_at = coalesce(completed_at, now()),
      failure_error_code = p_error_code
  where id = oauth_state.id;
  update public.organization_integrations
  set status = 'error',
      is_active = false,
      vault_secret_id = null,
      secret_reference = null,
      granted_scopes = '{}'::text[],
      last_error_code = p_error_code
  where id = integration.id;
  if pending_secret_id is not null then
    delete from vault.secrets where id = pending_secret_id;
  end if;

  select id into onboarding_id from public.customer_onboarding
  where organization_id = integration.organization_id;
  if onboarding_id is not null then
    insert into public.onboarding_events
      (onboarding_id, organization_id, event_type, actor_type,
       event_key, safe_payload)
    values
      (onboarding_id, integration.organization_id,
       'integration.failed', 'system',
       'oauth:' || oauth_state.id::text || ':failed',
       jsonb_build_object('integration_id', integration.id,
                          'error_code', p_error_code))
    on conflict (event_key) do nothing;
  end if;
  return jsonb_build_object('status', 'failed',
                            'integration_id', integration.id,
                            'error_code', p_error_code);
end;
$$;
revoke all on function public.hirelens_fail_google_integration(uuid, uuid, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_fail_google_integration(uuid, uuid, text)
  to service_role;

create or replace function public.hirelens_integration_sync_ready(
  p_integration_id uuid
)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
    from public.organization_integrations as i
    join public.organizations as o on o.id = i.organization_id
    join public.organization_subscriptions as s
      on s.organization_id = i.organization_id
    where i.id = p_integration_id
      and i.provider = 'gmail'
      and i.status = 'connected'
      and i.is_active
      and i.vault_secret_id is not null
      and i.granted_scopes = array[
        'https://www.googleapis.com/auth/gmail.modify'
      ]::text[]
      and o.status = 'active'
      and s.status = 'active'
      and (s.current_period_end is null or s.current_period_end > now())
  );
$$;
revoke all on function public.hirelens_integration_sync_ready(uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_integration_sync_ready(uuid)
  to service_role;

create or replace function public.hirelens_claim_integration_sync_job(
  p_worker_id text,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  sync_job public.integration_sync_jobs%rowtype;
  integration public.organization_integrations%rowtype;
begin
  if p_worker_id is null or length(btrim(p_worker_id)) not between 1 and 120
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'SYNC_LEASE_INVALID';
  end if;
  select j.* into sync_job
  from public.integration_sync_jobs as j
  where j.attempts < 20
    and (
      (j.status in ('queued', 'failed')
       and (j.next_retry_at is null or j.next_retry_at <= now()))
      or
      (j.status = 'processing'
       and (j.locked_at is null
            or j.locked_at <= now() - interval '10 minutes'))
    )
    and public.hirelens_integration_sync_ready(j.integration_id)
  order by j.created_at, j.id
  limit 1
  for update skip locked;
  if sync_job.id is null then
    return jsonb_build_object('status', 'none');
  end if;
  update public.integration_sync_jobs
  set status = 'processing',
      attempts = attempts + 1,
      locked_at = now(),
      locked_by = btrim(p_worker_id),
      lease_token_hash = p_lease_token_hash,
      next_retry_at = null,
      last_error_code = null
  where id = sync_job.id
  returning * into sync_job;
  select * into integration from public.organization_integrations
  where id = sync_job.integration_id;
  return jsonb_build_object(
    'status', 'processing',
    'job_id', sync_job.id,
    'organization_id', sync_job.organization_id,
    'integration_id', sync_job.integration_id,
    'provider_email', integration.provider_email,
    'vault_secret_id', integration.vault_secret_id,
    'attempts', sync_job.attempts);
end;
$$;
revoke all on function public.hirelens_claim_integration_sync_job(text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_claim_integration_sync_job(text, bytea)
  to service_role;

create or replace function public.hirelens_complete_integration_sync_job(
  p_job_id uuid,
  p_lease_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  sync_job public.integration_sync_jobs%rowtype;
  onboarding_id uuid;
begin
  update public.integration_sync_jobs
  set status = 'completed',
      completed_at = coalesce(completed_at, now()),
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      next_retry_at = null,
      last_error_code = null
  where id = p_job_id
    and status = 'processing'
    and lease_token_hash = p_lease_token_hash
    and p_lease_token_hash is not null
    and octet_length(p_lease_token_hash) = 32
  returning * into sync_job;
  if sync_job.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_INVALID');
  end if;
  update public.organization_integrations
  set last_sync_at = now(), last_error_code = null
  where id = sync_job.integration_id;
  select id into onboarding_id from public.customer_onboarding
  where organization_id = sync_job.organization_id;
  if onboarding_id is not null then
    insert into public.onboarding_events
      (onboarding_id, organization_id, event_type, actor_type,
       event_key, safe_payload)
    values
      (onboarding_id, sync_job.organization_id,
       'integration.initial_sync_completed', 'system',
       'sync:' || sync_job.id::text || ':completed',
       jsonb_build_object('integration_id', sync_job.integration_id,
                          'sync_job_id', sync_job.id))
    on conflict (event_key) do nothing;
  end if;
  return jsonb_build_object('status', 'completed',
                            'job_id', sync_job.id);
end;
$$;
revoke all on function public.hirelens_complete_integration_sync_job(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_complete_integration_sync_job(uuid, bytea)
  to service_role;

create or replace function public.hirelens_fail_integration_sync_job(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_error_code text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  sync_job public.integration_sync_jobs%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  select * into sync_job from public.integration_sync_jobs
  where id = p_job_id for update;
  if sync_job.id is null or sync_job.status <> 'processing'
     or sync_job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_INVALID');
  end if;
  update public.integration_sync_jobs
  set status = 'failed',
      last_error_code = p_error_code,
      next_retry_at = case
        when attempts >= 20 then null
        else now() + make_interval(
          mins => least(
            (power(2, least(greatest(attempts, 1), 5)))::integer,
            30))
      end,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null
  where id = sync_job.id
  returning * into sync_job;
  update public.organization_integrations
  set last_error_code = p_error_code
  where id = sync_job.integration_id
    and status = 'connected' and is_active;
  return jsonb_build_object(
    'status', case when sync_job.attempts >= 20
                   then 'failed' else 'retry_scheduled' end,
    'job_id', sync_job.id,
    'attempts', sync_job.attempts);
end;
$$;
revoke all on function public.hirelens_fail_integration_sync_job(
  uuid, bytea, text) from public, anon, authenticated;
grant execute on function public.hirelens_fail_integration_sync_job(
  uuid, bytea, text) to service_role;

commit;
