"""Runnable worker runtime for onboarding automation (dispatch + reconcile).

This module is the executable mirror of the ``onboarding-dispatcher`` Edge
Function so the system also runs unattended from a trusted VM/host via
``scripts/run_onboarding_workers.py`` (Task Scheduler / systemd / cron),
without waiting for Edge deployment.

Trust and hygiene rules:
- Provisioning and notifications are DRAINED by invoking their reviewed Edge
  workers (each call claims one unit inside a FOR UPDATE SKIP LOCKED RPC, so
  two concurrent dispatchers can never take the same job).
- Integration sync is claimed directly through the same lease RPCs; the
  Gmail refresh token exists only inside the executor call frame — it is
  never stored on ``self``, logged, embedded in an exception, or persisted.
- Every public method returns safe counters only (no PII, no tokens).
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time
import uuid as uuid_module
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import quote

import httpx

import config


PROVISION_DRAIN_LIMIT = 5
NOTIFICATION_BATCH = 10
SYNC_BATCH = 3
EDGE_TIMEOUT_SECONDS = 30.0
STALE_LOCK_MINUTES = 10

_WORKER_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")


class WorkerRuntimeError(RuntimeError):
    """Safe failure: machine error code only."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def new_worker_id(prefix: str = "pyworker") -> str:
    value = f"{prefix}-{uuid_module.uuid4()}"
    if not _WORKER_ID_PATTERN.fullmatch(value):
        raise WorkerRuntimeError("WORKER_ID_INVALID")
    return value


def new_lease() -> tuple[str, str]:
    """Return (raw_lease_token, bytea_hex_hash). Only the hash leaves memory."""
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return raw, "\\x" + digest


def lease_expired(locked_at: Any, *, ttl_minutes: int = STALE_LOCK_MINUTES,
                  now: datetime | None = None) -> bool:
    """Pure staleness rule shared with the SQL reconciler (same TTL default)."""
    if locked_at in (None, ""):
        return False
    if isinstance(locked_at, datetime):
        parsed = locked_at if locked_at.tzinfo else locked_at.replace(
            tzinfo=timezone.utc)
    else:
        try:
            parsed = datetime.fromisoformat(
                str(locked_at).replace("Z", "+00:00"))
        except ValueError:
            return True  # قفل غير قابل للقراءة يعامل كقفل منتهٍ (fail open للتحرير)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
    now_value = now or datetime.now(timezone.utc)
    return now_value > parsed + timedelta(minutes=max(1, int(ttl_minutes)))


class EdgeWorkerInvoker:
    """POSTs to sibling Edge workers with the dedicated worker secret.

    The bearer is ``ONBOARDING_WORKER_SECRET`` (a capability secret for
    schedulers), never the service-role key, and never appears in errors.
    """

    def __init__(self, *, base_url: str | None = None,
                 worker_secret: str | None = None,
                 transport: Any = None,
                 timeout_seconds: float = EDGE_TIMEOUT_SECONDS):
        base = str(base_url if base_url is not None
                   else config.SUPABASE_URL or "").rstrip("/")
        if not base.startswith("https://"):
            raise WorkerRuntimeError("FUNCTIONS_BASE_URL_INVALID")
        secret = str(worker_secret if worker_secret is not None
                     else getattr(config, "ONBOARDING_WORKER_SECRET", "")).strip()
        if len(secret) < 32:
            raise WorkerRuntimeError("WORKER_SECRET_REQUIRED")
        self._base = base
        self._secret = secret
        self._transport = transport
        self._timeout = float(timeout_seconds)

    def __repr__(self) -> str:  # السر لا يظهر أبدًا
        return f"EdgeWorkerInvoker(base={self._base!r})"

    __str__ = __repr__

    def invoke(self, function_name: str, payload: dict) -> dict:
        url = f"{self._base}/functions/v1/{function_name}"
        headers = {"Authorization": f"Bearer {self._secret}",
                   "Content-Type": "application/json"}
        try:
            if self._transport is not None:
                response = self._transport(method="POST", url=url,
                                           json=payload, headers=headers,
                                           timeout=self._timeout)
            else:
                response = httpx.post(url, json=payload, headers=headers,
                                      timeout=self._timeout)
        except Exception:
            # لا exception chaining: قد يحمل الطلب/الترويسة السر.
            return {"status": "worker_unreachable"}
        status = int(getattr(response, "status_code", 0))
        try:
            data = response.json()
        except Exception:
            data = {}
        if not 200 <= status < 300 or not isinstance(data, dict):
            return {"status": f"worker_error_{status or 'unknown'}"}
        return data


