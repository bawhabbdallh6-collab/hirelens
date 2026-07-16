import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { consumeRateLimit } from "../_shared/security.ts";
import { proofToken, publicReference } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const body = await readJson(request, 16 * 1024);
  const reference = publicReference(body.public_reference);
  const proof = proofToken(body.status_token);
  const proofHash = await hashAsBytea(proof);
  const service = serviceClient();
  await consumeRateLimit(service, request, "onboarding_status", reference, 120, 3600);
  const result = await rpc<Record<string, unknown> | null>(service, RPC.publicStatus, {
    p_public_reference: reference,
    p_status_token_hash: proofHash,
  });
  if (!result) throw new SafeError("ONBOARDING_STATUS_NOT_FOUND", 404);
  const status = String(result.status ?? "");
  if (!/^[a-z_]{2,40}$/.test(status)) throw new SafeError("ONBOARDING_STATUS_UNAVAILABLE", 503);
  return jsonResponse({
    status,
    plan_name_ar: String(result.plan_name_ar ?? "").slice(0, 120),
    integration_provider: String(result.integration_provider ?? "").slice(0, 30),
    integration_status: String(result.integration_status ?? "pending").slice(0, 30),
    email_verified: result.email_verified === true,
    needs_manual_review: result.needs_manual_review === true,
    payment_confirmed: ["paid", "provisioning", "account_created", "waiting_integration", "active"]
      .includes(status),
    account_created: ["account_created", "waiting_integration", "active"].includes(status),
    integration_connected: status === "active",
    retryable: status === "failed",
  }, 200, origin);
}));
