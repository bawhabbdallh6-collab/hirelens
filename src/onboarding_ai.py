"""Narrow, optional AI boundary for onboarding assistance.

This module is deliberately incapable of provisioning users, organizations,
subscriptions, SQL, or secrets.  Callers pass document bytes explicitly and
receive suggestions only; deterministic workflow code owns every decision.
"""
from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from typing import Any, Protocol


ALLOWED_SUGGESTION_FIELDS = frozenset({
    "legal_name_ar", "legal_name_en", "commercial_registration_number",
    "vat_number", "industry", "company_size", "city",
})
FORBIDDEN_AI_CAPABILITIES = frozenset({
    "create_user", "create_organization", "activate_subscription",
    "read_secrets", "execute_sql", "use_service_role", "accept_legal_terms",
})


@dataclass(frozen=True)
class OnboardingAIResult:
    confidence: float = 0.0
    suggestions: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    welcome_draft: str | None = None
    provider_status: str = "disabled"


class OnboardingAIAdapter(Protocol):
    """Suggestion-only adapter. Implementations receive no clients or keys."""

    def analyze_document(self, document: bytes, *, mime_type: str,
                         provided_fields: dict[str, str]) -> dict[str, Any]: ...

    def draft_welcome(self, safe_context: dict[str, str]) -> str: ...


def _document_prompt(provided_fields: dict[str, str]) -> str:
    known = json.dumps(provided_fields, ensure_ascii=False)
    return (
        "استخرج من مستند المنشأة قيمًا مقترحة فقط. لا تدّعِ تحققًا حكوميًا، "
        "ولا تستنتج قيمة غير ظاهرة. أعد JSON فقط بالشكل: "
        '{"confidence":0.0,"suggestions":{"legal_name_ar":"",'
        '"legal_name_en":"","commercial_registration_number":"",'
        '"industry":"","city":""},"warnings":[]}. '
        f"القيم التي أدخلها المستخدم للمقارنة فقط: {known}"
    )


