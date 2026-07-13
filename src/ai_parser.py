"""تحليل نص السيرة الذاتية عبر مزوّد ذكاء اصطناعي → JSON متحقق منه.

يدعم مزوّدين (يُختار عبر config.AI_PROVIDER في .env):
    gemini    → Google Gemini (الافتراضي)
    anthropic → Claude

الاستخدام العام يبقى كما هو: parse_cv_text(raw_text) -> dict
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Optional

import config

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "extract_prompt.txt"

LIST_FIELDS = ["education", "certifications", "skills", "software_skills", "languages",
               "previous_companies", "projects", "strengths", "weaknesses",
               "recommended_roles", "missing_information"]

_anthropic_client = None   # عميل Anthropic (كسول)
_gemini_client = None      # عميل Gemini (كسول)


class AIParseError(Exception):
    """فشل تحليل السيرة عبر الذكاء الاصطناعي."""


def _anthropic():
    """عميل Anthropic — يُستورد كسولًا حتى لا يلزم تثبيته عند استخدام Gemini."""
    global _anthropic_client
    if _anthropic_client is None:
        import anthropic
        if not config.ANTHROPIC_API_KEY:
            raise AIParseError("ANTHROPIC_API_KEY غير موجود في .env")
        _anthropic_client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    return _anthropic_client


def _gemini():
    """عميل Gemini — يُستورد كسولًا حتى لا يلزم تثبيته عند استخدام Claude."""
    global _gemini_client
    if _gemini_client is None:
        try:
            from google import genai
        except ImportError as e:
            raise AIParseError("مكتبة google-genai غير مثبتة — "
                               "شغّل: pip install -r requirements.txt") from e
        if not config.GEMINI_API_KEY:
            raise AIParseError("مفتاح Gemini غير موجود في .env")
        _gemini_client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _gemini_client


def _system_prompt() -> str:
    if not PROMPT_PATH.exists():
        raise AIParseError(f"ملف البرومبت غير موجود: {PROMPT_PATH}")
    return PROMPT_PATH.read_text(encoding="utf-8")


def _extract_json(text: str) -> dict:
    """يزيل أي Markdown أو نص زائد ويرجع الـ JSON — يرمي خطأ إذا الناتج غير صالح."""
    text = text.strip()
    # إزالة أسوار الكود إن وُجدت رغم التعليمات
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # آخر محاولة: اقتصاص من أول { إلى آخر }
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    raise AIParseError("ناتج النموذج ليس JSON صالحًا")


def normalize_saudi_phone(phone: str | None) -> str | None:
    """يحوّل رقم الجوال السعودي إلى الصيغة الدولية +966 إن أمكن — وإلا يعيده كما هو."""
    if not phone:
        return None
    digits = re.sub(r"[^\d+]", "", str(phone))
    if digits.startswith("+966"):
        return digits
    if digits.startswith("00966"):
        return "+966" + digits[5:]
    if digits.startswith("966") and len(digits) == 12:
        return "+" + digits
    if digits.startswith("05") and len(digits) == 10:
        return "+966" + digits[1:]
    if digits.startswith("5") and len(digits) == 9:
        return "+966" + digits
    return digits or None


def _validate(parsed: dict) -> dict:
    """تحقق وتطبيع: لا حقول ناقصة، لا تخصص خارج القائمة، ثقة بين 0 و 1."""
    if not isinstance(parsed, dict):
        raise AIParseError("الناتج ليس كائن JSON")

    out = dict(parsed)
    out["full_name"] = (str(out.get("full_name") or "").strip() or "غير معروف")

    for f in LIST_FIELDS:
        v = out.get(f)
        out[f] = v if isinstance(v, list) else ([] if v in (None, "") else [v])

    spec = str(out.get("specialization") or "other").strip().lower()
    out["specialization"] = spec if spec in config.SPECIALIZATIONS else "other"

    out["phone"] = normalize_saudi_phone(out.get("phone"))
    email = str(out.get("email") or "").strip().lower()
    out["email"] = email if re.fullmatch(r"[\w.+-]+@[\w-]+\.[\w.]+", email or "") else None

    try:
        conf = float(out.get("confidence_score"))
    except (TypeError, ValueError):
        conf = 0.5
    out["confidence_score"] = max(0.0, min(1.0, conf))

    years = out.get("years_of_experience")
    if years is not None:
        try:
            out["years_of_experience"] = max(0.0, float(years))
        except (TypeError, ValueError):
            out["years_of_experience"] = None

    sal = out.get("expected_salary")
    if not (isinstance(sal, dict) and sal.get("amount")):
        out["expected_salary"] = None

    return out


def _parse_json_with_retry(text: str, fix_fn) -> dict:
    """يحاول تحليل JSON؛ عند الفشل يطلب إصلاح النص مرة واحدة فقط (بدون إعادة تحليل السيرة)."""
    try:
        return _extract_json(text)
    except AIParseError:
        try:
            fixed = fix_fn(text)
        except Exception as e:
            raise AIParseError(f"تعذّر إصلاح ناتج JSON: {e}") from e
        return _extract_json(fixed)  # يرمي خطأ واضح إن فشل مرة ثانية


# ---------- Anthropic (Claude) ----------
def parse_with_anthropic(raw_text: str) -> dict:
    """يحلّل السيرة عبر Claude ويرجع بيانات المرشح كـ dict متحقق منه."""
    import anthropic

    def _ask(user_content: str) -> str:
        try:
            resp = _anthropic().messages.create(
                model=config.CLAUDE_MODEL, max_tokens=4096, temperature=0,
                system=_system_prompt(),
                messages=[{"role": "user", "content": user_content}])
        except (anthropic.APIStatusError, anthropic.APIConnectionError,
                anthropic.AnthropicError) as e:
            # رسالة ثابتة بلا أي محتوى ديناميكي من SDK (قد يعكس أجزاءً من الطلب/الرد)
            raise AIParseError("AI provider error [AI_PARSE_ERROR]") from e
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    text = _ask(f"نص السيرة الذاتية:\n\n{raw_text[:50000]}")
    parsed = _parse_json_with_retry(
        text, lambda bad: _ask(f"أصلح هذا الناتج ليصبح JSON صالحًا فقط بلا أي نص إضافي:\n\n{bad}"))
    return _validate(parsed)


# ---------- Google Gemini ----------
def parse_with_gemini(raw_text: str) -> dict:
    """يحلّل السيرة عبر Gemini ويرجع بيانات المرشح كـ dict متحقق منه."""
    client = _gemini()

    def _ask(user_content: str) -> str:
        from google.genai import types
        # الأخطاء العابرة (ضغط مؤقت على خوادم Google) تستحق إعادة محاولة قصيرة
        # قبل وسم الإيميل CV_Failed — وإلا تعلق سير سليمة بسبب 503 عابر.
        for attempt in range(3):
            try:
                resp = client.models.generate_content(
                    model=config.GEMINI_MODEL,
                    contents=user_content,
                    config=types.GenerateContentConfig(
                        system_instruction=_system_prompt(),
                        temperature=0,
                        response_mime_type="application/json",
                    ),
                )
                return resp.text or ""
            except Exception as e:  # SDK يرفع أنواع أخطاء متعددة
                # str(e) يُستخدم هنا فقط داخليًا لتحديد إن كان الخطأ عابرًا — لا يدخل
                # في رسالة AIParseError النهائية المخزَّنة/المعروضة (قد يحمل تفاصيل غير آمنة)
                transient = any(k in str(e) for k in
                                ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "overloaded"))
                if transient and attempt < 2:
                    time.sleep(4 * (attempt + 1))
                    continue
                raise AIParseError("AI provider error [AI_PARSE_ERROR]") from e

    text = _ask(f"نص السيرة الذاتية:\n\n{raw_text[:50000]}")
    parsed = _parse_json_with_retry(
        text, lambda bad: _ask(f"أصلح هذا الناتج ليصبح JSON صالحًا فقط بلا أي نص إضافي:\n\n{bad}"))
    return _validate(parsed)


# ---------- نقطة الدخول الموحّدة ----------
def parse_cv_text(raw_text: str) -> dict:
    """يحلّل السيرة عبر المزوّد المختار في .env (AI_PROVIDER) ويرجع dict متحقق منه."""
    if not (raw_text or "").strip():
        raise AIParseError("نص السيرة فارغ")

    provider = config.AI_PROVIDER
    if provider == "gemini":
        return parse_with_gemini(raw_text)
    if provider == "anthropic":
        return parse_with_anthropic(raw_text)
    raise AIParseError(f"مزوّد غير مدعوم AI_PROVIDER={provider} — استخدم gemini أو anthropic")
