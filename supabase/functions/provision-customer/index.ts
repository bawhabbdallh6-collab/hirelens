import { requireEnv, requireHttpsEnv } from "../_shared/config.ts";
import { RPC } from "../_shared/contracts.ts";
import { requireServiceCaller } from "../_shared/auth.ts";
import { hashAsBytea, randomToken } from "../_shared/crypto.ts";
import { rpc, serviceClient } from "../_shared/db.ts";
import { asSafeError, SafeError } from "../_shared/errors.ts";
import { assertMethod, edgeHandler, jsonResponse, readJson } from "../_shared/http.ts";
import { moveCrDocument } from "../_shared/storage.ts";
import { normalizeEmail, uuid } from "../_shared/validation.ts";

type Job = Record<string, unknown>;

async function ensureOwnerUser(
  service: ReturnType<typeof serviceClient>,
  job: Job,
  leaseHash: string,
): Promise<string> {
  const resolved = await rpc<Record<string, unknown>>(service, RPC.resolveOwner, {
    p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
    p_lease_token_hash: leaseHash,
  });
  let userId = String(resolved.owner_user_id ?? "");
  if (!userId) {
    const email = normalizeEmail(job.owner_email);
    const fullName = String(job.owner_full_name ?? "").trim().slice(0, 120);
    if (fullName.length < 2) throw new SafeError("OWNER_PROFILE_INVALID", 500);
    const { data, error } = await service.auth.admin.inviteUserByEmail(email, {
      redirectTo: requireHttpsEnv("OWNER_ACTIVATION_REDIRECT_URL"),
      data: { full_name: fullName }, // Never role/organization authority.
    });
    if (!error && data.user?.id) userId = data.user.id;
    if (!userId) {
      // Crash/retry or an already registered verified user: resolve from the
      // trusted, email-verified onboarding inside the database. Never accept a
      // user id from the request or from user metadata.
      const retried = await rpc<Record<string, unknown>>(service, RPC.resolveOwner, {
        p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
        p_lease_token_hash: leaseHash,
      });
      userId = String(retried.owner_user_id ?? "");
    }
  }
  return uuid(userId, "OWNER_USER_CREATE_FAILED");
}

Deno.serve((request) => edgeHandler(request, async (origin) => {
  assertMethod(request, "POST");
  await requireServiceCaller(request);
  const body = await readJson(request, 16 * 1024);
  const requestedOnboardingId = body.onboarding_id
    ? uuid(body.onboarding_id, "ONBOARDING_ID_INVALID")
    : null;
  const workerId = `edge-${crypto.randomUUID()}`;
  const leaseHash = await hashAsBytea(randomToken(32));
  const service = serviceClient();
  let job = await rpc<Job>(service, RPC.claimProvisioning, {
    p_onboarding_id: requestedOnboardingId,
    p_worker_id: workerId,
    p_lease_token_hash: leaseHash,
  });
  if (String(job.job_status ?? job.status ?? "") === "none") {
    return jsonResponse({ status: "idle" }, 200, origin);
  }
  if (String(job.job_status ?? job.status ?? "") !== "processing") {
    return jsonResponse({ status: "not_claimed" }, 202, origin);
  }

  try {
    job = await rpc<Job>(service, RPC.materializeProvisioning, {
      p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
      p_lease_token_hash: leaseHash,
    });
    const destination = await moveCrDocument(service, {
      onboardingId: uuid(job.onboarding_id, "ONBOARDING_ID_INVALID"),
      organizationId: uuid(job.organization_id, "TENANT_CONTEXT_REQUIRED"),
      path: String(job.document_path ?? "") || null,
      sha256: String(job.document_sha256 ?? "") || null,
    });
    if (destination) {
      await rpc(service, RPC.finalizeDocumentMove, {
        p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
        p_lease_token_hash: leaseHash,
        p_final_path: destination,
        p_sha256: String(job.document_sha256 ?? ""),
      });
    }
    const ownerUserId = await ensureOwnerUser(service, job, leaseHash);
    if (String(job.current_step ?? "") === "owner_user") {
      await rpc(service, RPC.advanceProvisioning, {
        p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
        p_lease_token_hash: leaseHash,
        p_expected_step: "owner_user",
        p_next_step: "membership",
      });
    }
    const finalized = await rpc<Record<string, unknown>>(service, RPC.finalizeAccount, {
      p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
      p_lease_token_hash: leaseHash,
      p_owner_user_id: ownerUserId,
      p_internal_admin_email: normalizeEmail(requireEnv("HIRELENS_INTERNAL_ADMIN_EMAIL")),
    });
    if (!new Set(["waiting_integration", "already_finalized"]).has(String(finalized.status ?? ""))) {
      throw new SafeError("ACCOUNT_FINALIZE_FAILED", 503);
    }
    return jsonResponse({ status: "waiting_integration" }, 200, origin);
  } catch (error) {
    const safe = asSafeError(error);
    const failed = await rpc<Record<string, unknown>>(service, RPC.failProvisioning, {
      p_job_id: uuid(job.job_id, "PROVISIONING_JOB_INVALID"),
      p_lease_token_hash: leaseHash,
      p_error_code: safe.errorCode,
      p_internal_admin_email: normalizeEmail(requireEnv("HIRELENS_INTERNAL_ADMIN_EMAIL")),
    });
    return jsonResponse({
      status: String(failed.status ?? "retry_scheduled"),
      error_code: safe.errorCode,
    }, String(failed.status ?? "") === "failed" ? 500 : 202, origin);
  }
}));
