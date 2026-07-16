"""★ نقطة التشغيل الرئيسية — الدورة الكاملة لمعالجة السير الذاتية.

    python src/pipeline.py           دورة واحدة
    python src/pipeline.py --loop    تشغيل مستمر كل POLL_INTERVAL_MINUTES
"""
from __future__ import annotations

import argparse
import sys
import time

# كونسول Windows الافتراضي cp1252 يكسر طباعة العربية — نفرض UTF-8
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

import ai_parser
import config
import cv_detect
import extract_text
import file_security
import matcher
import safe_log
import service_storage
from candidate_mapping import to_candidate_row
from gmail_client import GmailClient, GmailTenantContext
from ingestion_lock import scoped_ingestion_lock


def _timed(fn, *args, **kwargs):
    """ينفذ الدالة ويرجع (النتيجة, المدة بالمللي ثانية)."""
    t0 = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, int((time.perf_counter() - t0) * 1000)


def _to_candidate_row(parsed: dict) -> dict:
    """Backward-compatible alias for the pure mapper."""
    return to_candidate_row(parsed)


def _match_candidate(candidate_row: dict, candidate_id: str, resume_id: str,
                     email_log_id: str, stats: dict,
                     repository: service_storage.ServiceStorage) -> list[dict]:
    """يحسب التوافق مع كل الوظائف المفتوحة ويحفظ النتائج. يرجع المطابقات القوية."""
    strong = []
    jobs = repository.open_jobs()
    for job in jobs:
        reqs = repository.job_requirements(job["id"])
        match = matcher.compute_match(candidate_row, job, reqs)
        repository.save_match(candidate_id, job["id"], resume_id, match)
        stats["matches"] += 1
        if match["total_score"] >= config.STRONG_MATCH_THRESHOLD and not match["hard_filter_failed"]:
            strong.append({"job_title": job["job_title"], "score": match["total_score"],
                           "name": candidate_row["full_name"]})
    repository.log_step(email_log_id, "match", "success", resume_id=resume_id)
    return strong


