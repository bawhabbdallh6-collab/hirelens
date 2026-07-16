import type { SupabaseClient } from "npm:@supabase/supabase-js@2.49.8";
import { requireEnv } from "./config.ts";
import { constantTimeEqual } from "./crypto.ts";
import { SafeError } from "./errors.ts";
import { bearerToken } from "./http.ts";

type JwtClaims = { aal?: string; role?: string; sub?: string };

function decodeClaims(jwt: string): JwtClaims {
  const parts = jwt.split(".");
  if (parts.length !== 3) throw new SafeError("AUTH_REQUIRED", 401);
  try {
    const normalized = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "=");
    return JSON.parse(atob(padded)) as JwtClaims;
  } catch {
    throw new SafeError("AUTH_REQUIRED", 401);
  }
}

export async function authenticatedUser(
  request: Request,
  service: SupabaseClient,
): Promise<{ id: string; token: string; claims: JwtClaims }> {
  const token = bearerToken(request);
  const { data, error } = await service.auth.getUser(token);
  if (error || !data.user?.id) throw new SafeError("AUTH_REQUIRED", 401);
  const claims = decodeClaims(token);
  if (claims.sub !== data.user.id) throw new SafeError("AUTH_REQUIRED", 401);
  return { id: data.user.id, token, claims };
}

export async function requireAal2User(
  request: Request,
  service: SupabaseClient,
): Promise<{ id: string; token: string }> {
  const auth = await authenticatedUser(request, service);
  if (auth.claims.aal !== "aal2") throw new SafeError("AAL2_REQUIRED", 403);
  return { id: auth.id, token: auth.token };
}

export async function requireServiceCaller(request: Request): Promise<void> {
  const token = bearerToken(request);
  // Schedulers/workers receive only this dedicated capability secret. The
  // service-role key remains internal to the Edge runtime's database client.
  const expected = requireEnv("ONBOARDING_WORKER_SECRET");
  if (expected.length < 32) throw new SafeError("EDGE_CONFIGURATION_INVALID", 503);
  if (!await constantTimeEqual(token, expected)) {
    throw new SafeError("SERVICE_AUTH_REQUIRED", 401);
  }
}
