-- HireLens migration 009: one-page customer checkout and deferred setup.
-- REVIEW ONLY. Apply after migrations 001-008. This file is never executed by
-- the application or by the repository test suite.
--
-- Security invariants:
--   * the browser never supplies price, currency, organization or role;
--   * no account, tenant or Gmail credential exists before a trusted payment;
--   * ambiguous external side effects stop in reconciliation_required;
--   * deferred profile data is optional and tenant-authorized after payment.

begin;

do $$
begin
  if to_regclass('public.customer_onboarding') is null
     or to_regclass('public.onboarding_invoice_reservations') is null
     or to_regclass('public.provisioning_jobs') is null
     or to_regclass('public.integration_sync_jobs') is null
     or to_regprocedure(
          'public.hirelens_reconcile_onboarding_jobs(integer,integer,integer)')
        is null then
    raise exception using errcode = '55000',
      message = 'MIGRATIONS_001_TO_008_REQUIRED_FIRST';
  end if;
end;
$$;

-- ============================================================
-- 1) Deferred checkout fields and explicit post-payment settings
-- ============================================================

alter table public.customer_onboarding
  alter column industry drop not null,
  alter column company_size drop not null,
  alter column city drop not null,
  alter column billing_address drop not null,
  alter column expected_monthly_cv_volume drop not null,
  alter column owner_job_title drop not null,
  alter column integration_provider drop not null,
  alter column integration_provider drop default,
  alter column integration_email drop not null,
  alter column country_code set default 'SA',
  alter column historical_import_days set default 30;

-- The tenant profile must accept the same deferred fields without invented
-- placeholder values during paid provisioning.
alter table public.organization_profiles
  alter column industry drop not null,
  alter column company_size drop not null,
  alter column city drop not null,
  alter column billing_address drop not null,
  alter column expected_monthly_cv_volume drop not null,
  alter column expected_monthly_cv_volume drop default,
  alter column country_code set default 'SA';

alter table public.organization_profiles
  add column if not exists profile_completed_at timestamptz,
  add column if not exists backup_email text,
  add column if not exists cr_document_path text,
  add column if not exists cr_document_sha256 text,
  add column if not exists cr_document_mime text,
  add column if not exists cr_document_size_bytes integer,
  add column if not exists cr_document_uploaded_at timestamptz;

alter table public.organization_profiles
  drop constraint if exists organization_profiles_backup_email_check;
alter table public.organization_profiles
  add constraint organization_profiles_backup_email_check check (
    backup_email is null
    or (backup_email = lower(backup_email)
        and backup_email ~
          '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
        and length(backup_email) between 6 and 254)
  );

alter table public.organization_profiles
  drop constraint if exists organization_profiles_cr_document_path_check;
alter table public.organization_profiles
  add constraint organization_profiles_cr_document_path_check check (
    cr_document_path is null
    or (
      cr_document_path ~
        '^organizations/[0-9a-f-]{36}/company-profile/cr/[0-9a-f-]{36}[.](pdf|jpg|jpeg|png)$'
      and cr_document_path like
        'organizations/' || organization_id::text || '/company-profile/cr/%'
    )
  );
alter table public.organization_profiles
  drop constraint if exists organization_profiles_cr_document_sha_check;
alter table public.organization_profiles
  add constraint organization_profiles_cr_document_sha_check check (
    cr_document_sha256 is null or cr_document_sha256 ~ '^[0-9a-f]{64}$'
  );
alter table public.organization_profiles
  drop constraint if exists organization_profiles_cr_document_mime_check;
alter table public.organization_profiles
  add constraint organization_profiles_cr_document_mime_check check (
    cr_document_mime is null
    or cr_document_mime in ('application/pdf', 'image/jpeg', 'image/png')
  );
alter table public.organization_profiles
  drop constraint if exists organization_profiles_cr_document_size_check;
alter table public.organization_profiles
  add constraint organization_profiles_cr_document_size_check check (
    cr_document_size_bytes is null
    or cr_document_size_bytes between 1 and 10485760
  );
alter table public.organization_profiles
  drop constraint if exists organization_profiles_cr_document_complete_check;
alter table public.organization_profiles
  add constraint organization_profiles_cr_document_complete_check check (
    num_nonnulls(
      cr_document_path, cr_document_sha256, cr_document_mime,
      cr_document_size_bytes, cr_document_uploaded_at
    ) in (0, 5)
  );

alter table public.organization_settings
  alter column historical_import_days set default 30,
  add column if not exists gmail_attachment_policy text,
  add column if not exists gmail_preferences_confirmed_at timestamptz;
alter table public.organization_settings
  drop constraint if exists organization_settings_gmail_attachment_policy_check;
alter table public.organization_settings
  add constraint organization_settings_gmail_attachment_policy_check check (
    gmail_attachment_policy is null
    or gmail_attachment_policy in ('all', 'pdf_docx')
  );

alter table public.organization_integrations
  add column if not exists account_confirmed_at timestamptz,
  add column if not exists account_confirmed_by uuid
    references auth.users(id) on delete set null;
alter table public.organization_integrations
  drop constraint if exists organization_integrations_account_confirmation_check;
alter table public.organization_integrations
  add constraint organization_integrations_account_confirmation_check check (
    (account_confirmed_at is null and account_confirmed_by is null)
    or (account_confirmed_at is not null and account_confirmed_by is not null)
  );

-- External-call phase markers make a stale reservation distinguishable from a
-- request that definitely never left the database.
alter table public.onboarding_invoice_reservations
  add column if not exists provider_call_started_at timestamptz,
  add column if not exists provider_call_completed_at timestamptz,
  add column if not exists billing_interval_snapshot text,
  add column if not exists cv_limit_snapshot integer,
  add column if not exists user_limit_snapshot integer,
  add column if not exists entitlement_snapshot_captured_at timestamptz,
  add column if not exists checkout_contract_version smallint
    not null default 7;
alter table public.onboarding_invoice_reservations
  alter column checkout_contract_version set default 9,
  drop constraint if exists onboarding_invoice_reservations_contract_version_check;
alter table public.onboarding_invoice_reservations
  add constraint onboarding_invoice_reservations_contract_version_check check (
    checkout_contract_version in (7, 9)
  );
alter table public.onboarding_invoice_reservations
  drop constraint if exists onboarding_invoice_reservations_entitlement_check;
alter table public.onboarding_invoice_reservations
  add constraint onboarding_invoice_reservations_entitlement_check check (
    (
      entitlement_snapshot_captured_at is null
      and billing_interval_snapshot is null
      and cv_limit_snapshot is null
      and user_limit_snapshot is null
      and checkout_contract_version = 7
    )
    or (
      checkout_contract_version = 9
      and
      entitlement_snapshot_captured_at is not null
      and billing_interval_snapshot in ('monthly', 'yearly')
      and (cv_limit_snapshot is null or cv_limit_snapshot > 0)
      and (user_limit_snapshot is null or user_limit_snapshot > 0)
    )
  );

alter table public.provisioning_jobs
  add column if not exists owner_invite_status text not null default 'pending',
  add column if not exists owner_invite_started_at timestamptz,
  add column if not exists owner_invite_completed_at timestamptz,
  add column if not exists owner_invite_error_code text;
alter table public.provisioning_jobs
  drop constraint if exists provisioning_jobs_owner_invite_status_check;
alter table public.provisioning_jobs
  add constraint provisioning_jobs_owner_invite_status_check check (
    owner_invite_status in
      ('pending', 'sending', 'sent', 'reconciliation_required')
  );
alter table public.provisioning_jobs
  drop constraint if exists provisioning_jobs_owner_invite_error_check;
alter table public.provisioning_jobs
  add constraint provisioning_jobs_owner_invite_error_check check (
    owner_invite_error_code is null
    or owner_invite_error_code ~ '^[A-Z0-9_]{2,64}$'
  );

alter table public.onboarding_invoice_reservations
  drop constraint if exists onboarding_invoice_reservations_status_check;
alter table public.onboarding_invoice_reservations
  add constraint onboarding_invoice_reservations_status_check check (
    status in ('reserved', 'finalized', 'failed',
               'reconciliation_required')
  );

-- Old 007 reservations in the reserved phase cannot prove whether a provider
-- POST happened. They are quarantined instead of being retried automatically.
update public.onboarding_invoice_reservations
set status = 'reconciliation_required',
    last_error_code = 'LEGACY_PROVIDER_OUTCOME_UNKNOWN'
where status = 'reserved' and checkout_contract_version = 7;

alter table public.notification_outbox
  drop constraint if exists notification_outbox_status_check;
alter table public.notification_outbox
  add constraint notification_outbox_status_check check (
    status in ('pending', 'sending', 'sent', 'failed',
               'reconciliation_required')
  );

-- A migration cannot know whether a currently-sending provider request
-- completed. Quarantine it instead of risking a duplicate message.
update public.notification_outbox
set status = 'reconciliation_required',
    last_error_code = 'EMAIL_DELIVERY_OUTCOME_UNKNOWN',
    next_retry_at = null,
    locked_at = null,
    locked_by = null,
    lease_token_hash = null
where status = 'sending';

alter table public.customer_onboarding
  alter column status set default 'checkout_ready',
  drop constraint if exists customer_onboarding_status_check;
alter table public.customer_onboarding
  add constraint customer_onboarding_status_check check (status in (
    'email_verification_pending', 'email_verified',
    'checkout_ready', 'reconciliation_required', 'invoice_created',
    'paid', 'provisioning', 'account_created', 'waiting_integration',
    'active', 'failed', 'expired', 'canceled'
  ));

-- ============================================================
-- 2) State machine and short-form creation
-- ============================================================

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
    raise exception using errcode = '42501',
      message = 'ONBOARDING_IDENTITY_IMMUTABLE';
  end if;

  -- Only the legacy pre-verification flow may edit submitted facts. The new
  -- checkout is immutable as soon as it is accepted; deferred fields live in
  -- organization_profiles after trusted payment.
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
    raise exception using errcode = '42501',
      message = 'ONBOARDING_FACTS_IMMUTABLE';
  end if;

  if old.status not in ('email_verification_pending', 'email_verified') and (
       new.cr_document_sha256 is distinct from old.cr_document_sha256
       or new.cr_document_mime is distinct from old.cr_document_mime
       or new.cr_document_size_bytes is distinct from old.cr_document_size_bytes
       or new.cr_document_uploaded_at is distinct from old.cr_document_uploaded_at
     ) then
    raise exception using errcode = '42501',
      message = 'ONBOARDING_DOCUMENT_IMMUTABLE';
  end if;
  if old.payment_invoice_id is not null
     and new.payment_invoice_id is distinct from old.payment_invoice_id then
    raise exception using errcode = '42501',
      message = 'ONBOARDING_INVOICE_IMMUTABLE';
  end if;
  if old.organization_id is not null
     and new.organization_id is distinct from old.organization_id then
    raise exception using errcode = '42501',
      message = 'ONBOARDING_ORGANIZATION_IMMUTABLE';
  end if;
  if old.owner_user_id is not null
     and new.owner_user_id is distinct from old.owner_user_id then
    raise exception using errcode = '42501',
      message = 'ONBOARDING_OWNER_IMMUTABLE';
  end if;

  if new.status is distinct from old.status and not (
    (old.status = 'email_verification_pending'
      and new.status in ('email_verified', 'expired', 'canceled'))
    or (old.status = 'email_verified'
      and new.status in ('invoice_created', 'reconciliation_required',
                         'expired', 'canceled'))
    or (old.status = 'checkout_ready'
      and new.status in ('invoice_created', 'reconciliation_required',
                         'expired', 'canceled'))
    or (old.status = 'reconciliation_required' and (
      new.status in ('invoice_created', 'expired', 'canceled')
      or (new.status = 'paid'
          and old.last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
          and new.last_error_code is null)
    ))
    or (old.status = 'invoice_created'
      and new.status in ('paid', 'expired', 'canceled'))
    or (old.status = 'paid'
      and new.status in ('provisioning', 'failed',
                         'reconciliation_required'))
    or (old.status = 'provisioning'
      and new.status in ('account_created', 'failed',
                         'reconciliation_required'))
    or (old.status = 'account_created'
      and new.status in ('waiting_integration', 'failed'))
    or (old.status = 'waiting_integration'
      and new.status in ('active', 'failed'))
    or (old.status = 'failed'
      and new.status in ('provisioning', 'reconciliation_required'))
  ) then
    raise exception using errcode = '23514',
      message = 'ONBOARDING_TRANSITION_INVALID';
  end if;
  return new;