def process_attachment(gmail: GmailClient, msg_id: str, att: dict, email_log_id: str,
                       stats: dict, repository: service_storage.ServiceStorage,
                       pre_extracted: dict | None = None) -> tuple[str, list[dict]]:
    """يعالج مرفقًا واحدًا. يرجع (الحالة: processed|duplicate|failed, المطابقات القوية).

    يُنزّل بايتات المرفق عند الحاجة فقط (إن لم تُنزّل في طبقة الكشف).
    pre_extracted: نص مُستخرَج مسبقًا في طبقة الكشف — يُعاد استخدامه بدل استخراجه ثانيةً.
    """
    fname = att["filename"]
    # تنزيل عند الطلب (لا يُنزّل مرتين — يُخزَّن في att)
    data = att.get("data")
    if data is None:
        data = gmail.download_attachment(msg_id, att["attachment_id"])
        att["data"] = data
    fhash = service_storage.file_hash(data)
    print(f"    📎 [{fhash[:10]}] ({len(data) // 1024} KB)")
    repository.log_step(email_log_id, "download", "success")

    # بوابة أمنية موحّدة: صيغة مسموحة + حجم + magic bytes قبل أي تخزين أو AI
    valid = file_security.validate_resume_file(fname, data)
    if not valid["valid"]:
        repository.log_step(email_log_id, "file_security", "failed", error="FILE_VALIDATION_ERROR")
        raise file_security.FileSecurityError(valid["reason"])

    # منع التكرار بالـ hash
    existing_resume = repository.resume_by_hash(fhash)
    if existing_resume:
        stats["duplicates"] += 1
        repository.log_step(email_log_id, "dedupe", "skipped",
                         error="DUPLICATE_FILE_HASH", resume_id=existing_resume["id"])
        recovered = repository.ensure_matches_for_existing_resume(
            existing_resume["candidate_id"], existing_resume["id"])
        stats["matches"] += recovered["created"]
        repository.log_step(email_log_id, "match", "success", resume_id=existing_resume["id"])
        print(f"       ↩️ hash مكرر — اكتملت المطابقات الناقصة: {recovered['created']}")
        return "processed", recovered["strong"]
    repository.log_step(email_log_id, "dedupe", "success")

    # استخراج النص (يُعاد استخدام ما استُخرج في طبقة الكشف إن وُجد)
    try:
        if pre_extracted is not None:
            extracted = pre_extracted
            repository.log_step(email_log_id, "extract", "success")
        else:
            # مرّ المرفق مسبقًا عبر الكشف المحافظ؛ اسمح بنص قصير غير فارغ كي لا
            # يتحول CV واضح العنوان/الاسم إلى فشل قبل مرحلة التحليل.
            extracted, ms = _timed(
                extract_text.extract_text, fname, data, allow_short=True)
            repository.log_step(email_log_id, "extract", "success", duration_ms=ms)
        if extracted["ocr_used"]:
            repository.log_step(email_log_id, "ocr", "success")
        if extracted["warning"]:
            print(f"       ⚠️ {extracted['warning']}")
    except extract_text.ExtractionError as e:
        repository.log_step(email_log_id, "extract", "failed", error=safe_log.safe_error(e))
        raise

    # تحليل بالذكاء الاصطناعي (يُستدعى فقط بعد اجتياز فلترة CV)
    try:
        stats["gemini_calls"] += 1
        parsed, ms = _timed(ai_parser.parse_cv_text, extracted["raw_text"])
        repository.log_step(email_log_id, "ai_parse", "success", duration_ms=ms)
    except ai_parser.AIParseError as e:
        repository.log_step(email_log_id, "ai_parse", "failed", error=safe_log.safe_error(e))
        raise
    repository.log_step(email_log_id, "validate", "success")

    # حفظ المرشح + السيرة
    row = _to_candidate_row(parsed)
    candidate_id, is_new = repository.upsert_candidate(row)
    resume_id = repository.save_resume(
        candidate_id=candidate_id, file_name=fname, file_data=data, fhash=fhash,
        raw_text=extracted["raw_text"], extracted_json=parsed,
        email_log_id=email_log_id, ocr_used=extracted["ocr_used"],
        specialization=row["specialization"])
    stats["saved"] += 1
    repository.log_step(email_log_id, "store", "success", resume_id=resume_id)
    print(f"       ✅ {safe_log.mask_name(row['full_name'])} "
          f"({'جديد' if is_new else 'محدَّث'}) — ثقة {row.get('confidence_score', 0):.0%}")

    # المطابقة مع الوظائف المفتوحة
    row["raw_text"] = extracted["raw_text"]
    strong = _match_candidate(
        row, candidate_id, resume_id, email_log_id, stats, repository)
    return "processed", strong


def _detect_cv_attachment(gmail: GmailClient, msg_id: str, att: dict, fast_mode: bool):
    """كشف محلي محافظ لكل مرفق، بلا subject/label وبلا AI.

    يرجع (is_cv, None, reason_code). لا يمكن أن تكون النتيجة skip إلا بعد
    تنزيل المرفق والتحقق من extension/size/magic bytes واستخراج نص بدايته.

    ملاحظة أمنية: القرار يعتمد فقط على المرفق نفسه (اسمه أو محتواه بعد الاستخراج) —
    ليس على إشارات إيميل عامة (subject/body)، وليس على وجود Gmail label على الرسالة
    (label يعني "هذه الرسالة على الأرجح فيها سيرة"، لا يعني "كل مرفق فيها سيرة"، فمرفق
    ثانٍ مثل فاتورة أو تذكرة ضمن نفس الرسالة يجب ألا يُقبل تلقائيًا).

    في الوضع السريع تُقرأ أول ثلاث صفحات فقط للكشف؛ المستند المقبول يُستخرج كاملًا
    لاحقًا داخل process_attachment قبل AI.
    """
    fname = att["filename"]

    # فشل Gmail منفصل عن فشل validation/extraction؛ لا يتحول أي منها إلى CV_Skipped.
    try:
        data = att.get("data")
        if data is None:
            data = gmail.download_attachment(msg_id, att["attachment_id"])
            att["data"] = data
    except Exception:
        return False, None, "GMAIL_DOWNLOAD_ERROR"

    valid = file_security.validate_resume_file(fname, data)
    if not valid["valid"]:
        return False, None, "FILE_VALIDATION_ERROR"

    try:
        preview = extract_text.extract_preview_text(
            fname, data, max_pdf_pages=3 if fast_mode else 5)
    except extract_text.ExtractionError:
        return False, None, "TEXT_EXTRACTION_ERROR"
    except Exception:
        return False, None, "TEXT_EXTRACTION_ERROR"

    try:
        decision = cv_detect.classify_attachment(fname, preview)
    except Exception:
        return False, None, "PROCESSING_ERROR"
    if decision.is_possible_cv:
        decision_reason = safe_log.cv_decision_reason_code(decision.reason)
        if decision_reason is None:
            return False, None, "PROCESSING_ERROR"
        return True, None, decision_reason

    skip_reason = safe_log.skip_reason_code(decision.skip_reason)
    if skip_reason is None:
        return False, None, "PROCESSING_ERROR"
    return False, None, skip_reason


