"""User-scoped Supabase repository for the HireLens Dashboard.

Every instance owns a fresh public-key client bound to one Auth session and one
freshly validated :class:`tenant_context.TenantContext`.  It never reads the
service-role key, never caches a client, and applies ``organization_id`` to all
tenant-table operations in addition to database RLS.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from supabase import ClientOptions, create_client

import config
import job_validation
import matcher
import rbac
import runtime_security
import tenant_context


TENANT_TABLES = frozenset({
    "candidates", "resumes", "jobs", "job_requirements",
    "candidate_job_matches", "email_logs", "processing_logs", "tags",
    "candidate_tags", "candidate_status_history",
})
ORIGINAL_FILE_ROLES = frozenset({rbac.OWNER, rbac.ADMIN, rbac.RECRUITER})


class UserStorageError(RuntimeError):
    """Safe, non-sensitive repository error."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _uuid(value: Any, *, error_code: str = "TENANT_ID_INVALID") -> str:
    try:
        parsed = UUID(str(value or "").strip())
    except (AttributeError, TypeError, ValueError):
        raise UserStorageError(error_code) from None
    if not parsed.int:
        raise UserStorageError(error_code)
    return str(parsed)


def _public_key() -> str:
    value = (str(config.SUPABASE_PUBLISHABLE_KEY or "").strip()
             or str(config.SUPABASE_ANON_KEY or "").strip())
    if not value:
        raise UserStorageError("SUPABASE_PUBLIC_KEY_REQUIRED")
    key_class = runtime_security.classify_supabase_client_key(value)
    if key_class == runtime_security.PRIVILEGED_KEY:
        raise UserStorageError("SUPABASE_PUBLIC_KEY_PRIVILEGED")
    if (str(getattr(config, "APP_ENV", "development")).strip().lower() == "production"
            and key_class != runtime_security.PUBLIC_KEY):
        raise UserStorageError("SUPABASE_PUBLIC_KEY_UNRECOGNIZED")
    return value


def create_user_client(state: Any, *, client_factory: Any = None) -> Any:
    """Create and bind a new public client; tokens are never returned or logged."""
    expected_user_id = _uuid(
        state.get("auth_user_id"), error_code="AUTH_USER_ID_INVALID")
    access_token = str(state.get("access_token") or "")
    refresh_token = str(state.get("refresh_token") or "")
    if (state.get("authenticated") is not True
            or state.get("auth_session_provider") != "supabase"
            or not access_token or not refresh_token):
        raise UserStorageError("AUTH_SESSION_REQUIRED")
    if str(getattr(config, "APP_ENV", "development")).lower() == "production":
        if state.get("auth_aal") != "aal2" or state.get("mfa_verified") is not True:
            raise UserStorageError("AAL2_REQUIRED")

    try:
        if client_factory is None:
            options = ClientOptions(auto_refresh_token=False, persist_session=False)
            client = create_client(config.SUPABASE_URL, _public_key(), options=options)
        else:
            client = client_factory(config.SUPABASE_URL, _public_key())
        response = client.auth.set_session(access_token, refresh_token)
        session = _read(response, "session") or response
        user = _read(response, "user") or _read(session, "user")
        rebound_user_id = _uuid(
            _read(user, "id"), error_code="AUTH_SESSION_USER_MISMATCH")
        if rebound_user_id != expected_user_id:
            raise UserStorageError("AUTH_SESSION_USER_MISMATCH")

        # set_session may rotate an expired token pair. Keep it only in this user's state.
        new_access = _read(session, "access_token")
        new_refresh = _read(session, "refresh_token")
        if new_access and new_refresh:
            state["access_token"] = str(new_access)
            state["refresh_token"] = str(new_refresh)
        return client
    except UserStorageError:
        raise
    except Exception:
        raise UserStorageError("USER_CLIENT_BIND_FAILED") from None


def _inject_organization(payload: Any, organization_id: str) -> Any:
    def one(row: Any) -> dict:
        if not isinstance(row, dict):
            raise UserStorageError("TENANT_PAYLOAD_INVALID")
        supplied = row.get("organization_id")
        if supplied is not None and str(supplied) != organization_id:
            raise UserStorageError("CROSS_TENANT_PAYLOAD_REJECTED")
        return {**row, "organization_id": organization_id}

    if isinstance(payload, (list, tuple)):
        return [one(row) for row in payload]
    return one(payload)


