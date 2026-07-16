"""Moyasar REST client for trusted backends only (workers / Edge mirror).

Security contract:
- The secret key lives only in trusted processes. ``config.py`` strips
  ``MOYASAR_SECRET_KEY`` from the Dashboard process, and this module refuses to
  construct a client without a key (fail closed) instead of falling back.
- No method ever returns, logs, or embeds the secret key or a raw provider
  response. Responses are reduced to an explicit allow-list of fields, and all
  errors carry a machine error code only.
- Amounts are integer halalas end to end. The client validates amount,
  currency, and organization metadata before trusting any invoice as paid.
- Retries are bounded and applied to idempotent GET requests only.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from base64 import b64encode
from typing import Any

import httpx

import config


DEFAULT_TIMEOUT_SECONDS = 15.0
GET_RETRY_ATTEMPTS = 2          # retries after the first attempt (GET only)
RETRY_BACKOFF_SECONDS = 0.5
MAX_AMOUNT_HALALAS = 10_000_000  # 100,000 SAR — سقف وقائي للنسخة الأولى
ALLOWED_CURRENCIES = frozenset({"SAR"})

_INVOICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9\-_]{8,120}$")


class MoyasarError(RuntimeError):
    """Safe provider error: machine code only, never a raw response or key."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


def payload_hash(payload: Any) -> str:
    """Deterministic sha256 of a provider payload for audit without storing it."""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clean_id(value: Any, *, error_code: str) -> str:
    text = str(value or "").strip()
    if not _INVOICE_ID_PATTERN.fullmatch(text):
        raise MoyasarError(error_code)
    return text


