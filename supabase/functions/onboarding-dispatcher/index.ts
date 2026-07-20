/**
 * onboarding-dispatcher — نقطة الأتمتة الوحيدة التي يستدعيها pg_cron كل دقيقة
 * (migrations/008). لا يحمل منطق عمل خاصًا به:
 *   1) مصالحة SQL ذاتية (طلبات مدفوعة بلا مهمة، أقفال/رسائل عالقة).
 *   2) تفريغ provisioning_jobs عبر provision-customer (كل نداء يلتقط مهمة
 *      واحدة بقفل FOR UPDATE SKIP LOCKED داخل RPC — لا ازدواج أبدًا).
 *   3) تفريغ notification_outbox عبر notification-worker (dedupe + lease).
 *   4) تفريغ integration_sync_jobs عبر integration-sync-worker.
 *
 * الأمان: Bearer = ONBOARDING_WORKER_SECRET (سر قدرة مخصص للجدولة، ليس
 * service-role). النداءات الداخلية تمرر السر نفسه؛ لا أسرار في الاستجابة،
 * والملخص أعداد فقط.
 */
import { requireServiceCaller } from "../_shared/auth.ts";
import { requireEnv } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import {
  assertMethod,
  edgeHandler,
  jsonResponse,
  readJson,
} from "../_shared/http.ts";

const MAX_PROVISION_CALLS = 5;
const NOTIFICATION_BATCH = 10;
const SYNC_BATCH = 3;
const INTERNAL_CALL_TIMEOUT_MS = 25_000;

type WorkerSummary = { processed: number; last_status: string };

async function invokeWorker(
  functionName: string,
  body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const base = requireEnv("SUPABASE_URL").replace(/\/+$/, "");
  const secret = requireEnv("ONBOARDING_WORKER_SECRET");
  const response = await fetch(`${base}/functions/v1/${functionName}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${secret}`,
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(INTERNAL_CALL_TIMEOUT_MS),
  });
  let payload: Record<string, unknown> = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (!response.ok) {
    // لا يوقف فشل عامل واحد بقية الدورة؛ يُسجَّل كحالة فقط.
    return { status: `worker_error_${response.status}` };
  }
  return payload;
}

async function drainProvisioning(): Promise<WorkerSummary> {
  let processed = 0;
  let lastStatus = "none";
  for (let index = 0; index < MAX_PROVISION_CALLS; index += 1) {
    const result = await invokeWorker("provision-customer", {});
    lastStatus = String(result.status ?? "unknown");
    if (lastStatus === "none" || lastStatus === "idle" ||
        lastStatus.startsWith("worker_error")) break;
    processed += 1;
    // waiting_integration/completed تعني أن المهمة الملتقطة انتهت لهذه الدورة.
  }
  return { processed, last_status: lastStatus };
}

async function drainNotifications(): Promise<WorkerSummary> {
  const result = await invokeWorker("notification-worker", {
    batch_size: NOTIFICATION_BATCH,
  });
  const sent = Number(result.sent ?? result.processed ?? 0);
  return {
    processed: Number.isSafeInteger(sent) ? sent : 0,
    last_status: String(result.status ?? "unknown"),
  };
}

async function drainIntegrationSync(): Promise<WorkerSummary> {
  const result = await invokeWorker("integration-sync-worker", {
    batch_size: SYNC_BATCH,
  });
  const processed = Number(result.processed ?? 0);
  return {
    processed: Number.isSafeInteger(processed) ? processed : 0,
    last_status: String(result.status ?? "unknown"),
  };
}

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  await requireServiceCaller(request);
  await readJson(request, 4 * 1024); // الجسم وصفي فقط ولا يُوثق به.

  const service = serviceClient();

  // 1) المصالحة أولًا حتى تلتقط هذه الدورة نفسها ما جرى تحريره للتو.
  let reconcile: Record<string, unknown> = {};
  try {
    reconcile = await rpc<Record<string, unknown>>(
      service, RPC.reconcileOnboarding, {});
  } catch (error) {
    if (error instanceof SafeError) {
      reconcile = { status: "reconcile_failed", error_code: error.errorCode };
    } else {
      reconcile = { status: "reconcile_failed" };
    }
  }

  // 2) تفريغ الطوابير الثلاثة — كلٌّ بحدود دفعات صغيرة تناسب نداء cron دقيقيًا.
  const provisioning = await drainProvisioning();
  const notifications = await drainNotifications();
  const sync = await drainIntegrationSync();

  return jsonResponse({
    status: "ok",
    reconcile: {
      status: String(reconcile.status ?? "ok"),
      prepared_missing_jobs: Number(reconcile.prepared_missing_jobs ?? 0),
      released_provisioning_jobs:
        Number(reconcile.released_provisioning_jobs ?? 0),
      released_notifications: Number(reconcile.released_notifications ?? 0),
      owner_invites_reconciliation_required:
        Number(reconcile.owner_invites_reconciliation_required ?? 0),
      notifications_reconciliation_required:
        Number(reconcile.notifications_reconciliation_required ?? 0),
      invoices_reconciliation_required:
        Number(reconcile.invoices_reconciliation_required ?? 0),
      released_sync_jobs: Number(reconcile.released_sync_jobs ?? 0),
    },
    provisioning,
    notifications,
    sync,
  }, 200, origin);
}));