end;
$$;

revoke all on function public.hirelens_guard_onboarding_update()
  from public, anon, authenticated;
grant execute on function public.hirelens_guard_onboarding_update()
  to service_role;

-- Run this data transition only after the new trigger accepts it.
update public.customer_onboarding as o
set status = 'reconciliation_required',
    last_error_code = 'LEGACY_PROVIDER_OUTCOME_UNKNOWN'
from public.onboarding_invoice_reservations as r
where r.onboarding_id = o.id
  and r.status = 'reconciliation_required'
  and o.status in ('email_verified', 'checkout_ready');

-- The legacy SQL signature is retained so rolling Edge deployments do not hit
-- PostgREST overload ambiguity. The email-token and CR arguments are reserved
-- compatibility parameters; no token, document or notification is created.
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
  generated_onboarding_id uuid := gen_random_uuid();
  normalized_owner_email text;
  normalized_billing_email text;
  allowed_keys text[] := array[
    'legal_name_ar', 'commercial_registration_number', 'vat_number',
    'owner_full_name', 'owner_email', 'owner_mobile_e164', 'billing_email',
    'accept_terms', 'accept_privacy', 'accept_dpa',
    'authorized_signer_confirmed',
    'terms_version', 'privacy_version', 'dpa_version'
  ];
begin
  if p_form is null or jsonb_typeof(p_form) <> 'object'
     or p_form - allowed_keys <> '{}'::jsonb
     or p_public_reference is null
     or p_public_reference !~ '^[A-Za-z0-9_-]{32,64}$'
     or p_status_token_hash is null or octet_length(p_status_token_hash) <> 32
     or (p_email_token_hash is not null
         and octet_length(p_email_token_hash) <> 32)
     or p_idempotency_hash is null or octet_length(p_idempotency_hash) <> 32
     or p_request_payload_hash is null
     or octet_length(p_request_payload_hash) <> 32 then
    raise exception using errcode = '22023',
      message = 'ONBOARDING_REQUEST_INVALID';
  end if;
  if p_cr_document_sha256 is not null
     or p_cr_document_mime is not null
     or p_cr_document_size is not null then
    raise exception using errcode = '22023',
      message = 'PREPAY_DOCUMENT_NOT_ALLOWED';
  end if;
  if coalesce(p_form ->> 'accept_terms', '') <> 'true'
     or coalesce(p_form ->> 'accept_privacy', '') <> 'true'
     or coalesce(p_form ->> 'accept_dpa', '') <> 'true'
     or coalesce(p_form ->> 'authorized_signer_confirmed', '') <> 'true' then
    raise exception using errcode = '22023',
      message = 'LEGAL_ACCEPTANCE_REQUIRED';
  end if;
  if coalesce(p_form ->> 'terms_version', '')
       !~ '^[A-Za-z0-9._-]{1,40}$'
     or coalesce(p_form ->> 'privacy_version', '')
       !~ '^[A-Za-z0-9._-]{1,40}$'
     or coalesce(p_form ->> 'dpa_version', '')
       !~ '^[A-Za-z0-9._-]{1,40}$' then
    raise exception using errcode = '22023',
      message = 'LEGAL_VERSION_INVALID';
  end if;

  normalized_owner_email := lower(btrim(coalesce(p_form ->> 'owner_email', '')));
  normalized_billing_email := lower(btrim(coalesce(
    nullif(p_form ->> 'billing_email', ''), normalized_owner_email)));
  if length(btrim(coalesce(p_form ->> 'legal_name_ar', '')))
       not between 2 and 160
     or length(btrim(coalesce(p_form ->> 'owner_full_name', '')))
       not between 2 and 120
     or coalesce(p_form ->> 'commercial_registration_number', '')
       !~ '^[0-9]{7,15}$'
     or coalesce(p_form ->> 'owner_mobile_e164', '')
       !~ '^\+[1-9][0-9]{7,14}$'
     or normalized_owner_email
       !~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
     or length(normalized_owner_email) not between 6 and 254
     or normalized_billing_email
       !~ '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
     or length(normalized_billing_email) not between 6 and 254
     or (nullif(btrim(coalesce(p_form ->> 'vat_number', '')), '')
           is not null
         and btrim(p_form ->> 'vat_number') !~ '^[0-9]{10,15}$') then
    raise exception using errcode = '22023',
      message = 'ONBOARDING_FIELD_INVALID';
  end if;

  select * into selected_plan
  from public.billing_plans
  where code = lower(btrim(coalesce(p_plan_code, '')))
    and is_active;
  if selected_plan.id is null or selected_plan.price_halalas is null
     or selected_plan.price_halalas <= 0
     or selected_plan.currency <> 'SAR' then
    raise exception using errcode = '22023',
      message = 'PLAN_NOT_SELF_SERVICE';
  end if;

  select * into onboarding
  from public.customer_onboarding
  where submission_idempotency_hash = p_idempotency_hash;
  if onboarding.id is not null then
    if onboarding.submission_payload_hash <> p_request_payload_hash then
      raise exception using errcode = '23505',
        message = 'IDEMPOTENCY_KEY_CONFLICT';
    end if;
    return jsonb_build_object(
      'status', 'existing',
      'onboarding_id', onboarding.id,
      'onboarding_status', onboarding.status,
      'public_reference', onboarding.public_reference,
      'billing_email_defaulted',
        onboarding.billing_email = onboarding.owner_email,
      'account_created', onboarding.organization_id is not null);
  end if;

  insert into public.customer_onboarding (
    id, public_reference, status_token_hash,
    submission_idempotency_hash, submission_payload_hash,
    plan_id, status,
    legal_name_ar, commercial_registration_number, vat_number,
    owner_full_name, owner_email, owner_mobile_e164, billing_email,
    country_code, historical_import_days,
    terms_version, terms_accepted_at,
    privacy_version, privacy_accepted_at,
    dpa_version, dpa_accepted_at,
    authorized_signer_confirmed
  ) values (
    generated_onboarding_id, p_public_reference, p_status_token_hash,
    p_idempotency_hash, p_request_payload_hash,
    selected_plan.id, 'checkout_ready',
    btrim(p_form ->> 'legal_name_ar'),
    btrim(p_form ->> 'commercial_registration_number'),
    nullif(btrim(coalesce(p_form ->> 'vat_number', '')), ''),
    btrim(p_form ->> 'owner_full_name'),
    normalized_owner_email,
    btrim(p_form ->> 'owner_mobile_e164'),
    normalized_billing_email,
    'SA', 30,
    p_form ->> 'terms_version', now(),
    p_form ->> 'privacy_version', now(),
    p_form ->> 'dpa_version', now(),
    true
  )
  returning * into onboarding;

  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'checkout.accepted', 'customer',
     'onboarding:' || onboarding.id::text || ':checkout_accepted',
     jsonb_build_object('plan_code', selected_plan.code,
                        'status', onboarding.status,
                        'billing_email_defaulted',
                          onboarding.billing_email = onboarding.owner_email));

  return jsonb_build_object(
    'status', 'created',
    'onboarding_id', onboarding.id,
    'onboarding_status', onboarding.status,
    'public_reference', onboarding.public_reference,
    'billing_email_defaulted',
      onboarding.billing_email = onboarding.owner_email,
    'account_created', false);
end;
$$;

revoke all on function public.hirelens_create_customer_onboarding(
  text, jsonb, text, bytea, bytea, bytea, bytea,
  text, text, integer) from public, anon, authenticated;
grant execute on function public.hirelens_create_customer_onboarding(
  text, jsonb, text, bytea, bytea, bytea, bytea,
  text, text, integer) to service_role;

