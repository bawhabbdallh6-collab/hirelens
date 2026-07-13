"""بيانات ديمو HireLens — تشغيل يدوي فقط، ولا يكتب شيئًا بدون --apply صراحةً.

    python scripts/seed_demo_data.py --dry-run   معاينة ما سيُكتب (بلا أي كتابة)
    python scripts/seed_demo_data.py --apply     الكتابة الفعلية (3 وظائف + 10 مرشحين + مطابقات)
    python scripts/seed_demo_data.py --clean     حذف بيانات الديمو فقط (المقيدة بمعايير العزل أدناه)

آلية العزل عن بيانات العميل الحقيقية (لا تغيير في schema):
  - كل وظيفة ديمو:   department = "Demo — تجريبي"
  - كل مرشح ديمو:   بريده demo.candidateNN@example.com (نطاق example.com محجوز عالميًا)
  - كل مرشح ديمو:   موسوم بتاغ "Demo" عبر جدولي tags/candidate_tags الموجودين أصلًا
  والتنظيف (--clean) يحذف حصريًا بهذه المعايير — لا يوجد أي خيار حذف شامل لقاعدة البيانات.

آمن لإعادة التشغيل أي عدد من المرات (upsert منطقي في كل الجداول — لا تكرار).
لا يستدعي Gemini إطلاقًا (المطابقة عبر matcher الحتمي فقط) ولا يرفع ملفات لـ Storage.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

import matcher  # noqa: E402
import storage  # noqa: E402

DEMO_DEPT = "Demo — تجريبي"
DEMO_EMAIL_SUFFIX = "@example.com"
DEMO_EMAIL_PREFIX = "demo.candidate"
DEMO_TAG = "Demo"
TARGET_TABLES = ["jobs", "job_requirements", "candidates",
                 "candidate_job_matches", "tags", "candidate_tags"]

# ===================== الوظائف الثلاث (سوق سعودي واقعي) =====================
JOBS = [
    {
        "job": {"job_title": "مهندس ميكانيكي", "department": DEMO_DEPT,
                "required_specialization": "engineering", "minimum_years_experience": 5,
                "location": "الرياض", "salary_min": 10000, "salary_max": 16000},
        "reqs": [("required_skill", "HVAC", None),
                 ("required_skill", "AutoCAD", None),
                 ("required_skill", "Revit", None),
                 ("preferred_skill", "مشاريع مستشفيات", None),
                 ("language", "العربية", "fluent")],
    },
    {
        "job": {"job_title": "محاسب عام", "department": DEMO_DEPT,
                "required_specialization": "accounting", "minimum_years_experience": 3,
                "location": "جدة", "salary_min": 7000, "salary_max": 11000},
        "reqs": [("required_skill", "Excel", None),
                 ("required_skill", "ERP", None),
                 ("required_skill", "التقارير المالية", None),
                 ("required_skill", "ضريبة القيمة المضافة", None),
                 ("language", "العربية", "fluent")],
    },
    {
        "job": {"job_title": "مهندس شبكات", "department": DEMO_DEPT,
                "required_specialization": "it_infrastructure", "minimum_years_experience": 2,
                "location": "الرياض", "salary_min": 8000, "salary_max": 13000},
        "reqs": [("required_skill", "Cisco", None),
                 ("required_skill", "VLAN", None),
                 ("required_skill", "OSPF", None),
                 ("required_skill", "Firewall", None),
                 ("certification", "CCNA", None),
                 ("language", "العربية", "fluent")],
    },
]

# ===================== 10 مرشحين وهميين =====================
# التوزيع مصمم بحساب معادلة matcher الفعلية: 3 أقوياء (≥75) + 4 متوسطون (60-74)
# + 3 ضعفاء (<40). كل البيانات وهمية بالكامل: أسماء عربية شائعة غير حقيقية،
# بريد example.com (نطاق محجوز للتوثيق)، جوال تسلسلي +9665000000NN واضح أنه تجريبي.
_seq = iter(range(1, 100))


def _cand(name, spec, years, city, job_title, skills, certs=(), summary="",
          strengths=(), weaknesses=(), missing=()):
    n = next(_seq)
    return {
        "full_name": name,
        "email": f"{DEMO_EMAIL_PREFIX}{n:02d}{DEMO_EMAIL_SUFFIX}",
        "phone": f"+96650000{n:04d}",
        "specialization": spec,
        "years_of_experience": years,
        "city": city,
        "job_title": job_title,
        "skills": list(skills),
        "software_skills": [],
        "certifications": list(certs),
        "languages": [{"language": "العربية", "level": "native"},
                      {"language": "English", "level": "intermediate"}],
        "education": [], "previous_companies": [], "projects": [],
        "strengths": list(strengths), "weaknesses": list(weaknesses),
        "recommended_roles": [],
        "missing_information": list(missing),
        "cv_summary": summary,
        "confidence_score": 0.93,
    }


CANDIDATES = [
    # ===== أقوياء (واحد مثالي لكل وظيفة — كل المهارات + المدينة + الخبرة) =====
    _cand("فهد الحربي (تجريبي)", "engineering", 6, "الرياض", "مهندس ميكانيكي أول",
          ["HVAC", "AutoCAD", "Revit", "مشاريع مستشفيات"],
          summary="مهندس ميكانيكي بخبرة 6 سنوات في أنظمة التكييف المركزي وتصميم مشاريع "
                  "المستشفيات بالرياض، متمكن من AutoCAD وRevit.",
          strengths=["خبرة مباشرة في مشاريع المستشفيات", "إتقان أدوات التصميم الهندسي"],
          missing=["لم يذكر الراتب المتوقع"]),
    _cand("نورة السبيعي (تجريبي)", "accounting", 4, "جدة", "محاسبة عامة",
          ["Excel", "ERP", "التقارير المالية", "ضريبة القيمة المضافة"],
          summary="محاسبة بخبرة 4 سنوات في إعداد التقارير المالية والإقرارات الضريبية "
                  "على أنظمة ERP بجدة.",
          strengths=["خبرة عملية في إقرارات ضريبة القيمة المضافة", "دقة عالية في الإقفالات الشهرية"],
          missing=["لم تذكر الشهادات المهنية"]),
    _cand("خالد الزهراني (تجريبي)", "it_infrastructure", 3, "الرياض", "مهندس شبكات",
          ["Cisco", "VLAN", "OSPF", "Firewall"], certs=["CCNA"],
          summary="مهندس شبكات بخبرة 3 سنوات في تشغيل وصيانة شبكات Cisco وجدران الحماية "
                  "بالرياض، حاصل على CCNA.",
          strengths=["شهادة CCNA سارية", "خبرة تشغيلية في بيئات إنتاجية"],
          missing=["لم يذكر خبرة سحابية"]),
    # ===== متوسطون (نقص مهارة/مدينة/خبرة — الدرجة المحسوبة 60-74) =====
    _cand("سعود القحطاني (تجريبي)", "engineering", 5, "جدة", "مهندس ميكانيكي",
          ["HVAC", "AutoCAD"],
          summary="مهندس ميكانيكي بخبرة 5 سنوات في أنظمة التكييف بجدة.",
          strengths=["خبرة جيدة في HVAC"],
          weaknesses=["لا يجيد Revit"],
          missing=["لم يذكر استعداده للانتقال إلى الرياض"]),
    _cand("ماجد العتيبي (تجريبي)", "engineering", 12, "الرياض", "مهندس ميكانيكي أول",
          ["AutoCAD"],
          summary="مهندس ميكانيكي بخبرة 12 سنة في التصميم الميكانيكي العام بالرياض.",
          strengths=["خبرة طويلة"],
          weaknesses=["مهاراته المذكورة محدودة مقارنة بمتطلبات الوظيفة"],
          missing=["لم يذكر خبرة HVAC أو Revit"]),
    _cand("ريم المطيري (تجريبي)", "accounting", 2, "جدة", "محاسبة",
          ["Excel", "التقارير المالية"],
          summary="محاسبة بخبرة سنتين في الحسابات العامة وإعداد التقارير بجدة.",
          strengths=["أساس محاسبي جيد"],
          weaknesses=["الخبرة أقل من المطلوب بسنة"],
          missing=["لم تذكر خبرة ERP أو الضريبة"]),
    _cand("بدر الشهري (تجريبي)", "it_infrastructure", 2, "الرياض", "فني شبكات",
          ["Cisco", "VLAN"],
          summary="فني شبكات بخبرة سنتين في تجهيز الشبكات المحلية بالرياض.",
          strengths=["خبرة عملية في تجهيز الشبكات"],
          weaknesses=["بلا شهادة CCNA"],
          missing=["لم يذكر خبرة OSPF أو Firewall"]),
    # ===== ضعفاء / غير مطابقين (تخصصات بعيدة — الدرجة المحسوبة < 40) =====
    _cand("نايف الدوسري (تجريبي)", "customer_service", 2, "الدمام", "موظف خدمة عملاء",
          ["خدمة العملاء", "CRM"],
          summary="موظف خدمة عملاء بخبرة سنتين في قطاع الاتصالات بالدمام.",
          weaknesses=["تخصصه بعيد عن الوظائف المفتوحة"]),
    _cand("محمد عسيري (تجريبي)", "marketing", 4, "أبها", "أخصائي تسويق رقمي",
          ["Social Media", "SEO"],
          summary="أخصائي تسويق رقمي بخبرة 4 سنوات في إدارة الحملات بأبها.",
          weaknesses=["لا صلة لمهاراته بالوظائف المفتوحة"]),
    _cand("سارة الغامدي (تجريبي)", "admin", 1, "تبوك", "موظفة إدارية",
          ["إدارة المكاتب", "الأرشفة"],
          summary="موظفة إدارية بخبرة سنة في الأعمال المكتبية والأرشفة بتبوك.",
          weaknesses=["الخبرة قصيرة وتخصصها غير مطابق"]),
]


def _tier(score: float) -> str:
    return ("ترشيح قوي" if score >= 75 else "جيد" if score >= 60
            else "بحاجة مراجعة" if score >= 40 else "غير مناسب")


def _compute_local_matches() -> list[tuple[dict, float, str]]:
    """يحسب أفضل درجة لكل مرشح محليًا (matcher حتمي، بلا DB وبلا AI) — للمعاينة."""
    out = []
    for cand in CANDIDATES:
        reqs_by_job = [
            ({**item["job"]},
             [{"type": t, "value": v, "level": lvl} for t, v, lvl in item["reqs"]])
            for item in JOBS
        ]
        best = max(matcher.compute_match(cand, job, reqs)["total_score"]
                   for job, reqs in reqs_by_job)
        out.append((cand, best, _tier(best)))
    return out


def dry_run() -> None:
    """معاينة كاملة بلا أي اتصال كتابة (ولا حتى قراءة من Supabase)."""
    print("=== DRY-RUN — لن يُكتب أي شيء ===")
    print(f"الوظائف التي ستُضاف/تُحدَّث: {len(JOBS)}")
    for item in JOBS:
        print(f"  • {item['job']['job_title']} — {item['job']['location']} "
              f"(خبرة {item['job']['minimum_years_experience']}+ سنوات، "
              f"{len(item['reqs'])} شروط)")
    print(f"المرشحون الذين سيُضافون/يُحدَّثون: {len(CANDIDATES)}")
    tiers: dict[str, int] = {}
    for cand, best, tier in _compute_local_matches():
        tiers[tier] = tiers.get(tier, 0) + 1
        print(f"  • {cand['full_name']} — أفضل توافق متوقع {best:.0f} ({tier})")
    print(f"توزيع المستويات المتوقع: {tiers}")
    print(f"المطابقات التي ستُحسب: {len(CANDIDATES) * len(JOBS)} "
          f"({len(CANDIDATES)} مرشح × {len(JOBS)} وظائف) — matcher حتمي، بلا Gemini")
    print(f"الجداول المستهدفة عند --apply: {', '.join(TARGET_TABLES)}")
    print("للكتابة الفعلية: python scripts/seed_demo_data.py --apply")


def _upsert_job(db, job_data: dict, reqs: list) -> dict:
    """upsert منطقي: وظيفة الديمو تُحدَّد بـ (العنوان + قسم الديمو) — لا تكرار عند إعادة التشغيل."""
    existing = (db.table("jobs").select("id")
                .eq("job_title", job_data["job_title"])
                .eq("department", DEMO_DEPT).limit(1).execute().data)
    if existing:
        job_id = existing[0]["id"]
        db.table("jobs").update(job_data).eq("id", job_id).execute()
        # استبدال شروط وظيفة الديمو نفسها فقط (بيانات ديمو معزولة — ليست بيانات عميل)
        db.table("job_requirements").delete().eq("job_id", job_id).execute()
    else:
        job_id = db.table("jobs").insert(job_data).execute().data[0]["id"]
    rows = [{"job_id": job_id, "type": t, "value": v, "level": lvl}
            for t, v, lvl in reqs]
    db.table("job_requirements").insert(rows).execute()
    job = db.table("jobs").select("*").eq("id", job_id).execute().data[0]
    req_rows = db.table("job_requirements").select("*").eq("job_id", job_id).execute().data
    return {"job": job, "reqs": req_rows}


def _upsert_candidate(db, cand: dict) -> dict:
    """upsert بالبريد (فريد أصلًا في schema) — إعادة التشغيل تحدّث ولا تكرر."""
    existing = (db.table("candidates").select("id")
                .ilike("email", cand["email"]).limit(1).execute().data)
    if existing:
        row_id = existing[0]["id"]
        update = dict(cand)
        update.pop("current_status", None)  # لا نغيّر حالة قرّرها الموظف على مرشح ديمو موجود
        db.table("candidates").update(update).eq("id", row_id).execute()
        return db.table("candidates").select("*").eq("id", row_id).execute().data[0]
    return db.table("candidates").insert(cand).execute().data[0]


def _ensure_demo_tag(db) -> str:
    r = db.table("tags").upsert({"name": DEMO_TAG, "color": "#6366F1"},
                                on_conflict="name").execute()
    if r.data:
        return r.data[0]["id"]
    return db.table("tags").select("id").eq("name", DEMO_TAG).execute().data[0]["id"]


def apply_seed() -> None:
    db = storage.db()
    print(f"إنشاء/تحديث {len(JOBS)} وظائف ديمو (قسم: {DEMO_DEPT})...")
    job_rows = []
    for item in JOBS:
        result = _upsert_job(db, item["job"], item["reqs"])
        job_rows.append(result)
        print(f"  ✔ {result['job']['job_title']}")

    tag_id = _ensure_demo_tag(db)
    print(f"إنشاء/تحديث {len(CANDIDATES)} مرشحين ديمو (بريد {DEMO_EMAIL_SUFFIX}، تاغ {DEMO_TAG})...")
    tiers: dict[str, int] = {}
    for cand in CANDIDATES:
        row = _upsert_candidate(db, cand)
        db.table("candidate_tags").upsert(
            {"candidate_id": row["id"], "tag_id": tag_id},
            on_conflict="candidate_id,tag_id").execute()
        best = 0.0
        for jr in job_rows:
            m = matcher.compute_match(row, jr["job"], jr["reqs"])
            storage.save_match(row["id"], jr["job"]["id"], None, m)
            best = max(best, m["total_score"])
        tier = _tier(best)
        tiers[tier] = tiers.get(tier, 0) + 1
        print(f"  ✔ {cand['full_name']} — أفضل توافق {best:.0f} ({tier})")

    print(f"\nتوزيع المستويات: {tiers}")
    print("اكتمل — بيانات الديمو جاهزة. إعادة التشغيل آمنة (تحديث بلا تكرار).")
    print("للحذف لاحقًا (بيانات الديمو فقط): python scripts/seed_demo_data.py --clean")


def clean() -> None:
    """يحذف بيانات الديمو حصريًا بمعايير العزل — لا يقترب من أي بيانات حقيقية."""
    db = storage.db()
    jobs = db.table("jobs").delete().eq("department", DEMO_DEPT).execute().data
    cands = (db.table("candidates").delete()
             .like("email", f"{DEMO_EMAIL_PREFIX}%{DEMO_EMAIL_SUFFIX}").execute().data)
    print(f"حُذفت {len(jobs)} وظائف ديمو و{len(cands)} مرشحين ديمو "
          "(الشروط والمطابقات وروابط التاغ حُذفت تلقائيًا عبر cascade).")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="HireLens demo seeder — لا يكتب شيئًا بدون --apply صراحةً")
    parser.add_argument("--dry-run", action="store_true",
                        help="معاينة ما سيُكتب بلا أي كتابة")
    parser.add_argument("--apply", action="store_true",
                        help="الكتابة الفعلية (مطلوب صراحةً)")
    parser.add_argument("--clean", action="store_true",
                        help="حذف بيانات الديمو فقط (المعزولة بقسم/بريد الديمو)")
    args = parser.parse_args()

    if args.clean:
        clean()
        return 0
    if args.dry_run:
        dry_run()
        return 0
    if args.apply:
        apply_seed()
        return 0
    parser.print_help()
    print("\n⚠️ لم يُكتب أي شيء — استخدم --dry-run للمعاينة أو --apply للكتابة الفعلية.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
