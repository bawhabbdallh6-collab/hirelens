import { requireEnv, requireHttpsEnv } from "./config.ts";
import { deriveOnboardingToken, sha256Hex } from "./crypto.ts";
import { SafeError } from "./errors.ts";
import { normalizeEmail } from "./validation.ts";

// gmail.modify is the least scope compatible with HireLens' existing
// CV_Processed/CV_Skipped/CV_Failed label workflow. No Gmail send scope.
export const GMAIL_SCOPES = Object.freeze([
  "https://www.googleapis.com/auth/gmail.modify",
]);

function base64UrlFromHex(hex: string): string {
  let binary = "";
  for (const part of hex.match(/.{2}/g) ?? []) binary += String.fromCharCode(Number.parseInt(part, 16));
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export async function oauthAuthorizationUrl(state: string): Promise<string> {
  const verifier = await deriveOnboardingToken("oauth-pkce", state);
  const challenge = base64UrlFromHex(await sha256Hex(verifier));
  const params = new URLSearchParams({
    client_id: requireEnv("GOOGLE_OAUTH_CLIENT_ID"),
    redirect_uri: requireHttpsEnv("GOOGLE_OAUTH_REDIRECT_URI"),
    response_type: "code",
    scope: GMAIL_SCOPES.join(" "),
    state,
    access_type: "offline",
    prompt: "consent",
    code_challenge: challenge,
    code_challenge_method: "S256",
  });
  return `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`;
}

export type GoogleTokens = {
  accessToken: string;
  refreshToken: string;
  scopes: string[];
};

export async function exchangeGoogleCode(code: string, state: string): Promise<GoogleTokens> {
  if (!/^[A-Za-z0-9._\/-]{8,2048}$/.test(code)) throw new SafeError("OAUTH_CODE_INVALID", 400);
  const verifier = await deriveOnboardingToken("oauth-pkce", state);
  const body = new URLSearchParams({
    code,
    client_id: requireEnv("GOOGLE_OAUTH_CLIENT_ID"),
    client_secret: requireEnv("GOOGLE_OAUTH_CLIENT_SECRET"),
    redirect_uri: requireHttpsEnv("GOOGLE_OAUTH_REDIRECT_URI"),
    grant_type: "authorization_code",
    code_verifier: verifier,
  });
  let response: Response;
  try {
    response = await fetch("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    throw new SafeError("OAUTH_PROVIDER_UNAVAILABLE", 503);
  }
  if (!response.ok) throw new SafeError("OAUTH_CODE_EXCHANGE_FAILED", 400);
  let raw: Record<string, unknown>;
  try {
    raw = await response.json();
  } catch {
    throw new SafeError("OAUTH_PROVIDER_RESPONSE_INVALID", 502);
  }
  const accessToken = String(raw.access_token ?? "");
  const refreshToken = String(raw.refresh_token ?? "");
  const scopes = String(raw.scope ?? "").split(/\s+/).filter(Boolean);
  const uniqueScopes = new Set(scopes);
  if (accessToken.length < 20 || refreshToken.length < 20 ||
      uniqueScopes.size !== GMAIL_SCOPES.length ||
      !GMAIL_SCOPES.every((scope) => uniqueScopes.has(scope))) {
    throw new SafeError("OAUTH_REQUIRED_GRANTS_MISSING", 400);
  }
  return { accessToken, refreshToken, scopes };
}

export async function refreshGoogleAccessToken(
  refreshToken: string,
): Promise<string> {
  // تبادل Refresh→Access يتم هنا فقط (خادميًا). لا يُسجَّل أي من القيمتين.
  if (String(refreshToken ?? "").length < 20) {
    throw new SafeError("OAUTH_REFRESH_TOKEN_INVALID", 400);
  }
  const body = new URLSearchParams({
    refresh_token: refreshToken,
    client_id: requireEnv("GOOGLE_OAUTH_CLIENT_ID"),
    client_secret: requireEnv("GOOGLE_OAUTH_CLIENT_SECRET"),
    grant_type: "refresh_token",
  });
  let response: Response;
  try {
    response = await fetch("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body,
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    throw new SafeError("OAUTH_PROVIDER_UNAVAILABLE", 503);
  }
  if (!response.ok) throw new SafeError("OAUTH_REFRESH_FAILED", 400);
  let raw: Record<string, unknown>;
  try {
    raw = await response.json();
  } catch {
    throw new SafeError("OAUTH_PROVIDER_RESPONSE_INVALID", 502);
  }
  const accessToken = String(raw.access_token ?? "");
  if (accessToken.length < 20) {
    throw new SafeError("OAUTH_REFRESH_FAILED", 400);
  }
  return accessToken;
}

export async function countRecentAttachmentMessages(
  accessToken: string,
  historicalImportDays: number,
  options: { inboxLabel?: string | null; attachmentPolicy?: "all" | "pdf_docx" } = {},
): Promise<number> {
  // جرد آمن: عدد الرسائل ذات المرفقات فقط — لا محتوى ولا عناوين تُقرأ هنا.
  const days = Math.max(0, Math.min(365, Math.trunc(historicalImportDays)));
  const label = String(options.inboxLabel ?? "").trim();
  if (label.length > 80 || /[\u0000-\u001f\u007f]/.test(label)) {
    throw new SafeError("GMAIL_SYNC_SETTINGS_INVALID", 400);
  }
  const policy = options.attachmentPolicy ?? "all";
  if (!new Set(["all", "pdf_docx"]).has(policy)) {
    throw new SafeError("GMAIL_SYNC_SETTINGS_INVALID", 400);
  }
  const terms = [`has:attachment`, `newer_than:${days || 1}d`];
  if (label) terms.push(`label:"${label.replace(/["\\]/g, "\\$&")}"`);
  if (policy === "pdf_docx") terms.push("{filename:pdf filename:docx}");
  const query = encodeURIComponent(terms.join(" "));
  let response: Response;
  try {
    response = await fetch(
      "https://gmail.googleapis.com/gmail/v1/users/me/messages" +
        `?q=${query}&maxResults=500`,
      {
        headers: { Authorization: `Bearer ${accessToken}`, Accept: "application/json" },
        signal: AbortSignal.timeout(15_000),
      },
    );
  } catch {
    throw new SafeError("GMAIL_INVENTORY_FAILED", 503);
  }
  if (!response.ok) throw new SafeError("GMAIL_INVENTORY_FAILED", 400);
  let payload: Record<string, unknown>;
  try {
    payload = await response.json();
  } catch {
    throw new SafeError("GMAIL_INVENTORY_FAILED", 502);
  }
  const estimate = Number(payload.resultSizeEstimate ?? 0);
  return Number.isSafeInteger(estimate) && estimate >= 0 ? estimate : 0;
}

export async function testGmailConnection(accessToken: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch("https://gmail.googleapis.com/gmail/v1/users/me/profile", {
      headers: { Authorization: `Bearer ${accessToken}`, Accept: "application/json" },
      signal: AbortSignal.timeout(12_000),
    });
  } catch {
    throw new SafeError("GMAIL_CONNECTION_TEST_FAILED", 503);
  }
  if (!response.ok) throw new SafeError("GMAIL_CONNECTION_TEST_FAILED", 400);
  let profile: Record<string, unknown>;
  try {
    profile = await response.json();
  } catch {
    throw new SafeError("GMAIL_CONNECTION_TEST_FAILED", 502);
  }
  return normalizeEmail(profile.emailAddress);
}

export async function revokeGoogleTokenBestEffort(token: string): Promise<void> {
  try {
    await fetch("https://oauth2.googleapis.com/revoke", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ token }),
      signal: AbortSignal.timeout(8_000),
    });
  } catch {
    // Revocation is defense in depth after a rejected/mismatched account.
  }
}