def _clean_amount(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise MoyasarError("AMOUNT_MUST_BE_INTEGER_HALALAS")
    if not 0 < value <= MAX_AMOUNT_HALALAS:
        raise MoyasarError("AMOUNT_OUT_OF_RANGE")
    return value


def _clean_currency(value: Any) -> str:
    currency = str(value or "").strip().upper()
    if currency not in ALLOWED_CURRENCIES:
        raise MoyasarError("CURRENCY_NOT_ALLOWED")
    return currency


def _card_last_four(source: dict) -> str | None:
    masked = str(source.get("number") or "")
    digits = re.sub(r"[^0-9]", "", masked)[-4:]
    return digits if len(digits) == 4 else None


def _sanitize_payment(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise MoyasarError("PROVIDER_RESPONSE_INVALID")
    source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
    return {
        "id": str(raw.get("id") or ""),
        "status": str(raw.get("status") or "").lower(),
        "amount": raw.get("amount"),
        "currency": str(raw.get("currency") or "").upper(),
        "payment_method": str(source.get("type") or "") or None,
        "card_network": str(source.get("company") or "") or None,
        "card_last_four": _card_last_four(source),
        "paid_at": raw.get("paid_at") or raw.get("created_at"),
    }


def _sanitize_metadata(raw: Any) -> dict:
    metadata = raw if isinstance(raw, dict) else {}
    return {
        key: str(metadata.get(key) or "")
        for key in ("organization_id", "plan_code", "subscription_id", "period")
        if metadata.get(key)
    }


def _sanitize_invoice(raw: Any) -> dict:
    """Allow-list projection of a Moyasar invoice; raw payload is never exposed."""
    if not isinstance(raw, dict):
        raise MoyasarError("PROVIDER_RESPONSE_INVALID")
    payments = raw.get("payments")
    sanitized_payments = []
    if isinstance(payments, list):
        for item in payments:
            try:
                sanitized_payments.append(_sanitize_payment(item))
            except MoyasarError:
                continue
    return {
        "id": str(raw.get("id") or ""),
        "status": str(raw.get("status") or "").lower(),
        "amount": raw.get("amount"),
        "currency": str(raw.get("currency") or "").upper(),
        "description": str(raw.get("description") or "")[:400],
        "url": str(raw.get("url") or ""),
        "created_at": raw.get("created_at"),
        "expired_at": raw.get("expired_at"),
        "metadata": _sanitize_metadata(raw.get("metadata")),
        "payments": sanitized_payments,
        "payload_hash": payload_hash(raw),
    }


class MoyasarClient:
    """Minimal hosted-invoices client. Trusted backend use only."""

    def __init__(self, secret_key: str | None = None, *,
                 base_url: str | None = None,
                 timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 transport: Any = None,
                 sleeper: Any = time.sleep):
        key = str(secret_key if secret_key is not None
                  else getattr(config, "MOYASAR_SECRET_KEY", "")).strip()
        if not key:
            raise MoyasarError("MOYASAR_SECRET_KEY_REQUIRED")
        self._auth_header = "Basic " + b64encode(
            f"{key}:".encode("utf-8")).decode("ascii")
        self._base_url = str(base_url or getattr(
            config, "MOYASAR_API_BASE", "https://api.moyasar.com/v1")).rstrip("/")
        if not self._base_url.startswith("https://"):
            raise MoyasarError("MOYASAR_API_BASE_MUST_BE_HTTPS")
        self._timeout = float(timeout_seconds)
        self._transport = transport
        self._sleep = sleeper

    def __repr__(self) -> str:  # never expose the key or the auth header
        return f"MoyasarClient(base_url={self._base_url!r}, key=***)"

    __str__ = __repr__

    # ---------- transport ----------
    def _send(self, method: str, path: str, payload: dict | None) -> Any:
        url = f"{self._base_url}/{path.lstrip('/')}"
        headers = {"Authorization": self._auth_header,
                   "Accept": "application/json"}
        if self._transport is not None:
            return self._transport(method=method, url=url, json=payload,
                                   headers=headers, timeout=self._timeout)
        return httpx.request(method, url, json=payload, headers=headers,
                             timeout=self._timeout)

    def _request(self, method: str, path: str, *,
                 payload: dict | None = None) -> Any:
        attempts = 1 + (GET_RETRY_ATTEMPTS if method == "GET" else 0)
        last_code = "PROVIDER_REQUEST_FAILED"
        for attempt in range(attempts):
            try:
                response = self._send(method, path, payload)
            except MoyasarError:
                raise
            except Exception:
                # Never chain the transport exception: it may embed the
                # Authorization header or request internals.
                last_code = "PROVIDER_UNREACHABLE"
                response = None
            if response is not None:
                status = int(getattr(response, "status_code", 0))
                if 200 <= status < 300:
                    try:
                        return response.json()
                    except Exception:
                        raise MoyasarError("PROVIDER_RESPONSE_INVALID") from None
                if status in (401, 403):
                    raise MoyasarError("PROVIDER_AUTH_REJECTED")
                if status == 404:
                    raise MoyasarError("PROVIDER_RESOURCE_NOT_FOUND")
                if status == 429 or 500 <= status < 600:
                    last_code = "PROVIDER_TEMPORARILY_UNAVAILABLE"
                else:
                    raise MoyasarError("PROVIDER_REQUEST_REJECTED")
            if attempt + 1 < attempts:
                self._sleep(RETRY_BACKOFF_SECONDS * (attempt + 1))
        raise MoyasarError(last_code)

    # ---------- invoices ----------
    def create_invoice(self, *, amount_halalas: int, currency: str,
                       description: str, organization_id: str,
                       plan_code: str, callback_url: str | None = None,
                       success_url: str | None = None,
                       expired_at: str | None = None) -> dict:
        """Create one hosted invoice. Metadata always carries the tenant."""
        amount = _clean_amount(amount_halalas)
        clean_currency = _clean_currency(currency)
        organization = str(organization_id or "").strip()
        if not organization:
            raise MoyasarError("TENANT_CONTEXT_REQUIRED")
        for url_value in (callback_url, success_url):
            if url_value is not None and not str(url_value).startswith("https://"):
                raise MoyasarError("CALLBACK_URL_MUST_BE_HTTPS")
        payload: dict[str, Any] = {
            "amount": amount,
            "currency": clean_currency,
            "description": str(description or "HireLens subscription")[:255],
            "metadata": {
                "organization_id": organization,
                "plan_code": str(plan_code or "").strip().lower(),
            },
        }
        if callback_url:
            payload["callback_url"] = str(callback_url)
        if success_url:
            payload["success_url"] = str(success_url)
        if expired_at:
            payload["expired_at"] = str(expired_at)
        return _sanitize_invoice(self._request("POST", "invoices", payload=payload))

    def fetch_invoice(self, invoice_id: str) -> dict:
        clean = _clean_id(invoice_id, error_code="PROVIDER_INVOICE_ID_INVALID")
        return _sanitize_invoice(self._request("GET", f"invoices/{clean}"))

    def fetch_payment(self, payment_id: str) -> dict:
        clean = _clean_id(payment_id, error_code="PROVIDER_PAYMENT_ID_INVALID")
        return _sanitize_payment(self._request("GET", f"payments/{clean}"))

    def cancel_invoice(self, invoice_id: str) -> dict:
        clean = _clean_id(invoice_id, error_code="PROVIDER_INVOICE_ID_INVALID")
        return _sanitize_invoice(
            self._request("PUT", f"invoices/{clean}/cancel"))

    # ---------- server-side verification (the only trusted "paid" signal) ----------
    def verify_paid_invoice(self, invoice_id: str, *,
                            expected_amount_halalas: int,
                            expected_currency: str,
                            expected_organization_id: str) -> dict:
        """Fetch the invoice with the secret key and verify every claim.

        A redirect/success page or client callback parameter is never enough:
        this method is the single verification gate before any subscription
        activation.
        """
        expected_amount = _clean_amount(expected_amount_halalas)
        expected_curr = _clean_currency(expected_currency)
        expected_org = str(expected_organization_id or "").strip()
        if not expected_org:
            raise MoyasarError("TENANT_CONTEXT_REQUIRED")

        invoice = self.fetch_invoice(invoice_id)
        checks = (
            ("INVOICE_NOT_PAID", invoice.get("status") == "paid"),
            ("AMOUNT_MISMATCH", invoice.get("amount") == expected_amount),
            ("CURRENCY_MISMATCH", invoice.get("currency") == expected_curr),
            ("METADATA_ORGANIZATION_MISMATCH",
             invoice.get("metadata", {}).get("organization_id") == expected_org),
        )
        for error_code, passed in checks:
            if not passed:
                return {"ok": False, "status": "rejected",
                        "error_code": error_code, "invoice": invoice}

        paid_payment = next(
            (payment for payment in invoice.get("payments", [])
             if payment.get("status") == "paid"), None)
        return {"ok": True, "status": "verified", "invoice": invoice,
                "payment": paid_payment}


__all__ = [
    "MoyasarClient", "MoyasarError", "payload_hash",
    "DEFAULT_TIMEOUT_SECONDS", "MAX_AMOUNT_HALALAS", "ALLOWED_CURRENCIES",
]
