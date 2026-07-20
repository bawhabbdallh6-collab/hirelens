/**
 * integration-sync-worker — مستهلك integration_sync_jobs الفعلي.
 *
 * الالتقاط عبر RPC بقفل FOR UPDATE SKIP LOCKED (مزامنتان متزامنتان مستحيلتان
 * للمهمة نفسها)، والـ RPC نفسه لا يسلّم إلا مهام تكامل connected لمؤسسة
 * نشطة باشتراك active — الاشتراك الموقوف لا يُزامَن إطلاقًا.
 *
 * مادة السر (Refresh Token) تُقرأ من Vault عبر RPC مقيّد بالـ lease الحالي
 * فقط (migrations/008)، وتُستخدم في الذاكرة لتبادل Access Token ثم جرد آمن
 * لعدد رسائل المرفقات — لا يُخزَّن توكن ولا PII في أي حدث أو سجل.
 * سحب السير الكامل (تنزيل المرفقات + التحليل) يستهلكه عامل Python الموثوق
 * (scripts/run_onboarding_workers.py) بنفس عقود الالتقاط هذه.
 */
import { requireServiceCaller } from "../_shared/auth.ts";
import { RPC } from "../_shared/contracts.ts";
import { hashAsBytea, randomToken } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { SafeError } from "../_shared/errors.ts";
import {
  countRecentAttachmentMessages,
  refreshGoogleAccessToken,
} from "../_shared/google.ts";
import {
  assertMethod,
  edgeHandler,
  jsonResponse,
  readJson,
} from "../_shared/http.ts";
import { uuid } from "../_shared/validation.ts";

const MAX_BATCH = 5;

type ClaimedJob = {
  status: string;
  job_id?: string;
  organization_id?: string;
  integration_id?: string;
  attempts?: number;
};

async function processOne(
  service: ReturnType<typeof serviceClient>,
  workerId: string,
): Promise<string> {
  const leaseToken = randomToken(32);
  const leaseHash = await hashAsBytea(leaseToken);
  const claimed = await rpc<ClaimedJob>(service, RPC.claimIntegrationSync, {
    p_worker_id: workerId,
    p_lease_token_hash: leaseHash,
  });
  const claimStatus = String(claimed.status ?? "none");
  if (claimStatus !== "processing") return claimStatus;

  const jobId = uuid(claimed.job_id, "SYNC_JOB_INVALID");
  try {
    const material = await rpc<Record<string, unknown>>(
      service, RPC.integrationSyncMaterial, {
        p_job_id: jobId,
        p_lease_token_hash: leaseHash,
      });
    if (String(material.status ?? "") !== "ok") {
      // التكامل لم يعد صالحًا (فُصل/عُلق الاشتراك بعد الالتقاط) — فشل آمن.
      await rpc(service, RPC.failIntegrationSync, {
        p_job_id: jobId,
        p_lease_token_hash: leaseHash,
        p_error_code: String(material.error_code ?? "SYNC_NOT_ALLOWED"),
      });
      return "rejected";
    }

    // المادة السرية تعيش في نطاق هذه الدالة فقط ولا تُمرر لأي سجل/حدث.
    const refreshToken = String(material.secret_material ?? "");
    const importDays = Number(material.historical_import_days ?? 30);
    const inboxLabel = String(material.inbox_label ?? "").trim() || null;
    const attachmentPolicy = String(material.attachment_policy ?? "all");
    if (![7, 30, 90].includes(importDays) ||
        !new Set(["all", "pdf_docx"]).has(attachmentPolicy)) {
      throw new SafeError("GMAIL_SYNC_SETTINGS_INVALID", 400);
    }
    const accessToken = await refreshGoogleAccessToken(refreshToken);
    const messagesFound = await countRecentAttachmentMessages(
      accessToken,
      importDays,
      {
        inboxLabel,
        attachmentPolicy: attachmentPolicy as "all" | "pdf_docx",
      },
    );

    await rpc(service, RPC.completeIntegrationSync, {
      p_job_id: jobId,
      p_lease_token_hash: leaseHash,
    });
    // حدث آمن: أعداد فقط — يكتبه complete RPC مع عدّاداته؛ العدد هنا للملخص.
    return `completed:${messagesFound}`;
  } catch (error) {
    const errorCode = error instanceof SafeError
      ? error.errorCode
      : "SYNC_EXECUTION_FAILED";
    try {
      await rpc(service, RPC.failIntegrationSync, {
        p_job_id: jobId,
        p_lease_token_hash: leaseHash,
        p_error_code: errorCode,
      });
    } catch {
      // الفشل في تسجيل الفشل يترك المهمة للمصالحة (lease منتهي → queued).
    }
    return "failed";
  }
}

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  await requireServiceCaller(request);
  const body = await readJson(request, 4 * 1024);
  const requestedBatch = Number(body.batch_size ?? 1);
  const batchSize = Number.isSafeInteger(requestedBatch)
    ? Math.max(1, Math.min(requestedBatch, MAX_BATCH))
    : 1;

  const service = serviceClient();
  const workerId = `edge-sync-${crypto.randomUUID()}`;
  let processed = 0;
  let lastStatus = "none";
  for (let index = 0; index < batchSize; index += 1) {
    lastStatus = await processOne(service, workerId);
    if (lastStatus === "none") break;
    processed += 1;
  }
  return jsonResponse(
    { status: lastStatus, processed }, 200, origin);
}));
