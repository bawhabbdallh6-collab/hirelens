"""طبقة Supabase: قاعدة البيانات + تخزين الملفات + منع التكرار."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

import config
import job_validation
import safe_log
import service_storage

_COMPLETED_EMAIL_STATUSES = frozenset({
    "processed", "skipped", "duplicate", "no_attachment", "unsupported_format",
})


def db():
    """Removed unsafe global service client.

    Legacy callers fail closed. Trusted workers must create an explicitly
    tenant-bound repository through :mod:`service_storage`; Dashboard code must
    use :mod:`user_storage`.
    """
    raise service_storage.ServiceStorageError("UNSCOPED_SERVICE_CLIENT_FORBIDDEN")


def tenant_repository(organization_id: str, *, integration_id: str | None = None):
    return service_storage.service_repository(
        organization_id, integration_id=integration_id)


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------- Email logs ----------
def email_processing_status(gmail_message_id: str) -> str | None:
    r = (db().table("email_logs").select("processing_status")
         .eq("gmail_message_id", gmail_message_id).limit(1).execute())
    return r.data[0].get("processing_status") if r.data else None


def email_status_is_complete(status: str | None) -> bool:
    return status in _COMPLETED_EMAIL_STATUSES


def email_already_processed(gmail_message_id: str) -> bool:
    # pending/failed remain retryable; processed/skipped and other terminal outcomes do not.
    return email_status_is_complete(email_processing_status(gmail_message_id))


def log_email(gmail_message_id: str, sender: str, subject: str,
              received_at_ms: int, attachments_count: int) -> str:
    received = datetime.fromtimestamp(received_at_ms / 1000, tz=timezone.utc).isoformat()
    # upsert بدل insert: عند إعادة محاولة إيميل فاشل يُعاد استخدام نفس السجل
    # (gmail_message_id فريد في الجدول) بدل كسر قيد unique.
    r = db().table("email_logs").upsert({
        "gmail_message_id": gmail_message_id,
        "sender_email": safe_log.mask_email(_extract_email(sender)),
        "subject": safe_log.mask_subject(subject),
        "received_at": received,
        "attachments_count": attachments_count,
    }, on_conflict="gmail_message_id").execute()
    return r.data[0]["id"]


def set_email_status(email_log_id: str, status: str, failure_reason: str | None = None):
    db().table("email_logs").update({
        "processing_status": status,
        "failure_reason": safe_log.processing_error_code(failure_reason),
        "processed_at": datetime.now(timezone.utc).isoformat(),
    }).eq("id", email_log_id).execute()


def log_step(email_log_id: str, step: str, status: str,
             error: str | None = None, duration_ms: int | None = None,
             resume_id: str | None = None):
    # تسجيل الخطوة عملية تشخيصية ثانوية — فشلها (مثلًا قيمة step/status غير متوافقة مع
    # schema) يجب ألا يوقف معالجة المرفق/الإيميل الحالي ولا يترك email_logs عالقًا pending.
    try:
        db().table("processing_logs").insert({
            "email_log_id": email_log_id, "resume_id": resume_id,
            "step": step, "status": status,
            "error_message": safe_log.processing_error_code(error), "duration_ms": duration_ms,
        }).execute()
    except Exception as e:
        print(f"    ⚠️ تعذّر تسجيل خطوة [{step}] [{safe_log.safe_error(e)}]")


# ---------- منع التكرار ----------
def resume_exists(fhash: str) -> bool:
    r = db().table("resumes").select("id").eq("file_hash", fhash).execute()
    return len(r.data) > 0


def resume_by_hash(file_hash: str) -> dict | None:
    r = (db().table("resumes").select("id,candidate_id,is_latest")
         .eq("file_hash", file_hash).limit(1).execute())
    return r.data[0] if r.data else None


def find_candidate(email: str | None, phone: str | None) -> Optional[dict]:
    if email:
        r = db().table("candidates").select("*").ilike("email", email).execute()
        if r.data:
            return r.data[0]
    if phone:
        r = db().table("candidates").select("*").eq("phone", phone).execute()
        if r.data:
            return r.data[0]
    return None


# ---------- المرشحون والسير ----------
def upsert_candidate(data: dict) -> tuple[str, bool]:
    """يرجع (candidate_id, is_new). إذا موجود → يحدّث بياناته بالأحدث."""
    existing = find_candidate(data.get("email"), data.get("phone"))
    if existing:
        update = {k: v for k, v in data.items() if v not in (None, [], "")}
        update.pop("current_status", None)  # لا نغيّر حالة قرَّرها الموظف
        db().table("candidates").update(update).eq("id", existing["id"]).execute()
        return existing["id"], False
    r = db().table("candidates").insert(data).execute()
    return r.data[0]["id"], True


def save_resume(candidate_id: str, file_name: str, file_data: bytes, fhash: str,
                raw_text: str, extracted_json: dict, email_log_id: str,
                ocr_used: bool, specialization: str) -> str:
    # 1) رفع الملف للتخزين — مفاتيح Supabase Storage تقبل ASCII فقط
    # (\w وحدها تُبقي الحروف العربية فيُرفض المفتاح InvalidKey)
    safe_name = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._\-]", "_", file_name))
    path = f"{specialization}/{candidate_id}/{fhash[:12]}_{safe_name}"
    ext = file_name.rsplit(".", 1)[-1].lower()
    content_type = {
        "pdf": "application/pdf",
        "doc": "application/msword",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "txt": "text/plain",
    }.get(ext, "application/octet-stream")
    db().storage.from_(config.SUPABASE_STORAGE_BUCKET).upload(
        path, file_data, {"content-type": content_type, "upsert": "true"})

    # 2) الإصدارات: النسخة الجديدة هي الأحدث
    db().table("resumes").update({"is_latest": False}).eq("candidate_id", candidate_id).execute()
    r = db().table("resumes").insert({
        "candidate_id": candidate_id,
        "file_url": path,  # نخزن المسار — الرابط الموقّع يُولَّد عند الطلب
        "file_name": file_name,
        "file_type": file_name.rsplit(".", 1)[-1].lower(),
        "file_hash": fhash,
        "raw_text": raw_text[:100000],
        "extracted_json": extracted_json,
        "source_email_id": email_log_id,
        "is_latest": True,
        "ocr_used": ocr_used,
    }).execute()
    return r.data[0]["id"]


def signed_url(path: str, expires_sec: int = 900) -> str:  # 15 دقيقة — تقليل نافذة التسريب
    r = db().storage.from_(config.SUPABASE_STORAGE_BUCKET).create_signed_url(path, expires_sec)
    return r.get("signedURL") or r.get("signedUrl") or ""


def download_file(path: str) -> bytes:
    """يُنزّل بايتات الملف من التخزين الخاص عبر السيرفر (لا يجعل الملف عامًا)."""
    return db().storage.from_(config.SUPABASE_STORAGE_BUCKET).download(path)


# ---------- الوظائف والمطابقات ----------
def open_jobs() -> list[dict]:
    return db().table("jobs").select("*").eq("status", "open").execute().data


def _job_update_failure(status: str, error_code: str, **details) -> dict:
    result = {"ok": False, "status": status, "error_code": error_code}
    result.update(details)
    return result


def _valid_job_id(job_id: str) -> bool:
    try:
        UUID(str(job_id))
        return True
    except (TypeError, ValueError, AttributeError):
        return False


def _load_job_for_update(job_id: str) -> dict:
    try:
        rows = (db().table("jobs").select("*")
                .eq("id", job_id).limit(1).execute().data)
    except Exception:
        return _job_update_failure("database_error", "JOB_UPDATE_DATABASE_ERROR")
    if not rows:
        return _job_update_failure("not_found", "JOB_NOT_FOUND")
    return {"ok": True, "status": "success", "job": rows[0]}


def _prepare_job_update(existing: dict, updates: dict, *, allow_empty: bool = False) -> dict:
    if not updates and allow_empty:
        return {"ok": True, "status": "success", "updates": {}, "merged": dict(existing)}
    column_check = job_validation.validate_job_update_columns(updates)
    if not column_check["ok"]:
        return _job_update_failure("validation_error", "JOB_UPDATE_VALIDATION_ERROR")

    merged = dict(existing)
    merged.update(updates)
    validation = job_validation.validate_job_update({
        "job": merged,
        "requirements": [],
        "unknown_fields": (),
    })
    if not validation["ok"]:
        return _job_update_failure("validation_error", "JOB_UPDATE_VALIDATION_ERROR")
    return {"ok": True, "status": "success", "updates": dict(updates), "merged": merged}


def _write_job_update(job_id: str, updates: dict) -> dict:
    payload = dict(updates)
    if "status" in payload:
        payload["closed_at"] = (
            datetime.now(timezone.utc).isoformat() if payload["status"] == "closed" else None
        )
    try:
        result = db().table("jobs").update(payload).eq("id", job_id).execute()
    except Exception:
        return _job_update_failure("database_error", "JOB_UPDATE_DATABASE_ERROR")
    if not result.data:
        return _job_update_failure("not_found", "JOB_NOT_FOUND")
    return {"ok": True, "status": "success", "job": result.data[0]}


def update_job(job_id: str, updates: dict) -> dict:
    """Safely update allowlisted job columns and return a structured result.

    The caller never receives a raw Supabase response or exception. Cross-field
    validation is performed against the current database row before writing.
    """
    if not _valid_job_id(job_id):
        return _job_update_failure("validation_error", "JOB_ID_INVALID")
    current = _load_job_for_update(job_id)
    if not current["ok"]:
        return current
    prepared = _prepare_job_update(current["job"], updates)
    if not prepared["ok"]:
        return prepared
    return _write_job_update(job_id, prepared["updates"])


def _normalize_requirement_rows(requirements: list[dict]) -> list[dict]:
    normalized: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for row in requirements:
        requirement_type = row["type"]
        value = str(row["value"]).strip()
        level = str(row.get("level") or "").strip() or None
        if requirement_type != "language":
            level = None
        key = (requirement_type, value.casefold(), (level or "").casefold())
        if key in seen:
            continue
        seen.add(key)
        normalized.append({"type": requirement_type, "value": value, "level": level})
    return normalized


def _managed_requirements(job_id: str) -> dict:
    try:
        rows = (db().table("job_requirements").select("type,value,level")
                .eq("job_id", job_id)
                .in_("type", sorted(job_validation.EDITABLE_REQUIREMENT_TYPES))
                .execute().data)
    except Exception:
        return _job_update_failure("database_error", "JOB_REQUIREMENTS_READ_ERROR")
    return {"ok": True, "status": "success", "requirements": rows}


def _replace_managed_requirements(job_id: str, requirements: list[dict],
                                  old_requirements: list[dict]) -> dict:
    """Replace form-managed requirements with best-effort compensation.

    Supabase REST cannot make this delete+insert sequence a real transaction.
    If insertion fails after deletion, the previous rows are restored when
    possible and the structured result reports whether compensation succeeded.
    Requirements of types not managed by the form (for example nice_to_have)
    are deliberately preserved.
    """
    requirement_types = sorted(job_validation.EDITABLE_REQUIREMENT_TYPES)
    deleted = False
    try:
        (db().table("job_requirements").delete().eq("job_id", job_id)
         .in_("type", requirement_types).execute())
        deleted = True
        if requirements:
            payload = [{**row, "job_id": job_id} for row in requirements]
            db().table("job_requirements").insert(payload).execute()
    except Exception:
        # If delete raised before the client confirmed it, the server outcome is
        # ambiguous; do not claim that the previous rows are certainly intact.
        restored = False
        if deleted:
            try:
                (db().table("job_requirements").delete().eq("job_id", job_id)
                 .in_("type", requirement_types).execute())
                if old_requirements:
                    old_payload = [{
                        "job_id": job_id,
                        "type": row["type"],
                        "value": row["value"],
                        "level": row.get("level"),
                    } for row in old_requirements]
                    db().table("job_requirements").insert(old_payload).execute()
                restored = True
            except Exception:
                restored = False
        return _job_update_failure(
            "database_error",
            "JOB_REQUIREMENTS_UPDATE_ERROR",
            restored=restored,
        )
    return {
        "ok": True,
        "status": "success",
        "requirements_count": len(requirements),
    }


def replace_job_requirements(job_id: str, requirements: list[dict]) -> dict:
    """Safely replace only the requirement types exposed by the job form."""
    if not _valid_job_id(job_id):
        return _job_update_failure("validation_error", "JOB_ID_INVALID")
    validation = job_validation.validate_job_requirements(requirements)
    if not validation["ok"]:
        return _job_update_failure("validation_error", "JOB_REQUIREMENTS_VALIDATION_ERROR")
    current_job = _load_job_for_update(job_id)
    if not current_job["ok"]:
        return current_job
    old = _managed_requirements(job_id)
    if not old["ok"]:
        return old
    normalized = _normalize_requirement_rows(requirements)
    return _replace_managed_requirements(job_id, normalized, old["requirements"])


def update_job_with_requirements(job_id: str, updates: dict,
                                 requirements: list[dict] | None = None) -> dict:
    """Update a job and optionally replace its editable requirements.

    ``requirements=None`` means leave requirements untouched; ``[]`` means
    clear the editable requirement types. There is no real multi-table
    transaction through the current REST client, so this function validates
    and snapshots everything first, writes the job, and compensates both the
    requirements and job row if the second write fails. ``rolled_back`` makes
    any residual partial-update risk explicit instead of claiming atomicity.
    """
    if not _valid_job_id(job_id):
        return _job_update_failure("validation_error", "JOB_ID_INVALID")
    if requirements is None and not updates:
        return _job_update_failure("validation_error", "JOB_UPDATE_VALIDATION_ERROR")

    current = _load_job_for_update(job_id)
    if not current["ok"]:
        return current
    prepared = _prepare_job_update(current["job"], updates, allow_empty=requirements is not None)
    if not prepared["ok"]:
        return prepared

    old_requirements: list[dict] = []
    normalized_requirements: list[dict] | None = None
    if requirements is not None:
        validation = job_validation.validate_job_requirements(requirements)
        if not validation["ok"]:
            return _job_update_failure("validation_error", "JOB_REQUIREMENTS_VALIDATION_ERROR")
        old = _managed_requirements(job_id)
        if not old["ok"]:
            return old
        old_requirements = old["requirements"]
        normalized_requirements = _normalize_requirement_rows(requirements)

    job_result = ({"ok": True, "status": "success", "job": current["job"]}
                  if not updates else _write_job_update(job_id, prepared["updates"]))
    if not job_result["ok"]:
        return job_result

    if normalized_requirements is None:
        return job_result

    requirement_result = _replace_managed_requirements(
        job_id, normalized_requirements, old_requirements)
    if requirement_result["ok"]:
        return {
            "ok": True,
            "status": "success",
            "job": job_result["job"],
            "requirements_count": requirement_result["requirements_count"],
        }

    job_rolled_back = not updates
    if updates:
        rollback_payload = {
            field: current["job"].get(field)
            for field in updates
            if field in current["job"]
        }
        if "status" in updates:
            rollback_payload["closed_at"] = current["job"].get("closed_at")
        try:
            rollback = (db().table("jobs").update(rollback_payload)
                        .eq("id", job_id).execute())
            job_rolled_back = bool(rollback.data)
        except Exception:
            job_rolled_back = False
    requirements_rolled_back = bool(requirement_result.get("restored"))
    return _job_update_failure(
        "database_error",
        "JOB_UPDATE_PARTIAL_ERROR",
        rolled_back=job_rolled_back and requirements_rolled_back,
    )


def set_job_status(job_id: str, status: str) -> None:
    """يغيّر حالة الوظيفة (open/paused/closed). عند الإغلاق يسجّل closed_at،
    وعند إعادة الفتح يمسحه. لا يحذف المرشحين ولا نتائج المطابقة السابقة."""
    update = {"status": status,
              "closed_at": datetime.now(timezone.utc).isoformat() if status == "closed" else None}
    db().table("jobs").update(update).eq("id", job_id).execute()


def job_requirements(job_id: str) -> list[dict]:
    return db().table("job_requirements").select("*").eq("job_id", job_id).execute().data


def save_match(candidate_id: str, job_id: str, resume_id: str, match: dict):
    db().table("candidate_job_matches").upsert({
        "candidate_id": candidate_id,
        "job_id": job_id,
        "resume_id": resume_id,
        "total_score": match["total_score"],
        "score_breakdown": match["score_breakdown"],
        "match_reasons": match["match_reasons"],
        "exclusion_reasons": match["exclusion_reasons"],
        "hard_filter_failed": match["hard_filter_failed"],
        "explanation_ar": match["explanation_ar"],
        "computed_at": datetime.now(timezone.utc).isoformat(),
    }, on_conflict="candidate_id,job_id").execute()


def ensure_matches_for_existing_resume(candidate_id: str, resume_id: str) -> dict:
    """Create only missing open-job matches for a resume already stored; never calls AI."""
    import matcher

    candidate_rows = (db().table("candidates").select("*")
                      .eq("id", candidate_id).limit(1).execute().data)
    resume_rows = (db().table("resumes").select("id,raw_text,is_latest")
                   .eq("id", resume_id).eq("candidate_id", candidate_id)
                   .limit(1).execute().data)
    if not candidate_rows or not resume_rows:
        raise RuntimeError("MATCH_RECOVERY_ERROR")
    if not resume_rows[0].get("is_latest"):
        return {"created": 0, "strong": []}

    existing_rows = (db().table("candidate_job_matches").select("job_id,resume_id")
                     .eq("candidate_id", candidate_id).execute().data)
    current_job_ids = {
        row["job_id"] for row in existing_rows if row.get("resume_id") == resume_id
    }
    missing_jobs = [job for job in open_jobs() if job["id"] not in current_job_ids]

    candidate = dict(candidate_rows[0])
    candidate["raw_text"] = resume_rows[0].get("raw_text") or ""
    strong = []
    for job in missing_jobs:
        match = matcher.compute_match(candidate, job, job_requirements(job["id"]))
        save_match(candidate_id, job["id"], resume_id, match)
        if (match["total_score"] >= config.STRONG_MATCH_THRESHOLD
                and not match["hard_filter_failed"]):
            strong.append({
                "job_title": job["job_title"],
                "score": match["total_score"],
                "name": candidate["full_name"],
            })

    return {"created": len(missing_jobs), "strong": strong}


def _extract_email(sender: str) -> str:
    m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", sender or "")
    return m.group(0).lower() if m else (sender or "")


# ---------- إعادة مطابقة المرشحين الحاليين (rule-based فقط — بلا AI) ----------
def _latest_resumes_by_candidate() -> dict:
    """خريطة candidate_id → أحدث سيرة {id, raw_text} — استعلام واحد للجميع."""
    rows = (db().table("resumes").select("id, candidate_id, raw_text")
            .eq("is_latest", True).execute().data)
    return {r["candidate_id"]: r for r in rows}


def rematch_existing_candidates_for_job(job_id: str) -> dict:
    """يطابق كل المرشحين المحفوظين مع وظيفة واحدة — يجب أن تكون status=open.

    يستخدم بيانات المرشح والنص المستخرج المحفوظين سابقًا مع matcher الحتمي فقط:
    لا استدعاء Gemini، لا إعادة رفع CV، لا إعادة استخراج نص.
    الحفظ عبر save_match (upsert على candidate_id+job_id) — يحدّث الموجود ولا يكرر.
    يرجع: {status, matched, strong, job_title}
    """
    import matcher  # استيراد محلي — storage طبقة بيانات ولا يحتاج matcher إلا هنا

    rows = db().table("jobs").select("*").eq("id", job_id).execute().data
    if not rows:
        return {"status": "not_found", "matched": 0, "strong": 0, "job_title": None}
    job = rows[0]
    if job.get("status") != "open":
        return {"status": "not_open", "matched": 0, "strong": 0,
                "job_title": job.get("job_title")}

    reqs = job_requirements(job_id)
    candidates = db().table("candidates").select("*").execute().data
    latest = _latest_resumes_by_candidate()
    matched = strong = 0
    for cand in candidates:
        res = latest.get(cand["id"]) or {}
        row = dict(cand)
        row["raw_text"] = res.get("raw_text") or ""
        m = matcher.compute_match(row, job, reqs)
        save_match(cand["id"], job_id, res.get("id"), m)
        matched += 1
        if m["total_score"] >= config.STRONG_MATCH_THRESHOLD and not m["hard_filter_failed"]:
            strong += 1
    return {"status": "ok", "matched": matched, "strong": strong,
            "job_title": job.get("job_title")}


# ---------- حذف شامل لمرشح (معاينة فقط حاليًا — الحذف الحقيقي معطّل عمدًا) ----------
def delete_candidate_full(candidate_id: str, dry_run: bool = True) -> dict:
    """يجمع بيانات مرشح ومسارات ملفاته في Storage تمهيدًا للحذف.

    dry_run=True (الافتراضي — الوضع الوحيد المفعَّل حاليًا): لا يكتب/يحذف شيئًا،
    يرجع فقط ما سيُحذف للمعاينة.

    dry_run=False معطّل عمدًا ويُرفض فورًا (بلا أي استعلام قراءة/كتابة): الحذف عبر استعلامات
    REST منفصلة (DB ثم Storage) غير ذري — فشل منتصف الطريق قد يترك حذفًا جزئيًا. البديل الآمن
    دالة RPC تعمل داخل معاملة واحدة في Postgres (migrations/delete_candidate_full_rpc.sql) —
    لم تُراجَع/تُنفَّذ بعد. غير مربوطة بأي واجهة.
    """
    if not dry_run:
        raise NotImplementedError(
            "Real delete requires DB transaction/RPC. "
            "راجع migrations/delete_candidate_full_rpc.sql أولًا قبل تفعيل الحذف الحقيقي.")

    resumes = db().table("resumes").select("id, file_url").eq(
        "candidate_id", candidate_id).execute().data
    paths = [r["file_url"] for r in resumes if r.get("file_url")]
    matches = db().table("candidate_job_matches").select("id").eq(
        "candidate_id", candidate_id).execute().data

    return {
        "candidate_id": candidate_id, "dry_run": dry_run,
        "resume_paths": paths, "resumes_found": len(resumes),
        "matches_found": len(matches),
    }


def rematch_all_open_jobs() -> dict:
    """يعيد حساب المطابقة بين كل الوظائف المفتوحة وكل المرشحين — بلا AI وبلا تكرار."""
    jobs = open_jobs()
    total = 0
    per_job = []
    for job in jobs:
        r = rematch_existing_candidates_for_job(job["id"])
        total += r.get("matched", 0)
        per_job.append(r)
    return {"status": "ok", "jobs": len(jobs), "matches_computed": total, "per_job": per_job}