class ProvisioningDispatcher:
    """Drains provisioning_jobs by invoking provision-customer repeatedly.

    Each Edge call claims exactly one due job inside the SKIP LOCKED RPC, so
    a duplicate dispatcher run (or a concurrent one) processes nothing twice
    and can never create a second organization for the same onboarding.
    """

    def __init__(self, invoker: EdgeWorkerInvoker, *,
                 drain_limit: int = PROVISION_DRAIN_LIMIT):
        self._invoker = invoker
        self._drain_limit = max(1, min(int(drain_limit), 20))

    def run(self) -> dict:
        processed = 0
        last_status = "none"
        for _ in range(self._drain_limit):
            result = self._invoker.invoke("provision-customer", {})
            last_status = str(result.get("status") or "unknown")
            if last_status == "none" or last_status.startswith("worker_"):
                break
            processed += 1
        return {"processed": processed, "last_status": last_status}


class NotificationDispatcher:
    """Drains notification_outbox via notification-worker (dedupe + lease)."""

    def __init__(self, invoker: EdgeWorkerInvoker, *,
                 batch_size: int = NOTIFICATION_BATCH):
        self._invoker = invoker
        self._batch = max(1, min(int(batch_size), 50))

    def run(self) -> dict:
        result = self._invoker.invoke(
            "notification-worker", {"batch_size": self._batch})
        sent = result.get("sent", result.get("processed", 0))
        try:
            sent_count = max(0, int(sent))
        except (TypeError, ValueError):
            sent_count = 0
        return {"processed": sent_count,
                "last_status": str(result.get("status") or "unknown")}


class SyncDispatcher:
    """Claims integration_sync_jobs directly and runs the injected executor.

    The claim RPC only hands out jobs whose integration is ``connected`` and
    whose organization + subscription are ``active`` — a suspended tenant is
    never synced. The executor receives the secret material transiently and
    must never persist it; the default executor performs a real Google token
    refresh plus a safe attachment-message inventory.
    """

    def __init__(self, service_client: Any, executor: Callable[..., dict], *,
                 worker_id: str | None = None, batch_size: int = SYNC_BATCH):
        self._client = service_client
        self._executor = executor
        self._worker_id = worker_id or new_worker_id("pysync")
        self._batch = max(1, min(int(batch_size), 10))

    def _rpc(self, name: str, params: dict) -> dict:
        try:
            response = self._client.rpc(name, params).execute()
        except Exception:
            raise WorkerRuntimeError("SYNC_RPC_FAILED") from None
        data = getattr(response, "data", None)
        return data if isinstance(data, dict) else {}

    def run(self) -> dict:
        processed = failed = 0
        last_status = "none"
        for _ in range(self._batch):
            raw_lease, lease_hash = new_lease()
            claimed = self._rpc("hirelens_claim_integration_sync_job", {
                "p_worker_id": self._worker_id,
                "p_lease_token_hash": lease_hash,
            })
            last_status = str(claimed.get("status") or "none")
            if last_status != "processing":
                break
            job_id = str(claimed.get("job_id") or "")
            material = self._rpc("hirelens_integration_sync_material", {
                "p_job_id": job_id,
                "p_lease_token_hash": lease_hash,
            })
            if str(material.get("status") or "") != "ok":
                self._rpc("hirelens_fail_integration_sync_job", {
                    "p_job_id": job_id,
                    "p_lease_token_hash": lease_hash,
                    "p_error_code": str(material.get("error_code")
                                        or "SYNC_NOT_ALLOWED")[:64],
                })
                failed += 1
                continue
            try:
                # المادة السرية تمر للمنفذ ولا تلمس أي حالة أو سجل.
                outcome = self._executor(
                    organization_id=str(material.get("organization_id") or ""),
                    integration_id=str(material.get("integration_id") or ""),
                    provider_email=str(material.get("provider_email") or ""),
                    historical_import_days=int(
                        material.get("historical_import_days") or 30),
                    inbox_label=str(material.get("inbox_label") or "INBOX"),
                    attachment_policy=str(
                        material.get("attachment_policy") or "pdf_docx"),
                    secret_material=str(material.get("secret_material") or ""),
                )
                if not isinstance(outcome, dict) or not outcome.get("ok"):
                    raise WorkerRuntimeError(
                        str((outcome or {}).get("error_code")
                            or "SYNC_EXECUTOR_FAILED"))
                self._rpc("hirelens_complete_integration_sync_job", {
                    "p_job_id": job_id,
                    "p_lease_token_hash": lease_hash,
                })
                processed += 1
            except WorkerRuntimeError as exc:
                self._rpc("hirelens_fail_integration_sync_job", {
                    "p_job_id": job_id,
                    "p_lease_token_hash": lease_hash,
                    "p_error_code": exc.error_code[:64],
                })
                failed += 1
            except Exception:
                self._rpc("hirelens_fail_integration_sync_job", {
                    "p_job_id": job_id,
                    "p_lease_token_hash": lease_hash,
                    "p_error_code": "SYNC_EXECUTOR_FAILED",
                })
                failed += 1
        return {"processed": processed, "failed": failed,
                "last_status": last_status}


