import { requireEnv, requireHttpsEnv } from "./config.ts";
import { canonicalPayloadHash } from "./crypto.ts";
import { SafeError } from "./errors.ts";

const PROVIDER_ID = /^[A-Za-z0-9_-]{8,120}$/;

type Payment = {
  id: string;
  status: string;
  payment_method: string | null;
  card_network: string | null;
  card_last_four: string | null;
  paid_at: string | null;
};

export type MoyasarInvoice = {
  id: string;
  status: string;
  amount: number;
  currency: string;
  url: string | null;
  expired_at: string | null;
  metadata: { onboarding_id?: string; reservation_id?: string };
  payments: Payment[];
  payload_hash: string;
};

function authorization(): string {
  return `Basic ${btoa(`${requireEnv("MOYASAR_SECRET_KEY")}:`)}`;
}

function apiBase(): string {
  return requireHttpsEnv("MOYASAR_API_BASE");
}

function providerId(value: unknown, code: string): string {
  const id = String(value ?? "").trim();
  if (!PROVIDER_ID.test(id)) throw new SafeError(code, 502);
  return id;
}

function lastFour(value: unknown): string | null {
  const digits = String(value ?? "").replace(/\D/g, "").slice(-4);
  return digits.length === 4 ? digits : null;
}

export function moyasarHostedUrl(value: unknown): string | null {
  try {
    const parsed = new URL(String(value ?? ""));
    const host = parsed.hostname.toLowerCase();
    if (parsed.protocol !== "https:" || parsed.username || parsed.password ||
        !(host === "moyasar.com" || host.endsWith(".moyasar.com"))) {
      return null;
    }
    return parsed.toString();
  } catch {
    return null;
  }
}

async function parseInvoice(response: Response): Promise<MoyasarInvoice> {
  let raw: Record<string, unknown>;
  try {
    raw = await response.json();
  } catch {
    throw new SafeError("PAYMENT_PROVIDER_RESPONSE_INVALID", 502);
  }
  const rawPayments = Array.isArray(raw.payments) ? raw.payments : [];
  const payments: Payment[] = rawPayments.flatMap((item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return [];
    const payment = item as Record<string, unknown>;
    const source = payment.source && typeof payment.source === "object" &&
        !Array.isArray(payment.source)
      ? payment.source as Record<string, unknown>
      : {};
    const id = String(payment.id ?? "").trim();
    if (!PROVIDER_ID.test(id)) return [];
    return [{
      id,
      status: String(payment.status ?? "").toLowerCase(),
      payment_method: String(source.type ?? "").slice(0, 40) || null,
      card_network: String(source.company ?? "").slice(0, 40) || null,
      card_last_four: lastFour(source.number),
      paid_at: String(payment.paid_at ?? payment.created_at ?? "").slice(0, 40) || null,
    }];
  });
  const metadataSource = raw.metadata && typeof raw.metadata === "object" &&
      !Array.isArray(raw.metadata)
    ? raw.metadata as Record<string, unknown>
    : {};
  const amount = Number(raw.amount);
  if (!Number.isSafeInteger(amount) || amount <= 0) {
    throw new SafeError("PAYMENT_PROVIDER_RESPONSE_INVALID", 502);
  }
  return {
    id: providerId(raw.id, "PAYMENT_PROVIDER_RESPONSE_INVALID"),
    status: String(raw.status ?? "").toLowerCase(),
    amount,
    currency: String(raw.currency ?? "").trim().toUpperCase(),
    url: moyasarHostedUrl(raw.url),
    expired_at: String(raw.expired_at ?? "").slice(0, 40) || null,
    metadata: {
      onboarding_id: String(metadataSource.onboarding_id ?? "").slice(0, 80) || undefined,
      reservation_id: String(metadataSource.reservation_id ?? "").slice(0, 80) || undefined,
    },
    payments,
    payload_hash: await canonicalPayloadHash(raw),
  };
}

