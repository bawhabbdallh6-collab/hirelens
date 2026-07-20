import { requireAal2User } from "../_shared/auth.ts";
import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea, randomToken } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { GMAIL_SCOPES, oauthAuthorizationUrl } from "../_shared/google.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { uuid } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const service = serviceClient();
  const auth = await requireAal2User(request, service);
  const body = await readJson(request, 16 * 1024);
  if (Object.hasOwn(body, "organization_id") || Object.hasOwn(body, "role")) {
    throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
  }
  const integrationId = uuid(body.integration_id, "INTEGRATION_ID_INVALID");
  const { data: integration, error: integrationError } = await service
    .from("organization_integrations")
    .select("id,organization_id,provider,status")
    .eq("id", integrationId)
    .maybeSingle();
  if (integrationError) throw new SafeError("INTEGRATION_LOOKUP_FAILED", 503);
  if (!integration || integration.provider !== "gmail" ||
      !new Set(["pending", "error", "revoked"]).has(String(integration.status))) {
    throw new SafeError("INTEGRATION_NOT_AVAILABLE", 404);
  }
  const { data: membership, error: membershipError } = await service
    .from("organization_members")
    .select("role,is_active")
    .eq("organization_id", integration.organization_id)
    .eq("user_id", auth.id)
    .eq("is_active", true)
    .maybeSingle();
  const [{ data: org, error: orgError }, { data: profile, error: profileError }] = await Promise.all([
    service.from("organizations").select("status").eq("id", integration.organization_id).maybeSingle(),
    service.from("profiles").select("is_active").eq("id", auth.id).maybeSingle(),
  ]);
  if (membershipError || orgError || profileError) {
    throw new SafeError("INTEGRATION_AUTHORIZATION_UNAVAILABLE", 503);
  }
  // A UUID from another tenant is indistinguishable from a nonexistent one.
  if (!membership) throw new SafeError("INTEGRATION_NOT_AVAILABLE", 404);
  if (!["owner", "admin"].includes(String(membership.role)) ||
      org?.status !== "active" || profile?.is_active !== true) {
    throw new SafeError("INTEGRATION_ROLE_FORBIDDEN", 403);
  }

  const state = randomToken(32);
  const expiresAt = new Date(Date.now() + 10 * 60 * 1000).toISOString();
  const created = await rpc<Record<string, unknown>>(service, RPC.createOauthState, {
    p_integration_id: integrationId,
    p_requested_by: auth.id,
    p_state_hash: await hashAsBytea(state),
    p_expires_at: expiresAt,
    p_granted_scopes: GMAIL_SCOPES,
  });
  if (String(created.status ?? "") !== "created") {
    throw new SafeError("OAUTH_STATE_CREATE_FAILED", 503);
  }
  return jsonResponse({
    authorization_url: await oauthAuthorizationUrl(state),
    account_source: "google_oauth",
    confirmation_required: true,
    requested_scopes: GMAIL_SCOPES,
  }, 200, origin);
}));
