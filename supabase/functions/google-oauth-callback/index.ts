import { requireHttpsEnv } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import {
  exchangeGoogleCode,
  revokeGoogleTokenBestEffort,
  testGmailConnection,
} from "../_shared/google.ts";
import { assertMethod, edgeHandler } from "../_shared/http.ts";
import { normalizeEmail, proofToken, uuid } from "../_shared/validation.ts";

function redirect(status: "connected" | "error"): Response {
  const url = new URL(requireHttpsEnv("CONNECT_EMAIL_RETURN_URL"));
  // This is display-only. The page must fetch integration status from the
  // authenticated backend; this query value never activates anything.
  url.searchParams.set("result", status);
  return new Response(null, {
    status: 303,
    headers: {
      Location: url.toString(),
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
    },
  });
}

Deno.serve((request) => edgeHandler(request, async () => {
  assertMethod(request, "GET");
  const url = new URL(request.url);
  const state = proofToken(url.searchParams.get("state"), "OAUTH_STATE_INVALID");
  const service = serviceClient();
  // Claim-before-exchange is atomic and single-use. On a transient exchange
  // failure the customer starts a fresh flow; replaying the old callback is
  // never allowed.
  const claimed = await rpc<Record<string, unknown>>(service, RPC.claimOauthState, {
    p_state_hash: await hashAsBytea(state),
  });
  if (String(claimed.status ?? "") !== "claimed") {
    throw new SafeError("OAUTH_STATE_REJECTED", 400);
  }
  const integrationId = uuid(claimed.integration_id, "INTEGRATION_ID_INVALID");
  const stateId = uuid(claimed.state_id, "OAUTH_STATE_INVALID");

  const providerError = String(url.searchParams.get("error") ?? "");
  const code = String(url.searchParams.get("code") ?? "");
  if (providerError || !code) {
    await rpc(service, RPC.failGoogleIntegration, {
      p_state_id: stateId,
      p_integration_id: integrationId,
      p_error_code: "OAUTH_PROVIDER_REJECTED",
    });
    return redirect("error");
  }

  let accessToken = "";
  let refreshToken = "";
  let authorizedEmail = "";
  let grantedScopes: string[] = [];
  let vaultSecretId = "";
  let finalizeAttempted = false;
  let finalizeOutcomeKnown = false;
  try {
    const tokens = await exchangeGoogleCode(code, state);
    accessToken = tokens.accessToken;
    refreshToken = tokens.refreshToken;
    grantedScopes = tokens.scopes;
    authorizedEmail = await testGmailConnection(accessToken);
    const expectedEmail = normalizeEmail(claimed.integration_email);
    if (authorizedEmail !== expectedEmail) {
      await revokeGoogleTokenBestEffort(accessToken);
      await revokeGoogleTokenBestEffort(refreshToken);
      await rpc(service, RPC.failGoogleIntegration, {
        p_state_id: stateId,
        p_integration_id: integrationId,
        p_error_code: "OAUTH_EMAIL_MISMATCH",
      });
      return redirect("error");
    }
    // Raw refresh token crosses only this service-role RPC and is written by
    // the SQL function directly to Vault. It is never inserted into a public
    // table, returned to the browser, or included in logs/events.
    const secret = await rpc<Record<string, unknown>>(service, RPC.storeIntegrationSecret, {
      p_integration_id: integrationId,
      p_refresh_token: refreshToken,
    });
    vaultSecretId = uuid(secret.vault_secret_id, "VAULT_SECRET_STORE_FAILED");
    finalizeAttempted = true;
    const finalized = await rpc<Record<string, unknown>>(service, RPC.finalizeGoogleIntegration, {
      p_state_id: stateId,
      p_integration_id: integrationId,
      p_provider_email: authorizedEmail,
      p_granted_scopes: grantedScopes,
      p_vault_secret_id: vaultSecretId,
    });
    finalizeOutcomeKnown = true;
    if (!new Set(["connected", "already_connected"]).has(String(finalized.status ?? ""))) {
      throw new SafeError("INTEGRATION_FINALIZE_FAILED", 503);
    }
    accessToken = "";
    refreshToken = "";
    return redirect("connected");
  } catch (error) {
    const codeValue = error instanceof SafeError ? error.errorCode : "OAUTH_CALLBACK_FAILED";
    // A lost RPC response may mean finalization committed. Retry the idempotent
    // finalizer before revoking; revoking an access token can invalidate the
    // entire Google grant, including the refresh token already stored in Vault.
    if (finalizeAttempted && !finalizeOutcomeKnown && vaultSecretId && authorizedEmail) {
      const retried = await rpc<Record<string, unknown>>(
        service,
        RPC.finalizeGoogleIntegration,
        {
          p_state_id: stateId,
          p_integration_id: integrationId,
          p_provider_email: authorizedEmail,
          p_granted_scopes: grantedScopes,
          p_vault_secret_id: vaultSecretId,
        },
      ).catch(() => null);
      if (retried) finalizeOutcomeKnown = true;
      if (retried && new Set(["connected", "already_connected"]).has(String(retried.status ?? ""))) {
        accessToken = "";
        refreshToken = "";
        return redirect("connected");
      }
    }
    const failed = await rpc<Record<string, unknown>>(service, RPC.failGoogleIntegration, {
      p_state_id: stateId,
      p_integration_id: integrationId,
      p_error_code: codeValue,
    }).catch(() => null);
    if (String(failed?.status ?? "") === "already_connected") {
      accessToken = "";
      refreshToken = "";
      return redirect("connected");
    }
    // If both finalize and cleanup outcomes are unknowable, leave the Vault
    // credential untouched for reconciliation. A new flow supersedes it. In
    // every definitive failure, revoke both provider tokens defense-in-depth.
    if (!finalizeAttempted || finalizeOutcomeKnown || failed) {
      if (accessToken) await revokeGoogleTokenBestEffort(accessToken);
      if (refreshToken) await revokeGoogleTokenBestEffort(refreshToken);
    }
    return redirect("error");
  }
}));
