import { onboardingStorageBucket, requireEnv } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import {
  deriveOnboardingToken,
  hashAsBytea,
  randomToken,
  sha256Hex,
} from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { validateDocument } from "../_shared/document.ts";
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
import { sendNotification } from "../_shared/mailer.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  // A 10 MiB binary document expands to about 13.4 MiB in base64. The bound
  // is still enforced before JSON parsing by Content-Length and after reading.
  const body = await readJson(request, 15 * 1024 * 1024);
  for (const forbidden of [
    "amount", "amount_halalas", "currency", "price", "plan_id",
    "organization_id", "status", "owner_user_id",
  ] as const) {
    if (Object.hasOwn(body, forbidden)) throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
  }
  const plan = planCode(body.plan_code);
  if (plan === "enterprise") throw new SafeError("ENTERPRISE_CONTACT_SALES", 400);
  const form = normalizeOnboardingForm(body.form);
  await verifyTurnstile(request, body.turnstile_token);

  const service = serviceClient();
  await consumeRateLimit(service, request, "onboarding_create", String(form.owner_email), 5, 3600);
  const document = await validateDocument(body.document);
  const requestKey = idempotencyKey(request);
  const proposedReference = randomToken(24);
  const proposedStatusToken = await deriveOnboardingToken("status", proposedReference);
  const proposedEmailToken = await deriveOnboardingToken("verify-email", proposedReference);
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
  const acceptedAt = new Date().toISOString();
  const submissionHash = await sha256Hex(JSON.stringify({
    plan_code: plan,
    form,
    legal_versions: legalVersions,
    cr_document_sha256: document?.sha256 ?? null,
  }));
  const result = await rpc<Record<string, unknown>>(service, RPC.createOnboarding, {
    p_plan_code: plan,
    p_form: {
      ...form,
      accept_terms: true,
      accept_privacy: true,
      accept_dpa: true,
      ...legalVersions,
      terms_accepted_at: acceptedAt,
      privacy_accepted_at: acceptedAt,
      dpa_accepted_at: acceptedAt,
    },
    p_public_reference: proposedReference,
    p_status_token_hash: await hashAsBytea(proposedStatusToken),
    p_email_token_hash: await hashAsBytea(proposedEmailToken),
    p_idempotency_hash: await hashAsBytea(requestKey),
    p_request_payload_hash: `\\x${submissionHash}`,
    p_cr_document_sha256: document?.sha256 ?? null,
    p_cr_document_mime: document?.mime ?? null,
    p_cr_document_size: document?.size ?? null,
  });
  const status = String(result.status ?? "");
  if (!new Set(["created", "existing"]).has(status)) {
    const code = String(result.error_code ?? "ONBOARDING_CREATE_REJECTED");
    throw new SafeError(/^[A-Z0-9_]{2,64}$/.test(code) ? code : "ONBOARDING_CREATE_REJECTED", 400);
  }
  const publicReference = String(result.public_reference ?? proposedReference);
  if (!/^[A-Za-z0-9_-]{32,64}$/.test(publicReference)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }
  // Deterministic HMAC lets an idempotent retry reconstruct the same proof
  // while the database still stores only SHA-256.
  const currentStatus = String(result.onboarding_status ?? "email_verification_pending");
  if (!/^[a-z_]{2,40}$/.test(currentStatus)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }
  // Status alone cannot reveal the proof phase: `expired`/`canceled` may be
  // reached before or after email verification. SQL therefore returns only a
  // non-sensitive boolean, never a raw token.
  const statusToken = result.email_verified === true
    ? await deriveOnboardingToken(
      "status",
      await deriveOnboardingToken("verify-email", publicReference),
    )
    : await deriveOnboardingToken("status", publicReference);
  const onboardingId = String(result.onboarding_id ?? "");
  if (!/^[0-9a-f-]{36}$/i.test(onboardingId)) {
    throw new SafeError("ONBOARDING_CREATE_RESPONSE_INVALID", 503);
  }

  if (document) {
    const existingHash = String(result.cr_document_sha256 ?? "");
    const objectPath = String(result.cr_document_path ?? "");
    const temporaryPath = new RegExp(
      `^onboarding/${onboardingId}/cr/[0-9a-f-]{36}\\.${document.extension}$`,
      "i",
    ).test(objectPath);
    const finalizedPath = new RegExp(
      `^organizations/[0-9a-f-]{36}/onboarding/cr/[0-9a-f-]{36}\\.${document.extension}$`,
      "i",
    ).test(objectPath);
    if (existingHash !== document.sha256 || (!temporaryPath && !finalizedPath)) {
      throw new SafeError("IDEMPOTENCY_PAYLOAD_MISMATCH", 409);
    }
    // A very late idempotent retry can observe a document that provisioning
    // already moved into its trusted organization prefix. Never copy it back
    // to the pre-tenant area or re-run the attachment transition.
    if (temporaryPath) {
      const bucket = onboardingStorageBucket();
      const storage = service.storage.from(bucket);
      const uploaded = await storage.upload(objectPath, document.bytes, {
        contentType: document.mime,
        upsert: false,
      });
      const uploadedNew = !uploaded.error;
      if (uploaded.error) {
        const existing = await storage.download(objectPath);
        if (existing.error || !existing.data) {
          await rpc(service, RPC.failDocument, {
            p_onboarding_id: onboardingId,
            p_error_code: "CR_DOCUMENT_UPLOAD_FAILED",
          }).catch(() => null);
          throw new SafeError("CR_DOCUMENT_UPLOAD_FAILED", 503);
        }
        const existingBytes = new Uint8Array(await existing.data.arrayBuffer());
        if (existingBytes.length !== document.size ||
            await sha256Hex(existingBytes) !== document.sha256) {
          throw new SafeError("CR_DOCUMENT_STORAGE_CONFLICT", 409);
        }
      }
      try {
        const attached = await rpc<Record<string, unknown>>(service, RPC.attachDocument, {
          p_onboarding_id: onboardingId,
          p_status_token_hash: await hashAsBytea(statusToken),
          p_path: objectPath,
          p_sha256: document.sha256,
          p_mime: document.mime,
          p_size: document.size,
        });
        if (!new Set(["attached", "already_attached"]).has(String(attached.status ?? ""))) {
          throw new SafeError("CR_DOCUMENT_ATTACH_FAILED", 503);
        }
      } catch (error) {
        if (uploadedNew) await storage.remove([objectPath]).catch(() => null);
        await rpc(service, RPC.failDocument, {
          p_onboarding_id: onboardingId,
          p_error_code: "CR_DOCUMENT_ATTACH_FAILED",
        }).catch(() => null);
        throw error;
      }
    }
  }

  // Claim the deterministic verification outbox row. The raw token is derived
  // only in this process (or the trusted mail worker on retry); DB stores its
  // hash and safe public_reference, never the raw bearer value.
  const notificationId = String(result.verification_notification_id ?? "");
  if (!/^[0-9a-f-]{36}$/i.test(notificationId)) {
    throw new SafeError("VERIFICATION_NOTIFICATION_MISSING", 503);
  }
  {
    const mailWorkerId = `create-${crypto.randomUUID()}`;
    const mailLeaseHash = await hashAsBytea(randomToken(32));
    const claimed = await rpc<Record<string, unknown>>(service, RPC.claimNotification, {
      p_notification_id: notificationId,
      p_worker_id: mailWorkerId,
      p_lease_token_hash: mailLeaseHash,
    });
    if (String(claimed.status ?? "") === "sending") {
      try {
        const providerMessageId = await sendNotification({
          id: notificationId,
          template_code: "verify_owner_email",
          recipient_email: String(form.owner_email),
          delivery_data: { public_reference: publicReference },
        });
        const completed = await rpc<Record<string, unknown>>(service, RPC.completeNotification, {
          p_notification_id: notificationId,
          p_lease_token_hash: mailLeaseHash,
          p_provider_message_id: providerMessageId,
        });
        if (String(completed.status ?? "") !== "sent") {
          throw new SafeError("VERIFICATION_EMAIL_CONFIRM_FAILED", 503);
        }
      } catch (error) {
        await rpc(service, RPC.failNotification, {
          p_notification_id: notificationId,
          p_lease_token_hash: mailLeaseHash,
          p_error_code: "VERIFICATION_EMAIL_SEND_FAILED",
        }).catch(() => null);
        throw new SafeError("VERIFICATION_EMAIL_SEND_FAILED", 503);
      }
    }
  }
  return jsonResponse({
    status: currentStatus,
    public_reference: publicReference,
    status_token: statusToken,
  }, status === "created" ? 201 : 200, origin);
}));
