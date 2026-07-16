import { SafeError } from "./errors.ts";

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const COMPANY_SIZES = new Set(["1-10", "11-50", "51-200", "201-500", "500+"]);
const PROVIDERS = new Set(["gmail", "microsoft365"]);
const FORBIDDEN_FIELDS = new Set([
  "amount", "amount_halalas", "currency", "price", "plan_id",
  "organization_id", "owner_user_id", "payment_invoice_id", "status",
  "email_verified_at", "is_active", "role", "access_token", "refresh_token",
]);

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new SafeError("FORM_INVALID", 400);
  }
  return value as Record<string, unknown>;
}

function cleanText(value: unknown, min: number, max: number, code: string): string {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (text.length < min || text.length > max) throw new SafeError(code, 400);
  return text;
}

function optionalText(value: unknown, min: number, max: number, code: string): string | null {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (!text) return null;
  if (text.length < min || text.length > max) throw new SafeError(code, 400);
  return text;
}

export function normalizeEmail(value: unknown): string {
  const email = String(value ?? "").trim().toLowerCase();
  if (email.length < 6 || email.length > 254 || !EMAIL.test(email)) {
    throw new SafeError("EMAIL_INVALID", 400);
  }
  return email;
}

function optionalEmail(value: unknown): string | null {
  return String(value ?? "").trim() ? normalizeEmail(value) : null;
}

function normalizeMobile(value: unknown): string {
  let mobile = String(value ?? "").replace(/[^\d+]/g, "");
  if (mobile.startsWith("00")) mobile = `+${mobile.slice(2)}`;
  if (/^05\d{8}$/.test(mobile)) mobile = `+966${mobile.slice(1)}`;
  else if (/^9665\d{8}$/.test(mobile)) mobile = `+${mobile}`;
  else if (/^5\d{8}$/.test(mobile)) mobile = `+966${mobile}`;
  if (!/^\+[1-9]\d{7,14}$/.test(mobile)) throw new SafeError("MOBILE_INVALID", 400);
  return mobile;
}

function digits(value: unknown, min: number, max: number, code: string): string {
  const result = String(value ?? "").replace(/\D/g, "");
  if (result.length < min || result.length > max) throw new SafeError(code, 400);
  return result;
}

function optionalDigits(value: unknown, min: number, max: number, code: string): string | null {
  return String(value ?? "").trim() ? digits(value, min, max, code) : null;
}

function integer(value: unknown, min: number, max: number, code: string): number {
  if (typeof value === "boolean") throw new SafeError(code, 400);
  const parsed = Number(value);
  if (!Number.isSafeInteger(parsed) || parsed < min || parsed > max) {
    throw new SafeError(code, 400);
  }
  return parsed;
}

function httpsUrl(value: unknown): string | null {
  const raw = String(value ?? "").trim();
  if (!raw) return null;
  if (raw.length > 200) throw new SafeError("WEBSITE_INVALID", 400);
  try {
    const parsed = new URL(raw);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password) throw new Error();
    return parsed.toString();
  } catch {
    throw new SafeError("WEBSITE_INVALID", 400);
  }
}

export function planCode(value: unknown): string {
  const code = String(value ?? "").trim().toLowerCase();
  if (!/^[a-z0-9_]{2,40}$/.test(code)) throw new SafeError("PLAN_CODE_INVALID", 400);
  return code;
}

export function publicReference(value: unknown): string {
  const reference = String(value ?? "").trim();
  if (!/^[A-Za-z0-9_-]{32,64}$/.test(reference)) {
    throw new SafeError("ONBOARDING_REFERENCE_INVALID", 400);
  }
  return reference;
}

export function proofToken(value: unknown, code = "ONBOARDING_PROOF_REQUIRED"): string {
  const token = String(value ?? "").trim();
  if (!/^[A-Za-z0-9_-]{40,128}$/.test(token)) throw new SafeError(code, 403);
  return token;
}

export function uuid(value: unknown, code = "IDENTIFIER_INVALID"): string {
  const result = String(value ?? "").trim().toLowerCase();
  if (!UUID.test(result)) throw new SafeError(code, 400);
  return result;
}

export function normalizeOnboardingForm(value: unknown): Record<string, unknown> {
  const source = object(value);
  for (const key of Object.keys(source)) {
    if (FORBIDDEN_FIELDS.has(key.toLowerCase())) {
      throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
    }
  }
  const companySize = String(source.company_size ?? "").trim();
  const provider = String(source.integration_provider ?? "").trim().toLowerCase();
  if (!COMPANY_SIZES.has(companySize)) throw new SafeError("COMPANY_SIZE_INVALID", 400);
  if (!PROVIDERS.has(provider)) throw new SafeError("INTEGRATION_PROVIDER_INVALID", 400);
  if (provider === "microsoft365") {
    // The schema is future-ready, but this release only provisions Google OAuth.
    throw new SafeError("MICROSOFT365_NOT_AVAILABLE", 400);
  }
  if (source.terms_accepted !== true || source.privacy_accepted !== true ||
      source.dpa_accepted !== true || source.authorized_signer_confirmed !== true) {
    throw new SafeError("LEGAL_ACCEPTANCE_REQUIRED", 400);
  }

  return {
    legal_name_ar: cleanText(source.legal_name_ar, 2, 160, "LEGAL_NAME_INVALID"),
    legal_name_en: optionalText(source.legal_name_en, 2, 160, "LEGAL_NAME_INVALID"),
    commercial_registration_number: digits(
      source.commercial_registration_number, 7, 15, "CR_NUMBER_INVALID",
    ),
    vat_number: optionalDigits(source.vat_number, 10, 15, "VAT_NUMBER_INVALID"),
    industry: cleanText(source.industry, 2, 80, "INDUSTRY_INVALID"),
    company_size: companySize,
    country_code: "SA",
    city: cleanText(source.city, 2, 80, "CITY_INVALID"),
    billing_address: cleanText(source.billing_address, 5, 400, "BILLING_ADDRESS_INVALID"),
    website: httpsUrl(source.website),
    expected_monthly_cv_volume: integer(
      source.expected_monthly_cv_volume, 1, 100_000, "CV_VOLUME_INVALID",
    ),
    owner_full_name: cleanText(source.owner_full_name, 2, 120, "OWNER_NAME_INVALID"),
    owner_job_title: cleanText(source.owner_job_title, 2, 120, "OWNER_TITLE_INVALID"),
    owner_email: normalizeEmail(source.owner_email),
    owner_mobile_e164: normalizeMobile(source.owner_mobile_e164),
    billing_email: normalizeEmail(source.billing_email),
    backup_email: optionalEmail(source.backup_email),
    integration_provider: provider,
    integration_email: normalizeEmail(source.integration_email),
    inbox_label: optionalText(source.inbox_label, 1, 80, "INBOX_LABEL_INVALID"),
    historical_import_days: integer(
      source.historical_import_days ?? 30, 0, 365, "IMPORT_DAYS_INVALID",
    ),
    authorized_signer_confirmed: true,
  };
}

export function safeErrorCode(value: unknown, fallback: string): string {
  const result = String(value ?? "").trim().toUpperCase();
  return /^[A-Z0-9_]{2,64}$/.test(result) ? result : fallback;
}
