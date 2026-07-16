"""Trusted-worker Supabase repository with mandatory tenant scope.

This module is for background workers only.  It uses the service-role key, so
RLS cannot protect a forgotten filter.  The immutable repository context and
query wrappers therefore inject ``organization_id`` into every tenant read,
write and delete.  Constructing a repository without a valid organization
fails before a Supabase client is created.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from supabase import create_client

import config
import matcher
import resume_preview
import safe_log


TENANT_TABLES = frozenset({
    "candidates", "resumes", "jobs", "job_requirements",
    "candidate_job_matches", "email_logs", "processing_logs", "tags",
    "candidate_tags", "candidate_status_history",
})
_COMPLETED_EMAIL_STATUSES = frozenset({
    "processed", "skipped", "duplicate", "no_attachment", "unsupported_format",
})


class ServiceStorageError(RuntimeError):
    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def require_organization_id(value: Any) -> str:
    try:
        parsed = UUID(str(value or "").strip())
    except (AttributeError, TypeError, ValueError):
        raise ServiceStorageError("TENANT_CONTEXT_REQUIRED") from None
    if not parsed.int:
        raise ServiceStorageError("TENANT_CONTEXT_REQUIRED")
    return str(parsed)


def _optional_uuid(value: Any, *, error_code: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        parsed = UUID(str(value).strip())
    except (AttributeError, TypeError, ValueError):
        raise ServiceStorageError(error_code) from None
    if not parsed.int:
        raise ServiceStorageError(error_code)
    return str(parsed)


def _tenant_secret_reference(value: Any, organization_id: str) -> str:
    reference = str(value or "").strip()
    if (not 16 <= len(reference) <= 512
            or any(character.isspace() for character in reference)
            or not reference.startswith(
                f"tenant-secret://{organization_id}/")):
        raise ServiceStorageError("GMAIL_SECRET_REFERENCE_SCOPE_INVALID")
    return reference


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def email_status_is_complete(status: str | None) -> bool:
    return status in _COMPLETED_EMAIL_STATUSES


def _inject(payload: Any, organization_id: str) -> Any:
    def one(row: Any) -> dict:
        if not isinstance(row, dict):
            raise ServiceStorageError("TENANT_PAYLOAD_INVALID")
        supplied = row.get("organization_id")
        if supplied is not None and str(supplied) != organization_id:
            raise ServiceStorageError("CROSS_TENANT_PAYLOAD_REJECTED")
        return {**row, "organization_id": organization_id}
    if isinstance(payload, (list, tuple)):
        return [one(row) for row in payload]
    return one(payload)


class _Query:
    def __init__(self, query: Any, organization_id: str, scope: bool):
        self._query = query
        self._organization_id = organization_id
        self._scope = scope

    def eq(self, column: str, value: Any):
        if column == "organization_id" and str(value) != self._organization_id:
            raise ServiceStorageError("CROSS_TENANT_QUERY_REJECTED")
        self._query = self._query.eq(column, value)
        return self

    def execute(self):
        if self._scope:
            self._query = self._query.eq("organization_id", self._organization_id)
            self._scope = False
        try:
            return self._query.execute()
        except ServiceStorageError:
            raise
        except Exception:
            raise ServiceStorageError("SERVICE_TENANT_QUERY_FAILED") from None

    def __getattr__(self, name: str):
        attribute = getattr(self._query, name)
        if not callable(attribute):
            return attribute
        def delegated(*args: Any, **kwargs: Any):
            result = attribute(*args, **kwargs)
            if result is not None:
                self._query = result
            return self
        return delegated


class _Table:
    def __init__(self, table: Any, organization_id: str):
        self._table = table
        self._organization_id = organization_id

    def select(self, *args: Any, **kwargs: Any) -> _Query:
        return _Query(self._table.select(*args, **kwargs), self._organization_id, True)

    def update(self, payload: dict, *args: Any, **kwargs: Any) -> _Query:
        safe = _inject(payload, self._organization_id)
        safe.pop("organization_id", None)
        return _Query(self._table.update(safe, *args, **kwargs), self._organization_id, True)

    def delete(self, *args: Any, **kwargs: Any) -> _Query:
        return _Query(self._table.delete(*args, **kwargs), self._organization_id, True)

    def insert(self, payload: Any, *args: Any, **kwargs: Any) -> _Query:
        return _Query(
            self._table.insert(_inject(payload, self._organization_id), *args, **kwargs),
            self._organization_id, False)

    def upsert(self, payload: Any, *args: Any, **kwargs: Any) -> _Query:
        return _Query(
            self._table.upsert(_inject(payload, self._organization_id), *args, **kwargs),
            self._organization_id, False)


def _extract_email(sender: str) -> str:
    match = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", sender or "")
    return match.group(0).lower() if match else (sender or "")


def _safe_filename(value: str) -> str:
    name = PurePosixPath(str(value or "").replace("\\", "/")).name
    safe = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._\-]", "_", name))
    return safe[:180] or "resume.bin"


class ServiceStorage:
    """Immutable tenant boundary for one trusted worker operation/cycle."""

    def __init__(self, organization_id: Any, *, integration_id: Any = None,
                 client_factory: Any = None):
        # Validate before reading a secret or invoking the factory (fail closed).
        self._organization_id = require_organization_id(organization_id)
        self._integration_id = _optional_uuid(
            integration_id, error_code="INTEGRATION_ID_INVALID")
        if not config.SUPABASE_URL or not config.SUPABASE_SERVICE_KEY:
            raise ServiceStorageError("SERVICE_STORAGE_CONFIG_REQUIRED")
        try:
            factory = client_factory or create_client
            self._client = factory(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)
        except Exception:
            raise ServiceStorageError("SERVICE_CLIENT_CREATE_FAILED") from None

    @property
    def organization_id(self) -> str:
        """Read-only tenant scope; callers cannot retarget a service repository."""
        return self._organization_id

    @property
    def integration_id(self) -> str | None:
        return self._integration_id

    def table(self, name: str) -> _Table:
        if name not in TENANT_TABLES:
            raise ServiceStorageError("UNSCOPED_TABLE_REJECTED")
        return _Table(self._client.table(name), self.organization_id)

    def gmail_integration(self) -> dict:
        """Resolve one explicitly supplied mailbox mapping; never enumerate tenants."""
        if self.integration_id is None:
            raise ServiceStorageError("GMAIL_INTEGRATION_MAPPING_REQUIRED")
        try:
            rows = (self._client.table("organization_integrations")
                    .select("id,organization_id,provider,external_account_id,secret_reference,configuration,is_active")
                    .eq("organization_id", self.organization_id)
                    .eq("id", self.integration_id)
                    .eq("provider", "gmail")
                    .eq("is_active", True).limit(1).execute().data)
        except Exception:
            raise ServiceStorageError("GMAIL_INTEGRATION_LOOKUP_FAILED") from None
        if not rows:
            raise ServiceStorageError("GMAIL_INTEGRATION_MAPPING_REQUIRED")
        row = rows[0]
        if row.get("organization_id") != self.organization_id:
            raise ServiceStorageError("GMAIL_INTEGRATION_MAPPING_REQUIRED")
        if row.get("secret_reference"):
            row["secret_reference"] = _tenant_secret_reference(
                row["secret_reference"], self.organization_id)
        elif config.APP_ENV == "production":
            raise ServiceStorageError("GMAIL_SECRET_REFERENCE_REQUIRED")
        return row

    def email_processing_status(self, gmail_message_id: str) -> str | None:
        if self.integration_id is None:
            raise ServiceStorageError("GMAIL_INTEGRATION_MAPPING_REQUIRED")
        rows = self.table("email_logs").select("processing_status").eq(
            "integration_id", self.integration_id).eq(
                "gmail_message_id", gmail_message_id).limit(1).execute().data
        return rows[0].get("processing_status") if rows else None

    def email_already_processed(self, gmail_message_id: str) -> bool:
        return email_status_is_complete(self.email_processing_status(gmail_message_id))

    def log_email(self, gmail_message_id: str, sender: str, subject: str,
                  received_at_ms: int, attachments_count: int) -> str:
        if self.integration_id is None:
            raise ServiceStorageError("GMAIL_INTEGRATION_MAPPING_REQUIRED")
        received = datetime.fromtimestamp(
            received_at_ms / 1000, tz=timezone.utc).isoformat()
        payload = {
            "gmail_message_id": gmail_message_id,
            "integration_id": self.integration_id,
            "sender_email": safe_log.mask_email(_extract_email(sender)),
            "subject": safe_log.mask_subject(subject),
            "received_at": received,
            "attachments_count": attachments_count,
        }
        rows = self.table("email_logs").upsert(
            payload,
            on_conflict="organization_id,integration_id,gmail_message_id",
        ).execute().data
        if not rows:
            raise ServiceStorageError("EMAIL_LOG_WRITE_FAILED")
        return str(rows[0]["id"])

    def set_email_status(self, email_log_id: str, status: str,
                         failure_reason: str | None = None) -> None:
        safe_status = str(status or "")
        if safe_status not in {
            "pending", "processed", "failed", "skipped", "no_attachment",
            "duplicate", "unsupported_format",
        }:
            raise ServiceStorageError("EMAIL_STATUS_INVALID")
        rows = self.table("email_logs").update({
            "processing_status": safe_status,
            "failure_reason": safe_log.processing_error_code(failure_reason),
            "processed_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", email_log_id).execute().data
        if not rows:
            raise ServiceStorageError("EMAIL_LOG_NOT_FOUND")

    def log_step(self, email_log_id: str, step: str, status: str,
                 error: str | None = None, duration_ms: int | None = None,
                 resume_id: str | None = None) -> None:
        allowed_steps = {
            "download", "extract", "ocr", "ai_parse", "validate", "dedupe",
            "match", "store", "cv_filter", "file_security",
        }
        if step not in allowed_steps or status not in {"success", "failed", "skipped"}:
            raise ServiceStorageError("PROCESSING_LOG_VALUE_INVALID")
        try:
            self.table("processing_logs").insert({
                "email_log_id": email_log_id,
                "resume_id": resume_id,
                "step": step,
                "status": status,
                "error_message": safe_log.processing_error_code(error),
                "duration_ms": duration_ms,
            }).execute()
        except ServiceStorageError:
            # Diagnostics must not strand a real processing operation.
            return

    def resume_exists(self, fhash: str) -> bool:
        return bool(self.table("resumes").select("id").eq(
            "file_hash", fhash).limit(1).execute().data)

    def resume_by_hash(self, fhash: str) -> dict | None:
        rows = self.table("resumes").select(
            "id,candidate_id,is_latest").eq("file_hash", fhash).limit(1).execute().data
        return rows[0] if rows else None

    def find_candidate(self, email: str | None, phone: str | None) -> dict | None:
        if email:
            rows = self.table("candidates").select("*").ilike(
                "email", str(email).strip()).limit(1).execute().data
            if rows:
                return rows[0]
        if phone:
            rows = self.table("candidates").select("*").eq(
                "phone", phone).limit(1).execute().data
            if rows:
                return rows[0]
        return None

    def upsert_candidate(self, data: dict) -> tuple[str, bool]:
        existing = self.find_candidate(data.get("email"), data.get("phone"))
        if existing:
            payload = {k: v for k, v in data.items() if v not in (None, [], "")}
            payload.pop("current_status", None)
            rows = self.table("candidates").update(payload).eq(
                "id", existing["id"]).execute().data
            if not rows:
                raise ServiceStorageError("CANDIDATE_UPDATE_FAILED")
            return str(existing["id"]), False
        rows = self.table("candidates").insert(data).execute().data
        if not rows:
            raise ServiceStorageError("CANDIDATE_INSERT_FAILED")
        return str(rows[0]["id"]), True

    def save_resume(self, *, candidate_id: str, file_name: str,
                    file_data: bytes, fhash: str, raw_text: str,
                    extracted_json: dict, email_log_id: str | None,
                    ocr_used: bool, specialization: str | None = None) -> str:
        candidate_id = require_organization_id(candidate_id)
        if not self.table("candidates").select("id").eq(
                "id", candidate_id).limit(1).execute().data:
            raise ServiceStorageError("CANDIDATE_NOT_FOUND")
        safe_name = _safe_filename(file_name)
        path = f"{self.organization_id}/{candidate_id}/{fhash}_{safe_name}"
        ext = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
        content_type = {
            "pdf": "application/pdf",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }.get(ext, "application/octet-stream")
        bucket = self._client.storage.from_(config.SUPABASE_STORAGE_BUCKET)
        uploaded_original = False
        inserted_resume_id: str | None = None
        try:
            bucket.upload(path, file_data, {
                "content-type": content_type, "upsert": "false"})
            uploaded_original = True
            rows = self.table("resumes").insert({
                "candidate_id": candidate_id,
                "file_url": path,
                "file_name": file_name,
                "file_type": ext,
                "file_hash": fhash,
                "raw_text": str(raw_text or "")[:100000],
                "extracted_json": extracted_json,
                "source_email_id": email_log_id,
                "is_latest": True,
                "ocr_used": bool(ocr_used),
            }).execute().data
            if not rows:
                raise ServiceStorageError("RESUME_INSERT_FAILED")
            resume_id = str(rows[0]["id"])
            inserted_resume_id = resume_id
            self.table("resumes").update({"is_latest": False}).eq(
                "candidate_id", candidate_id).neq("id", resume_id).execute()
            if ext == "pdf":
                preview_paths: list[str] = []
                try:
                    for page_number, image in enumerate(
                            resume_preview.pdf_preview_pages(file_data), start=1):
                        preview_path = (
                            f"{self.organization_id}/{candidate_id}/previews/"
                            f"{resume_id}/page_{page_number}.png")
                        bucket.upload(preview_path, image, {
                            "content-type": "image/png", "upsert": "false"})
                        preview_paths.append(preview_path)
                    self.table("resumes").update({
                        "preview_paths": preview_paths,
                    }).eq("id", resume_id).execute()
                except Exception:
                    if preview_paths:
                        try:
                            bucket.remove(preview_paths)
                        except Exception:
                            pass
            return resume_id
        except Exception as exc:
            if inserted_resume_id:
                try:
                    self.table("resumes").delete().eq(
                        "id", inserted_resume_id).execute()
                except Exception:
                    pass
            if uploaded_original:
                try:
                    bucket.remove([path])
                except Exception:
                    pass
            if isinstance(exc, ServiceStorageError):
                raise
            raise ServiceStorageError("RESUME_SAVE_FAILED") from None

    def open_jobs(self) -> list[dict]:
        return self.table("jobs").select("*").eq("status", "open").execute().data

    def job_requirements(self, job_id: str) -> list[dict]:
        return self.table("job_requirements").select("*").eq(
            "job_id", require_organization_id(job_id)).execute().data

    def save_match(self, candidate_id: str, job_id: str,
                   resume_id: str | None, match: dict) -> None:
        self.table("candidate_job_matches").upsert({
            "candidate_id": require_organization_id(candidate_id),
            "job_id": require_organization_id(job_id),
            "resume_id": (_optional_uuid(resume_id, error_code="RESUME_ID_INVALID")
                          if resume_id else None),
            "total_score": match["total_score"],
            "score_breakdown": match["score_breakdown"],
            "match_reasons": match["match_reasons"],
            "exclusion_reasons": match["exclusion_reasons"],
            "hard_filter_failed": match["hard_filter_failed"],
            "explanation_ar": match["explanation_ar"],
            "computed_at": datetime.now(timezone.utc).isoformat(),
        }, on_conflict="organization_id,candidate_id,job_id").execute()

    def ensure_matches_for_existing_resume(self, candidate_id: str,
                                           resume_id: str) -> dict:
        candidate_id = require_organization_id(candidate_id)
        resume_id = require_organization_id(resume_id)
        candidates = self.table("candidates").select("*").eq(
            "id", candidate_id).limit(1).execute().data
        resumes = self.table("resumes").select("id,raw_text,is_latest").eq(
            "id", resume_id).eq("candidate_id", candidate_id).limit(1).execute().data
        if not candidates or not resumes:
            raise ServiceStorageError("MATCH_RECOVERY_NOT_FOUND")
        if not resumes[0].get("is_latest"):
            return {"created": 0, "strong": []}
        existing = self.table("candidate_job_matches").select(
            "job_id,resume_id").eq("candidate_id", candidate_id).execute().data
        current = {row["job_id"] for row in existing if row.get("resume_id") == resume_id}
        jobs = [job for job in self.open_jobs() if job["id"] not in current]
        candidate = dict(candidates[0])
        candidate["raw_text"] = resumes[0].get("raw_text") or ""
        strong: list[dict] = []
        for job in jobs:
            computed = matcher.compute_match(
                candidate, job, self.job_requirements(job["id"]))
            self.save_match(candidate_id, job["id"], resume_id, computed)
            if (computed["total_score"] >= config.STRONG_MATCH_THRESHOLD
                    and not computed["hard_filter_failed"]):
                strong.append({
                    "job_title": job["job_title"],
                    "score": computed["total_score"],
                    "name": candidate["full_name"],
                })
        return {"created": len(jobs), "strong": strong}


def service_repository(organization_id: Any, *, integration_id: Any = None,
                       client_factory: Any = None) -> ServiceStorage:
    return ServiceStorage(
        organization_id, integration_id=integration_id,
        client_factory=client_factory)


__all__ = [
    "ServiceStorage", "ServiceStorageError", "service_repository",
    "require_organization_id", "email_status_is_complete", "file_hash",
]
