"""Matching Engine — حساب درجة توافق المرشح مع الوظيفة (من 100).

حتمي بالكامل (بدون AI) لضمان ثبات النتائج وقابلية التفسير:
  30% المهارات المطلوبة | 20% الخبرة | 15% التخصص | 10% الشهادات
  10% الموقع | 10% اللغة | 5% عوامل إضافية
شرط must_have فاشل → السقف 40 مع ذكر السبب.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# --- قاموس مرادفات المهارات (قابل للتوسعة من prompts/synonyms.json) ---
DEFAULT_SYNONYMS: dict[str, list[str]] = {
    "excel": ["microsoft excel", "ms excel", "اكسل", "إكسل"],
    "word": ["microsoft word", "ms word", "وورد"],
    "powerpoint": ["ms powerpoint", "بوربوينت"],
    "sap": ["sap erp", "sap fico"],
    "quickbooks": ["quick books", "كويك بوكس"],
    "bank reconciliation": ["reconciliations", "التسويات البنكية", "تسويات بنكية"],
    "journal entries": ["القيود اليومية", "قيود يومية", "قيود محاسبية"],
    "vat": ["ضريبة القيمة المضافة", "value added tax", "zatca"],
    "social media": ["سوشال ميديا", "وسائل التواصل", "social media marketing"],
    "seo": ["search engine optimization", "تحسين محركات البحث"],
    "google ads": ["adwords", "اعلانات قوقل", "إعلانات جوجل"],
    "python": ["بايثون"],
    "javascript": ["js", "جافا سكريبت"],
    "sql": ["mysql", "postgresql", "sql server"],
    "customer service": ["خدمة العملاء", "خدمة عملاء"],
    "arabic": ["العربية", "عربي"],
    "english": ["الإنجليزية", "الانجليزية", "انجليزي"],
    # --- مدن (لمطابقة الموقع عربي/إنجليزي) ---
    "riyadh": ["الرياض"],
    "jeddah": ["جدة", "جده"],
    "dammam": ["الدمام"],
    "khobar": ["الخبر"],
    "makkah": ["مكة", "مكه", "mecca"],
    "madinah": ["المدينة المنورة", "المدينه", "medina"],
    "abha": ["أبها", "ابها"],
    "tabuk": ["تبوك"],
    "jubail": ["الجبيل"],
    "taif": ["الطائف"],
    "buraidah": ["بريدة", "بريده", "القصيم", "qassim"],
}

# تقارب التخصصات: (تخصص الوظيفة → التخصصات القريبة)
ADJACENT_SPECIALIZATIONS: dict[str, list[str]] = {
    "accounting": ["operations", "admin"],
    "sales": ["marketing", "customer_service"],
    "marketing": ["sales"],
    "it_software": ["it_infrastructure", "engineering"],
    "it_infrastructure": ["it_software"],
    "hr": ["admin", "operations"],
    "engineering": ["it_software", "operations"],
    "operations": ["admin", "engineering"],
    "customer_service": ["sales", "admin"],
    "admin": ["hr", "operations"],
}

LEVEL_RANK = {"basic": 1, "intermediate": 2, "fluent": 3, "native": 4}


def _load_synonyms() -> dict[str, list[str]]:
    path = Path(__file__).resolve().parent.parent / "prompts" / "synonyms.json"
    syn = dict(DEFAULT_SYNONYMS)
    if path.exists():
        try:
            syn.update(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            pass
    return syn


def _norm(s: str) -> str:
    s = (s or "").lower().strip()
    s = re.sub(r"[أإآ]", "ا", s)
    s = re.sub(r"ة\b", "ه", s)
    s = re.sub(r"\s+", " ", s)
    return s


def _skill_in_text(skill: str, haystack: str, synonyms: dict) -> bool:
    """هل المهارة (أو أحد مرادفاتها) موجودة في نص المرشح؟"""
    skill_n = _norm(skill)
    variants = {skill_n}
    for canon, alts in synonyms.items():
        group = {_norm(canon), *(_norm(a) for a in alts)}
        if skill_n in group:
            variants |= group
    return any(v and v in haystack for v in variants)


def compute_match(candidate: dict, job: dict, requirements: list[dict]) -> dict:
    """يحسب درجة التوافق.

    candidate: صف من جدول candidates (dict) + اختياريًا 'raw_text'
    job: صف من جدول jobs
    requirements: صفوف job_requirements [{type, value, level}, ...]
    """
    synonyms = _load_synonyms()

    # نص المرشح المجمع للبحث فيه
    cand_lists = []
    for f in ("skills", "software_skills", "certifications", "strengths", "recommended_roles"):
        v = candidate.get(f) or []
        cand_lists += [str(x) for x in (v if isinstance(v, list) else [v])]
    haystack = _norm(" | ".join(cand_lists) + " | " + str(candidate.get("cv_summary") or "")
                     + " | " + str(candidate.get("job_title") or "")
                     + " | " + str(candidate.get("raw_text") or "")[:15000])

    req = {t: [] for t in ("required_skill", "preferred_skill", "certification",
                           "language", "must_have", "nice_to_have")}
    for r in requirements:
        if r.get("type") in req:
            req[r["type"]].append(r)

    breakdown: dict[str, dict] = {}
    reasons: list[str] = []
    misses: list[str] = []

    # --- الأوزان (تُعاد التوزئة إذا لا شهادات مطلوبة) ---
    w_skills, w_exp, w_cert = 30.0, 20.0, 10.0
    if not req["certification"]:
        w_skills, w_exp, w_cert = 35.0, 25.0, 0.0

    # 1) المهارات المطلوبة
    matched_sk, missing_sk = [], []
    for r in req["required_skill"]:
        (matched_sk if _skill_in_text(r["value"], haystack, synonyms) else missing_sk).append(r["value"])
    total_sk = len(req["required_skill"])
    pts = round(w_skills * len(matched_sk) / total_sk, 1) if total_sk else w_skills
    breakdown["skills"] = {"points": pts, "max": w_skills, "matched": matched_sk, "missing": missing_sk}
    if matched_sk:
        reasons.append(f"يمتلك {len(matched_sk)}/{total_sk} من المهارات المطلوبة: {'، '.join(matched_sk)}")
    if missing_sk:
        misses.append(f"مهارات مطلوبة غير مذكورة: {'، '.join(missing_sk)}")

    # 2) سنوات الخبرة
    years = candidate.get("years_of_experience")
    min_years = float(job.get("minimum_years_experience") or 0)
    if years is None:
        pts_exp = w_exp * 0.5
        misses.append("سنوات الخبرة غير مذكورة في السيرة")
    elif min_years <= 0 or float(years) >= min_years:
        pts_exp = w_exp
        reasons.append(f"خبرة {years} سنة (المطلوب {min_years}+)")
        if min_years > 0 and float(years) > 2 * min_years:
            misses.append("قد يكون Overqualified — خبرته ضعف المطلوب")
    else:
        pts_exp = round(w_exp * float(years) / min_years, 1)
        misses.append(f"خبرة {years} سنة أقل من المطلوب ({min_years})")
    breakdown["experience"] = {"points": pts_exp, "max": w_exp, "candidate_years": years, "required": min_years}

    # 3) التخصص
    c_spec = _norm(str(candidate.get("specialization") or "other"))
    j_spec = _norm(str(job.get("required_specialization") or ""))
    if c_spec == j_spec:
        pts_spec = 15.0
        reasons.append("التخصص مطابق تمامًا")
    elif c_spec in [_norm(x) for x in ADJACENT_SPECIALIZATIONS.get(j_spec, [])]:
        pts_spec = 8.0
        misses.append(f"التخصص قريب وليس مطابقًا ({c_spec})")
    else:
        pts_spec = 0.0
        misses.append(f"التخصص مختلف: {c_spec} بدل {j_spec}")
    breakdown["specialization"] = {"points": pts_spec, "max": 15.0}

    # 4) الشهادات
    matched_ct, missing_ct = [], []
    for r in req["certification"]:
        (matched_ct if _skill_in_text(r["value"], haystack, synonyms) else missing_ct).append(r["value"])
    pts_cert = round(w_cert * len(matched_ct) / len(req["certification"]), 1) if req["certification"] else 0.0
    breakdown["certifications"] = {"points": pts_cert, "max": w_cert, "matched": matched_ct, "missing": missing_ct}
    if matched_ct:
        reasons.append(f"شهادات متحققة: {'، '.join(matched_ct)}")
    if missing_ct:
        misses.append(f"شهادات مطلوبة ناقصة: {'، '.join(missing_ct)}")

    # 5) الموقع
    j_loc = _norm(str(job.get("location") or ""))
    c_city = _norm(str(candidate.get("city") or candidate.get("current_location") or ""))
    if not j_loc:
        pts_loc = 10.0
    elif j_loc and c_city and (j_loc in c_city or c_city in j_loc
                               or _skill_in_text(j_loc, c_city, synonyms)):
        pts_loc = 10.0
        reasons.append(f"نفس المدينة ({candidate.get('city')})")
    elif any(k in haystack for k in ("relocat", "استعداد للانتقال", "قابل للانتقال")):
        pts_loc = 4.0
        misses.append("مدينة مختلفة لكنه مستعد للانتقال")
    elif not c_city:
        pts_loc = 3.0
        misses.append("المدينة غير مذكورة في السيرة")
    else:
        pts_loc = 0.0
        misses.append(f"المدينة مختلفة: {candidate.get('city')} بدل {job.get('location')}")
    breakdown["location"] = {"points": pts_loc, "max": 10.0}

    # 6) اللغات
    cand_langs = {(_norm(l.get("language", "")) if isinstance(l, dict) else _norm(str(l))):
                  (l.get("level", "intermediate") if isinstance(l, dict) else "intermediate")
                  for l in (candidate.get("languages") or [])}
    lang_reqs = req["language"]
    if not lang_reqs:
        pts_lang = 10.0
    else:
        share = 10.0 / len(lang_reqs)
        pts_lang = 0.0
        for r in lang_reqs:
            want = _norm(r["value"])
            want_level = LEVEL_RANK.get((r.get("level") or "intermediate").lower(), 2)
            found = None
            for lang, level in cand_langs.items():
                if _skill_in_text(want, lang, synonyms) or want in lang:
                    found = LEVEL_RANK.get(level, 2)
                    break
            if found is None:
                misses.append(f"اللغة المطلوبة غير مذكورة: {r['value']}")
            elif found >= want_level:
                pts_lang += share
                reasons.append(f"يجيد {r['value']} بالمستوى المطلوب")
            else:
                pts_lang += share / 2
                misses.append(f"مستوى {r['value']} أقل من المطلوب")
        pts_lang = round(pts_lang, 1)
    breakdown["languages"] = {"points": pts_lang, "max": 10.0}

    # 7) عوامل إضافية (5)
    pts_extra = 0.0
    pref_hits = [r["value"] for r in req["preferred_skill"] if _skill_in_text(r["value"], haystack, synonyms)]
    pts_extra += min(2, len(pref_hits))
    nice_hits = [r["value"] for r in req["nice_to_have"] if _skill_in_text(r["value"], haystack, synonyms)]
    pts_extra += min(2, len(nice_hits))
    sal = candidate.get("expected_salary_amount")
    if sal and job.get("salary_min") and job.get("salary_max"):
        if float(job["salary_min"]) <= float(sal) <= float(job["salary_max"]):
            pts_extra += 1
            reasons.append("الراتب المتوقع ضمن نطاق الوظيفة")
        else:
            misses.append(f"الراتب المتوقع ({sal}) خارج نطاق الوظيفة")
    if pref_hits:
        reasons.append(f"مهارات مفضلة إضافية: {'، '.join(pref_hits)}")
    breakdown["extras"] = {"points": pts_extra, "max": 5.0,
                           "preferred_matched": pref_hits, "nice_to_have_matched": nice_hits}

    # --- Hard Filter: شروط must_have ---
    hard_failed = False
    for r in req["must_have"]:
        if not _skill_in_text(r["value"], haystack, synonyms):
            hard_failed = True
            misses.insert(0, f"⛔ شرط إلزامي غير متحقق: {r['value']}")

    total = round(sum(b["points"] for b in breakdown.values()), 1)
    if hard_failed and total > 40:
        breakdown["hard_filter_cap"] = {"points": round(40 - total, 1), "max": 0,
                                        "note": "سقف 40 بسبب شرط إلزامي فاشل"}
        total = 40.0

    # --- الشرح العربي (Template حتمي من الـ breakdown) ---
    tier = ("مرشح قوي 🟢" if total >= 75 else "مناسب 🟡" if total >= 60
            else "ضعيف التوافق 🟠" if total >= 40 else "غير متوافق 🔴")
    explanation = f"النتيجة {total}/100 — {tier}."
    if reasons:
        explanation += "\nأسباب الترشيح: " + "؛ ".join(reasons[:5]) + "."
    if misses:
        explanation += "\nنقاط النقص: " + "؛ ".join(misses[:5]) + "."
    explanation += "\n(ترشيح مبدئي آلي — القرار النهائي للموظف المسؤول)"

    return {
        "total_score": total,
        "score_breakdown": breakdown,
        "match_reasons": reasons,
        "exclusion_reasons": misses,
        "hard_filter_failed": hard_failed,
        "explanation_ar": explanation,
    }