class _TenantQuery:
    def __init__(self, query: Any, *, organization_id: str,
                 scope_on_execute: bool):
        self._query = query
        self._organization_id = organization_id
        self._scope_on_execute = scope_on_execute
        self._executed = False

    def eq(self, column: str, value: Any):
        if column == "organization_id" and str(value) != self._organization_id:
            raise UserStorageError("CROSS_TENANT_QUERY_REJECTED")
        self._query = self._query.eq(column, value)
        return self

    def execute(self):
        if self._executed:
            raise UserStorageError("QUERY_ALREADY_EXECUTED")
        self._executed = True
        if self._scope_on_execute:
            self._query = self._query.eq("organization_id", self._organization_id)
        try:
            return self._query.execute()
        except UserStorageError:
            raise
        except Exception:
            raise UserStorageError("TENANT_QUERY_FAILED") from None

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


class _TenantTable:
    def __init__(self, table: Any, *, organization_id: str,
                 role: str, table_name: str):
        self._table = table
        self._organization_id = organization_id
        self._role = rbac.normalize_role(role)
        self._table_name = table_name

    def _require_write(self, *, delete: bool = False) -> None:
        if self._table_name in {
            "email_logs", "processing_logs", "candidate_status_history",
        }:
            raise UserStorageError("AUDIT_LOG_WRITE_FORBIDDEN")
        allowed = ({rbac.OWNER, rbac.ADMIN, rbac.RECRUITER}
                   if not delete or self._table_name == "job_requirements"
                   else {rbac.OWNER, rbac.ADMIN})
        if self._role not in allowed:
            raise UserStorageError("TENANT_WRITE_FORBIDDEN")

    def select(self, *args: Any, **kwargs: Any) -> _TenantQuery:
        if self._table_name == "resumes" and self._role == rbac.VIEWER:
            # Viewer resume metadata comes only from the allowlisted RPC below;
            # this prevents an accidental raw_text/extracted_json REST query even
            # before the database RLS policy is reached.
            raise UserStorageError("RESUME_PRIVATE_READ_FORBIDDEN")
        return _TenantQuery(
            self._table.select(*args, **kwargs),
            organization_id=self._organization_id,
            scope_on_execute=True,
        )

    def update(self, payload: dict, *args: Any, **kwargs: Any) -> _TenantQuery:
        self._require_write()
        safe = _inject_organization(payload, self._organization_id)
        # organization_id is immutable and need not be sent in an UPDATE.
        safe.pop("organization_id", None)
        return _TenantQuery(
            self._table.update(safe, *args, **kwargs),
            organization_id=self._organization_id,
            scope_on_execute=True,
        )

    def delete(self, *args: Any, **kwargs: Any) -> _TenantQuery:
        self._require_write(delete=True)
        return _TenantQuery(
            self._table.delete(*args, **kwargs),
            organization_id=self._organization_id,
            scope_on_execute=True,
        )

    def insert(self, payload: Any, *args: Any, **kwargs: Any) -> _TenantQuery:
        self._require_write()
        safe = _inject_organization(payload, self._organization_id)
        return _TenantQuery(
            self._table.insert(safe, *args, **kwargs),
            organization_id=self._organization_id,
            scope_on_execute=False,
        )

    def upsert(self, payload: Any, *args: Any, **kwargs: Any) -> _TenantQuery:
        self._require_write()
        safe = _inject_organization(payload, self._organization_id)
        return _TenantQuery(
            self._table.upsert(safe, *args, **kwargs),
            organization_id=self._organization_id,
            scope_on_execute=False,
        )


def _safe_object_path(path: Any, organization_id: str) -> str:
    value = str(path or "").replace("\\", "/").strip()
    candidate = PurePosixPath(value)
    parts = candidate.parts
    if (not value or candidate.is_absolute() or ".." in parts or "." in parts
            or len(parts) < 3 or parts[0] != organization_id):
        raise UserStorageError("STORAGE_PATH_REJECTED")
    _uuid(parts[1], error_code="STORAGE_CANDIDATE_PATH_INVALID")
    return candidate.as_posix()


def _safe_filename(value: str) -> str:
    name = PurePosixPath(str(value or "").replace("\\", "/")).name
    safe = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._\-]", "_", name))
    return safe[:180] or "resume.bin"


