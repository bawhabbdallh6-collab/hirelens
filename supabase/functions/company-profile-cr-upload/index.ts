import { requireAal2User } from "../_shared/auth.ts";
import { onboardingStorageBucket } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import { sha256Hex } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { validateDocument } from "../_shared/document.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { consumeRateLimit } from "../_shared/security.ts";
import { uuid } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const service = serviceClient();
  const auth = await requireAal2User(request, service);
  // A 10 MiB document expands to about 13.4 MiB in base64.
  const body = await readJson(request, 15 * 1024 * 1024);
  if (Object.keys(body).some((key) => !new Set(["organization_id", "document"]).has(key))) {
    throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
  }
  const organizationId = uuid(body.organization_id, "TENANT_CONTEXT_REQUIRED");
  await consumeRateLimit(service, request, "company_profile_cr", auth.id, 5, 3600);

  const [{ data: membership, error: membershipError },
    { data: organization, error: organizationError },
    { data: profile, error: profileError },
    { data: subscription, error: subscriptionError }] = await Promise.all([
    service.from("organization_members").select("role,is_active")
      .eq("organization_id", organizationId).eq("user_id", auth.id)
      .eq("is_active", true).maybeSingle(),
    service.from("organizations").select("status")
      .eq("id", organizationId).maybeSingle(),
    service.from("profiles").select("is_active")
      .eq("id", auth.id).maybeSingle(),
    service.from("organization_subscriptions").select("id")
      .eq("organization_id", organizationId).eq("status", "active")
      .limit(1).maybeSingle(),
  ]);
  if (membershipError || organizationError || profileError || subscriptionError) {
    throw new SafeError("PROFILE_AUTHORIZATION_UNAVAILABLE", 503);
  }
  if (!membership || !subscription) throw new SafeError("PROFILE_NOT_AVAILABLE", 404);
  if (!new Set(["owner", "admin"]).has(String(membership.role ?? "")) ||
      organization?.status !== "active" || profile?.is_active !== true) {
    throw new SafeError("PROFILE_ROLE_FORBIDDEN", 403);
  }

  const document = await validateDocument(body.document);
  if (!document) throw new SafeError("CR_DOCUMENT_REQUIRED", 400);
  // A deterministic UUID-shaped object id makes an authenticated retry
  // idempotent without storing the raw filename or exposing the full digest.
  const objectId = [
    document.sha256.slice(0, 8),
    document.sha256.slice(8, 12),
    `5${document.sha256.slice(13, 16)}`,
    `a${document.sha256.slice(17, 20)}`,
    document.sha256.slice(20, 32),
  ].join("-");
  const objectPath = `organizations/${organizationId}/company-profile/cr/` +
    `${objectId}.${document.extension}`;
  const storage = service.storage.from(onboardingStorageBucket());
  const uploaded = await storage.upload(objectPath, document.bytes, {
    contentType: document.mime,
    upsert: false,
  });
  if (uploaded.error) {
    const existing = await storage.download(objectPath);
    if (existing.error || !existing.data || existing.data.size !== document.size ||
        await sha256Hex(new Uint8Array(await existing.data.arrayBuffer())) !== document.sha256) {
      throw new SafeError("CR_DOCUMENT_UPLOAD_FAILED", 503);
    }
  }

  const attached = await rpc<Record<string, unknown>>(
    service,
    RPC.attachOrganizationCrDocument,
    {
      p_organization_id: organizationId,
      p_object_path: objectPath,
      p_sha256: document.sha256,
      p_mime: document.mime,
      p_size_bytes: document.size,
    },
  ).catch(() => null);
  const status = String(attached?.status ?? "");
  if (!new Set(["attached", "existing"]).has(status)) {
    // A null result can mean the database committed but its response was lost;
    // preserve the private object so a committed reference never breaks.
    if (attached && uploaded.error === null) {
      await storage.remove([objectPath]).catch(() => null);
    }
    if (!attached) throw new SafeError("CR_DOCUMENT_ATTACH_OUTCOME_UNKNOWN", 503);
    const code = String(attached.error_code ?? "CR_DOCUMENT_ATTACH_FAILED");
    throw new SafeError(
      /^[A-Z0-9_]{2,64}$/.test(code) ? code : "CR_DOCUMENT_ATTACH_FAILED",
      400,
    );
  }
  return jsonResponse({ status: "attached", document_uploaded: true }, 200, origin);
}));
