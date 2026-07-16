"""فحص أمني للقراءة فقط: خصوصية bucket السير الذاتية + تحقق best-effort من RLS.

    python scripts/check_supabase_security.py

لا يطبع أي مفتاح أو قيمة سرية. كل نتيجة PASS/FAIL/UNKNOWN صريحة —
حالة غير مؤكَّدة (استثناء، قيمة مجهولة، جدول فارغ بلا دليل قاطع) لا تُعتبر أبدًا PASS.
لا يعدّل أي بيانات.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import config  # noqa: E402

SENSITIVE_TABLES = [
    "organizations", "organization_members", "organization_invitations",
    "organization_integrations",
    "users", "candidates", "resumes", "jobs", "job_requirements",
    "candidate_job_matches", "email_logs", "processing_logs",
    "tags", "candidate_tags", "candidate_status_history",
]


def _bucket_attr(bucket, name: str):
    if isinstance(bucket, dict):
        return bucket.get(name)
    return getattr(bucket, name, None)


def check_bucket_private() -> str:
    """يرجع PASS | FAIL | UNKNOWN — لا يفترض private عند عدم اليقين."""
    try:
        from supabase import create_client
        # Read-only administrative metadata check; no tenant business table access.
        admin_client = create_client(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)
        buckets = admin_client.storage.list_buckets()
    except Exception as e:
        print(f"UNKNOWN: تعذّر جلب قائمة buckets [{type(e).__name__}].")
        return "UNKNOWN"

    target = None
    for b in buckets:
        if _bucket_attr(b, "id") == config.SUPABASE_STORAGE_BUCKET or \
           _bucket_attr(b, "name") == config.SUPABASE_STORAGE_BUCKET:
            target = b
            break

    if target is None:
        print(f"FAIL: bucket '{config.SUPABASE_STORAGE_BUCKET}' غير موجود في Supabase Storage.")
        return "FAIL"

    is_public = _bucket_attr(target, "public")
    if is_public is True:
        print("FAIL: خطر حرج: bucket السير الذاتية عام. يجب جعله Private فورًا.")
        return "FAIL"
    if is_public is False:
        print(f"PASS: bucket '{config.SUPABASE_STORAGE_BUCKET}' خاص (public=false).")
        return "PASS"
    print(f"UNKNOWN: قيمة public غير معروفة للـ bucket ({is_public!r}) — "
          "تحقّق يدويًا من Supabase → Storage → إعدادات الـ bucket.")
    return "UNKNOWN"


def check_rls() -> str:
    """يرجع PASS | FAIL | UNKNOWN.

    هذا الفحص best-effort فقط عبر عميل anon، ولا يمكنه إثبات PASS بشكل قاطع أبدًا:
    استجابة فارغة قد تعني أن RLS يعمل، أو قد تعني فقط أن الجدول فارغ — لا فرق بينهما من
    طرف العميل. الفحص الموثوق الوحيد هو استعلام rowsecurity في security_hardening.sql
    (يُشغَّل يدويًا في Supabase → SQL Editor).
    """
    anon_key = os.getenv("SUPABASE_ANON_KEY")
    if not anon_key:
        print("UNKNOWN: لا يمكن اختبار anon access بدون SUPABASE_ANON_KEY — "
              "تحقّق يدويًا عبر استعلام RLS في security_hardening.sql (Supabase → SQL Editor).")
        return "UNKNOWN"

    try:
        from supabase import create_client
        anon_client = create_client(config.SUPABASE_URL, anon_key)
    except Exception as e:
        print(f"UNKNOWN: تعذّر إنشاء عميل anon [{type(e).__name__}].")
        return "UNKNOWN"

    any_fail = False
    any_unknown = False
    for table in SENSITIVE_TABLES:
        try:
            r = anon_client.table(table).select("*").limit(1).execute()
        except Exception as e:
            print(f"UNKNOWN: {table} — لا يمكن الحكم من نوع الخطأ [{type(e).__name__}].")
            any_unknown = True
            continue
        if r.data:
            print(f"FAIL: جدول {table} يُرجع بيانات لعميل anon — راجع RLS/policies فورًا.")
            any_fail = True
        else:
            print(f"UNKNOWN: {table} لم يُرجع صفوفًا لعميل anon — قد يعني RLS يعمل، "
                  "أو أن الجدول فارغ فعلًا. لا يمكن الجزم من هذا وحده.")
            any_unknown = True

    if any_fail:
        return "FAIL"
    if any_unknown:
        return "UNKNOWN"
    return "PASS"  # لن يصل هذا المسار عمليًا ما دام أي جدول فارغ يُصنَّف UNKNOWN دائمًا


def main() -> int:
    config.check_required("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
    print("=== فحص أمني لـ Supabase (قراءة فقط) ===")
    bucket_result = check_bucket_private()
    print()
    rls_result = check_rls()
    print()

    results = {bucket_result, rls_result}
    if "FAIL" in results:
        overall = "FAIL"
    elif "UNKNOWN" in results:
        overall = "UNKNOWN"
    else:
        overall = "PASS"

    print(f"bucket: {bucket_result} | RLS (best-effort): {rls_result}")
    print(f"النتيجة الإجمالية: {overall}")
    if overall != "PASS":
        print("ملاحظة: UNKNOWN لا تعني آمن — راجع الأسطر أعلاه واستعلام RLS اليدوي في "
              "security_hardening.sql قبل الوثوق بأي شيء لم يظهر PASS صريحة.")
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