def _parse_provider_json(value: Any) -> dict[str, Any]:
    text = str(value or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("AI_RESPONSE_INVALID")
    parsed = json.loads(text[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("AI_RESPONSE_INVALID")
    return parsed


class ConfiguredDocumentAIAdapter:
    """Lazy document adapter; credentials never enter UI state or repr."""

    def __init__(self, *, provider: str, api_key: str, model: str):
        self._provider = str(provider or "").strip().lower()
        self._api_key = str(api_key or "").strip()
        self._model = str(model or "").strip()

    def __repr__(self) -> str:
        return f"ConfiguredDocumentAIAdapter(provider={self._provider!r})"

    def analyze_document(self, document: bytes, *, mime_type: str,
                         provided_fields: dict[str, str]) -> dict[str, Any]:
        prompt = _document_prompt(provided_fields)
        if self._provider == "gemini":
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=self._api_key)
            response = client.models.generate_content(
                model=self._model,
                contents=[
                    types.Part.from_bytes(data=document, mime_type=mime_type),
                    prompt,
                ],
                config=types.GenerateContentConfig(
                    temperature=0, response_mime_type="application/json"),
            )
            return _parse_provider_json(getattr(response, "text", ""))
        if self._provider == "anthropic":
            import anthropic
            media_type = str(mime_type or "")
            block_type = "document" if media_type == "application/pdf" else "image"
            client = anthropic.Anthropic(api_key=self._api_key)
            response = client.messages.create(
                model=self._model,
                max_tokens=900,
                temperature=0,
                messages=[{"role": "user", "content": [
                    {
                        "type": block_type,
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": base64.b64encode(document).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": prompt},
                ]}],
            )
            text = "".join(
                str(getattr(block, "text", ""))
                for block in getattr(response, "content", [])
                if getattr(block, "type", "") == "text"
            )
            return _parse_provider_json(text)
        raise RuntimeError("AI_PROVIDER_UNSUPPORTED")

    def draft_welcome(self, safe_context: dict[str, str]) -> str:
        return ""


def configured_document_adapter(config_obj: Any) -> ConfiguredDocumentAIAdapter | None:
    """Build an optional adapter from already-filtered Dashboard settings."""
    provider = str(getattr(config_obj, "AI_PROVIDER", "") or "").lower()
    if provider == "gemini":
        key = str(getattr(config_obj, "GEMINI_API_KEY", "") or "")
        model = str(getattr(config_obj, "GEMINI_MODEL", "") or "")
    elif provider == "anthropic":
        key = str(getattr(config_obj, "ANTHROPIC_API_KEY", "") or "")
        model = str(getattr(config_obj, "CLAUDE_MODEL", "") or "")
    else:
        return None
    return (ConfiguredDocumentAIAdapter(
        provider=provider, api_key=key, model=model)
            if key.strip() and model.strip() else None)


def _safe_result(raw: Any, *, low_confidence_threshold: float) -> OnboardingAIResult:
    if not isinstance(raw, dict):
        return OnboardingAIResult(
            warnings=("AI_RESPONSE_INVALID",), provider_status="warning")
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    source = raw.get("suggestions") if isinstance(raw.get("suggestions"), dict) else {}
    suggestions = {
        str(key): str(value).strip()[:200]
        for key, value in source.items()
        if key in ALLOWED_SUGGESTION_FIELDS and str(value).strip()
    }
    warnings = [
        str(code)[:64] for code in (raw.get("warnings") or [])
        if str(code).replace("_", "").isalnum()
    ][:20]
    if confidence < low_confidence_threshold:
        warnings.append("AI_LOW_CONFIDENCE_MANUAL_REVIEW")
    welcome = str(raw.get("welcome_draft") or "").strip()[:2000] or None
    return OnboardingAIResult(
        confidence=confidence,
        suggestions=suggestions,
        warnings=tuple(dict.fromkeys(warnings)),
        welcome_draft=welcome,
        provider_status="ok" if confidence >= low_confidence_threshold else "warning",
    )


def review_document_optional(adapter: OnboardingAIAdapter | None,
                             document: bytes, *, mime_type: str,
                             provided_fields: dict[str, str],
                             low_confidence_threshold: float = 0.70,
                             max_document_bytes: int = 10 * 1024 * 1024,
                             ) -> OnboardingAIResult:
    """Return suggestions or a safe warning; AI failure never blocks payment."""
    if adapter is None:
        return OnboardingAIResult()
    if not isinstance(document, (bytes, bytearray)) or not document:
        return OnboardingAIResult(
            warnings=("AI_DOCUMENT_EMPTY",), provider_status="warning")
    if len(document) > max_document_bytes:
        return OnboardingAIResult(
            warnings=("AI_DOCUMENT_TOO_LARGE",), provider_status="warning")
    safe_fields = {
        key: str(value)[:200]
        for key, value in provided_fields.items()
        if key in ALLOWED_SUGGESTION_FIELDS
    }
    try:
        raw = adapter.analyze_document(
            bytes(document), mime_type=str(mime_type)[:80],
            provided_fields=safe_fields)
    except Exception:
        return OnboardingAIResult(
            warnings=("AI_PROVIDER_UNAVAILABLE",), provider_status="warning")
    return _safe_result(raw, low_confidence_threshold=low_confidence_threshold)


def draft_welcome_optional(adapter: OnboardingAIAdapter | None,
                           safe_context: dict[str, str]) -> str | None:
    """Draft copy only. The notification worker still owns actual delivery."""
    if adapter is None:
        return None
    allowed = {"organization_name", "plan_name", "support_email"}
    context = {key: str(value)[:200] for key, value in safe_context.items()
               if key in allowed}
    try:
        return str(adapter.draft_welcome(context)).strip()[:2000] or None
    except Exception:
        return None


__all__ = [
    "ALLOWED_SUGGESTION_FIELDS", "FORBIDDEN_AI_CAPABILITIES",
    "OnboardingAIResult", "OnboardingAIAdapter",
    "ConfiguredDocumentAIAdapter", "configured_document_adapter",
    "review_document_optional",
    "draft_welcome_optional",
]
