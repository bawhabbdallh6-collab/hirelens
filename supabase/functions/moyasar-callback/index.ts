import { RPC } from "../_shared/contracts.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, emptyResponse, readJson } from "../_shared/http.ts";
import { fetchInvoice } from "../_shared/moyasar.ts";

const PROVIDER_ID = /^[A-Za-z0-9_-]{8,120}$/;

Deno.serve((request) => edgeHandler(request, async () => {
  assertMethod(request, "POST");
  const body = await readJson(request, 16 * 1024);
  // The callback body is untrusted. Only the opaque provider invoice id is
  // used, and it is verified by a server-to-server GET to Moyasar.
  const providerInvoiceId = String(body.id ?? body.invoice_id ?? "").trim();
  if (!PROVIDER_ID.test(providerInvoiceId)) throw new SafeError("PROVIDER_INVOICE_ID_INVALID", 400);

  const service = serviceClient();
  const internal = await rpc<Record<string, unknown> | null>(
    service,
    RPC.invoiceForCallback,
    { p_provider_invoice_id: providerInvoiceId },
  );
  if (!internal) {
    // Unknown invoices never create an onboarding, organization, or event with
    // provider payload data. A 200 prevents an attacker from creating a retry storm.
    return emptyResponse(200);
  }
  const invoice = await fetchInvoice(providerInvoiceId);
  const paidPayment = invoice.payments.find((payment) => payment.status === "paid");
  const onboardingId = String(internal.onboarding_id ?? "");
  const reservationId = String(internal.reservation_id ?? "");
  const expectedAmount = Number(internal.amount_halalas);
  const expectedCurrency = String(internal.currency ?? "").toUpperCase();
  const verified = invoice.id === providerInvoiceId &&
    invoice.status === "paid" &&
    invoice.amount === expectedAmount &&
    invoice.currency === expectedCurrency &&
    invoice.metadata.onboarding_id === onboardingId &&
    invoice.metadata.reservation_id === reservationId &&
    Boolean(paidPayment);
  const paymentId = paidPayment?.id ?? `unverified-${invoice.payload_hash.slice(0, 16)}`;
  const eventKey = `moyasar:onboarding:${providerInvoiceId}:${paymentId}`.slice(0, 200);
  const providerOnboardingId = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
      .test(invoice.metadata.onboarding_id ?? "")
    ? invoice.metadata.onboarding_id!
    : "00000000-0000-0000-0000-000000000000";

  // This RPC re-checks the internal amount/currency/onboarding under a row
  // lock, records replay protection, and atomically marks paid. Provider data
  // is reduced to an allowlist; no raw callback/provider payload is stored.
  const applied = await rpc<Record<string, unknown>>(service, RPC.applyPaidInvoice, {
    p_provider_invoice_id: providerInvoiceId,
    p_provider_payment_id: paymentId,
    // Never let a provider-level `paid` string bypass the full verification
    // predicate (including the presence of a paid payment record).
    p_provider_status: verified ? "paid" : "unverified",
    p_verified_amount_halalas: invoice.amount,
    p_verified_currency: invoice.currency,
    p_verified_onboarding_id: providerOnboardingId,
    p_payment_method: paidPayment?.payment_method ?? null,
    p_card_network: paidPayment?.card_network ?? null,
    p_card_last_four: paidPayment?.card_last_four ?? null,
    p_paid_at: paidPayment?.paid_at ?? null,
    p_raw_payload_hash: invoice.payload_hash,
    p_event_key: eventKey,
  });
  const applyStatus = String(applied.status ?? "");
  if (!verified || applyStatus === "rejected") return emptyResponse(200);
  if (!new Set(["applied", "already_processed", "duplicate_event"]).has(applyStatus)) {
    throw new SafeError("PAYMENT_APPLY_FAILED", 503);
  }

  const trustedOnboardingId = String(applied.onboarding_id ?? onboardingId);
  if (trustedOnboardingId !== onboardingId) throw new SafeError("PAYMENT_SCOPE_MISMATCH", 503);
  // Idempotent on every callback, including duplicate events. If an earlier
  // invocation crashed after marking paid, the retry still creates the one job.
  const prepared = await rpc<Record<string, unknown>>(service, RPC.prepareProvisioning, {
    p_onboarding_id: trustedOnboardingId,
  });
  if (!new Set(["prepared", "already_prepared"]).has(String(prepared.status ?? ""))) {
    throw new SafeError("PROVISIONING_PREPARE_FAILED", 503);
  }
  // Provisioning is deliberately not executed in the payment callback.
  return emptyResponse(200);
}));
