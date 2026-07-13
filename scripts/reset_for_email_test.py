"""تنظيف بيانات HireLens التجريبية استعدادًا لاختبار رحلة Gmail الكاملة.

    python scripts/reset_for_email_test.py                  # معاينة فقط (لا حذف)
    python scripts/reset_for_email_test.py --confirm-delete # ينفّذ الحذف فعليًا

يحذف بيانات العمل فقط (بالترتيب الآمن للعلاقات) + ملفات السير في bucket (cvs).
لا يمسّ: users / الجداول خارج القائمة / bucket نفسه / .env / credentials.json / token.json.
لا يطبع أي أسرار.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import config  # noqa: E402
import storage  # noqa: E402

SENTINEL = "00000000-0000-0000-0000-000000000000"

# (اسم الجدول, عمود المفتاح المستخدم للحذف الشامل) — بالترتيب الآمن (الأبناء أولًا)
DELETE_ORDER = [
    ("candidate_job_matches", "id"),
    ("candidate_status_history", "id"),
    ("candidate_tags", "candidate_id"),   # مفتاح مركّب — لا عمود id
    ("processing_logs", "id"),
    ("resumes", "id"),
    ("email_logs", "id"),
    ("job_requirements", "id"),
    ("candidates", "id"),
    ("jobs", "id"),
]
# لا تُحذف أبدًا
PROTECTED = {"users", "tags", "system_config", "app_settings"}


def _count(db, table: str, col: str) -> int | None:
    try:
        return db.table(table).select(col, count="exact").limit(1).execute().count
    except Exception as e:
        print(f"  ⚠️ {table}: غير موجود أو خطأ — يُتجاوز ({str(e)[:50]})")
        return None


def _list_storage_files(db) -> list[str]:
    """يمشي على مجلدات bucket cvs ويجمع مسارات كل الملفات."""
    bucket = db.storage.from_(config.SUPABASE_STORAGE_BUCKET)
    found: list[str] = []

    def walk(prefix: str, depth: int = 0):
        if depth > 6:
            return
        try:
            items = bucket.list(prefix) or []
        except Exception:
            return
        for it in items:
            name = it.get("name")
            if not name:
                continue
            path = f"{prefix}/{name}" if prefix else name
            # ملف حقيقي له metadata؛ المجلد غالبًا id=None
            if it.get("id") is None and it.get("metadata") is None:
                walk(path, depth + 1)
            else:
                found.append(path)
    walk("")
    return found


def main() -> int:
    confirm = "--confirm-delete" in sys.argv
    print("=" * 56)
    print("HireLens — تنظيف بيانات الاختبار")
    print("الوضع:", "🔴 حذف فعلي (--confirm-delete)" if confirm else "🟡 معاينة فقط")
    print("=" * 56)

    config.check_required("SUPABASE_URL", "SUPABASE_SERVICE_KEY")
    db = storage.db()
    print("Supabase: متصل ✓   |   Bucket:", config.SUPABASE_STORAGE_BUCKET)
    print("AI_PROVIDER:", config.AI_PROVIDER)
    print("-" * 56)

    # 1) معاينة الأعداد
    print("سجلات ستُحذف من كل جدول:")
    total = 0
    counts = {}
    for table, col in DELETE_ORDER:
        n = _count(db, table, col)
        if n is not None:
            counts[table] = n
            total += n
            print(f"  {table:26} : {n}")
    files = _list_storage_files(db)
    print(f"  {'ملفات Storage (cvs)':26} : {len(files)}")
    print("-" * 56)
    print(f"إجمالي السجلات: {total}   |   الملفات: {len(files)}")
    print("محميّة (لن تُحذف):", ", ".join(sorted(PROTECTED)))

    if not confirm:
        print("\n🟡 معاينة فقط — لم يُحذف شيء.")
        print("للتنفيذ: python scripts/reset_for_email_test.py --confirm-delete")
        return 0

    # 2) الحذف الفعلي
    print("\n🔴 بدء الحذف...")
    for table, col in DELETE_ORDER:
        if table not in counts:
            continue
        try:
            db.table(table).delete().neq(col, SENTINEL).execute()
            print(f"  ✔ حُذف {table}")
        except Exception as e:
            print(f"  ⚠️ فشل حذف {table}: {str(e)[:60]}")

    # 3) حذف ملفات Storage (لا يُحذف bucket نفسه)
    if files:
        try:
            db.storage.from_(config.SUPABASE_STORAGE_BUCKET).remove(files)
            print(f"  ✔ حُذف {len(files)} ملف من Storage")
        except Exception as e:
            print(f"  ⚠️ فشل حذف ملفات Storage: {str(e)[:60]}")

    # 4) تحقق نهائي
    print("-" * 56)
    print("التحقق بعد الحذف:")
    for table, col in DELETE_ORDER:
        if table in counts:
            print(f"  {table:26} : {_count(db, table, col)}")
    print("\n✅ اكتمل التنظيف.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
