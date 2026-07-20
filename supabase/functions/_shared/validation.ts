import { SafeError } from "./errors.ts";

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const FORBIDDEN_FIELDS = new Set([
  "amount", "amount_halalas", "currency", "price", "plan_id",
  "organization_id", "owner_user_id", "payment_invoice_id", "status",
  "email_verified_at", "is_active", "role", "access_token", "refresh_token",
]);
const CHECKOUT_FIELDS = new Set([
  "legal_name_ar",
  "owner_full_name",
  "owner_email",
  "owner_mobile_e164",
  "commercial_registration_number",
  "accept_legal_documents",
  "authorized_signer_confirmed",
  "vat_number",
  "billing_email",
  "promo_code",
  "terms_version_seen",
  "privacy_version_seen",
  "dpa_version_seen",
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
    if (!CHECKOUT_FIELDS.has(key)) {
      // The checkout deliberately accepts only the short pre-payment form.
      // Deferred company/Gmail/profile fields must be completed after payment.
      throw new SafeError("CHECKOUT_FIELD_NOT_ALLOWED", 400);
    }
  }
  if (source.accept_legal_documents !== true ||
      source.authorized_signer_confirmed !== true) {
    throw new SafeError("LEGAL_ACCEPTANCE_REQUIRED", 400);
  }

  const ownerEmail = normalizeEmail(source.owner_email);
  const billingEmail = String(source.billing_email ?? "").trim()
    ? normalizeEmail(source.billing_email)
    : ownerEmail;
  const promoCode = optionalText(source.promo_code, 2, 40, "PROMO_CODE_INVALID");
  if (promoCode && !/^[A-Za-z0-9_-]{2,40}$/.test(promoCode)) {
    throw new SafeError("PROMO_CODE_INVALID", 400);
  }

  return {
    legal_name_ar: cleanText(source.legal_name_ar, 2, 160, "LEGAL_NAME_INVALID"),
    commercial_registration_number: digits(
      source.commercial_registration_number, 7, 15, "CR_NUMBER_INVALID",
    ),
    vat_number: optionalDigits(source.vat_number, 10, 15, "VAT_NUMBER_INVALID"),
    owner_full_name: cleanText(source.owner_full_name, 2, 120, "OWNER_NAME_INVALID"),
    owner_email: ownerEmail,
    owner_mobile_e164: normalizeMobile(source.owner_mobile_e164),
    billing_email: billingEmail,
    // Accepted only so the UI can preserve/acknowledge it. It has no pricing
    // effect and is intentionally omitted from the database RPC payload.
    promo_code: promoCode,
    authorized_signer_confirmed: true,
  };
}

export function safeErrorCode(value: unknown, fallback: string): string {
  const result = String(value ?? "").trim().toUpperCase();
  return /^[A-Z0-9_]{2,64}$/.test(result) ? result : fallback;
}