async function request(path: string, init: RequestInit): Promise<Response> {
  const providerCreate = path.replace(/^\//, "") === "invoices" &&
    String(init.method ?? "GET").toUpperCase() === "POST";
  let response: Response;
  try {
    response = await fetch(`${apiBase()}/${path.replace(/^\//, "")}`, {
      ...init,
      headers: {
        Authorization: authorization(),
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...(init.headers ?? {}),
      },
      signal: AbortSignal.timeout(15_000),
    });
  } catch {
    // A timeout/network error after POST starts has an unknowable outcome.
    // Never classify it as retryable: a second POST could create a duplicate.
    throw new SafeError(
      providerCreate
        ? "PAYMENT_PROVIDER_OUTCOME_UNKNOWN"
        : "PAYMENT_PROVIDER_UNAVAILABLE",
      503,
    );
  }
  if (response.status === 401 || response.status === 403) {
    throw new SafeError("PAYMENT_PROVIDER_CONFIGURATION_INVALID", 503);
  }
  if (!response.ok) {
    if (providerCreate &&
        (response.status === 408 || response.status === 409 || response.status === 425 ||
          response.status === 429 || response.status >= 500)) {
      throw new SafeError("PAYMENT_PROVIDER_OUTCOME_UNKNOWN", 503);
    }
    throw new SafeError("PAYMENT_PROVIDER_REQUEST_FAILED", 502);
  }
  return response;
}

export function assertHostedInvoiceReady(input: {
  amountHalalas: number;
  currency: string;
}): void {
  if (!Number.isSafeInteger(input.amountHalalas) || input.amountHalalas <= 0 ||
      input.currency !== "SAR") {
    throw new SafeError("INTERNAL_INVOICE_INVALID", 500);
  }
  // Resolve all local configuration before the database records that a
  // provider POST started. A failure here is definitive and safely retryable.
  authorization();
  apiBase();
  requireHttpsEnv("MOYASAR_ONBOARDING_CALLBACK_URL");
  requireHttpsEnv("ONBOARDING_PAYMENT_RETURN_URL");
}

export async function createHostedInvoice(input: {
  amountHalalas: number;
  currency: string;
  planCode: string;
  onboardingId: string;
  reservationId: string;
  providerIdempotencyKey: string;
}): Promise<MoyasarInvoice> {
  assertHostedInvoiceReady(input);
  const callbackUrl = requireHttpsEnv("MOYASAR_ONBOARDING_CALLBACK_URL");
  const successUrl = requireHttpsEnv("ONBOARDING_PAYMENT_RETURN_URL");
  const payload = {
    amount: input.amountHalalas,
    currency: input.currency,
    description: `HireLens ${input.planCode}`.slice(0, 120),
    callback_url: callbackUrl,
    success_url: successUrl,
    metadata: {
      onboarding_id: input.onboardingId,
      reservation_id: input.reservationId,
    },
  };
  const response = await request("invoices", {
    method: "POST",
    // Correlation/deduplication aid only. Correctness does not rely on Moyasar
    // honoring this header; SQL's call_started state blocks automatic reposts.
    headers: { "Idempotency-Key": input.providerIdempotencyKey },
    body: JSON.stringify(payload),
  });
  try {
    return await parseInvoice(response);
  } catch {
    // A successful HTTP response with an unreadable body may already identify
    // a created invoice at the provider. It requires reconciliation, not POST.
    throw new SafeError("PAYMENT_PROVIDER_OUTCOME_UNKNOWN", 503);
  }
}

export async function fetchInvoice(invoiceId: string): Promise<MoyasarInvoice> {
  const id = providerId(invoiceId, "PROVIDER_INVOICE_ID_INVALID");
  return await parseInvoice(await request(`invoices/${encodeURIComponent(id)}`, { method: "GET" }));
}

export async function cancelInvoiceBestEffort(invoiceId: string): Promise<void> {
  try {
    const id = providerId(invoiceId, "PROVIDER_INVOICE_ID_INVALID");
    await request(`invoices/${encodeURIComponent(id)}/cancel`, { method: "PUT" });
  } catch {
    // A provider orphan is reconciled operationally; never leak or mask the
    // already-finalized internal invoice because cancellation failed.
  }
}
