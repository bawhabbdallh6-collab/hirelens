import { RPC } from "../_shared/contracts.ts";
import { deriveOnboardingToken, hashAsBytea } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { consumeRateLimit } from "../_shared/security.ts";
import { proofToken } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const body = await readJson(request, 16 * 1024);
  const token = proofToken(body.token, "EMAIL_VERIFICATION_TOKEN_INVALID");
  const tokenHash = await hashAsBytea(token);
  const newStatusToken = await deriveOnboardingToken("status", token);
  const service = serviceClient();
  await consumeRateLimit(service, request, "onboarding_verify_email", tokenHash, 20, 3600);
  // Consumption and state transition are one SQL statement/transaction. A
  // select-then-update flow here would permit concurrent token replay.
  const result = await rpc<Record<string, unknown>>(service, RPC.verifyEmail, {
    p_token_hash: tokenHash,
    p_new_status_token_hash: await hashAsBytea(newStatusToken),
  });
  if (String(result.status ?? "") !== "verified") {
    const code = String(result.error_code ?? "EMAIL_VERIFICATION_REJECTED");
    throw new SafeError(/^[A-Z0-9_]{2,64}$/.test(code) ? code : "EMAIL_VERIFICATION_REJECTED", 400);
  }
  const reference = String(result.public_reference ?? "");
  if (!/^[A-Za-z0-9_-]{32,64}$/.test(reference)) {
    throw new SafeError("EMAIL_VERIFICATION_RESPONSE_INVALID", 503);
  }
  return jsonResponse({
    status: "email_verified",
    public_reference: reference,
    status_token: newStatusToken,
  }, 200, origin);
}));
