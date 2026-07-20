import { requireEnv } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import {
  deriveOnboardingToken,
  hashAsBytea,
  randomToken,
  sha256Hex,
} from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import {
  assertMethod,
  edgeHandler,
  idempotencyKey,
  jsonResponse,
  readJson,
} from "../_shared/http.ts";
import { consumeRateLimit, verifyTurnstile } from "../_shared/security.ts";
import { normalizeOnboardingForm, planCode } from "../_shared/validation.ts";

const BODY_FIELDS = new Set(["plan_code", "form", "turnstile_token"]);
const CLIENT_TRUST_FIELDS = new Set([
  "amount", "amount_halalas", "currency", "price", "plan_id",
  "organization_id", "status", "owner_user_id", "document",
]);

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const body = await readJson(request, 32 * 1024);
  for (const key of Object.keys(body)) {
    if (CLIENT_TRUST_FIELDS.has(key.toLowerCase())) {
      throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
    }
    if (!BODY_FIELDS.has(key)) throw new SafeError("CHECKOUT_FIELD_NOT_ALLOWED", 400);
  }

  const plan = planCode(body.plan_code);
  if (plan === "enterprise") throw new SafeError("ENTERPRISE_CONTACT_SALES", 400);
  const form = normalizeOnboardingForm(body.form);
  await verifyTurnstile(request, body.turnstile_token);

  const service = serviceClient();
  await consumeRateLimit(service, request, "onboarding_create", String(form.owner_email), 5, 3600);
  const requestKey = idempotencyKey(request);
  const proposedReference = randomToken(24);
  const proposedStatusToken = await deriveOnboardingToken("status", proposedReference);
  const legalVersions = {
    terms_version: requireEnv("ONBOARDING_TERMS_VERSION"),
    privacy_version: requireEnv("ONBOARDING_PRIVACY_VERSION"),
    dpa_version: requireEnv("ONBOARDING_DPA_VERSION"),
  };
  for (const version of Object.values(legalVersions)) {
    if (!/^[A-Za-z0-9._-]{1,40}$/.test(version)) {
      throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
    }
  }
  const submittedForm = body.form as Record<string, unknown>;
  if (String(submittedForm.terms_version_seen ?? "") !== legalVersions.terms_version ||
      String(submittedForm.privacy_version_seen ?? "") !== legalVersions.privacy_version ||
      String(submittedForm.dpa_version_seen ?? "") !== legalVersions.dpa_version) {
    throw new SafeError("LEGAL_VERSION_STALE", 409);
  }

  // promo_code is accepted for UI continuity only. It participates in the
  // idempotency payload, but is not sent to SQL and cannot alter the trusted
  // price read from billing_plans.
  const promoCode = form.promo_code ?? null;
  const persistedForm = {
    legal_name_ar: form.legal_name_ar,
    commercial_registration_number: form.commercial_registration_number,
    vat_number: form.vat_number,
    owner_full_name: form.owner_full_name,
    owner_email: form.owner_email,
    owner_mobile_e164: form.owner_mobile_e164,
    billing_email: form.billing_email,
    accept_terms: true,
    accept_privacy: true,
    accept_dpa: true,
    authorized_signer_confirmed: true,
    ...legalVersions,
  };
  const submissionHash = await sha256Hex(JSON.stringify({
    plan_code: plan,
    form: persistedForm,
    promo_code: promoCode,
  }));
  const result = await rpc<Record<string, unknown>>(service, RPC.createOnboarding, {
    p_plan_code: plan,
    p_form: persistedForm,
    p_public_reference: proposedReference,
    p_status_token_hash: await hashAsBytea(proposedStatusToken),
    // Migration 009 retains the old RPC signature for safe rolling deploys,
    // but the simplified checkout does not create an email-verification proof
    // or accept a pre-payment CR document.
    p_email_token_hash: null,
    p_idempotency_hash: await hashAsBytea(requestKey),
    p_request_payload_hash: `\\x${submissionHash}`,
    p_cr_document_sha256: null,
    p_cr_document_mime: null,
    p_cr_document_size: null,
  });
  const createStatus = String(result.status ?? "");
  if (!new Set(["created", "existing"]).has(createStatus)) {
    const code = String(result.error_code ?? "ONBOARDING_CREATE_REJECTED");
    throw new SafeError(
      /^[A-Z0-9_]{2,64}$/.test(code) ? code : "ONBOARDING_CREATE_REJECTED",
      400,
    );
  }
  const publicReference = String(result.public_reference ?? proposedReference);
  if (!/^[A-Za-z0-9_-]{32,64}$/.test(publicReference)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }
  const currentStatus = String(result.onboarding_status ?? "checkout_ready");
  if (!/^[a-z_]{2,40}$/.test(currentStatus)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }
  const onboardingId = String(result.onboarding_id ?? "");
  if (!/^[0-9a-f-]{36}$/i.test(onboardingId)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }

  // A retry can return the original reference. Re-derive its deterministic
  // proof rather than returning the token derived for the unused proposal.
  const statusToken = await deriveOnboardingToken("status", publicReference);
  return jsonResponse({
    status: currentStatus,
    public_reference: publicReference,
    status_token: statusToken,
  }, createStatus === "created" ? 201 : 200, origin);
}));
