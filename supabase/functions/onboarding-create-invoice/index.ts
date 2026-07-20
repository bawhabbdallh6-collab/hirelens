import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { asSafeError, SafeError } from "../_shared/errors.ts";
import {
  assertMethod,
  edgeHandler,
  idempotencyKey,
  jsonResponse,
  readJson,
} from "../_shared/http.ts";
import {
  assertHostedInvoiceReady,
  cancelInvoiceBestEffort,
  createHostedInvoice,
  moyasarHostedUrl,
} from "../_shared/moyasar.ts";
import { consumeRateLimit } from "../_shared/security.ts";
import { proofToken, publicReference, uuid } from "../_shared/validation.ts";

function safeHostedUrl(value: unknown): string {
  const url = moyasarHostedUrl(value);
  if (!url) throw new SafeError("HOSTED_INVOICE_URL_INVALID", 503);
  // دفاع في العمق داخل هذه الدالة نفسها: رابط الدفع لا يُعاد للعميل إلا إذا
  // كان https على نطاق ميسر حصريًا (moyasar.com أو نطاق فرعي له).
  const host = new URL(url).hostname.toLowerCase();
  if (host !== "moyasar.com" && !host.endsWith(".moyasar.com")) {
    throw new SafeError("HOSTED_INVOICE_URL_INVALID", 503);
  }
  return url;
}

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  const body = await readJson(request, 16 * 1024);
  const allowedFields = new Set(["public_reference", "status_token"]);
  for (const forbidden of ["amount", "amount_halalas", "currency", "price", "organization_id"] as const) {
    if (Object.hasOwn(body, forbidden)) throw new SafeError("CLIENT_TRUST_FIELD_FORBIDDEN", 400);
  }
  if (Object.keys(body).some((key) => !allowedFields.has(key))) {
    throw new SafeError("CHECKOUT_FIELD_NOT_ALLOWED", 400);
  }
  const reference = publicReference(body.public_reference);
  const proofHash = await hashAsBytea(proofToken(body.status_token));
  idempotencyKey(request); // Required at the public boundary; DB owns provider idempotency.
  const service = serviceClient();
  await consumeRateLimit(service, request, "onboarding_invoice", reference, 10, 3600);
  const reserved = await rpc<Record<string, unknown>>(service, RPC.reserveInvoice, {
    p_public_reference: reference,
    p_status_token_hash: proofHash,
  });
  const reservedStatus = String(reserved.status ?? "");
  if (reservedStatus === "existing") {
    return jsonResponse({
      status: "existing",
      invoice_id: String(reserved.invoice_id ?? ""),
      hosted_payment_url: safeHostedUrl(reserved.hosted_payment_url),
      amount_halalas: Number(reserved.amount_halalas),
      currency: String(reserved.currency ?? ""),
    }, 200, origin);
  }
  if (reservedStatus === "in_progress") {
    return jsonResponse({ status: "in_progress" }, 202, origin);
  }
  if (reservedStatus === "reconciliation_required") {
    return jsonResponse({ status: "reconciliation_required" }, 202, origin);
  }
  if (reservedStatus !== "reserved") {
    const code = String(reserved.error_code ?? "INVOICE_CREATE_REJECTED");
    throw new SafeError(/^[A-Z0-9_]{2,64}$/.test(code) ? code : "INVOICE_CREATE_REJECTED", 400);
  }
  const reservationId = uuid(reserved.reservation_id, "INVOICE_RESERVATION_INVALID");
  const onboardingId = uuid(reserved.onboarding_id, "ONBOARDING_ID_INVALID");
  const amount = Number(reserved.amount_halalas);
  const currency = String(reserved.currency ?? "").toUpperCase();
  const plan = String(reserved.plan_code ?? "").toLowerCase();
  if (!Number.isSafeInteger(amount) || amount <= 0 || currency !== "SAR" ||
      !/^[a-z0-9_]{2,40}$/.test(plan)) {
    throw new SafeError("INTERNAL_INVOICE_INVALID", 503);
  }
  // Validate all local configuration before the durable call_started marker.
  // Once marked, no retry path may issue another provider POST.
  assertHostedInvoiceReady({ amountHalalas: amount, currency });
  const marked = await rpc<Record<string, unknown>>(
    service,
    RPC.markInvoiceProviderCallStarted,
    {
      p_reservation_id: reservationId,
      p_status_token_hash: proofHash,
    },
  );
  const markStatus = String(marked.status ?? "");
  if (markStatus === "reconciliation_required") {
    return jsonResponse({ status: "reconciliation_required" }, 202, origin);
  }
  if (markStatus === "existing") {
    // A concurrent caller finalized between reserve and mark. Re-read the
    // public projection rather than trusting a partial race response.
    const existing = await rpc<Record<string, unknown>>(service, RPC.reserveInvoice, {
      p_public_reference: reference,
      p_status_token_hash: proofHash,
    });
    if (String(existing.status ?? "") !== "existing") {
      throw new SafeError("INVOICE_FINALIZE_STATE_UNAVAILABLE", 503);
    }
    return jsonResponse({
      status: "existing",
      invoice_id: String(existing.invoice_id ?? ""),
      hosted_payment_url: safeHostedUrl(existing.hosted_payment_url),
      amount_halalas: Number(existing.amount_halalas),
      currency: String(existing.currency ?? ""),
    }, 200, origin);
  }
  if (markStatus !== "call_started") {
    throw new SafeError("INVOICE_PROVIDER_CALL_NOT_RESERVED", 503);
  }
  const providerIdempotencyKey = String(marked.provider_idempotency_key ?? "");
  if (!/^[A-Za-z0-9:_-]{16,128}$/.test(providerIdempotencyKey)) {
    throw new SafeError("INTERNAL_INVOICE_INVALID", 503);
  }

  let providerInvoice: Awaited<ReturnType<typeof createHostedInvoice>> | null = null;
  let finalized: Record<string, unknown>;
  try {
    providerInvoice = await createHostedInvoice({
      amountHalalas: amount,
      currency,
      planCode: plan,
      onboardingId,
      reservationId,
      providerIdempotencyKey,
    });
    if (!providerInvoice.url) throw new SafeError("HOSTED_INVOICE_URL_INVALID", 502);
    if (providerInvoice.amount !== amount || providerInvoice.currency !== currency ||
        providerInvoice.metadata.onboarding_id !== onboardingId ||
        providerInvoice.metadata.reservation_id !== reservationId) {
      throw new SafeError("PAYMENT_PROVIDER_RESPONSE_MISMATCH", 502);
    }
    const finalizeArgs = {
      p_reservation_id: reservationId,
      p_status_token_hash: proofHash,
      p_provider_invoice_id: providerInvoice.id,
      p_hosted_payment_url: providerInvoice.url,
      p_expires_at: providerInvoice.expired_at,
    };
    // Retrying this database-only idempotent transition is safe. It does not
    // contact Moyasar and can recover a lost successful RPC response.
    finalized = await rpc<Record<string, unknown>>(
      service, RPC.finalizeInvoice, finalizeArgs,
    ).catch(() => rpc<Record<string, unknown>>(
      service, RPC.finalizeInvoice, finalizeArgs,
    ));
    if (!new Set(["created", "existing"]).has(String(finalized.status ?? ""))) {
      throw new SafeError("INVOICE_FINALIZE_FAILED", 503);
    }
  } catch (error) {
    const safe = asSafeError(error);
    const definitiveFailure = new Set([
      "EDGE_CONFIGURATION_MISSING",
      "EDGE_CONFIGURATION_INVALID",
      "PAYMENT_PROVIDER_CONFIGURATION_INVALID",
      "PAYMENT_PROVIDER_REQUEST_FAILED",
      "INTERNAL_INVOICE_INVALID",
    ]).has(safe.errorCode);
    if (definitiveFailure && !providerInvoice) {
      await rpc(service, RPC.failInvoice, {
        p_reservation_id: reservationId,
        p_error_code: safe.errorCode,
      }).catch(() => null);
      throw safe;
    }
    if (providerInvoice &&
        new Set(["PAYMENT_PROVIDER_RESPONSE_MISMATCH", "HOSTED_INVOICE_URL_INVALID"])
          .has(safe.errorCode)) {
      await cancelInvoiceBestEffort(providerInvoice.id);
    }
    // Timeout/5xx, unreadable success, provider mismatch, or an unknowable
    // finalize outcome can all mean a provider invoice exists. Freeze the
    // reservation for reconciliation; never issue another POST automatically.
    const reconciliation = await rpc<Record<string, unknown>>(
      service,
      RPC.markInvoiceReconciliation,
      {
        p_reservation_id: reservationId,
        p_error_code: safe.errorCode,
      },
    ).catch(() => null);
    if (String(reconciliation?.status ?? "") === "reconciliation_required") {
      return jsonResponse({ status: "reconciliation_required" }, 202, origin);
    }
    throw new SafeError("INVOICE_RECONCILIATION_REQUIRED", 503);
  }
  if (!providerInvoice) throw new SafeError("INVOICE_CREATE_FAILED", 503);
  const acceptedProviderId = String(finalized.provider_invoice_id ?? providerInvoice.id);
  if (acceptedProviderId !== providerInvoice.id) {
    await cancelInvoiceBestEffort(providerInvoice.id);
  }
  return jsonResponse({
    status: String(finalized.status),
    invoice_id: String(finalized.invoice_id ?? ""),
    hosted_payment_url: safeHostedUrl(finalized.hosted_payment_url ?? providerInvoice.url),
    amount_halalas: Number(finalized.amount_halalas ?? amount),
    currency: String(finalized.currency ?? currency),
  }, String(finalized.status) === "created" ? 201 : 200, origin);
}));
