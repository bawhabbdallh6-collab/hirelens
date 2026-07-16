"""اختبار سريع لمحلّل Gemini — لا يطبع المفتاح ولا النص الكامل.

    python scripts/test_gemini_parser.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# كونسول Windows الافتراضي cp1252 يكسر طباعة العربية — نفرض UTF-8 (كما في pipeline.py)
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

SAMPLE_CV = ("Ahmed Mohammed, Mechanical Engineer, 5 years experience, Riyadh, "
             "skills: AutoCAD, HVAC, English")


def main() -> int:
    # Keep the live smoke-test dependencies lazy. unittest discovery can then
    # inspect this file without importing an AI SDK, reading provider settings,
    # or creating any possibility of an external request.
    import config
    import ai_parser

    # 1) التأكد من الإعدادات (بدون طباعة المفتاح)
    print("AI_PROVIDER =", config.AI_PROVIDER)
    if config.AI_PROVIDER != "gemini":
        print("⚠️ AI_PROVIDER ليس gemini — عيّنه في .env لاختبار Gemini.")
        return 1
    try:
        config.require_ai_key()
    except RuntimeError as e:
        print("❌", e)
        return 1
    print("GEMINI_API_KEY: موجود ✓   |   GEMINI_MODEL =", config.GEMINI_MODEL)

    # 2) تحليل سيرة تجريبية
    try:
        r = ai_parser.parse_with_gemini(SAMPLE_CV)
    except ai_parser.AIParseError as e:
        print("❌ فشل التحليل:", e)
        return 1

    # 3) طباعة حقول مختارة فقط
    print("\n--- نتيجة الاستخراج ---")
    print("full_name          :", r.get("full_name"))
    print("specialization     :", r.get("specialization"))
    print("years_of_experience:", r.get("years_of_experience"))
    print("skills             :", r.get("skills"))
    print("confidence_score   :", r.get("confidence_score"))
    print("\n✅ Gemini يعمل.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