def _aggregate_skip_reason(reasons: list[str]) -> str | None:
    """سبب ثابت لمستوى الرسالة؛ التفاصيل تبقى خطوة مستقلة لكل مرفق."""
    safe_reasons = [safe_log.skip_reason_code(reason) for reason in reasons]
    if not safe_reasons or any(reason is None for reason in safe_reasons):
        return None
    unique = set(safe_reasons)
    return safe_reasons[0] if len(unique) == 1 else "no_cv_signals"


def process_message(gmail: GmailClient, msg: dict, stats: dict,
                    repository: service_storage.ServiceStorage) -> tuple[str, list[dict]]:
    """يعالج رسالة واحدة. يرجع (outcome, strong_matches).

    outcome ∈ processed | duplicate | failed | no_attachment | skipped_not_cv | already
    """
    print(f"  ✉️ {safe_log.mask_sender(msg['sender'])} — "
          f"{safe_log.mask_subject(msg['subject']) if msg['subject'] else '(بدون موضوع)'}")

    if repository.email_already_processed(msg["id"]):
        # Reconcile a missing Gmail outcome label after a previous API interruption.
        existing_status = repository.email_processing_status(msg["id"])
        if existing_status == "skipped":
            gmail.mark_skipped(msg["id"])
        elif existing_status in ("processed", "duplicate"):
            gmail.mark(msg["id"], config.GMAIL_PROCESSED_LABEL)
        else:
            gmail.mark(msg["id"], config.GMAIL_FAILED_LABEL)
        print("     ↩️ سبق تسجيلها — تخطّي")
        return "already", []

    apply_filter = config.GMAIL_SCAN_MODE == "auto"
    # Label mode is a human-curated CV queue, so ambiguous names receive full local detection.
    fast_mode = config.GMAIL_FAST_MODE and apply_filter
    atts = msg.get("attachments") or []
    stats["attachments"] += len(atts)

    # لا مرفقات مدعومة (PDF/DOC/DOCX)
    if not atts:
        if apply_filter:
            email_log_id = repository.log_email(msg["id"], msg["sender"], msg["subject"],
                                                msg["received_at_ms"], 0)
            repository.log_step(email_log_id, "cv_filter", "skipped",
                             error="unsupported_attachment")
            repository.set_email_status(email_log_id, "skipped", "unsupported_attachment")
            gmail.mark_skipped(msg["id"])
            print("     ⏭️ لا مرفقات مدعومة — CV_Skipped [unsupported_attachment]")
            return "skipped_not_cv", []
        email_log_id = repository.log_email(msg["id"], msg["sender"], msg["subject"],
                                            msg["received_at_ms"], 0)
        repository.set_email_status(email_log_id, "no_attachment", "NO_SUPPORTED_ATTACHMENTS")
        gmail.mark(msg["id"], config.GMAIL_FAILED_LABEL)
        print("     ⚠️ لا مرفقات سير ذاتية")
        return "no_attachment", []

    # ---- طبقة الكشف المحلية (قبل AI) — كل مرفق يُحكم عليه مستقلًا ----
    cv_items = []  # [(att, pre_extracted_or_None)]
    skipped = []  # skip reason codes only — بلا filename أو نص مستخرج
    detection_errors = []  # error codes only; transient failures must not become permanent skips
    for i, att in enumerate(atts, start=1):
        is_cv, extracted, note = _detect_cv_attachment(
            gmail, msg["id"], att, fast_mode)
        file_ref = safe_log.mask_filename(att.get("filename"))
        safe_cv_reason = safe_log.cv_decision_reason_code(note) if is_cv else None
        if is_cv and safe_cv_reason is not None:
            cv_items.append((att, extracted))
            stats["cv_candidates"] += 1
            print(f"    🔎 مرفق #{i} {file_ref}: يبدو سيرة ذاتية [{safe_cv_reason}]")
        elif is_cv:
            detection_errors.append("PROCESSING_ERROR")
            stats["failed_attachments"] += 1
            print(f"    ❌ مرفق #{i} {file_ref}: فشل الكشف [PROCESSING_ERROR]")
        elif (safe_reason := safe_log.skip_reason_code(note)) is not None:
            skipped.append(safe_reason)
            print(f"    ⏭️ مرفق #{i} {file_ref}: استبعاد آمن [{safe_reason}] — لن يُرسل للذكاء الاصطناعي")
        else:
            code = safe_log.processing_error_code(note) or "PROCESSING_ERROR"
            detection_errors.append(code)
            stats["failed_attachments"] += 1
            print(f"    ❌ مرفق #{i} {file_ref}: فشل الكشف [{code}]")

    stats["skipped_attachments"] += len(skipped)

    # No CV and no detection error: record a terminal skip and exclude future watcher cycles.
    if not cv_items and not detection_errors:
        email_log_id = repository.log_email(msg["id"], msg["sender"], msg["subject"],
                                            msg["received_at_ms"], len(atts))
        for reason in skipped:
            repository.log_step(email_log_id, "cv_filter", "skipped", error=reason)
        message_reason = _aggregate_skip_reason(skipped)
        if message_reason is None:
            repository.log_step(email_log_id, "cv_filter", "failed", error="PROCESSING_ERROR")
            repository.set_email_status(email_log_id, "failed", "PROCESSING_ERROR")
            gmail.mark(msg["id"], config.GMAIL_FAILED_LABEL)
            print("     ❌ فشل قرار الكشف [PROCESSING_ERROR]")
            return "failed", []
        repository.set_email_status(email_log_id, "skipped", message_reason)
        gmail.mark_skipped(msg["id"])
        print(f"     ⏭️ Skipped - not a CV [CV_Skipped:{message_reason}]")
        return "skipped_not_cv", []

    # ---- الآن فقط: أنشئ سجل الإيميل وعالج مرفقات السير عبر AI ----
    email_log_id = repository.log_email(msg["id"], msg["sender"], msg["subject"],
                                        msg["received_at_ms"], len(atts))
    for reason in skipped:
        repository.log_step(email_log_id, "cv_filter", "skipped", error=reason)
    for code in detection_errors:
        repository.log_step(email_log_id, "cv_filter", "failed", error=code)
    results, strong_all = (["failed"] if detection_errors else []), []
    for att, pre in cv_items:
        try:
            status, strong = process_attachment(
                gmail, msg["id"], att, email_log_id, stats, repository, pre)
            results.append(status)
            strong_all += strong
            if status == "processed":
                stats["processed_attachments"] += 1
        except Exception as e:
            results.append("failed")
            stats["failed_attachments"] += 1
            code = safe_log.safe_error(e)
            repository.log_step(email_log_id, "store", "failed", error=code)
            print(f"       ❌ فشل [{code}]")

    # فشل مرفق واحد حقيقي يكفي لعدم وسم الإيميل CV_Processed — حتى لو نجح مرفق آخر
    # (schema الحالي بلا partial_failed، فنستخدم failed مع رسالة ثابتة منقّحة).
    if "failed" in results:
        repository.set_email_status(email_log_id, "failed", "ATTACHMENT_PROCESSING_FAILED")
        gmail.mark(msg["id"], config.GMAIL_FAILED_LABEL)
        return "failed", strong_all
    if "processed" in results:
        repository.set_email_status(email_log_id, "processed")
        gmail.mark(msg["id"], config.GMAIL_PROCESSED_LABEL)
        return "processed", strong_all
    # لا فشل ولا نجاح → كل المرفقات مكررة
    repository.set_email_status(email_log_id, "duplicate", "ALL_ATTACHMENTS_DUPLICATE")
    gmail.mark(msg["id"], config.GMAIL_PROCESSED_LABEL)
    return "duplicate", []