class UserStorage:
    """One user session + one organization; safe to keep only for one rerun."""

    def __init__(self, client: Any, context: tenant_context.TenantContext):
        self._client = client
        self.context = context
        self.organization_id = _uuid(context.organization_id)

    @classmethod
    def from_state(cls, state: Any, *, client_factory: Any = None) -> "UserStorage":
        client = create_user_client(state, client_factory=client_factory)
        context = tenant_context.require_tenant_context(state)
        if context.user_id != _uuid(state.get("auth_user_id")):
            raise UserStorageError("TENANT_USER_MISMATCH")
        return cls(client, context)

    def table(self, name: str) -> _TenantTable:
        if name not in TENANT_TABLES:
            raise UserStorageError("UNSCOPED_TABLE_REJECTED")
        return _TenantTable(
            self._client.table(name), organization_id=self.organization_id,
            role=self.context.role, table_name=name)

    def list_members(self) -> list[dict]:
        try:
            response = (self._client.table("organization_members")
                        .select("organization_id,user_id,role,is_active,created_at")
                        .eq("organization_id", self.organization_id).execute())
            return list(response.data or [])
        except Exception:
            raise UserStorageError("ORGANIZATION_MEMBERS_LOAD_FAILED") from None

    def update_member(self, user_id: str, *, role: str,
                      is_active: bool) -> dict:
        normalized_role = rbac.normalize_role(role)
        if self.context.role not in {rbac.OWNER, rbac.ADMIN} or normalized_role is None:
            return {"ok": False, "status": "forbidden", "error_code": "MEMBER_UPDATE_FORBIDDEN"}
        if normalized_role == rbac.OWNER and self.context.role != rbac.OWNER:
            return {"ok": False, "status": "forbidden", "error_code": "OWNER_ROLE_REQUIRES_OWNER"}
        try:
            user_id = _uuid(user_id, error_code="MEMBER_USER_ID_INVALID")
            response = (self._client.table("organization_members")
                        .update({"role": normalized_role, "is_active": bool(is_active)})
                        .eq("organization_id", self.organization_id)
                        .eq("user_id", user_id).execute())
            if not response.data:
                return {"ok": False, "status": "not_found", "error_code": "MEMBER_NOT_FOUND"}
            return {"ok": True, "status": "updated"}
        except UserStorageError as exc:
            return {"ok": False, "status": "validation_error", "error_code": exc.error_code}
        except Exception:
            return {"ok": False, "status": "database_error", "error_code": "MEMBER_UPDATE_FAILED"}

    def list_invitations(self) -> list[dict]:
        try:
            response = (self._client.table("organization_invitations")
                        .select("id,email,role,expires_at,accepted_at,created_at")
                        .eq("organization_id", self.organization_id)
                        .order("created_at", desc=True).execute())
            return list(response.data or [])
        except Exception:
            raise UserStorageError("ORGANIZATION_INVITATIONS_LOAD_FAILED") from None

    def list_resume_previews(self, *, candidate_id: str | None = None,
                             latest_only: bool = False) -> list[dict]:
        """Return only Viewer-safe resume metadata and registered preview paths."""
        if candidate_id is not None:
            candidate_id = _uuid(candidate_id, error_code="CANDIDATE_ID_INVALID")
        try:
            response = self._client.rpc("list_tenant_resume_previews", {
                "p_organization_id": self.organization_id,
                "p_candidate_id": candidate_id,
                "p_latest_only": bool(latest_only),
            }).execute()
            safe_rows: list[dict] = []
            for row in list(response.data or []):
                if not isinstance(row, dict):
                    raise UserStorageError("RESUME_PREVIEW_RESPONSE_INVALID")
                row_id = _uuid(
                    row.get("id"), error_code="RESUME_PREVIEW_RESPONSE_INVALID")
                row_candidate_id = _uuid(
                    row.get("candidate_id"), error_code="RESUME_PREVIEW_RESPONSE_INVALID")
                if candidate_id is not None and row_candidate_id != candidate_id:
                    raise UserStorageError("CROSS_TENANT_RESPONSE_REJECTED")
                preview_paths = []
                for path in row.get("preview_paths") or []:
                    safe_path = _safe_object_path(path, self.organization_id)
                    parts = PurePosixPath(safe_path).parts
                    if (len(parts) != 5 or parts[2] != "previews"
                            or parts[1] != row_candidate_id or parts[3] != row_id
                            or not re.fullmatch(r"page_[1-9][0-9]*[.]png", parts[4])):
                        raise UserStorageError("RESUME_PREVIEW_RESPONSE_INVALID")
                    preview_paths.append(safe_path)
                safe_rows.append({
                    "id": row_id,
                    "candidate_id": row_candidate_id,
                    "file_name": str(row.get("file_name") or ""),
                    "file_type": str(row.get("file_type") or ""),
                    "preview_paths": preview_paths,
                    "received_date": row.get("received_date"),
                    "is_latest": bool(row.get("is_latest")),
                })
            return safe_rows
        except UserStorageError:
            raise
        except Exception:
            raise UserStorageError("RESUME_PREVIEW_LOAD_FAILED") from None

    def create_invitation(self, email: str, role: str, *,
                          delivery_callback: Any = None,
                          expires_hours: int = 72) -> dict:
        """Create a hashed invitation and deliver the raw token exactly once.

        A production caller must provide a reviewed Edge Function/email callback.
        Without one, no row is created and no raw token is returned or persisted.
        """
        normalized_email = str(email or "").strip().lower()
        normalized_role = rbac.normalize_role(role)
        if self.context.role not in {rbac.OWNER, rbac.ADMIN}:
            return {"ok": False, "status": "forbidden", "error_code": "INVITATION_FORBIDDEN"}
        if normalized_role not in {rbac.ADMIN, rbac.RECRUITER, rbac.VIEWER}:
            return {"ok": False, "status": "validation_error", "error_code": "INVITATION_ROLE_INVALID"}
        if delivery_callback is None and config.INVITATION_EDGE_FUNCTION:
            def delivery_callback(**delivery):
                response = self._client.functions.invoke(
                    config.INVITATION_EDGE_FUNCTION,
                    invoke_options={"body": {
                        "invitation_id": delivery["invitation_id"],
                        "token": delivery["token"],
                    }},
                )
                return response is not None
        if "@" not in normalized_email or not callable(delivery_callback):
            return {"ok": False, "status": "delivery_not_configured",
                    "error_code": "INVITATION_DELIVERY_REQUIRED"}
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).digest()
        now_value = datetime.now(timezone.utc)
        expiry = now_value.timestamp() + max(1, min(expires_hours, 168)) * 3600
        expires_at = datetime.fromtimestamp(expiry, tz=timezone.utc).isoformat()
        try:
            # An expired, unaccepted row is no longer a live credential. Remove
            # it within this same tenant so the partial unique index does not
            # block issuing a fresh invitation to the same address.
            (self._client.table("organization_invitations").delete()
             .eq("organization_id", self.organization_id)
             .eq("email", normalized_email)
             .is_("accepted_at", "null")
             .lt("expires_at", now_value.isoformat()).execute())
            response = self._client.table("organization_invitations").insert({
                "organization_id": self.organization_id,
                "email": normalized_email,
                "role": normalized_role,
                "token_hash": "\\x" + token_hash.hex(),
                "invited_by": self.context.user_id,
                "expires_at": expires_at,
            }).execute()
            if not response.data:
                raise UserStorageError("INVITATION_CREATE_FAILED")
            invitation_id = str(response.data[0]["id"])
            try:
                delivered = bool(delivery_callback(
                    invitation_id=invitation_id, token=token, email=normalized_email,
                    organization_id=self.organization_id, role=normalized_role,
                    expires_at=expires_at))
            except Exception:
                # Delivery adapters are external trust boundaries. Never expose
                # their exception and never leave a usable pending row when the
                # one-time raw token was not delivered.
                delivered = False
            if not delivered:
                try:
                    (self._client.table("organization_invitations").delete()
                     .eq("organization_id", self.organization_id)
                     .eq("id", invitation_id).execute())
                except Exception:
                    # The hash alone cannot reveal the token; expiry remains a
                    # secondary fail-safe if cleanup itself is unavailable.
                    pass
                return {"ok": False, "status": "delivery_failed",
                        "error_code": "INVITATION_DELIVERY_FAILED"}
            return {"ok": True, "status": "sent", "invitation_id": invitation_id}
        except UserStorageError as exc:
            return {"ok": False, "status": "database_error", "error_code": exc.error_code}
        except Exception:
            return {"ok": False, "status": "database_error", "error_code": "INVITATION_CREATE_FAILED"}

    def accept_invitation(self, token: str) -> dict:
        value = str(token or "").strip()
        if len(value) < 32 or len(value) > 512:
            return {"ok": False, "status": "validation_error", "error_code": "INVITATION_TOKEN_INVALID"}
        try:
            response = self._client.rpc(
                "accept_organization_invitation", {"p_token": value}).execute()
            organization_id = _uuid(
                response.data, error_code="INVITATION_RESPONSE_INVALID")
            return {"ok": True, "status": "accepted",
                    "organization_id": organization_id}
        except UserStorageError as exc:
            return {"ok": False, "status": "invalid", "error_code": exc.error_code}
        except Exception:
            return {"ok": False, "status": "invalid", "error_code": "INVITATION_NOT_AVAILABLE"}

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
            update = {k: v for k, v in data.items() if v not in (None, [], "")}
            update.pop("current_status", None)
            rows = self.table("candidates").update(update).eq(
                "id", existing["id"]).execute().data
            if not rows:
                raise UserStorageError("CANDIDATE_UPDATE_FAILED")
            return str(existing["id"]), False
        rows = self.table("candidates").insert(data).execute().data
        if not rows:
            raise UserStorageError("CANDIDATE_INSERT_FAILED")
        return str(rows[0]["id"]), True

    def save_resume(self, *, candidate_id: str, file_name: str,
                    file_data: bytes, fhash: str, raw_text: str,
                    extracted_json: dict, email_log_id: str | None,
                    ocr_used: bool, specialization: str | None = None) -> str:
        candidate_id = _uuid(candidate_id, error_code="CANDIDATE_ID_INVALID")
        candidates = self.table("candidates").select("id").eq(
            "id", candidate_id).limit(1).execute().data
        if not candidates:
            raise UserStorageError("CANDIDATE_NOT_FOUND")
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
                "content-type": content_type,
                "upsert": "false",
            })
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
                raise UserStorageError("RESUME_INSERT_FAILED")
            resume_id = str(rows[0]["id"])
            inserted_resume_id = resume_id
            self.table("resumes").update({"is_latest": False}).eq(
                "candidate_id", candidate_id).neq("id", resume_id).execute()
            # Preview objects are intentionally not created with an end-user
            # JWT. Only the trusted worker/service path may derive them, which
            # prevents a recruiter from uploading an original disguised as a
            # Viewer-readable preview. Manual uploads remain stored safely and
            # show a "preview not prepared" message until a trusted job derives it.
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
            if isinstance(exc, UserStorageError):
                raise
            raise UserStorageError("RESUME_SAVE_FAILED") from None

    def _authorized_object(self, path: str, *, allow_preview: bool) -> tuple[str, bool]:
        safe_path = _safe_object_path(path, self.organization_id)
        is_preview = len(PurePosixPath(safe_path).parts) >= 4 and (
            PurePosixPath(safe_path).parts[2] == "previews")
        if self.context.role not in ORIGINAL_FILE_ROLES and not (allow_preview and is_preview):
            raise UserStorageError("STORAGE_OBJECT_FORBIDDEN")
        if is_preview and self.context.role == rbac.VIEWER:
            try:
                response = self._client.rpc(
                    "is_registered_resume_preview", {"object_name": safe_path}).execute()
                rows = [True] if response.data is True or response.data == [True] else []
            except Exception:
                raise UserStorageError("STORAGE_OBJECT_NOT_FOUND") from None
        elif is_preview:
            rows = self.table("resumes").select("id,preview_paths").contains(
                "preview_paths", [safe_path]).limit(1).execute().data
        else:
            rows = self.table("resumes").select("id").eq(
                "file_url", safe_path).limit(1).execute().data
        if not rows:
            raise UserStorageError("STORAGE_OBJECT_NOT_FOUND")
        return safe_path, is_preview

    def signed_url(self, path: str, expires_sec: int = 900) -> str:
        safe_path, _ = self._authorized_object(path, allow_preview=False)
        result = self._client.storage.from_(config.SUPABASE_STORAGE_BUCKET).create_signed_url(
            safe_path, max(60, min(int(expires_sec), 900)))
        return result.get("signedURL") or result.get("signedUrl") or ""

    def download_file(self, path: str, *, preview: bool = False) -> bytes:
        safe_path, _ = self._authorized_object(path, allow_preview=preview)
        return self._client.storage.from_(config.SUPABASE_STORAGE_BUCKET).download(safe_path)

    def open_jobs(self) -> list[dict]:
        return self.table("jobs").select("*").eq("status", "open").execute().data

    def job_requirements(self, job_id: str) -> list[dict]:
        return self.table("job_requirements").select("*").eq(
            "job_id", _uuid(job_id, error_code="JOB_ID_INVALID")).execute().data

    def save_match(self, candidate_id: str, job_id: str,
                   resume_id: str | None, match: dict) -> None:
        payload = {
            "candidate_id": _uuid(candidate_id, error_code="CANDIDATE_ID_INVALID"),
            "job_id": _uuid(job_id, error_code="JOB_ID_INVALID"),
            "resume_id": (_uuid(resume_id, error_code="RESUME_ID_INVALID")
                          if resume_id else None),
            "total_score": match["total_score"],
            "score_breakdown": match["score_breakdown"],
            "match_reasons": match["match_reasons"],
            "exclusion_reasons": match["exclusion_reasons"],
            "hard_filter_failed": match["hard_filter_failed"],
            "explanation_ar": match["explanation_ar"],
            "computed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.table("candidate_job_matches").upsert(
            payload,
            on_conflict="organization_id,candidate_id,job_id",
        ).execute()

    def create_job_with_requirements(self, job: dict,
                                     requirements: list[dict]) -> dict:
        """Create both resources atomically through the user-scoped RPC."""
        if self.context.role not in {rbac.OWNER, rbac.ADMIN, rbac.RECRUITER}:
            return {"ok": False, "status": "forbidden",
                    "error_code": "JOB_CREATE_FORBIDDEN"}
        columns = job_validation.validate_job_update_columns(job)
        validation = job_validation.validate_job_update({
            "job": job, "requirements": requirements, "unknown_fields": (),
        })
        requirement_validation = job_validation.validate_job_requirements(requirements)
        if not columns["ok"] or not validation["ok"] or not requirement_validation["ok"]:
            return {"ok": False, "status": "validation_error",
                    "error_code": "JOB_CREATE_VALIDATION_ERROR"}
        safe_requirements = [{
            "type": item["type"],
            "value": str(item["value"]).strip(),
            "level": (str(item.get("level") or "").strip() or None),
        } for item in requirements]
        try:
            response = self._client.rpc("create_tenant_job", {
                "p_organization_id": self.organization_id,
                "p_job": job,
                "p_requirements": safe_requirements,
            }).execute()
            created_job = response.data
            if not isinstance(created_job, dict):
                raise UserStorageError("JOB_CREATE_RESPONSE_INVALID")
            job_id = _uuid(
                created_job.get("id"), error_code="JOB_CREATE_RESPONSE_INVALID")
            response_org = _uuid(
                created_job.get("organization_id"),
                error_code="JOB_CREATE_RESPONSE_INVALID")
            if response_org != self.organization_id:
                raise UserStorageError("JOB_CREATE_RESPONSE_INVALID")
            return {"ok": True, "status": "success",
                    "job": {**created_job, "id": job_id}}
        except UserStorageError as exc:
            return {"ok": False, "status": "outcome_unknown",
                    "error_code": exc.error_code}
        except Exception:
            # A transport failure can occur after PostgreSQL committed the RPC.
            # Never tell the user to retry blindly and create a duplicate.
            return {"ok": False, "status": "outcome_unknown",
                    "error_code": "JOB_CREATE_OUTCOME_UNKNOWN"}

    def update_job(self, job_id: str, updates: dict) -> dict:
        try:
            job_id = _uuid(job_id, error_code="JOB_ID_INVALID")
            rows = self.table("jobs").select("*").eq("id", job_id).limit(1).execute().data
            if not rows:
                return {"ok": False, "status": "not_found", "error_code": "JOB_NOT_FOUND"}
            columns = job_validation.validate_job_update_columns(updates)
            if not columns["ok"]:
                return {"ok": False, "status": "validation_error", "error_code": "JOB_UPDATE_VALIDATION_ERROR"}
            merged = {**rows[0], **updates}
            validation = job_validation.validate_job_update({
                "job": merged, "requirements": [], "unknown_fields": (),
            })
            if not validation["ok"]:
                return {"ok": False, "status": "validation_error", "error_code": "JOB_UPDATE_VALIDATION_ERROR"}
            payload = dict(updates)
            if "status" in payload:
                payload["closed_at"] = (
                    datetime.now(timezone.utc).isoformat()
                    if payload["status"] == "closed" else None)
            result = self.table("jobs").update(payload).eq("id", job_id).execute().data
            if not result:
                return {"ok": False, "status": "not_found", "error_code": "JOB_NOT_FOUND"}
            return {"ok": True, "status": "success", "job": result[0]}
        except UserStorageError as exc:
            return {"ok": False, "status": "database_error", "error_code": exc.error_code}

    def update_job_with_requirements(self, job_id: str, updates: dict,
                                     requirements: list[dict] | None = None) -> dict:
        """Update a job with best-effort compensation across REST writes.

        PostgREST cannot make the job UPDATE and requirement replacement one
        transaction. Validate and snapshot both resources first; if the second
        write fails, restore the previous requirement rows and job columns. The
        structured result never claims atomicity when compensation is uncertain.
        """
        try:
            job_id = _uuid(job_id, error_code="JOB_ID_INVALID")
            if not updates and requirements is None:
                return {"ok": False, "status": "validation_error",
                        "error_code": "JOB_UPDATE_VALIDATION_ERROR"}
            current_rows = self.table("jobs").select("*").eq(
                "id", job_id).limit(1).execute().data
            if not current_rows:
                return {"ok": False, "status": "not_found",
                        "error_code": "JOB_NOT_FOUND"}
            current_job = current_rows[0]

            if updates:
                columns = job_validation.validate_job_update_columns(updates)
                merged = {**current_job, **updates}
                validated = job_validation.validate_job_update({
                    "job": merged, "requirements": [], "unknown_fields": (),
                })
                if not columns["ok"] or not validated["ok"]:
                    return {"ok": False, "status": "validation_error",
                            "error_code": "JOB_UPDATE_VALIDATION_ERROR"}

            editable = sorted(job_validation.EDITABLE_REQUIREMENT_TYPES)
            old_requirements: list[dict] = []
            normalized: list[dict] | None = None
            if requirements is not None:
                validation = job_validation.validate_job_requirements(requirements)
                if not validation["ok"]:
                    return {"ok": False, "status": "validation_error",
                            "error_code": "JOB_REQUIREMENTS_VALIDATION_ERROR"}
                old_requirements = self.table("job_requirements").select(
                    "type,value,level").eq("job_id", job_id).in_(
                        "type", editable).execute().data
                normalized = []
                seen: set[tuple[str, str, str]] = set()
                for item in requirements:
                    level = str(item.get("level") or "").strip() or None
                    if item["type"] != "language":
                        level = None
                    value = str(item["value"]).strip()
                    key = (item["type"], value.casefold(), (level or "").casefold())
                    if key in seen:
                        continue
                    seen.add(key)
                    normalized.append({
                        "job_id": job_id, "type": item["type"],
                        "value": value, "level": level,
                    })

            job_result = (self.update_job(job_id, updates) if updates else
                          {"ok": True, "status": "success", "job": current_job})
            if not job_result.get("ok") or normalized is None:
                return job_result

            requirements_restored = False
            try:
                self.table("job_requirements").delete().eq(
                    "job_id", job_id).in_("type", editable).execute()
                if normalized:
                    self.table("job_requirements").insert(normalized).execute()
                return {**job_result, "requirements_count": len(normalized)}
            except UserStorageError:
                try:
                    self.table("job_requirements").delete().eq(
                        "job_id", job_id).in_("type", editable).execute()
                    if old_requirements:
                        self.table("job_requirements").insert([
                            {"job_id": job_id, **row} for row in old_requirements
                        ]).execute()
                    requirements_restored = True
                except UserStorageError:
                    requirements_restored = False

                job_restored = not updates
                if updates:
                    rollback_payload = {
                        field: current_job.get(field)
                        for field in updates if field in current_job
                    }
                    if "status" in updates:
                        rollback_payload["closed_at"] = current_job.get("closed_at")
                    try:
                        job_restored = bool(self.table("jobs").update(
                            rollback_payload).eq("id", job_id).execute().data)
                    except UserStorageError:
                        job_restored = False
                return {
                    "ok": False,
                    "status": "database_error",
                    "error_code": "JOB_UPDATE_PARTIAL_ERROR",
                    "rolled_back": bool(job_restored and requirements_restored),
                }
        except UserStorageError as exc:
            return {"ok": False, "status": "database_error",
                    "error_code": exc.error_code}

    def ensure_matches_for_existing_resume(self, candidate_id: str,
                                           resume_id: str) -> dict:
        """Create missing open-job matches for a stored resume without AI."""
        candidate_id = _uuid(candidate_id, error_code="CANDIDATE_ID_INVALID")
        resume_id = _uuid(resume_id, error_code="RESUME_ID_INVALID")
        candidates = self.table("candidates").select("*").eq(
            "id", candidate_id).limit(1).execute().data
        resumes = self.table("resumes").select("id,raw_text,is_latest").eq(
            "id", resume_id).eq("candidate_id", candidate_id).limit(1).execute().data
        if not candidates or not resumes:
            raise UserStorageError("MATCH_RECOVERY_NOT_FOUND")
        if not resumes[0].get("is_latest"):
            return {"created": 0, "strong": []}
        existing = self.table("candidate_job_matches").select(
            "job_id,resume_id").eq("candidate_id", candidate_id).execute().data
        current = {row["job_id"] for row in existing
                   if row.get("resume_id") == resume_id}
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
                })
        return {"created": len(jobs), "strong": strong}

    def rematch_existing_candidates_for_job(self, job_id: str) -> dict:
        try:
            job_id = _uuid(job_id, error_code="JOB_ID_INVALID")
            rows = self.table("jobs").select("*").eq("id", job_id).limit(1).execute().data
            if not rows:
                return {"status": "not_found", "matched": 0, "strong": 0, "job_title": None}
            job = rows[0]
            if job.get("status") != "open":
                return {"status": "not_open", "matched": 0, "strong": 0,
                        "job_title": job.get("job_title")}
            requirements = self.job_requirements(job_id)
            candidates = self.table("candidates").select("*").execute().data
            resume_rows = self.table("resumes").select(
                "id,candidate_id,raw_text").eq("is_latest", True).execute().data
            latest = {row["candidate_id"]: row for row in resume_rows}
            matched = strong = 0
            for candidate in candidates:
                resume = latest.get(candidate["id"]) or {}
                candidate_row = dict(candidate)
                candidate_row["raw_text"] = resume.get("raw_text") or ""
                computed = matcher.compute_match(candidate_row, job, requirements)
                self.save_match(candidate["id"], job_id, resume.get("id"), computed)
                matched += 1
                if (computed["total_score"] >= config.STRONG_MATCH_THRESHOLD
                        and not computed["hard_filter_failed"]):
                    strong += 1
            return {"status": "ok", "matched": matched, "strong": strong,
                    "job_title": job.get("job_title")}
        except UserStorageError as exc:
            return {"status": "database_error", "error_code": exc.error_code,
                    "matched": 0, "strong": 0, "job_title": None}


def repository_from_state(state: Any, *, client_factory: Any = None) -> UserStorage:
    return UserStorage.from_state(state, client_factory=client_factory)


def accept_invitation_from_state(state: Any, token: str, *,
                                 client_factory: Any = None) -> dict:
    """Accept a server-authorized invitation before a tenant context exists."""
    value = str(token or "").strip()
    if len(value) < 32 or len(value) > 512:
        return {"ok": False, "status": "validation_error",
                "error_code": "INVITATION_TOKEN_INVALID"}
    try:
        client = create_user_client(state, client_factory=client_factory)
        response = client.rpc(
            "accept_organization_invitation", {"p_token": value}).execute()
        organization_id = _uuid(
            response.data, error_code="INVITATION_RESPONSE_INVALID")
        return {"ok": True, "status": "accepted",
                "organization_id": organization_id}
    except UserStorageError as exc:
        return {"ok": False, "status": "invalid", "error_code": exc.error_code}
    except Exception:
        return {"ok": False, "status": "invalid",
                "error_code": "INVITATION_NOT_AVAILABLE"}


__all__ = [
    "TENANT_TABLES", "UserStorage", "UserStorageError", "create_user_client",
    "repository_from_state", "accept_invitation_from_state", "file_hash",
]
