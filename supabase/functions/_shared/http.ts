import { optionalEnv } from "./config.ts";
import { asSafeError, SafeError } from "./errors.ts";

const JSON_HEADERS = {
  "Content-Type": "application/json; charset=utf-8",
  "Cache-Control": "no-store, max-age=0",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
};

function allowedOrigins(): Set<string> {
  return new Set(
    optionalEnv("ONBOARDING_ALLOWED_ORIGINS")
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean),
  );
}

export function assertAllowedOrigin(request: Request): string | null {
  const origin = request.headers.get("Origin");
  if (!origin) return null; // Trusted server-to-server Streamlit calls have no Origin.
  const allowed = allowedOrigins();
  if (allowed.size === 0 || !allowed.has(origin)) {
    throw new SafeError("ORIGIN_FORBIDDEN", 403);
  }
  return origin;
}

function corsHeaders(origin: string | null): Record<string, string> {
  if (!origin) return {};
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Headers": "authorization, apikey, content-type, idempotency-key",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Max-Age": "600",
    Vary: "Origin",
  };
}

export function jsonResponse(
  payload: Record<string, unknown> | Array<unknown>,
  status = 200,
  origin: string | null = null,
): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { ...JSON_HEADERS, ...corsHeaders(origin) },
  });
}

export function emptyResponse(status = 204, origin: string | null = null): Response {
  return new Response(null, { status, headers: { ...JSON_HEADERS, ...corsHeaders(origin) } });
}

export function optionsResponse(request: Request): Response {
  const origin = assertAllowedOrigin(request);
  return emptyResponse(204, origin);
}

export function assertMethod(request: Request, method: "GET" | "POST"): void {
  if (request.method !== method) throw new SafeError("METHOD_NOT_ALLOWED", 405);
}

export async function readJson(
  request: Request,
  maxBytes = 128 * 1024,
): Promise<Record<string, unknown>> {
  const declared = Number(request.headers.get("Content-Length") ?? "0");
  if (Number.isFinite(declared) && declared > maxBytes) {
    throw new SafeError("REQUEST_TOO_LARGE", 413);
  }
  let text: string;
  try {
    text = await request.text();
  } catch {
    throw new SafeError("REQUEST_BODY_INVALID", 400);
  }
  if (new TextEncoder().encode(text).byteLength > maxBytes) {
    throw new SafeError("REQUEST_TOO_LARGE", 413);
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new SafeError("REQUEST_BODY_INVALID", 400);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new SafeError("REQUEST_BODY_INVALID", 400);
  }
  return parsed as Record<string, unknown>;
}

export function bearerToken(request: Request): string {
  const value = request.headers.get("Authorization") ?? "";
  const match = /^Bearer\s+([^\s]{20,4096})$/i.exec(value);
  if (!match) throw new SafeError("AUTH_REQUIRED", 401);
  return match[1];
}

export function idempotencyKey(request: Request): string {
  const value = (request.headers.get("Idempotency-Key") ?? "").trim();
  if (!/^[A-Za-z0-9:_-]{16,128}$/.test(value)) {
    throw new SafeError("IDEMPOTENCY_KEY_REQUIRED", 400);
  }
  return value;
}

export function clientIp(request: Request): string {
  // The right-most forwarded address is appended by the closest trusted edge;
  // the left-most value can be supplied by a client before proxying.
  const forwarded = (request.headers.get("x-forwarded-for") ?? "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean)
    .at(-1) ?? "";
  const candidate = request.headers.get("cf-connecting-ip")?.trim() ||
    request.headers.get("x-real-ip")?.trim() || forwarded || "unknown";
  return candidate.slice(0, 80);
}

export function safeErrorResponse(
  error: unknown,
  requestId: string,
  origin: string | null = null,
): Response {
  const safe = asSafeError(error);
  // Only an opaque request id and an allowlisted machine code are logged.
  console.error(JSON.stringify({ event: "edge_failure", request_id: requestId, error_code: safe.errorCode }));
  return jsonResponse({ error_code: safe.errorCode, request_id: requestId }, safe.httpStatus, origin);
}

export async function edgeHandler(
  request: Request,
  handler: (origin: string | null, requestId: string) => Promise<Response>,
): Promise<Response> {
  const requestId = crypto.randomUUID();
  let origin: string | null = null;
  try {
    if (request.method === "OPTIONS") return optionsResponse(request);
    origin = assertAllowedOrigin(request);
    return await handler(origin, requestId);
  } catch (error) {
    return safeErrorResponse(error, requestId, origin);
  }
}