-- ============================================================
-- 3) Hosted invoice: server price + explicit external-call boundary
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
  select * into onboarding
  from public.customer_onboarding
  where public_reference = p_public_reference
  for update;
  if onboarding.id is null
     or onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;

  select * into selected_plan
  from public.billing_plans
  where id = onboarding.plan_id;

  if onboarding.payment_invoice_id is not null then
    select * into invoice
    from public.billing_invoices
    where id = onboarding.payment_invoice_id
      and onboarding_id = onboarding.id;
    if invoice.id is not null then
      return jsonb_build_object(
        'status', 'existing',
        'onboarding_id', onboarding.id,
        'invoice_id', invoice.id,
        'plan_code', selected_plan.code,
        'amount_halalas', invoice.amount_halalas,
        'currency', invoice.currency,
        'hosted_payment_url', invoice.hosted_payment_url);
    end if;
  end if;

  select * into reservation
  from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id
  for update;

  if reservation.id is not null and reservation.status = 'finalized' then
    select * into invoice from public.billing_invoices
    where id = reservation.invoice_id;
    return jsonb_build_object(
      'status', 'existing',
      'onboarding_id', onboarding.id,
      'reservation_id', reservation.id,
      'invoice_id', invoice.id,
      'plan_code', selected_plan.code,
      'amount_halalas', reservation.amount_halalas,
      'currency', reservation.currency,
      'hosted_payment_url', invoice.hosted_payment_url);
  end if;

  if reservation.id is not null
     and reservation.status = 'reconciliation_required' then
    return jsonb_build_object(
      'status', 'reconciliation_required',
      'onboarding_id', onboarding.id,
      'reservation_id', reservation.id,
      'error_code', coalesce(reservation.last_error_code,
                             'PROVIDER_OUTCOME_UNKNOWN'));
  end if;

  -- A finalized invoice is an immutable contract and was returned above even
  -- if the catalogue entry was later disabled or repriced.  Only a new
  -- provider call may depend on the current self-service catalogue state.
  if selected_plan.id is null or not selected_plan.is_active
     or selected_plan.price_halalas is null
     or selected_plan.price_halalas <= 0
     or selected_plan.currency <> 'SAR' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PLAN_NOT_SELF_SERVICE');
  end if;

  if onboarding.status not in ('checkout_ready', 'email_verified') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'CHECKOUT_NOT_READY');
  end if;

  if reservation.id is not null and reservation.status = 'reserved' then
    if reservation.provider_call_started_at is not null then
      update public.onboarding_invoice_reservations
      set status = 'reconciliation_required',
          last_error_code = 'PROVIDER_OUTCOME_UNKNOWN'
      where id = reservation.id
      returning * into reservation;
      update public.customer_onboarding
      set status = 'reconciliation_required',
          last_error_code = 'PROVIDER_OUTCOME_UNKNOWN'
      where id = onboarding.id and status in ('checkout_ready', 'email_verified');
      return jsonb_build_object(
        'status', 'reconciliation_required',
        'onboarding_id', onboarding.id,
        'reservation_id', reservation.id,
        'error_code', 'PROVIDER_OUTCOME_UNKNOWN');
    end if;
    -- No provider call was marked as started; returning this reservation is
    -- safe and does not increment attempts.
    update public.onboarding_invoice_reservations
    set plan_id = selected_plan.id,
        amount_halalas = selected_plan.price_halalas,
        currency = selected_plan.currency,
        billing_interval_snapshot = selected_plan.billing_interval,
        cv_limit_snapshot = selected_plan.cv_limit,
        user_limit_snapshot = selected_plan.user_limit,
        entitlement_snapshot_captured_at = now(),
        checkout_contract_version = 9
    where id = reservation.id
    returning * into reservation;
  elsif reservation.id is not null and reservation.status = 'failed' then
    if reservation.attempts >= 10
       or (reservation.next_retry_at is not null
           and reservation.next_retry_at > now()) then
      return jsonb_build_object('status', 'in_progress',
                                'error_code', 'INVOICE_RETRY_PENDING');
    end if;
    update public.onboarding_invoice_reservations
    set status = 'reserved',
        plan_id = selected_plan.id,
        amount_halalas = selected_plan.price_halalas,
        currency = selected_plan.currency,
        billing_interval_snapshot = selected_plan.billing_interval,
        cv_limit_snapshot = selected_plan.cv_limit,
        user_limit_snapshot = selected_plan.user_limit,
        entitlement_snapshot_captured_at = now(),
        provider_call_started_at = null,
        provider_call_completed_at = null,
        checkout_contract_version = 9,
        next_retry_at = null,
        last_error_code = null
    where id = reservation.id
    returning * into reservation;
  elsif reservation.id is null then
    insert into public.onboarding_invoice_reservations
      (onboarding_id, plan_id, amount_halalas, currency,
       provider_idempotency_key, status, attempts,
       billing_interval_snapshot, cv_limit_snapshot, user_limit_snapshot,
       entitlement_snapshot_captured_at, checkout_contract_version)
    values
      (onboarding.id, selected_plan.id, selected_plan.price_halalas,
       selected_plan.currency, 'onboarding:' || onboarding.id::text,
       'reserved', 0, selected_plan.billing_interval,
       selected_plan.cv_limit, selected_plan.user_limit, now(), 9)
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
  on conflict (event_key) where event_key is not null do nothing;

  return jsonb_build_object(
    'status', 'reserved',
    'onboarding_id', onboarding.id,
    'reservation_id', reservation.id,
    'plan_code', selected_plan.code,
    'amount_halalas', reservation.amount_halalas,
    'currency', reservation.currency);
end;
$$;

