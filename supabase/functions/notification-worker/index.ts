import { requireServiceCaller } from "../_shared/auth.ts";
import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea, randomToken } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { asSafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { sendNotification } from "../_shared/mailer.ts";
import { uuid } from "../_shared/validation.ts";

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  await requireServiceCaller(request);
  const body = await readJson(request, 16 * 1024);
  const requestedId = body.notification_id
    ? uuid(body.notification_id, "NOTIFICATION_ID_INVALID")
    : null;
  const requestedBatch = Number(body.batch_size ?? 1);
  const batchSize = Number.isSafeInteger(requestedBatch)
    ? Math.min(10, Math.max(1, requestedBatch))
    : 1;
  const workerId = `mail-${crypto.randomUUID()}`;
  const service = serviceClient();
  let sent = 0;
  let deferred = 0;
  for (let index = 0; index < batchSize; index += 1) {
    const leaseHash = await hashAsBytea(randomToken(32));
    const claimed = await rpc<Record<string, unknown>>(service, RPC.claimNotification, {
      p_notification_id: index === 0 ? requestedId : null,
      p_worker_id: workerId,
      p_lease_token_hash: leaseHash,
    });
    if (String(claimed.status ?? "") === "none") break;
    if (String(claimed.status ?? "") !== "sending") {
      deferred += 1;
      continue;
    }
    const notificationId = uuid(claimed.id, "NOTIFICATION_ID_INVALID");
    let providerAccepted = false;
    try {
      // The outbox stores only routing data and non-sensitive identifiers.
      // Delivery-only PII is assembled by this lease-bound RPC and is never
      // written back to the outbox or included in logs.
      const delivery = await rpc<Record<string, unknown>>(
        service,
        RPC.notificationPayload,
        {
          p_notification_id: notificationId,
          p_lease_token_hash: leaseHash,
        },
      );
      const deliveryPayload = delivery.payload;
      if (String(delivery.status ?? "") !== "ready" || !deliveryPayload ||
          typeof deliveryPayload !== "object" || Array.isArray(deliveryPayload)) {
        throw new Error("notification payload unavailable");
      }
      const providerMessageId = await sendNotification({
        id: notificationId,
        template_code: String(claimed.template_code ?? ""),
        recipient_email: String(claimed.recipient_email ?? ""),
        delivery_data: deliveryPayload as Record<string, unknown>,
      });
      providerAccepted = true;
      const completed = await rpc<Record<string, unknown>>(service, RPC.completeNotification, {
        p_notification_id: notificationId,
        p_lease_token_hash: leaseHash,
        p_provider_message_id: providerMessageId,
      });
      if (String(completed.status ?? "") !== "sent") throw new Error("completion failed");
      sent += 1;
    } catch (error) {
      const safe = asSafeError(error);
      if (providerAccepted || safe.errorCode === "EMAIL_DELIVERY_OUTCOME_UNKNOWN") {
        // Either the provider accepted the message and DB completion failed,
        // or the provider outcome itself is unknowable. Never auto-retry.
        await rpc(service, RPC.markNotificationReconciliation, {
          p_notification_id: notificationId,
          p_lease_token_hash: leaseHash,
          p_error_code: providerAccepted
            ? "EMAIL_COMPLETION_OUTCOME_UNKNOWN"
            : safe.errorCode,
        }).catch(() => null);
      } else {
        await rpc(service, RPC.failNotification, {
          p_notification_id: notificationId,
          p_lease_token_hash: leaseHash,
          p_error_code: safe.errorCode,
        }).catch(() => null);
      }
      deferred += 1;
    }
  }
  return jsonResponse({ status: "completed", sent, deferred }, 200, origin);
}));