def _notify_strong_matches(gmail: GmailClient, strong: list[dict],
                           recipient: str | None):
    if not (strong and recipient):
        return
    lines = [f"- {s['name']} ← {s['job_title']} ({s['score']:.0f}/100)" for s in strong]
    body = ("مطابقات قوية جديدة في نظام فلترة السير الذاتية:\n\n" + "\n".join(lines)
            + "\n\n(ترشيح مبدئي آلي — القرار النهائي للموظف المسؤول)")
    try:
        gmail.send_notification(recipient,
                                f"🟢 {len(strong)} مطابقة قوية جديدة", body)
        print(f"  📧 أُرسل تنبيه إلى {safe_log.mask_email(recipient)}")
    except Exception as e:
        print(f"  ⚠️ فشل إرسال التنبيه [{safe_log.safe_error(e)}]")


def run_once(context: GmailTenantContext, *, gmail: GmailClient | None = None,
             repository: service_storage.ServiceStorage | None = None,
             credential_loader=None) -> dict:
    """Run one explicitly tenant-bound worker cycle.

    There is no default organization. The Dashboard never calls this function.
    """
    if not isinstance(context, GmailTenantContext):
        raise RuntimeError("GMAIL_TENANT_MAPPING_REQUIRED")
    repository = repository or service_storage.service_repository(
        context.organization_id, integration_id=context.integration_id)
    if (repository.organization_id != context.organization_id
            or repository.integration_id != context.integration_id):
        raise RuntimeError("GMAIL_TENANT_MAPPING_MISMATCH")
    integration = repository.gmail_integration()
    resolved_context = GmailTenantContext(
        organization_id=context.organization_id,
        integration_id=context.integration_id,
        external_account_id=integration.get("external_account_id"),
        secret_reference=integration.get("secret_reference"),
    )
    t0 = time.perf_counter()
    mode = "auto" if config.GMAIL_SCAN_MODE == "auto" else "label"
    effective_fast = config.GMAIL_FAST_MODE and mode == "auto"
    fast = "ON" if effective_fast else "OFF"
    query_mode = f"{mode}_{'fast' if effective_fast else 'full'}"
    print(f"🔄 بدء دورة معالجة... [Query mode: {query_mode} | حد الرسائل: {config.GMAIL_MAX_MESSAGES}]")
    gmail = gmail or GmailClient(
        resolved_context, credential_loader=credential_loader)
    messages = gmail.fetch_cv_messages()
    strong_all = []
    counts = {"processed": 0, "failed": 0, "duplicate": 0,
              "skipped_not_cv": 0, "no_attachment": 0, "already": 0}
    stats = {"attachments": 0, "cv_candidates": 0, "gemini_calls": 0,
             "saved": 0, "duplicates": 0, "matches": 0,
             "processed_attachments": 0, "failed_attachments": 0, "skipped_attachments": 0}
    if messages:
        print(f"  وُجدت {len(messages)} رسالة فيها مرفقات — بدء الفحص الذكي.")
        for msg in messages:
            try:
                outcome, strong = process_message(gmail, msg, stats, repository)
                counts[outcome] = counts.get(outcome, 0) + 1
                strong_all += strong
            except Exception as e:
                counts["failed"] += 1
                print(f"  ❌ خطأ غير متوقع [{safe_log.safe_error(e)}] "
                      f"في الرسالة {safe_log.short_id(msg['id'])}")
        integration_config = integration.get("configuration") or {}
        notification_email = (integration_config.get("notification_email")
                              if isinstance(integration_config, dict) else None)
        _notify_strong_matches(gmail, strong_all, notification_email)
    else:
        print("  لا رسائل مطابقة للبحث.")

    elapsed = time.perf_counter() - t0
    print("=" * 52)
    print("Fast Gmail Scan Summary:")
    print("  - Query used       : configured_query")
    print(f"  - Query mode       : {query_mode}")
    print(f"  - Scan mode        : {mode} | Fast Mode: {fast}")
    print(f"  - Max messages     : {config.GMAIL_MAX_MESSAGES}")
    print(f"  - Messages checked : {len(messages)}")
    print(f"  - Attachments found: {stats['attachments']}")
    print(f"  - Possible CVs     : {stats['cv_candidates']}")
    print(f"  - Gemini calls     : {stats['gemini_calls']}")
    print(f"  - Saved candidates : {stats['saved']}")
    print(f"  - Matches created  : {stats['matches']}")
    print(f"  - Skipped not CV   : {counts['skipped_not_cv']}")
    print(f"  - Duplicates       : {stats['duplicates']}")
    print(f"  - Processed        : {counts['processed']}")
    print(f"  - Failed           : {counts['failed']}")
    print(f"  - Processed attachments : {stats['processed_attachments']}")
    print(f"  - Failed attachments    : {stats['failed_attachments']}")
    print(f"  - Skipped attachments   : {stats['skipped_attachments']}")
    print(f"  - Time elapsed     : {elapsed:.1f}s")
    print("=" * 52)
    print("✅ انتهت الدورة.")
    return {
        "query": "configured_query", "query_mode": query_mode,
        "scan_mode": mode,
        "fast_mode": effective_fast, "max_messages": config.GMAIL_MAX_MESSAGES,
        "messages_checked": len(messages), "attachments": stats["attachments"],
        "possible_cvs": stats["cv_candidates"], "gemini_calls": stats["gemini_calls"],
        "saved": stats["saved"], "matches": stats["matches"],
        "processed_attachments": stats["processed_attachments"],
        "failed_attachments": stats["failed_attachments"],
        "skipped_attachments": stats["skipped_attachments"],
        "duplicates": stats["duplicates"], "skipped_not_cv": counts["skipped_not_cv"],
        "already": counts["already"], "processed": counts["processed"],
        "failed": counts["failed"], "elapsed_sec": round(elapsed, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Resume Screening Pipeline")
    parser.add_argument("--loop", action="store_true",
                        help=f"تشغيل مستمر كل {config.POLL_INTERVAL_MINUTES} دقيقة")
    args = parser.parse_args()

    config.check_required(
        "SUPABASE_URL", "SUPABASE_SERVICE_KEY",
        "GMAIL_ORGANIZATION_ID", "GMAIL_INTEGRATION_ID")
    config.require_ai_key()  # يتحقق من مفتاح المزوّد المختار (gemini أو anthropic)

    # قفل ingestion المشترك (المستدعي الخارجي هو المالك — run_once لا يأخذه بنفسه):
    # يمنع التشغيل اليدوي أثناء دورة watcher أو سحب من الداشبورد، والعكس.
    if args.loop:
        interval = max(1.0, config.POLL_INTERVAL_MINUTES) * 60
        print(f"♻️ وضع التشغيل المستمر (كل {config.POLL_INTERVAL_MINUTES} دقيقة) — Ctrl+C للإيقاف")
        while True:
            try:
                # القفل يُحتجز أثناء الدورة فقط — يُحرَّر قبل الانتظار
                with scoped_ingestion_lock(config.GMAIL_INTEGRATION_ID) as acquired:
                    if not acquired:
                        print("Ingestion already running; cycle skipped")
                    else:
                        run_once(GmailTenantContext(
                            config.GMAIL_ORGANIZATION_ID,
                            config.GMAIL_INTEGRATION_ID))
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f"❌ خطأ غير متوقع [{safe_log.safe_error(e)}] — سيُعاد المحاولة")
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                print("\n👋 تم الإيقاف.")
                break
    else:
        with scoped_ingestion_lock(config.GMAIL_INTEGRATION_ID) as acquired:
            if not acquired:
                # عملية سحب أخرى تعمل (watcher/داشبورد) — خروج نظيف بلا Gmail/Gemini/كتابة
                print("Ingestion already running")
                return
            run_once(GmailTenantContext(
                config.GMAIL_ORGANIZATION_ID,
                config.GMAIL_INTEGRATION_ID))


if __name__ == "__main__":
    main()