revoke all on function public.hirelens_reserve_onboarding_invoice(text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_reserve_onboarding_invoice(text, bytea)
  to service_role;

create or replace function public.hirelens_mark_invoice_provider_call_started(
  p_reservation_id uuid,
  p_status_token_hash bytea
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  reservation public.onboarding_invoice_reservations%rowtype;
  onboarding public.customer_onboarding%rowtype;
begin
  if p_reservation_id is null or p_status_token_hash is null
     or octet_length(p_status_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  select * into reservation
  from public.onboarding_invoice_reservations
  where id = p_reservation_id
  for update;
  if reservation.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_NOT_FOUND');
  end if;
  select * into onboarding
  from public.customer_onboarding
  where id = reservation.onboarding_id
  for update;
  if onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  if reservation.status = 'finalized' then
    return jsonb_build_object('status', 'existing',
                              'invoice_id', reservation.invoice_id);
  end if;
  if reservation.status = 'reconciliation_required' then
    return jsonb_build_object('status', 'reconciliation_required',
                              'reservation_id', reservation.id);
  end if;
  if reservation.status <> 'reserved'
     or onboarding.status not in ('checkout_ready', 'email_verified') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_STATE_INVALID');
  end if;
  if reservation.provider_call_started_at is not null then
    update public.onboarding_invoice_reservations
    set status = 'reconciliation_required',
        last_error_code = 'PROVIDER_OUTCOME_UNKNOWN'
    where id = reservation.id;
    update public.customer_onboarding
    set status = 'reconciliation_required',
        last_error_code = 'PROVIDER_OUTCOME_UNKNOWN'
    where id = onboarding.id and status in ('checkout_ready', 'email_verified');
    return jsonb_build_object('status', 'reconciliation_required',
                              'reservation_id', reservation.id);
  end if;
  if reservation.attempts >= 10 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INVOICE_RETRY_LIMIT');
  end if;
  update public.onboarding_invoice_reservations
  set provider_call_started_at = now(),
      provider_call_completed_at = null,
      attempts = attempts + 1,
      last_error_code = null
  where id = reservation.id
  returning * into reservation;
  return jsonb_build_object(
    'status', 'call_started',
    'reservation_id', reservation.id,
    'onboarding_id', reservation.onboarding_id,
    'amount_halalas', reservation.amount_halalas,
    'currency', reservation.currency,
    'provider_idempotency_key', reservation.provider_idempotency_key);
end;
$$;

revoke all on function public.hirelens_mark_invoice_provider_call_started(
  uuid, bytea) from public, anon, authenticated;
grant execute on function public.hirelens_mark_invoice_provider_call_started(
  uuid, bytea) to service_role;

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
    raise exception using errcode = '22023',
      message = 'PROVIDER_INVOICE_INVALID';
  end if;
  select * into reservation
  from public.onboarding_invoice_reservations
  where id = p_reservation_id
  for update;
  if reservation.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_NOT_FOUND');
  end if;
  select * into onboarding
  from public.customer_onboarding
  where id = reservation.onboarding_id
  for update;
  if onboarding.status_token_hash <> p_status_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_PROOF_INVALID');
  end if;
  if reservation.status = 'finalized' then
    select * into invoice from public.billing_invoices
    where id = reservation.invoice_id;
    return jsonb_build_object(
      'status', 'existing',
      'onboarding_id', onboarding.id,
      'reservation_id', reservation.id,
      'invoice_id', invoice.id,
      'provider_invoice_id', invoice.provider_invoice_id,
      'hosted_payment_url', invoice.hosted_payment_url,
      'amount_halalas', invoice.amount_halalas,
      'currency', invoice.currency);
  end if;
  if reservation.status not in ('reserved', 'reconciliation_required')
     or reservation.provider_call_started_at is null
     or onboarding.status not in
          ('checkout_ready', 'email_verified', 'reconciliation_required')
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
  set status = 'finalized',
      provider_invoice_id = invoice.provider_invoice_id,
      invoice_id = invoice.id,
      provider_call_completed_at = now(),
      finalized_at = now(),
      next_retry_at = null,
      last_error_code = null
  where id = reservation.id;
  update public.customer_onboarding
  set payment_invoice_id = invoice.id,
      status = 'invoice_created',
      last_error_code = null
  where id = onboarding.id;
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'invoice.created', 'system',
     'onboarding:' || onboarding.id::text || ':invoice_created',
     jsonb_build_object('invoice_id', invoice.id,
                        'amount_halalas', invoice.amount_halalas,
                        'currency', invoice.currency))
  on conflict (event_key) where event_key is not null do nothing;
  return jsonb_build_object(
    'status', 'created',
    'onboarding_id', onboarding.id,
    'reservation_id', reservation.id,
    'invoice_id', invoice.id,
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
    raise exception using errcode = '22023',
      message = 'ERROR_CODE_INVALID';
  end if;
  -- This RPC is only for a definitive provider rejection. Ambiguous network,
  -- timeout and 5xx outcomes must use the reconciliation RPC below.
  update public.onboarding_invoice_reservations
  set status = 'failed',
      provider_call_completed_at = now(),
      last_error_code = p_error_code,
      next_retry_at = now() + make_interval(
        mins => least(greatest(attempts, 1) * 2, 30))
  where id = p_reservation_id
    and status = 'reserved'
    and provider_call_started_at is not null
    and provider_call_completed_at is null;
end;
$$;

revoke all on function public.hirelens_fail_onboarding_invoice(uuid, text)
  from public, anon, authenticated;
grant execute on function public.hirelens_fail_onboarding_invoice(uuid, text)
  to service_role;

create or replace function public.hirelens_mark_invoice_reconciliation_required(
  p_reservation_id uuid,
  p_error_code text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  reservation public.onboarding_invoice_reservations%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023',
      message = 'ERROR_CODE_INVALID';
  end if;
  select * into reservation
  from public.onboarding_invoice_reservations
  where id = p_reservation_id
  for update;
  if reservation.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'RESERVATION_NOT_FOUND');
  end if;
  if reservation.status = 'finalized' then
    return jsonb_build_object('status', 'existing',
                              'invoice_id', reservation.invoice_id);
  end if;
  if reservation.status = 'reconciliation_required' then
    return jsonb_build_object('status', 'reconciliation_required',
                              'reservation_id', reservation.id);
  end if;
  if reservation.status <> 'reserved'
     or reservation.provider_call_started_at is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVIDER_CALL_NOT_STARTED');
  end if;
  update public.onboarding_invoice_reservations
  set status = 'reconciliation_required',
      last_error_code = p_error_code,
      next_retry_at = null
  where id = reservation.id
  returning * into reservation;
  update public.customer_onboarding
  set status = 'reconciliation_required',
      last_error_code = p_error_code
  where id = reservation.onboarding_id
    and status in ('checkout_ready', 'email_verified');
  return jsonb_build_object('status', 'reconciliation_required',
                            'reservation_id', reservation.id);
end;
$$;

revoke all on function public.hirelens_mark_invoice_reconciliation_required(
  uuid, text) from public, anon, authenticated;
grant execute on function public.hirelens_mark_invoice_reconciliation_required(
  uuid, text) to service_role;

-- Status remains proof-bound. New records expose progress booleans rather than
-- a pre-payment email-verification step or unmasked customer data.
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
           'payment_confirmed', coalesce(i.status = 'paid', false),
           'workspace_status', case
             when o.organization_id is not null then 'created'
             when i.status = 'paid' then 'provisioning'
             else 'waiting_payment'
           end,
           'invite_sent', o.owner_user_id is not null,
           'integration_status', case
             when g.status is null then 'not_connected'
             when g.status <> 'connected' then g.status
             when g.account_confirmed_at is null
               then 'confirmation_required'
             when g.sync_preferences_confirmed_at is null
               then 'preferences_required'
             else 'connected'
           end,
           'gmail_account_confirmed', g.account_confirmed_at is not null,
           'profile_completion_available', o.organization_id is not null,
           -- Legacy key retained for old status clients only.
           'email_verified', o.email_verified_at is not null,
           'needs_manual_review', o.needs_manual_review
         )
    into result
  from public.customer_onboarding as o
  join public.billing_plans as p on p.id = o.plan_id
  left join public.billing_invoices as i on i.id = o.payment_invoice_id
  left join lateral (
    select integration.status, integration.account_confirmed_at,
           settings.gmail_preferences_confirmed_at
             as sync_preferences_confirmed_at
    from public.organization_integrations as integration
    left join public.organization_settings as settings
      on settings.organization_id = integration.organization_id
    where integration.organization_id = o.organization_id
      and integration.provider = 'gmail'
    order by integration.created_at desc
    limit 1
  ) as g on true
  where o.public_reference = p_public_reference
    and o.status_token_hash = p_status_token_hash;
  return result;
end;
$$;

revoke all on function public.hirelens_onboarding_public_status(text, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_onboarding_public_status(text, bytea)
  to service_role;

-- Provisioning trusts the immutable paid reservation/invoice contract.  The
-- mutable catalogue is intentionally not consulted for price or entitlements.
-- Legacy contract-7 rows have no entitlement snapshot and require an explicit
-- reconciliation instead of receiving today's plan limits by accident.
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
  job public.provisioning_jobs%rowtype;
begin
  if p_onboarding_id is null then
    raise exception using errcode = '22023',
      message = 'ONBOARDING_ID_REQUIRED';
  end if;
  select * into onboarding
  from public.customer_onboarding
  where id = p_onboarding_id
  for update;
  if onboarding.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_NOT_FOUND');
  end if;
  select * into invoice
  from public.billing_invoices
  where id = onboarding.payment_invoice_id
    and onboarding_id = onboarding.id
  for update;
  select * into reservation
  from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id
  for update;

  if invoice.id is null or invoice.status <> 'paid'
     or invoice.plan_id is distinct from onboarding.plan_id
     or reservation.id is null or reservation.status <> 'finalized'
     or reservation.invoice_id is distinct from invoice.id
     or reservation.plan_id is distinct from onboarding.plan_id
     or reservation.amount_halalas is distinct from invoice.amount_halalas
     or reservation.currency is distinct from invoice.currency
     or not exists (
       select 1
       from public.payment_transactions as payment
       where payment.invoice_id = invoice.id
         and payment.onboarding_id = onboarding.id
         and payment.status = 'paid'
         and payment.amount_halalas = invoice.amount_halalas
         and payment.currency = invoice.currency
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAID_INVOICE_PROOF_INVALID');
  end if;

  if reservation.entitlement_snapshot_captured_at is null
     or reservation.billing_interval_snapshot not in ('monthly', 'yearly') then
    update public.onboarding_invoice_reservations
    set status = 'reconciliation_required',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
    where id = reservation.id;
    update public.customer_onboarding
    set status = 'reconciliation_required',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
    where id = onboarding.id
      and status in ('paid', 'provisioning', 'failed');
    return jsonb_build_object(
      'status', 'reconciliation_required',
      'error_code', 'ENTITLEMENT_SNAPSHOT_REQUIRED');
  end if;

  select * into job
  from public.provisioning_jobs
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
                        'plan_id', reservation.plan_id,
                        'checkout_contract_version',
                          reservation.checkout_contract_version));
  return jsonb_build_object('status', 'prepared', 'job_id', job.id,
                            'job_status', job.status,
                            'current_step', job.current_step);
end;
$$;

revoke all on function public.hirelens_prepare_customer_provisioning(uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_prepare_customer_provisioning(uuid)
  to service_role;

-- Contract-7 invoices predate entitlement snapshots. An operator may recover
-- one only after verifying the historical interval and limits from billing
-- records. The browser cannot call this RPC, and the immutable paid invoice
-- proof must still match before the row can return to provisioning.
create or replace function public.hirelens_resolve_entitlement_reconciliation(
  p_onboarding_id uuid,
  p_billing_interval text,
  p_cv_limit integer,
  p_user_limit integer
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
  prepare_result jsonb;
begin
  if p_onboarding_id is null
     or p_billing_interval is null
     or p_billing_interval not in ('monthly', 'yearly')
     or (p_cv_limit is not null and p_cv_limit <= 0)
     or (p_user_limit is not null and p_user_limit <= 0) then
    raise exception using errcode = '22023',
      message = 'ENTITLEMENT_RECONCILIATION_INPUT_INVALID';
  end if;

  select * into onboarding
  from public.customer_onboarding
  where id = p_onboarding_id
  for update;
  if onboarding.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ONBOARDING_NOT_FOUND');
  end if;
  select * into invoice
  from public.billing_invoices
  where id = onboarding.payment_invoice_id
    and onboarding_id = onboarding.id
  for update;
  select * into reservation
  from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id
  for update;

  if exists (
    select 1 from public.provisioning_jobs as active_job
    where active_job.onboarding_id = onboarding.id
      and active_job.status = 'processing'
  ) then
    return jsonb_build_object(
      'status', 'busy',
      'error_code', 'ENTITLEMENT_RECONCILIATION_BUSY');
  end if;

  if onboarding.status not in
       ('paid', 'provisioning', 'failed', 'reconciliation_required')
     or invoice.id is null or invoice.status <> 'paid'
     or invoice.plan_id is distinct from onboarding.plan_id
     or reservation.id is null
     or reservation.status not in ('finalized', 'reconciliation_required')
     or reservation.checkout_contract_version <> 7
     or reservation.entitlement_snapshot_captured_at is not null
     or reservation.billing_interval_snapshot is not null
     or reservation.cv_limit_snapshot is not null
     or reservation.user_limit_snapshot is not null
     or reservation.invoice_id is distinct from invoice.id
     or reservation.plan_id is distinct from onboarding.plan_id
     or reservation.amount_halalas is distinct from invoice.amount_halalas
     or reservation.currency is distinct from invoice.currency
     or exists (
       select 1 from public.provisioning_jobs as incompatible_job
       where incompatible_job.onboarding_id = onboarding.id
         and incompatible_job.status not in ('queued', 'failed')
     )
     or not exists (
       select 1
       from public.payment_transactions as payment
       where payment.invoice_id = invoice.id
         and payment.onboarding_id = onboarding.id
         and payment.status = 'paid'
         and payment.amount_halalas = invoice.amount_halalas
         and payment.currency = invoice.currency
     ) then
    return jsonb_build_object(
      'status', 'rejected',
      'error_code', 'ENTITLEMENT_RECONCILIATION_PROOF_INVALID');
  end if;

  if onboarding.status <> 'reconciliation_required' then
    update public.customer_onboarding
    set status = 'reconciliation_required',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
    where id = onboarding.id;
  end if;
  update public.onboarding_invoice_reservations
  set billing_interval_snapshot = p_billing_interval,
      cv_limit_snapshot = p_cv_limit,
      user_limit_snapshot = p_user_limit,
      entitlement_snapshot_captured_at = clock_timestamp(),
      checkout_contract_version = 9,
      status = 'finalized',
      last_error_code = null
  where id = reservation.id;
  update public.customer_onboarding
  set status = 'paid', last_error_code = null
  where id = onboarding.id;
  update public.provisioning_jobs
  set status = 'queued',
      attempts = 0,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      next_retry_at = null,
      last_error_code = null
  where onboarding_id = onboarding.id
    and status in ('queued', 'failed');
  insert into public.onboarding_events
    (onboarding_id, event_type, actor_type, event_key, safe_payload)
  values
    (onboarding.id, 'entitlement_snapshot.reconciled', 'system',
     'onboarding:' || onboarding.id::text || ':entitlement_reconciled',
     jsonb_build_object(
       'invoice_id', invoice.id,
       'billing_interval', p_billing_interval,
       'cv_limit', p_cv_limit,
       'user_limit', p_user_limit))
  on conflict (event_key) where event_key is not null do nothing;

  prepare_result := public.hirelens_prepare_customer_provisioning(onboarding.id);
  return jsonb_build_object('status', 'reconciled',
                            'provisioning', prepare_result);
end;
$$;

revoke all on function public.hirelens_resolve_entitlement_reconciliation(
  uuid, text, integer, integer) from public, anon, authenticated;
grant execute on function public.hirelens_resolve_entitlement_reconciliation(
  uuid, text, integer, integer) to service_role;

-- ============================================================
-- 4) Paid provisioning with no invented profile or Gmail identity
-- ============================================================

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
  reservation public.onboarding_invoice_reservations%rowtype;
  selected_plan public.billing_plans%rowtype;
  org_id uuid;
  org_slug text;
  integration public.organization_integrations%rowtype;
  created_subscription_id uuid;
  period_start timestamptz;
  period_end timestamptz;
begin
  select * into job
  from public.provisioning_jobs
  where id = p_job_id
  for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding
  from public.customer_onboarding
  where id = job.onboarding_id
  for update;
  select * into invoice
  from public.billing_invoices
  where id = onboarding.payment_invoice_id
    and onboarding_id = onboarding.id
    and status = 'paid';
  select * into reservation
  from public.onboarding_invoice_reservations
  where onboarding_id = onboarding.id
  for update;
  select * into selected_plan
  from public.billing_plans
  where id = onboarding.plan_id;
  if onboarding.status <> 'provisioning'
     or invoice.id is null or selected_plan.id is null
     or reservation.id is null or reservation.status <> 'finalized'
     or reservation.invoice_id is distinct from invoice.id
     or reservation.plan_id is distinct from onboarding.plan_id
     or reservation.amount_halalas is distinct from invoice.amount_halalas
     or reservation.currency is distinct from invoice.currency then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PAID_ONBOARDING_REQUIRED');
  end if;
  if reservation.entitlement_snapshot_captured_at is null
     or reservation.billing_interval_snapshot not in ('monthly', 'yearly') then
    update public.onboarding_invoice_reservations
    set status = 'reconciliation_required',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
    where id = reservation.id;
    update public.customer_onboarding
    set status = 'reconciliation_required',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED'
    where id = onboarding.id;
    update public.provisioning_jobs
    set status = 'failed',
        last_error_code = 'ENTITLEMENT_SNAPSHOT_REQUIRED',
        next_retry_at = null,
        locked_at = null,
        locked_by = null,
        lease_token_hash = null
    where id = job.id;
    return jsonb_build_object('status', 'reconciliation_required',
                              'error_code',
                                'ENTITLEMENT_SNAPSHOT_REQUIRED');
  end if;

  if job.current_step in ('owner_user', 'membership') then
    org_id := onboarding.organization_id;
    select s.id into created_subscription_id
    from public.organization_subscriptions as s
    where s.organization_id = org_id
      and s.plan_id = selected_plan.id
      and s.status = 'active';
    if onboarding.integration_provider is not null
       and onboarding.integration_email is not null then
      select * into integration
      from public.organization_integrations
      where organization_id = org_id
        and provider = onboarding.integration_provider
        and provider_email = onboarding.integration_email
      order by created_at
      limit 1;
    end if;
    if org_id is null
       or job.organization_id is distinct from org_id
       or created_subscription_id is null
       or invoice.organization_id is distinct from org_id
       or invoice.subscription_id is distinct from created_subscription_id
       or not exists (
         select 1 from public.organization_profiles as op
         where op.organization_id = org_id)
       or not exists (
         select 1 from public.organization_settings as os
         where os.organization_id = org_id
           and os.cv_limit is not distinct from
                 reservation.cv_limit_snapshot
           and os.user_limit is not distinct from
                 reservation.user_limit_snapshot)
       or ((onboarding.integration_provider is null)
           <> (onboarding.integration_email is null))
       or (onboarding.integration_provider is not null
           and integration.id is null)
       or exists (
         select 1 from public.payment_transactions as payment
         where payment.invoice_id = invoice.id
           and payment.organization_id is distinct from org_id) then
      return jsonb_build_object(
        'status', 'rejected',
        'error_code', 'PROVISIONING_MATERIALIZATION_INCOMPLETE');
    end if;
    return jsonb_build_object(
      'status', 'materialized',
      'job_id', job.id,
      'job_status', job.status,
      'current_step', job.current_step,
      'onboarding_id', onboarding.id,
      'organization_id', org_id,
      'integration_id', integration.id,
      'plan_code', selected_plan.code,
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

  if (onboarding.integration_provider is null)
     <> (onboarding.integration_email is null) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'LEGACY_INTEGRATION_INCOMPLETE');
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
    set organization_id = org_id
    where id = onboarding.id;
  elsif job.organization_id is not null
        and job.organization_id <> org_id then
    raise exception using errcode = '23514',
      message = 'PROVISIONING_TENANT_MISMATCH';
  end if;

  insert into public.organization_profiles (
    organization_id, legal_name_ar, legal_name_en,
    commercial_registration_number, vat_number, industry, company_size,
    country_code, city, billing_address, website,
    expected_monthly_cv_volume, billing_email, backup_email
  ) values (
    org_id, onboarding.legal_name_ar, onboarding.legal_name_en,
    onboarding.commercial_registration_number, onboarding.vat_number,
    onboarding.industry, onboarding.company_size,
    coalesce(onboarding.country_code, 'SA'),
    onboarding.city, onboarding.billing_address, onboarding.website,
    onboarding.expected_monthly_cv_volume,
    coalesce(onboarding.billing_email, onboarding.owner_email),
    onboarding.backup_email
  )
  on conflict (organization_id) do nothing;

  period_start := coalesce(invoice.paid_at, now());
  period_end := period_start + case
    when reservation.billing_interval_snapshot = 'yearly'
      then interval '1 year'
    else interval '1 month'
  end;
  insert into public.organization_subscriptions (
    organization_id, plan_id, status, starts_at,
    current_period_start, current_period_end
  ) values (
    org_id, selected_plan.id, 'active', period_start,
    period_start, period_end
  )
  on conflict (organization_id) do update
  set plan_id = excluded.plan_id,
      status = 'active',
      current_period_start = excluded.current_period_start,
      current_period_end = excluded.current_period_end,
      grace_period_ends_at = null,
      canceled_at = null
  where public.organization_subscriptions.plan_id = excluded.plan_id
    and public.organization_subscriptions.status in ('trialing', 'active');

  if not exists (
    select 1 from public.organization_subscriptions as s
    where s.organization_id = org_id
      and s.plan_id = selected_plan.id
      and s.status = 'active'
  ) then
    raise exception using errcode = '23514',
      message = 'SUBSCRIPTION_IDEMPOTENCY_CONFLICT';
  end if;
  select s.id into created_subscription_id
  from public.organization_subscriptions as s
  where s.organization_id = org_id
    and s.plan_id = selected_plan.id
    and s.status = 'active';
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
    inbox_label, historical_import_days,
    gmail_attachment_policy, gmail_preferences_confirmed_at
  ) values (
    org_id, reservation.cv_limit_snapshot, reservation.user_limit_snapshot,
    org_id::text || '/', null, 30, null, null
  )
  on conflict (organization_id) do nothing;

  -- Legacy 7-step requests keep their explicit integration stub. New short
  -- checkout rows have both fields NULL and create no Gmail identity here.
  if onboarding.integration_provider is not null then
    insert into public.organization_integrations (
      organization_id, provider, external_account_id, secret_reference,
      configuration, is_active, provider_email, status, granted_scopes
    ) values (
      org_id, onboarding.integration_provider, null, null,
      '{}'::jsonb, false, onboarding.integration_email,
      'pending', '{}'::text[]
    )
    on conflict on constraint organization_integrations_org_provider_account_key
    do nothing
    returning * into integration;
    if integration.id is null then
      select * into integration
      from public.organization_integrations
      where organization_id = org_id
        and provider = onboarding.integration_provider
        and external_account_id is null;
      if integration.id is null
         or integration.provider_email
              is distinct from onboarding.integration_email then
        raise exception using errcode = '23505',
          message = 'INTEGRATION_IDEMPOTENCY_CONFLICT';
      end if;
    end if;
  end if;

  update public.provisioning_jobs
  set organization_id = org_id,
      current_step = 'owner_user'
  where id = job.id
  returning * into job;
  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  values
    (onboarding.id, org_id, 'tenant.materialized', 'system',
     'onboarding:' || onboarding.id::text || ':tenant_materialized',
     jsonb_build_object('organization_id', org_id,
                        'plan_code', selected_plan.code,
                        'legacy_integration_stub', integration.id is not null))
  on conflict (event_key) where event_key is not null do nothing;
  return jsonb_build_object(
    'status', 'materialized',
    'job_id', job.id,
    'job_status', job.status,
    'current_step', job.current_step,
    'onboarding_id', onboarding.id,
    'organization_id', org_id,
    'integration_id', integration.id,
    'plan_code', selected_plan.code,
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

-- Supabase Auth invite reservation. Only status=send permits the worker to
-- invoke the external Admin API. A lost outcome never causes an automatic
-- second invite.
create or replace function public.hirelens_reserve_owner_invite(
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
  existing_user_id uuid;
begin
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32
     or job.current_step not in ('owner_user', 'membership') then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROVISIONING_LEASE_INVALID');
  end if;
  select * into onboarding from public.customer_onboarding
  where id = job.onboarding_id;
  select u.id into existing_user_id
  from auth.users as u
  where lower(u.email) = onboarding.owner_email
  order by u.created_at
  limit 1;
  if existing_user_id is not null then
    update public.provisioning_jobs
    set owner_invite_status = 'sent',
        owner_invite_completed_at = coalesce(owner_invite_completed_at, now()),
        owner_invite_error_code = null
    where id = job.id;
    return jsonb_build_object('status', 'existing',
                              'owner_user_id', existing_user_id);
  end if;
  if job.owner_invite_status = 'reconciliation_required' then
    return jsonb_build_object('status', 'reconciliation_required');
  end if;
  if job.owner_invite_status in ('sending', 'sent') then
    update public.provisioning_jobs
    set owner_invite_status = 'reconciliation_required',
        owner_invite_error_code = 'OWNER_INVITE_OUTCOME_UNKNOWN'
    where id = job.id;
    return jsonb_build_object('status', 'reconciliation_required');
  end if;
  update public.provisioning_jobs
  set owner_invite_status = 'sending',
      owner_invite_started_at = now(),
      owner_invite_completed_at = null,
      owner_invite_error_code = null
  where id = job.id;
  return jsonb_build_object('status', 'send');
end;
$$;

revoke all on function public.hirelens_reserve_owner_invite(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_reserve_owner_invite(uuid, bytea)
  to service_role;

create or replace function public.hirelens_complete_owner_invite(
  p_job_id uuid,
  p_lease_token_hash bytea,
  p_owner_user_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  job public.provisioning_jobs%rowtype;
  onboarding public.customer_onboarding%rowtype;
  auth_email text;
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
  where id = job.onboarding_id;
  select lower(u.email) into auth_email
  from auth.users as u
  where u.id = p_owner_user_id;
  if auth_email is null or auth_email <> onboarding.owner_email then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OWNER_AUTH_IDENTITY_MISMATCH');
  end if;
  if job.owner_invite_status = 'sent' then
    return jsonb_build_object('status', 'existing',
                              'owner_user_id', p_owner_user_id);
  end if;
  if job.owner_invite_status <> 'sending' then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OWNER_INVITE_STATE_INVALID');
  end if;
  update public.provisioning_jobs
  set owner_invite_status = 'sent',
      owner_invite_completed_at = now(),
      owner_invite_error_code = null
  where id = job.id;
  return jsonb_build_object('status', 'completed',
                            'owner_user_id', p_owner_user_id);
end;
$$;

revoke all on function public.hirelens_complete_owner_invite(uuid, bytea, uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_complete_owner_invite(uuid, bytea, uuid)
  to service_role;

create or replace function public.hirelens_mark_owner_invite_reconciliation_required(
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
  job public.provisioning_jobs%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  update public.provisioning_jobs
  set owner_invite_status = 'reconciliation_required',
      owner_invite_error_code = p_error_code
  where id = p_job_id
    and status = 'processing'
    and owner_invite_status = 'sending'
    and lease_token_hash = p_lease_token_hash
    and p_lease_token_hash is not null
    and octet_length(p_lease_token_hash) = 32
  returning * into job;
  if job.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'OWNER_INVITE_STATE_INVALID');
  end if;
  return jsonb_build_object('status', 'reconciliation_required');
end;
$$;

revoke all on function public.hirelens_mark_owner_invite_reconciliation_required(
  uuid, bytea, text) from public, anon, authenticated;
grant execute on function public.hirelens_mark_owner_invite_reconciliation_required(
  uuid, bytea, text) to service_role;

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
  select * into job from public.provisioning_jobs
  where id = p_job_id for update;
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
  update public.provisioning_jobs
  set owner_invite_status = 'sent',
      owner_invite_completed_at = coalesce(owner_invite_completed_at, now()),
      owner_invite_error_code = null
  where id = job.id;
  return jsonb_build_object('status', 'found',
                            'job_id', job.id,
                            'current_step', job.current_step,
                            'owner_user_id', owner_id);
end;
$$;

revoke all on function public.hirelens_resolve_provisioning_owner(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_resolve_provisioning_owner(uuid, bytea)
  to service_role;

-- ============================================================
-- 5) Optional authenticated company-profile completion
-- ============================================================

create or replace function public.hirelens_complete_company_profile(
  p_organization_id uuid,
  p_profile jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  profile_row public.organization_profiles%rowtype;
  allowed_keys text[] := array[
    'legal_name_en', 'industry', 'company_size', 'city',
    'country_code', 'billing_address', 'website',
    'expected_monthly_cv_volume', 'backup_email'
  ];
  next_legal_name_en text;
  next_industry text;
  next_company_size text;
  next_country_code text;
  next_city text;
  next_billing_address text;
  next_website text;
  next_cv_volume integer;
  next_backup_email text;
begin
  if p_organization_id is null
     or p_profile is null
     or jsonb_typeof(p_profile) <> 'object'
     or p_profile - allowed_keys <> '{}'::jsonb
     or not public.hirelens_has_aal2()
     or not public.has_organization_role(
       p_organization_id, array['owner', 'admin']::text[]) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROFILE_UPDATE_FORBIDDEN');
  end if;
  select op.* into profile_row
  from public.organization_profiles as op
  join public.organizations as o on o.id = op.organization_id
  join public.organization_subscriptions as s
    on s.organization_id = o.id
  where op.organization_id = p_organization_id
    and o.status = 'active'
    and s.status = 'active'
    and (s.current_period_end is null or s.current_period_end > now())
  for update of op;
  if profile_row.organization_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROFILE_NOT_AVAILABLE');
  end if;

  next_legal_name_en := case when p_profile ? 'legal_name_en'
    then nullif(btrim(coalesce(p_profile ->> 'legal_name_en', '')), '')
    else profile_row.legal_name_en end;
  next_industry := case when p_profile ? 'industry'
    then nullif(btrim(coalesce(p_profile ->> 'industry', '')), '')
    else profile_row.industry end;
  next_company_size := case when p_profile ? 'company_size'
    then nullif(btrim(coalesce(p_profile ->> 'company_size', '')), '')
    else profile_row.company_size end;
  next_country_code := case when p_profile ? 'country_code'
    then nullif(upper(btrim(coalesce(p_profile ->> 'country_code', ''))), '')
    else profile_row.country_code end;
  next_city := case when p_profile ? 'city'
    then nullif(btrim(coalesce(p_profile ->> 'city', '')), '')
    else profile_row.city end;
  next_billing_address := case when p_profile ? 'billing_address'
    then nullif(btrim(coalesce(p_profile ->> 'billing_address', '')), '')
    else profile_row.billing_address end;
  next_website := case when p_profile ? 'website'
    then nullif(btrim(coalesce(p_profile ->> 'website', '')), '')
    else profile_row.website end;
  if p_profile ? 'expected_monthly_cv_volume' then
    if nullif(btrim(coalesce(
         p_profile ->> 'expected_monthly_cv_volume', '')), '') is null then
      next_cv_volume := null;
    elsif (p_profile ->> 'expected_monthly_cv_volume') !~ '^[0-9]{1,6}$' then
      return jsonb_build_object('status', 'rejected',
                                'error_code', 'PROFILE_FIELD_INVALID');
    else
      next_cv_volume := (p_profile ->> 'expected_monthly_cv_volume')::integer;
    end if;
  else
    next_cv_volume := profile_row.expected_monthly_cv_volume;
  end if;
  next_backup_email := case when p_profile ? 'backup_email'
    then nullif(lower(btrim(coalesce(p_profile ->> 'backup_email', ''))), '')
    else profile_row.backup_email end;

  if (next_legal_name_en is not null
      and (length(next_legal_name_en) not between 2 and 160
           or next_legal_name_en ~ '[[:cntrl:]]'))
     or (next_industry is not null
         and (length(next_industry) not between 2 and 80
              or next_industry ~ '[[:cntrl:]]'))
     or (next_company_size is not null
         and next_company_size not in
           ('1-10', '11-50', '51-200', '201-500', '500+'))
     or next_country_code is null
     or next_country_code !~ '^[A-Z]{2}$'
     or (next_city is not null
         and (length(next_city) not between 2 and 80
              or next_city ~ '[[:cntrl:]]'))
     or (next_billing_address is not null
         and (length(next_billing_address) not between 5 and 400
              or next_billing_address ~ '[[:cntrl:]]'))
     or (next_website is not null
         and (next_website not like 'https://%'
              or length(next_website) > 200
              or next_website ~ '[[:space:][:cntrl:]]'
              or next_website ~ '^https://[^/@[:space:]]+@'))
     or (next_cv_volume is not null
         and next_cv_volume not between 1 and 100000)
     or (next_backup_email is not null
         and (next_backup_email !~
           '^[^@[:space:]]+@[^@[:space:]]+[.][^@[:space:]]+$'
           or length(next_backup_email) not between 6 and 254)) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROFILE_FIELD_INVALID');
  end if;

  update public.organization_profiles
  set legal_name_en = next_legal_name_en,
      industry = next_industry,
      company_size = next_company_size,
      country_code = next_country_code,
      city = next_city,
      billing_address = next_billing_address,
      website = next_website,
      expected_monthly_cv_volume = next_cv_volume,
      backup_email = next_backup_email,
      profile_completed_at = now()
  where organization_id = p_organization_id;

  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  select o.id, p_organization_id, 'company_profile.updated', 'customer',
         'onboarding:' || o.id::text || ':company_profile_updated',
         jsonb_build_object('profile_completed', true)
  from public.customer_onboarding as o
  where o.organization_id = p_organization_id
  on conflict (event_key) where event_key is not null do nothing;

  return jsonb_build_object('status', 'completed',
                            'organization_id', p_organization_id);
end;
$$;

revoke all on function public.hirelens_complete_company_profile(uuid, jsonb)
  from public, anon;
grant execute on function public.hirelens_complete_company_profile(uuid, jsonb)
  to authenticated;

-- Compatibility alias for server code that used the earlier proposed name.
create or replace function public.hirelens_update_company_profile(
  p_organization_id uuid,
  p_profile jsonb
)
returns jsonb
language sql
security definer
set search_path = ''
as $$
  select public.hirelens_complete_company_profile(
    p_organization_id, p_profile);
$$;
revoke all on function public.hirelens_update_company_profile(uuid, jsonb)
  from public, anon;
grant execute on function public.hirelens_update_company_profile(uuid, jsonb)
  to authenticated;

create or replace function public.hirelens_attach_organization_cr_document(
  p_organization_id uuid,
  p_object_path text,
  p_sha256 text,
  p_mime text,
  p_size_bytes integer
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  profile_row public.organization_profiles%rowtype;
begin
  if p_organization_id is null
     or p_object_path is null
     or p_object_path <> lower(p_object_path)
     or p_object_path !~
       '^organizations/[0-9a-f-]{36}/company-profile/cr/[0-9a-f-]{36}[.](pdf|jpg|jpeg|png)$'
     or p_object_path not like
       'organizations/' || p_organization_id::text || '/company-profile/cr/%'
     or p_sha256 is null or p_sha256 !~ '^[0-9a-f]{64}$'
     or p_mime is null
     or p_mime not in ('application/pdf', 'image/jpeg', 'image/png')
     or p_size_bytes is null
     or p_size_bytes not between 1 and 10485760 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'DOCUMENT_METADATA_INVALID');
  end if;
  select op.* into profile_row
  from public.organization_profiles as op
  join public.organizations as o on o.id = op.organization_id
  join public.organization_subscriptions as s
    on s.organization_id = o.id
  where op.organization_id = p_organization_id
    and o.status = 'active'
    and s.status = 'active'
    and (s.current_period_end is null or s.current_period_end > now())
  for update of op;
  if profile_row.organization_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'PROFILE_NOT_AVAILABLE');
  end if;
  if profile_row.cr_document_path is not null then
    if profile_row.cr_document_path = p_object_path
       and profile_row.cr_document_sha256 = p_sha256
       and profile_row.cr_document_mime = p_mime
       and profile_row.cr_document_size_bytes = p_size_bytes then
      return jsonb_build_object('status', 'existing');
    end if;
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'DOCUMENT_ALREADY_ATTACHED');
  end if;
  update public.organization_profiles
  set cr_document_path = p_object_path,
      cr_document_sha256 = p_sha256,
      cr_document_mime = p_mime,
      cr_document_size_bytes = p_size_bytes,
      cr_document_uploaded_at = now()
  where organization_id = p_organization_id;
  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  select o.id, p_organization_id,
         'company_profile.document_attached', 'customer',
         'onboarding:' || o.id::text || ':company_profile_document_attached',
         jsonb_build_object('mime_code', case p_mime
           when 'application/pdf' then 'pdf'
           when 'image/png' then 'png'
           else 'jpeg' end,
           'size_bytes', p_size_bytes)
  from public.customer_onboarding as o
  where o.organization_id = p_organization_id
  on conflict (event_key) where event_key is not null do nothing;
  return jsonb_build_object('status', 'attached');
end;
$$;

revoke all on function public.hirelens_attach_organization_cr_document(
  uuid, text, text, text, integer) from public, anon, authenticated;
grant execute on function public.hirelens_attach_organization_cr_document(
  uuid, text, text, text, integer) to service_role;

-- ============================================================
-- 6) Gmail identity from OAuth, explicit confirmation, then preferences
-- ============================================================

-- Recreate the browser-safe metadata projection because PostgreSQL cannot
-- change a RETURNS TABLE shape with CREATE OR REPLACE. Vault ids, secret
-- references and tokens remain absent.
drop function if exists public.hirelens_my_gmail_integrations(uuid);
create function public.hirelens_my_gmail_integrations(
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
  created_at timestamptz,
  account_confirmed_at timestamptz,
  account_confirmed boolean,
  sync_preferences_confirmed_at timestamptz,
  inbox_label text,
  historical_import_days integer,
  attachment_policy text
)
language sql
stable
security definer
set search_path = ''
as $$
  select i.id,
         i.organization_id,
         i.provider,
         i.provider_email,
         case
           when i.status <> 'connected' then i.status
           when i.account_confirmed_at is null then 'confirmation_required'
           when settings.gmail_preferences_confirmed_at is null
             then 'preferences_required'
           else 'connected'
         end as status,
         i.granted_scopes,
         i.connected_at,
         i.last_sync_at,
         i.last_error_code,
         i.created_at,
         i.account_confirmed_at,
         i.account_confirmed_at is not null as account_confirmed,
         settings.gmail_preferences_confirmed_at,
         settings.inbox_label,
         settings.historical_import_days,
         settings.gmail_attachment_policy as attachment_policy
  from public.organization_integrations as i
  left join public.organization_settings as settings
    on settings.organization_id = i.organization_id
  where i.organization_id = p_organization_id
    and i.provider = 'gmail'
    and public.hirelens_has_aal2()
    and public.has_organization_role(
      p_organization_id, array['owner', 'admin']::text[])
    and exists (
      select 1
      from public.organizations as o
      join public.organization_subscriptions as s
        on s.organization_id = o.id
      where o.id = p_organization_id
        and o.status = 'active'
        and s.status = 'active'
        and (s.current_period_end is null or s.current_period_end > now())
    )
  order by i.created_at desc
  limit 25;
$$;
revoke all on function public.hirelens_my_gmail_integrations(uuid)
  from public, anon;
grant execute on function public.hirelens_my_gmail_integrations(uuid)
  to authenticated;

create or replace function public.hirelens_prepare_gmail_integration(
  p_organization_id uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  integration public.organization_integrations%rowtype;
begin
  if p_organization_id is null
     or not public.hirelens_has_aal2()
     or not public.has_organization_role(
       p_organization_id, array['owner', 'admin']::text[])
     or not exists (
       select 1
       from public.organizations as o
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       where o.id = p_organization_id
         and o.status = 'active'
         and s.status = 'active'
         and (s.current_period_end is null
              or s.current_period_end > now())
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'INTEGRATION_FORBIDDEN');
  end if;
  select * into integration
  from public.organization_integrations
  where organization_id = p_organization_id
    and provider = 'gmail'
  order by created_at desc
  limit 1
  for update;
  if integration.id is null then
    insert into public.organization_integrations (
      organization_id, provider, external_account_id, secret_reference,
      configuration, is_active, provider_email, status, granted_scopes
    ) values (
      p_organization_id, 'gmail', null, null, '{}'::jsonb,
      false, null, 'pending', '{}'::text[]
    )
    on conflict on constraint organization_integrations_org_provider_account_key
    do nothing
    returning * into integration;
    if integration.id is not null then
      return jsonb_build_object('status', 'created',
                                'integration_id', integration.id);
    end if;
    -- Concurrent prepare: reuse the row protected by the existing
    -- UNIQUE NULLS NOT DISTINCT tenant/provider/account constraint.
    select * into integration
    from public.organization_integrations
    where organization_id = p_organization_id
      and provider = 'gmail'
      and external_account_id is null
    order by created_at desc
    limit 1;
    if integration.id is null then
      return jsonb_build_object('status', 'rejected',
                                'error_code', 'INTEGRATION_PREPARE_CONFLICT');
    end if;
  end if;
  return jsonb_build_object('status', 'existing',
                            'integration_id', integration.id,
                            'integration_status', integration.status,
                            'account_confirmed',
                              integration.account_confirmed_at is not null);
end;
$$;

revoke all on function public.hirelens_prepare_gmail_integration(uuid)
  from public, anon;
grant execute on function public.hirelens_prepare_gmail_integration(uuid)
  to authenticated;

-- OAuth completion stores only the Google-derived identity and Vault
-- reference. It deliberately does not activate onboarding or release initial
-- sync until the signed-in customer confirms the account and preferences.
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
  sync_job public.integration_sync_jobs%rowtype;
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
  select * into oauth_state
  from public.oauth_states
  where id = p_state_id
  for update;
  -- Keep the same lock order used by sync completion/failure: job, then
  -- integration.  A grant must never overwrite a live sync lease.
  select * into sync_job
  from public.integration_sync_jobs
  where integration_id = p_integration_id and job_type = 'initial'
  for update;
  select * into integration
  from public.organization_integrations
  where id = p_integration_id
  for update;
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
     and integration.vault_secret_id = p_vault_secret_id
     and integration.provider_email = lower(btrim(p_provider_email)) then
    return jsonb_build_object('status', 'already_connected',
                              'organization_id', integration.organization_id,
                              'integration_id', integration.id,
                              'initial_sync_status', sync_job.status,
                              'sync_job_id', sync_job.id);
  end if;
  if oauth_state.used_at is null or oauth_state.completed_at is not null
     or oauth_state.failure_error_code is not null
     or oauth_state.expires_at + interval '5 minutes' <= now()
     or oauth_state.requested_scopes is distinct from p_granted_scopes
     or integration.vault_secret_id <> p_vault_secret_id
     or not exists (
       select 1 from vault.secrets as secret_row
       where secret_row.id = p_vault_secret_id)
     or not exists (
       select 1
       from public.organizations as o
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       join public.organization_members as m
         on m.organization_id = o.id
        and m.user_id = oauth_state.requested_by
       join public.profiles as profile on profile.id = m.user_id
       where o.id = integration.organization_id
         and o.status = 'active'
         and s.status = 'active'
         and m.is_active and m.role in ('owner', 'admin')
         and profile.is_active
         and (s.current_period_end is null
              or s.current_period_end > now())
     )
     or not exists (
       select 1
       from public.organization_settings as settings
       where settings.organization_id = integration.organization_id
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
      -- Unlike now(), clock_timestamp() is evaluated after the job and
      -- integration locks were acquired.  This makes a newer OAuth grant a
      -- deterministic generation marker even when this transaction waited
      -- for a worker that claimed the old grant after our transaction began.
      token_refreshed_at = clock_timestamp(),
      account_confirmed_at = null,
      account_confirmed_by = null,
      last_error_code = null
  where id = integration.id
  returning * into integration;
  update public.oauth_states
  set completed_at = now(),
      refresh_secret_vault_id = p_vault_secret_id,
      failure_error_code = null
  where id = oauth_state.id;
  -- Preferences belong to a specific confirmed Google grant.  Keep the old
  -- values as a draft, but close readiness until the customer saves again.
  update public.organization_settings
  set gmail_preferences_confirmed_at = null
  where organization_id = integration.organization_id;

  if sync_job.id is null then
    insert into public.integration_sync_jobs
      (organization_id, integration_id, job_type, status)
    values
      (integration.organization_id, integration.id, 'initial', 'queued')
    returning * into sync_job;
  elsif sync_job.status = 'processing' then
    -- The old worker keeps its lease.  Its completion/failure RPC below sees
    -- token_refreshed_at newer than locked_at and safely requeues this row.
    null;
  else
    update public.integration_sync_jobs
    set status = 'queued',
        attempts = 0,
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = null,
        last_error_code = null,
        completed_at = null
    where id = sync_job.id
    returning * into sync_job;
  end if;
  sync_job_id := sync_job.id;
  sync_job_status := sync_job.status;
  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  select o.id, integration.organization_id,
         'integration.oauth_connected', 'customer',
         'onboarding:' || o.id::text || ':integration_oauth_connected',
         jsonb_build_object('integration_id', integration.id,
                            'provider_code', 'gmail',
                            'account_confirmation_required', true)
  from public.customer_onboarding as o
  where o.organization_id = integration.organization_id
  on conflict (event_key) where event_key is not null do nothing;
  return jsonb_build_object('status', 'connected',
                            'organization_id', integration.organization_id,
                            'integration_id', integration.id,
                            'initial_sync_status', sync_job_status,
                            'sync_job_id', sync_job_id,
                            'account_confirmation_required', true);
end;
$$;

revoke all on function public.hirelens_finalize_google_integration(
  uuid, uuid, text, text[], uuid) from public, anon, authenticated;
grant execute on function public.hirelens_finalize_google_integration(
  uuid, uuid, text, text[], uuid) to service_role;

create or replace function public.hirelens_confirm_google_account(
  p_integration_id uuid,
  p_confirmed_by uuid
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  integration public.organization_integrations%rowtype;
begin
  select * into integration
  from public.organization_integrations
  where id = p_integration_id
  for update;
  if integration.id is null or integration.provider <> 'gmail'
     or integration.status <> 'connected' or not integration.is_active
     or integration.provider_email is null
     or integration.vault_secret_id is null
     or not exists (
       select 1
       from public.organization_members as m
       join public.profiles as p on p.id = m.user_id
       join public.organizations as o on o.id = m.organization_id
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       where m.organization_id = integration.organization_id
         and m.user_id = p_confirmed_by
         and m.is_active and m.role in ('owner', 'admin')
         and p.is_active and o.status = 'active'
         and s.status = 'active'
         and (s.current_period_end is null
              or s.current_period_end > now())
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'GOOGLE_ACCOUNT_CONFIRM_FORBIDDEN');
  end if;
  if integration.account_confirmed_at is not null then
    return jsonb_build_object('status', 'already_confirmed',
                              'integration_id', integration.id,
                              'provider_email', integration.provider_email);
  end if;
  update public.organization_integrations
  set account_confirmed_at = now(),
      account_confirmed_by = p_confirmed_by
  where id = integration.id
  returning * into integration;
  return jsonb_build_object('status', 'confirmed',
                            'integration_id', integration.id,
                            'provider_email', integration.provider_email);
end;
$$;

revoke all on function public.hirelens_confirm_google_account(uuid, uuid)
  from public, anon, authenticated;
grant execute on function public.hirelens_confirm_google_account(uuid, uuid)
  to service_role;

create or replace function public.hirelens_update_gmail_sync_preferences(
  p_organization_id uuid,
  p_integration_id uuid,
  p_inbox_label text,
  p_historical_import_days integer,
  p_attachment_policy text
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  integration public.organization_integrations%rowtype;
  sync_job public.integration_sync_jobs%rowtype;
begin
  if p_organization_id is null or p_integration_id is null
     or p_inbox_label is null
     or length(btrim(p_inbox_label)) not between 1 and 80
     or p_historical_import_days is null
     or p_historical_import_days not in (7, 30, 90)
     or p_attachment_policy is null
     or p_attachment_policy not in ('all', 'pdf_docx')
     or not public.hirelens_has_aal2()
     or not public.has_organization_role(
       p_organization_id, array['owner', 'admin']::text[])
     or not exists (
       select 1
       from public.organizations as o
       join public.organization_subscriptions as s
         on s.organization_id = o.id
       where o.id = p_organization_id
         and o.status = 'active'
         and s.status = 'active'
         and (s.current_period_end is null
              or s.current_period_end > now())
     ) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'GMAIL_PREFERENCES_INVALID');
  end if;
  select * into integration
  from public.organization_integrations
  where id = p_integration_id
    and organization_id = p_organization_id
  for update;
  if integration.id is null or integration.provider <> 'gmail'
     or integration.status <> 'connected' or not integration.is_active
     or integration.account_confirmed_at is null
     or integration.provider_email is null
     or integration.vault_secret_id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'GMAIL_ACCOUNT_NOT_CONFIRMED');
  end if;
  update public.organization_settings
  set inbox_label = btrim(p_inbox_label),
      historical_import_days = p_historical_import_days,
      gmail_attachment_policy = p_attachment_policy,
      gmail_preferences_confirmed_at = now()
  where organization_id = p_organization_id;
  if not found then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'ORGANIZATION_SETTINGS_MISSING');
  end if;
  update public.integration_sync_jobs
  set status = 'queued',
      next_retry_at = null,
      last_error_code = null,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null
  where integration_id = integration.id
    and job_type = 'initial'
    and status = 'failed'
    and attempts < 20;
  select * into sync_job
  from public.integration_sync_jobs
  where integration_id = integration.id and job_type = 'initial';
  update public.customer_onboarding
  set status = 'active', last_error_code = null
  where organization_id = p_organization_id
    and status = 'waiting_integration';
  update public.provisioning_jobs
  set status = 'completed',
      current_step = 'done',
      completed_at = coalesce(completed_at, now()),
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      next_retry_at = null,
      last_error_code = null
  where organization_id = p_organization_id
    and status = 'waiting_integration';
  insert into public.onboarding_events
    (onboarding_id, organization_id, event_type, actor_type,
     event_key, safe_payload)
  select o.id, p_organization_id, 'integration.connected', 'customer',
         'onboarding:' || o.id::text || ':integration_connected',
         jsonb_build_object('integration_id', integration.id,
                            'provider_code', 'gmail',
                            'scope_code', 'gmail_modify',
                            'preferences_confirmed', true,
                            'initial_sync_status', sync_job.status,
                            'sync_job_id', sync_job.id)
  from public.customer_onboarding as o
  where o.organization_id = p_organization_id
  on conflict (event_key) where event_key is not null do nothing;
  return jsonb_build_object('status', 'saved',
                            'integration_id', integration.id,
                            'initial_sync_status', sync_job.status,
                            'sync_job_id', sync_job.id);
end;
$$;

revoke all on function public.hirelens_update_gmail_sync_preferences(
  uuid, uuid, text, integer, text) from public, anon;
grant execute on function public.hirelens_update_gmail_sync_preferences(
  uuid, uuid, text, integer, text) to authenticated;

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
      on s.organization_id = o.id
    join public.organization_settings as settings
      on settings.organization_id = o.id
    where i.id = p_integration_id
      and i.provider = 'gmail'
      and i.status = 'connected'
      and i.is_active
      and i.vault_secret_id is not null
      and i.provider_email is not null
      and i.account_confirmed_at is not null
      and i.account_confirmed_by is not null
      and settings.gmail_preferences_confirmed_at is not null
      and settings.inbox_label is not null
      and settings.historical_import_days in (7, 30, 90)
      and settings.gmail_attachment_policy in ('all', 'pdf_docx')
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
  settings public.organization_settings%rowtype;
  refresh_value text;
begin
  if p_job_id is null or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023', message = 'SYNC_LEASE_INVALID';
  end if;
  select * into job
  from public.integration_sync_jobs
  where id = p_job_id
  for update;
  if job.id is null or job.status <> 'processing'
     or job.lease_token_hash is distinct from p_lease_token_hash then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_MISMATCH');
  end if;
  select * into integration
  from public.organization_integrations
  where id = job.integration_id
    and organization_id = job.organization_id;
  if integration.id is null or integration.status <> 'connected'
     or integration.vault_secret_id is null
     or not public.hirelens_integration_sync_ready(integration.id) then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_NOT_ALLOWED');
  end if;
  select * into settings
  from public.organization_settings
  where organization_id = job.organization_id;
  select s.decrypted_secret into refresh_value
  from vault.decrypted_secrets as s
  where s.id = integration.vault_secret_id;
  if refresh_value is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'VAULT_SECRET_MISSING');
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'organization_id', job.organization_id,
    'integration_id', integration.id,
    'provider', integration.provider,
    'provider_email', integration.provider_email,
    'inbox_label', settings.inbox_label,
    'historical_import_days', settings.historical_import_days,
    'attachment_policy', settings.gmail_attachment_policy,
    'secret_material', refresh_value);
end;
$$;

revoke all on function public.hirelens_integration_sync_material(uuid, bytea)
  from public, anon, authenticated;
grant execute on function public.hirelens_integration_sync_material(uuid, bytea)
  to service_role;

-- A worker may have claimed the previous Google grant immediately before a
-- reconnect.  Preserve its lease, but never let its terminal callback mark
-- the new grant synchronized.  token_refreshed_at is advanced only by OAuth
-- completion, so a value newer than locked_at is an unambiguous generation
-- boundary for this one durable initial-sync row.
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
  integration public.organization_integrations%rowtype;
  onboarding_id uuid;
begin
  select * into sync_job
  from public.integration_sync_jobs
  where id = p_job_id
  for update;
  if sync_job.id is null or sync_job.status <> 'processing'
     or sync_job.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_INVALID');
  end if;
  select * into integration
  from public.organization_integrations
  where id = sync_job.integration_id
  for update;
  if integration.token_refreshed_at is not null
     and sync_job.locked_at is not null
     and integration.token_refreshed_at > sync_job.locked_at then
    update public.integration_sync_jobs
    set status = 'queued',
        attempts = 0,
        completed_at = null,
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = null,
        last_error_code = null
    where id = sync_job.id
    returning * into sync_job;
    return jsonb_build_object('status', 'requeued_for_new_grant',
                              'job_id', sync_job.id);
  end if;

  update public.integration_sync_jobs
  set status = 'completed',
      completed_at = coalesce(completed_at, now()),
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      next_retry_at = null,
      last_error_code = null
  where id = sync_job.id
  returning * into sync_job;
  update public.organization_integrations
  set last_sync_at = now(), last_error_code = null
  where id = sync_job.integration_id;
  select id into onboarding_id
  from public.customer_onboarding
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
  integration public.organization_integrations%rowtype;
begin
  if p_error_code is null or p_error_code !~ '^[A-Z0-9_]{2,64}$' then
    raise exception using errcode = '22023', message = 'ERROR_CODE_INVALID';
  end if;
  select * into sync_job
  from public.integration_sync_jobs
  where id = p_job_id
  for update;
  if sync_job.id is null or sync_job.status <> 'processing'
     or sync_job.lease_token_hash is distinct from p_lease_token_hash
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'SYNC_LEASE_INVALID');
  end if;
  select * into integration
  from public.organization_integrations
  where id = sync_job.integration_id
  for update;
  if integration.token_refreshed_at is not null
     and sync_job.locked_at is not null
     and integration.token_refreshed_at > sync_job.locked_at then
    update public.integration_sync_jobs
    set status = 'queued',
        attempts = 0,
        completed_at = null,
        locked_at = null,
        locked_by = null,
        lease_token_hash = null,
        next_retry_at = null,
        last_error_code = null
    where id = sync_job.id
    returning * into sync_job;
    return jsonb_build_object('status', 'requeued_for_new_grant',
                              'job_id', sync_job.id);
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

-- ============================================================
-- 7) Notification exactly-once boundary and safe reconciliation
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
  if p_worker_id is null
     or length(btrim(p_worker_id)) not between 1 and 120
     or p_lease_token_hash is null
     or octet_length(p_lease_token_hash) <> 32 then
    raise exception using errcode = '22023',
      message = 'NOTIFICATION_LEASE_INVALID';
  end if;
  -- Never reclaim sending: a crashed worker may have completed the external
  -- POST. Only explicit reconciliation may decide delivered vs not delivered.
  select n.* into outbox_row
  from public.notification_outbox as n
  where (p_notification_id is null or n.id = p_notification_id)
    and n.attempts < 10
    and n.status in ('pending', 'failed')
    and (n.next_retry_at is null or n.next_retry_at <= now())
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

create or replace function public.hirelens_mark_notification_reconciliation_required(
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
  update public.notification_outbox
  set status = 'reconciliation_required',
      last_error_code = p_error_code,
      next_retry_at = null,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null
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
  return jsonb_build_object('status', 'reconciliation_required',
                            'id', outbox_row.id);
end;
$$;

revoke all on function public.hirelens_mark_notification_reconciliation_required(
  uuid, bytea, text) from public, anon, authenticated;
grant execute on function public.hirelens_mark_notification_reconciliation_required(
  uuid, bytea, text) to service_role;

-- Manual/controlled reconciliation must first check the provider. A confirmed
-- delivery is completed; a confirmed non-delivery is the only path back to
-- pending. This RPC is intentionally service-only.
create or replace function public.hirelens_resolve_notification_reconciliation(
  p_notification_id uuid,
  p_was_delivered boolean,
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
  if p_was_delivered is null
     or (p_provider_message_id is not null
         and (length(p_provider_message_id) not between 1 and 200
              or p_provider_message_id ~ '[[:cntrl:]]')) then
    raise exception using errcode = '22023',
      message = 'NOTIFICATION_RECONCILIATION_INVALID';
  end if;
  update public.notification_outbox
  set status = case when p_was_delivered then 'sent' else 'pending' end,
      provider_message_id = case when p_was_delivered
        then p_provider_message_id else null end,
      sent_at = case when p_was_delivered
        then coalesce(sent_at, now()) else null end,
      next_retry_at = case when p_was_delivered then null else now() end,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null,
      last_error_code = null
  where id = p_notification_id
    and status = 'reconciliation_required'
  returning * into outbox_row;
  if outbox_row.id is null then
    return jsonb_build_object('status', 'rejected',
                              'error_code', 'NOTIFICATION_STATE_INVALID');
  end if;
  return jsonb_build_object('status', case when p_was_delivered
    then 'sent' else 'retry_allowed' end,
    'id', outbox_row.id);
end;
$$;

revoke all on function public.hirelens_resolve_notification_reconciliation(
  uuid, boolean, text) from public, anon, authenticated;
grant execute on function public.hirelens_resolve_notification_reconciliation(
  uuid, boolean, text) to service_role;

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
  notifications_reconciliation integer := 0;
  owner_invites_reconciliation integer := 0;
  invoices_reconciliation integer := 0;
  released_sync integer := 0;
  lock_ttl interval;
  sending_ttl interval;
begin
  lock_ttl := make_interval(
    mins => greatest(2, least(coalesce(p_stale_lock_minutes, 10), 120)));
  sending_ttl := make_interval(
    mins => greatest(2, least(coalesce(p_sending_lock_minutes, 15), 120)));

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

  -- Mark an ambiguous Auth invite before releasing its provisioning lease.
  update public.provisioning_jobs
  set owner_invite_status = 'reconciliation_required',
      owner_invite_error_code = 'OWNER_INVITE_OUTCOME_UNKNOWN'
  where status = 'processing'
    and owner_invite_status = 'sending'
    and owner_invite_started_at is not null
    and owner_invite_started_at < now() - sending_ttl;
  get diagnostics owner_invites_reconciliation = row_count;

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

  update public.notification_outbox
  set status = 'reconciliation_required',
      last_error_code = 'EMAIL_DELIVERY_OUTCOME_UNKNOWN',
      next_retry_at = null,
      locked_at = null,
      locked_by = null,
      lease_token_hash = null
  where status = 'sending'
    and locked_at is not null
    and locked_at < now() - sending_ttl;
  get diagnostics notifications_reconciliation = row_count;

  update public.onboarding_invoice_reservations
  set status = 'reconciliation_required',
      last_error_code = 'PROVIDER_OUTCOME_UNKNOWN',
      next_retry_at = null
  where status = 'reserved'
    and provider_call_started_at is not null
    and provider_call_completed_at is null
    and provider_call_started_at < now() - lock_ttl;
  get diagnostics invoices_reconciliation = row_count;
  update public.customer_onboarding as o
  set status = 'reconciliation_required',
      last_error_code = 'PROVIDER_OUTCOME_UNKNOWN'
  from public.onboarding_invoice_reservations as r
  where r.onboarding_id = o.id
    and r.status = 'reconciliation_required'
    and o.status in ('checkout_ready', 'email_verified');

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
    'owner_invites_reconciliation_required', owner_invites_reconciliation,
    'notifications_reconciliation_required', notifications_reconciliation,
    'invoices_reconciliation_required', invoices_reconciliation,
    'released_sync_jobs', released_sync,
    'ran_at', now());
end;
$$;

revoke all on function public.hirelens_reconcile_onboarding_jobs(
  integer, integer, integer) from public, anon, authenticated;
grant execute on function public.hirelens_reconcile_onboarding_jobs(
  integer, integer, integer) to service_role;

commit;
