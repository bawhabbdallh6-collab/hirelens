import { requireAal2User } from "../_shared/auth.ts";
import { RPC } from "../_shared/contracts.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { uuid } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const service = serviceClient();
  const auth = await requireAal2User(request, service);
  const body = await readJson(request, 8 * 1024);
  if (Object.keys(body).some((key) => key !== "integration_id")) {
    throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
  }
  const integrationId = uuid(body.integration_id, "INTEGRATION_ID_INVALID");

  const { data: integration, error: integrationError } = await service
    .from("organization_integrations")
    .select("id,organization_id,provider,status,is_active")
    .eq("id", integrationId)
    .maybeSingle();
  if (integrationError) throw new SafeError("INTEGRATION_LOOKUP_FAILED", 503);
  if (!integration || integration.provider !== "gmail" ||
      integration.status !== "connected" || integration.is_active !== true) {
    throw new SafeError("INTEGRATION_NOT_AVAILABLE", 404);
  }
  const [{ data: membership, error: membershipError },
    { data: organization, error: organizationError },
    { data: profile, error: profileError }] = await Promise.all([
    service.from("organization_members").select("role,is_active")
      .eq("organization_id", integration.organization_id)
      .eq("user_id", auth.id).eq("is_active", true).maybeSingle(),
    service.from("organizations").select("status")
      .eq("id", integration.organization_id).maybeSingle(),
    service.from("profiles").select("is_active")
      .eq("id", auth.id).maybeSingle(),
  ]);
  if (membershipError || organizationError || profileError) {
    throw new SafeError("INTEGRATION_AUTHORIZATION_UNAVAILABLE", 503);
  }
  if (!membership) throw new SafeError("INTEGRATION_NOT_AVAILABLE", 404);
  if (!new Set(["owner", "admin"]).has(String(membership.role ?? "")) ||
      organization?.status !== "active" || profile?.is_active !== true) {
    throw new SafeError("INTEGRATION_ROLE_FORBIDDEN", 403);
  }

  const confirmed = await rpc<Record<string, unknown>>(
    service,
    RPC.confirmGoogleAccount,
    { p_integration_id: integrationId, p_confirmed_by: auth.id },
  );
  const status = String(confirmed.status ?? "");
  if (!new Set(["confirmed", "already_confirmed"]).has(status)) {
    const code = String(confirmed.error_code ?? "INTEGRATION_CONFIRM_FAILED");
    throw new SafeError(
      /^[A-Z0-9_]{2,64}$/.test(code) ? code : "INTEGRATION_CONFIRM_FAILED",
      400,
    );
  }
  // provider_email is intentionally omitted. The authenticated metadata RPC
  // is the sole browser-facing source for displaying the Google account.
  return jsonResponse({ status, integration_id: integrationId }, 200, origin);
}));