def gmail_bootstrap_executor(*, organization_id: str, integration_id: str,
                             provider_email: str,
                             historical_import_days: int,
                             inbox_label: str = "INBOX",
                             attachment_policy: str = "pdf_docx",
                             secret_material: str,
                             transport: Any = None,
                             client_id: str | None = None,
                             client_secret: str | None = None) -> dict:
    """Real initial-sync executor: token refresh + safe attachment inventory.

    Returns counters only. The refresh/access tokens never leave this frame.
    Full CV pull/parse remains the multi-tenant pipeline's job and consumes
    the same claim contracts (documented in ONBOARDING-SETUP-GUIDE.md).
    """
    resolved_id = str(client_id if client_id is not None
                      else getattr(config, "GOOGLE_OAUTH_CLIENT_ID", "")).strip()
    resolved_secret = str(client_secret if client_secret is not None
                          else getattr(config, "GOOGLE_OAUTH_CLIENT_SECRET",
                                       "")).strip()
    if not resolved_id or not resolved_secret:
        return {"ok": False, "error_code": "GOOGLE_OAUTH_CONFIG_REQUIRED"}
    if len(str(secret_material or "")) < 20:
        return {"ok": False, "error_code": "OAUTH_REFRESH_TOKEN_INVALID"}

    def _post(url: str, data: dict, headers: dict) -> Any:
        if transport is not None:
            return transport(method="POST", url=url, data=data,
                             headers=headers, timeout=15.0)
        return httpx.post(url, data=data, headers=headers, timeout=15.0)

    def _get(url: str, headers: dict) -> Any:
        if transport is not None:
            return transport(method="GET", url=url, data=None,
                             headers=headers, timeout=15.0)
        return httpx.get(url, headers=headers, timeout=15.0)

    try:
        token_response = _post(
            "https://oauth2.googleapis.com/token",
            {
                "refresh_token": secret_material,
                "client_id": resolved_id,
                "client_secret": resolved_secret,
                "grant_type": "refresh_token",
            },
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
    except Exception:
        return {"ok": False, "error_code": "OAUTH_PROVIDER_UNREACHABLE"}
    if int(getattr(token_response, "status_code", 0)) != 200:
        return {"ok": False, "error_code": "OAUTH_REFRESH_FAILED"}
    try:
        access_token = str(token_response.json().get("access_token") or "")
    except Exception:
        access_token = ""
    if len(access_token) < 20:
        return {"ok": False, "error_code": "OAUTH_REFRESH_FAILED"}

    try:
        days = int(historical_import_days)
    except (TypeError, ValueError):
        return {"ok": False, "error_code": "SYNC_PREFERENCES_INVALID"}
    label = re.sub(r"\s+", " ", str(inbox_label or "INBOX")).strip()
    policy = str(attachment_policy or "pdf_docx").strip().lower()
    if days not in {7, 30, 90} or not 1 <= len(label) <= 80:
        return {"ok": False, "error_code": "SYNC_PREFERENCES_INVALID"}
    if policy not in {"all", "pdf_docx"}:
        return {"ok": False, "error_code": "SYNC_PREFERENCES_INVALID"}
    query_parts = ["has:attachment", f"newer_than:{days}d"]
    query_parts.append("in:inbox" if label.upper() == "INBOX"
                       else f'label:"{label}"')
    if policy == "pdf_docx":
        query_parts.append("{filename:pdf filename:docx}")
    query = quote(" ".join(query_parts), safe="")
    try:
        inventory = _get(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages"
            f"?q={query}&maxResults=500",
            {"Authorization": f"Bearer {access_token}",
             "Accept": "application/json"},
        )
    except Exception:
        return {"ok": False, "error_code": "GMAIL_INVENTORY_FAILED"}
    if int(getattr(inventory, "status_code", 0)) != 200:
        return {"ok": False, "error_code": "GMAIL_INVENTORY_FAILED"}
    try:
        estimate = int(inventory.json().get("resultSizeEstimate") or 0)
    except Exception:
        estimate = 0
    return {"ok": True, "messages_found": max(0, estimate)}


class Reconciler:
    """Runs the idempotent SQL self-healing RPC (migrations/008)."""

    def __init__(self, service_client: Any):
        self._client = service_client

    def run(self) -> dict:
        try:
            response = self._client.rpc(
                "hirelens_reconcile_onboarding_jobs", {}).execute()
        except Exception:
            raise WorkerRuntimeError("RECONCILE_RPC_FAILED") from None
        data = getattr(response, "data", None)
        if not isinstance(data, dict) or data.get("status") != "ok":
            raise WorkerRuntimeError("RECONCILE_RESPONSE_INVALID")
        return {
            "prepared_missing_jobs": int(data.get("prepared_missing_jobs") or 0),
            "released_provisioning_jobs":
                int(data.get("released_provisioning_jobs") or 0),
            "released_notifications":
                int(data.get("released_notifications") or 0),
            "released_sync_jobs": int(data.get("released_sync_jobs") or 0),
        }


class OnboardingWorkerRuntime:
    """One full automation cycle: reconcile → provision → notify → sync."""

    def __init__(self, *, service_client: Any,
                 invoker: EdgeWorkerInvoker,
                 sync_executor: Callable[..., dict] = gmail_bootstrap_executor,
                 worker_id: str | None = None):
        worker = worker_id or new_worker_id()
        self.reconciler = Reconciler(service_client)
        self.provisioning = ProvisioningDispatcher(invoker)
        self.notifications = NotificationDispatcher(invoker)
        self.sync = SyncDispatcher(service_client, sync_executor,
                                   worker_id=worker)

    def run_cycle(self) -> dict:
        summary: dict[str, Any] = {"started_at":
                                   datetime.now(timezone.utc).isoformat()}
        try:
            summary["reconcile"] = self.reconciler.run()
        except WorkerRuntimeError as exc:
            summary["reconcile"] = {"error_code": exc.error_code}
        summary["provisioning"] = self.provisioning.run()
        summary["notifications"] = self.notifications.run()
        summary["sync"] = self.sync.run()
        return summary


def run_forever(runtime: OnboardingWorkerRuntime, *,
                interval_seconds: int, on_summary: Callable[[dict], None],
                should_stop: Callable[[], bool] = lambda: False,
                sleeper: Callable[[float], None] = time.sleep) -> int:
    """Simple resilient loop for the CLI runner; returns completed cycles."""
    cycles = 0
    interval = max(15, int(interval_seconds))
    while not should_stop():
        summary = runtime.run_cycle()
        cycles += 1
        try:
            on_summary(summary)
        except Exception:
            pass  # الطباعة تشخيصية؛ لا توقف الأتمتة
        if should_stop():
            break
        sleeper(interval)
    return cycles


__all__ = [
    "WorkerRuntimeError", "EdgeWorkerInvoker", "ProvisioningDispatcher",
    "NotificationDispatcher", "SyncDispatcher", "Reconciler",
    "OnboardingWorkerRuntime", "gmail_bootstrap_executor", "run_forever",
    "new_worker_id", "new_lease", "lease_expired",
    "PROVISION_DRAIN_LIMIT", "NOTIFICATION_BATCH", "SYNC_BATCH",
    "STALE_LOCK_MINUTES",
]
