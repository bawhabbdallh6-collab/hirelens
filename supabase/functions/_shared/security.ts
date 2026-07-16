import type { SupabaseClient } from "npm:@supabase/supabase-js@2.49.8";
import { envFlag, optionalEnv, requireEnv } from "./config.ts";
import { fingerprint } from "./crypto.ts";
import { rpc } from "./db.ts";
import { SafeError } from "./errors.ts";
import { clientIp } from "./http.ts";
import { RPC } from "./contracts.ts";

export async function verifyTurnstile(request: Request, responseToken: unknown): Promise<void> {
  // The deployment must make the policy choice explicitly. Missing security
  // configuration is not interpreted as "disabled".
  requireEnv("ONBOARDING_TURNSTILE_REQUIRED");
  const required = envFlag("ONBOARDING_TURNSTILE_REQUIRED", false);
  const secret = optionalEnv("TURNSTILE_SECRET_KEY");
  const token = String(responseToken ?? "").trim();
  if (!required && !token) return;
  if (!secret || !token || token.length > 2048) {
    throw new SafeError("HUMAN_VERIFICATION_REQUIRED", 403);
  }
  const body = new URLSearchParams({
    secret,
    response: token,
  });
  // This endpoint is called by the Streamlit backend, so request IP is the
  // server rather than the browser that solved the challenge. Turnstile's
  // remoteip is optional; omit a misleading value.
  let response: Response;
  try {
    response = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
      signal: AbortSignal.timeout(8_000),
    });
  } catch {
    throw new SafeError("HUMAN_VERIFICATION_UNAVAILABLE", 503);
  }
  if (!response.ok) throw new SafeError("HUMAN_VERIFICATION_UNAVAILABLE", 503);
  let result: Record<string, unknown> = {};
  try {
    result = await response.json();
  } catch {
    throw new SafeError("HUMAN_VERIFICATION_UNAVAILABLE", 503);
  }
  if (result.success !== true) throw new SafeError("HUMAN_VERIFICATION_FAILED", 403);
}

export async function consumeRateLimit(
  client: SupabaseClient,
  request: Request,
  scope: string,
  discriminator: string,
  limit: number,
  windowSeconds: number,
): Promise<void> {
  requireEnv("ONBOARDING_RATE_LIMIT_PEPPER");
  const key = await fingerprint(scope, `${clientIp(request)}:${discriminator}`);
  const result = await rpc<Record<string, unknown>>(client, RPC.consumeRateLimit, {
    p_action: scope,
    p_bucket_hash: key,
    p_limit: limit,
    p_window_seconds: windowSeconds,
  });
  if (result.allowed !== true) throw new SafeError("RATE_LIMITED", 429);
}
