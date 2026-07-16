"""Billing domain logic for HireLens (Moyasar hosted invoices, v1).

Trust model:
- Dashboard (user JWT + RLS) only reads billing rows and asks a reviewed Edge
  Function to open an invoice. It never sees the Moyasar secret key and can
  never write payment state (no RLS write policies exist).
- Trusted backends (Edge Function / worker) verify a payment **server-side**
  against Moyasar before calling one atomic, idempotent database RPC. The
  organization is always resolved from the internal ``billing_invoices`` row,
  never from a callback payload or query parameter.
- A success/redirect page alone activates nothing (:func:`handle_payment_redirect`).

Roles: billing is managed by Owner/Admin only. This module keeps its own gate
so the shared RBAC matrix (frozen by production tests) stays untouched.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from supabase import create_client

import config
import rbac
import tenant_context
from moyasar_client import MoyasarClient, MoyasarError


SUBSCRIPTION_STATUSES = frozenset({
    "trialing", "active", "past_due", "suspended", "canceled",
})
INVOICE_STATUSES = frozenset({
    "initiated", "paid", "failed", "expired", "canceled", "refunded",
})
BILLING_MANAGER_ROLES = frozenset({rbac.OWNER, rbac.ADMIN})
BILLING_TABLES = frozenset({
    "billing_plans", "organization_subscriptions",
    "billing_invoices", "payment_transactions",
})

SUBSCRIPTION_STATUS_AR = {
    "trialing": "تجريبي",
    "active": "نشط",
    "past_due": "متأخر السداد (فترة سماح)",
    "suspended": "موقوف",
    "canceled": "ملغى",
    "none": "لا يوجد اشتراك",
}
INVOICE_STATUS_AR = {
    "initiated": "بانتظار الدفع",
    "paid": "مدفوعة",
    "failed": "فشلت",
    "expired": "منتهية",
    "canceled": "ملغاة",
    "refunded": "مستردة",
}

_PLAN_COLUMNS = ("id, code, name_ar, name_en, price_halalas, currency, "
                 "billing_interval, cv_limit, user_limit, is_active")
_SUBSCRIPTION_COLUMNS = ("id, organization_id, plan_id, status, starts_at, "
                         "current_period_start, current_period_end, "
                         "grace_period_ends_at, canceled_at")
_INVOICE_COLUMNS = ("id, organization_id, provider, provider_invoice_id, "
                    "amount_halalas, currency, status, hosted_payment_url, "
                    "description, expires_at, paid_at, created_at")


class BillingError(RuntimeError):
    """Safe billing failure: machine error code only."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(error_code)


# ============================================================
# الأدوار — Owner/Admin فقط يديران الفوترة (بلا تعديل مصفوفة RBAC)
# ============================================================
def can_view_billing(role: Any) -> bool:
    return rbac.normalize_role(role) in BILLING_MANAGER_ROLES


def can_manage_billing(role: Any) -> bool:
    return rbac.normalize_role(role) in BILLING_MANAGER_ROLES


# ============================================================
# حالة الاشتراك الفعلية وقواعد الوصول
# ============================================================
def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def halalas_to_sar_text(amount_halalas: Any) -> str:
    try:
        amount = int(amount_halalas)
    except (TypeError, ValueError):
        return "-"
    riyals, halalas = divmod(amount, 100)
    return f"{riyals:,}.{halalas:02d}"


def effective_subscription_status(subscription: dict | None,
                                  now: datetime | None = None,
                                  grace_days: int | None = None) -> str:
    """Resolve the enforceable status from the stored row + clock.

    - انتهاء الفترة المدفوعة يحوّل active إلى past_due.
    - انقضاء فترة السماح يحوّل past_due إلى suspended.
    """
    if not subscription:
        return "none"
    now_value = now or datetime.now(timezone.utc)
    grace = timedelta(days=int(grace_days if grace_days is not None
                               else config.BILLING_GRACE_DAYS))
    status = str(subscription.get("status") or "").strip().lower()
    if status not in SUBSCRIPTION_STATUSES:
        return "none"
    period_end = _parse_ts(subscription.get("current_period_end"))
    if status == "active" and period_end is not None and now_value > period_end:
        status = "past_due"
    if status == "past_due":
        grace_end = _parse_ts(subscription.get("grace_period_ends_at"))
        if grace_end is None and period_end is not None:
            grace_end = period_end + grace
        if grace_end is not None and now_value > grace_end:
            return "suspended"
    return status


def subscription_access(effective_status: str) -> dict:
    """Capability flags the app consults; billing never widens RBAC."""
    status = str(effective_status or "none").strip().lower()
    if status in ("active", "trialing"):
        return {"status": status, "can_upload_cv": True, "can_create_job": True,
                "read_only": False, "message_ar": ""}
    if status == "past_due":
        return {"status": status, "can_upload_cv": True, "can_create_job": True,
                "read_only": False,
                "message_ar": "الاشتراك متأخر السداد — سدّد الفاتورة خلال فترة السماح لتفادي الإيقاف."}
    if status == "suspended":
        return {"status": status, "can_upload_cv": False, "can_create_job": False,
                "read_only": True,
                "message_ar": "الاشتراك موقوف — القراءة محدودة ولا يمكن رفع سير أو إنشاء وظائف حتى السداد."}
    if status == "canceled":
        return {"status": status, "can_upload_cv": False, "can_create_job": False,
                "read_only": True,
                "message_ar": "الاشتراك ملغى — وصول قراءة مؤقت حسب سياسة الاحتفاظ."}
    return {"status": "none", "can_upload_cv": True, "can_create_job": True,
            "read_only": False,
            "message_ar": "لا يوجد اشتراك مفعّل — اختر باقة لتفعيل الفوترة."}


# ============================================================
# قراءات الداشبورد (عميل المستخدم + RLS) — organization_id إجباري
# ============================================================
def _require_org(organization_id: Any) -> str:
    normalized = tenant_context.normalize_uuid(organization_id)
    if normalized is None:
        raise BillingError("TENANT_CONTEXT_REQUIRED")
    return normalized


def load_plans(user_client: Any) -> list[dict]:
    try:
        rows = (user_client.table("billing_plans").select(_PLAN_COLUMNS)
                .eq("is_active", True).order("price_halalas").execute().data)
        return [row for row in (rows or []) if isinstance(row, dict)]
    except Exception:
        raise BillingError("BILLING_PLANS_LOAD_FAILED") from None


def load_subscription(user_client: Any, organization_id: Any) -> dict | None:
    organization = _require_org(organization_id)
    try:
        rows = (user_client.table("organization_subscriptions")
                .select(_SUBSCRIPTION_COLUMNS)
                .eq("organization_id", organization).limit(1).execute().data)
    except Exception:
        raise BillingError("SUBSCRIPTION_LOAD_FAILED") from None
    if not rows:
        return None
    row = rows[0]
    if tenant_context.normalize_uuid(row.get("organization_id")) != organization:
        raise BillingError("CROSS_TENANT_RESPONSE_REJECTED")
    return row


def load_invoices(user_client: Any, organization_id: Any, *,
                  limit: int = 20) -> list[dict]:
    organization = _require_org(organization_id)
    try:
        rows = (user_client.table("billing_invoices").select(_INVOICE_COLUMNS)
                .eq("organization_id", organization)
                .order("created_at", desc=True)
                .limit(max(1, min(int(limit), 100))).execute().data)
    except Exception:
        raise BillingError("BILLING_INVOICES_LOAD_FAILED") from None
    safe_rows: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if tenant_context.normalize_uuid(row.get("organization_id")) != organization:
            raise BillingError("CROSS_TENANT_RESPONSE_REJECTED")
        safe_rows.append(row)
    return safe_rows


def _safe_hosted_url(value: Any) -> str:
    url = str(value or "").strip()
    match = re.fullmatch(r"https://([a-z0-9.-]+)(/.*)?", url)
    host = (match.group(1) if match else "").lower()
    if not match or not (host == "moyasar.com" or host.endswith(".moyasar.com")):
        raise BillingError("HOSTED_URL_INVALID")
    return url


def _invoke_response_dict(response: Any) -> dict:
    data = response
    for attribute in ("data", "json"):
        candidate = getattr(data, attribute, None)
        if callable(candidate):
            try:
                data = candidate()
                break
            except Exception:
                continue
        if candidate is not None:
            data = candidate
            break
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8", errors="replace")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise BillingError("BILLING_EDGE_RESPONSE_INVALID") from None
    if not isinstance(data, dict):
        raise BillingError("BILLING_EDGE_RESPONSE_INVALID")
    return data


def request_hosted_invoice(user_client: Any, *, organization_id: Any,
                           organization_role: Any, plan_code: str,
                           edge_function: str | None = None) -> dict:
    """Ask the reviewed Edge Function (user JWT) to open a hosted invoice.

    The Edge Function re-derives membership and role from the JWT and reads the
    price from ``billing_plans``; the values sent here are requests, not trust.
    """
    organization = _require_org(organization_id)
    if not can_manage_billing(organization_role):
        raise BillingError("BILLING_ROLE_FORBIDDEN")
    normalized_plan = str(plan_code or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{2,40}", normalized_plan):
        raise BillingError("PLAN_CODE_INVALID")
    if normalized_plan == "enterprise":
        raise BillingError("ENTERPRISE_CONTACT_SALES")
    function_name = str(edge_function if edge_function is not None
                        else config.BILLING_EDGE_FUNCTION).strip()
    if not function_name:
        raise BillingError("BILLING_DISABLED")
    try:
        response = user_client.functions.invoke(
            function_name,
            invoke_options={"body": {
                "organization_id": organization,
                "plan_code": normalized_plan,
            }},
        )
    except Exception:
        raise BillingError("BILLING_EDGE_INVOKE_FAILED") from None
    data = _invoke_response_dict(response)
    status = str(data.get("status") or "")
    if status not in ("created", "existing"):
        raise BillingError(str(data.get("error_code") or "BILLING_EDGE_REJECTED"))
    amount = data.get("amount_halalas")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise BillingError("BILLING_EDGE_RESPONSE_INVALID")
    currency = str(data.get("currency") or "").strip().upper()
    if currency != "SAR":
        raise BillingError("CURRENCY_NOT_ALLOWED")
    return {
        "status": status,
        "invoice_id": str(data.get("invoice_id") or ""),
        "hosted_payment_url": _safe_hosted_url(data.get("hosted_payment_url")),
        "amount_halalas": amount,
        "currency": currency,
    }


def handle_payment_redirect(query_params: Any) -> dict:
    """Pure redirect handler: NEVER activates anything.

    Whatever ``status=paid`` or ``message`` says in the URL, the only outcome
    is "verification pending" — activation happens exclusively after the
    trusted backend verifies the invoice with Moyasar server-side.
    """
    params = query_params if isinstance(query_params, dict) else {}
    raw_id = params.get("invoice_id") or params.get("id") or ""
    if isinstance(raw_id, (list, tuple)):
        raw_id = raw_id[0] if raw_id else ""
    invoice_id = str(raw_id).strip()
    if not re.fullmatch(r"[A-Za-z0-9\-_]{8,120}", invoice_id):
        invoice_id = ""
    return {
        "status": "verification_pending",
        "activated": False,
        "provider_invoice_id": invoice_id or None,
        "message_ar": "استلمنا إشعار العودة من صفحة الدفع — يُفعَّل الاشتراك فقط "
                      "بعد التحقق من العملية لدى ميسر عبر الخادم.",
    }


# ============================================================
# الخلفية الموثوقة (Service Role) — organization_id إجباري وصريح
# ============================================================
def _service_client(client_factory: Any = None) -> Any:
    if not config.SUPABASE_URL or not config.SUPABASE_SERVICE_KEY:
        raise BillingError("SERVICE_BILLING_CONFIG_REQUIRED")
    try:
        factory = client_factory or create_client
        return factory(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)
    except BillingError:
        raise
    except Exception:
        raise BillingError("SERVICE_CLIENT_CREATE_FAILED") from None


class BillingService:
    """Tenant-scoped billing operations for trusted workers.

    Mirrors ``service_storage.ServiceStorage``: the organization is validated
    before a client exists, is immutable afterwards, and every tenant query is
    scoped explicitly because service-role bypasses RLS.
    """

    def __init__(self, organization_id: Any, *, client_factory: Any = None):
        normalized = tenant_context.normalize_uuid(organization_id)
        if normalized is None:
            raise BillingError("TENANT_CONTEXT_REQUIRED")
        self._organization_id = normalized
        self._client = _service_client(client_factory)

    @property
    def organization_id(self) -> str:
        return self._organization_id

    def current_subscription(self) -> dict | None:
        try:
            rows = (self._client.table("organization_subscriptions")
                    .select(_SUBSCRIPTION_COLUMNS)
                    .eq("organization_id", self._organization_id)
                    .limit(1).execute().data)
        except Exception:
            raise BillingError("SUBSCRIPTION_LOAD_FAILED") from None
        return rows[0] if rows else None

    def find_open_invoice(self) -> dict | None:
        try:
            rows = (self._client.table("billing_invoices")
                    .select(_INVOICE_COLUMNS)
                    .eq("organization_id", self._organization_id)
                    .eq("status", "initiated")
                    .order("created_at", desc=True).limit(1).execute().data)
        except Exception:
            raise BillingError("BILLING_INVOICES_LOAD_FAILED") from None
        if not rows:
            return None
        row = rows[0]
        expires_at = _parse_ts(row.get("expires_at"))
        if expires_at is not None and expires_at <= datetime.now(timezone.utc):
            return None
        return row

    def initiate_invoice(self, moyasar: MoyasarClient, *, plan_code: str,
                         callback_url: str | None = None,
                         success_url: str | None = None) -> dict:
        """Open (or reuse) one hosted invoice; price comes from the catalog."""
        normalized_plan = str(plan_code or "").strip().lower()
        existing = self.find_open_invoice()
        if existing is not None:
            return {"status": "existing",
                    "invoice_id": str(existing.get("id") or ""),
                    "provider_invoice_id": str(existing.get("provider_invoice_id") or ""),
                    "hosted_payment_url": str(existing.get("hosted_payment_url") or ""),
                    "amount_halalas": existing.get("amount_halalas"),
                    "currency": existing.get("currency")}
        try:
            plans = (self._client.table("billing_plans").select(_PLAN_COLUMNS)
                     .eq("code", normalized_plan).eq("is_active", True)
                     .limit(1).execute().data)
        except Exception:
            raise BillingError("BILLING_PLANS_LOAD_FAILED") from None
        if not plans:
            raise BillingError("PLAN_NOT_FOUND")
        plan = plans[0]
        price = plan.get("price_halalas")
        if not isinstance(price, int) or isinstance(price, bool) or price <= 0:
            raise BillingError("ENTERPRISE_CONTACT_SALES")

        created = moyasar.create_invoice(
            amount_halalas=price,
            currency=str(plan.get("currency") or "SAR"),
            description=f"HireLens {plan.get('name_en')} ({plan.get('billing_interval')})",
            organization_id=self._organization_id,
            plan_code=normalized_plan,
            callback_url=callback_url,
            success_url=success_url,
        )
        provider_invoice_id = str(created.get("id") or "")
        try:
            response = self._client.rpc("hirelens_open_billing_invoice", {
                "p_organization_id": self._organization_id,
                "p_plan_code": normalized_plan,
                "p_provider_invoice_id": provider_invoice_id,
                "p_hosted_payment_url": created.get("url"),
                "p_expires_at": created.get("expired_at"),
            }).execute()
        except Exception:
            raise BillingError("BILLING_INVOICE_RECORD_FAILED") from None
        data = response.data if isinstance(response.data, dict) else {}
        if (data.get("status") == "existing"
                and str(data.get("provider_invoice_id") or "") != provider_invoice_id):
            # سباق نادر: سُجّلت فاتورة أخرى أولًا — ألغِ فاتورتنا لدى المزود (أفضل جهد).
            try:
                moyasar.cancel_invoice(provider_invoice_id)
            except MoyasarError:
                pass
        if data.get("status") not in ("created", "existing"):
            raise BillingError("BILLING_INVOICE_RECORD_FAILED")
        return {
            "status": str(data.get("status")),
            "invoice_id": str(data.get("invoice_id") or ""),
            "provider_invoice_id": str(data.get("provider_invoice_id") or ""),
            "hosted_payment_url": str(data.get("hosted_payment_url") or ""),
            "amount_halalas": data.get("amount_halalas"),
            "currency": data.get("currency"),
        }


def _record_rejected_event(service_client: Any, *, event_key: str | None,
                           error_code: str, payload_hash_value: str | None) -> None:
    if not event_key:
        return
    try:
        (service_client.table("payment_webhook_events").upsert({
            "provider": "moyasar",
            "provider_event_key": str(event_key)[:200],
            "payload_hash": payload_hash_value,
            "status": "rejected",
            "error_code": error_code[:64],
        }, on_conflict="provider,provider_event_key").execute())
    except Exception:
        # سجل التكرار تشخيصي؛ فشله لا يفتح أي مسار تفعيل.
        return


def apply_verified_payment(moyasar: MoyasarClient, *,
                           provider_invoice_id: str,
                           event_key: str | None = None,
                           service_client: Any = None,
                           client_factory: Any = None) -> dict:
    """The single trusted activation path (callback + reconciliation).

    1. Resolve the internal invoice row — the organization comes from here,
       never from the caller payload.
    2. Fetch the invoice from Moyasar with the secret key and verify status,
       amount, currency, and organization metadata.
    3. Apply the transition through one atomic, idempotent database RPC.
    """
    clean_id = str(provider_invoice_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9\-_]{8,120}", clean_id):
        raise BillingError("PROVIDER_INVOICE_ID_INVALID")
    client = service_client if service_client is not None else _service_client(client_factory)

    try:
        rows = (client.table("billing_invoices").select(
            "id, organization_id, amount_halalas, currency, status")
            .eq("provider", "moyasar")
            .eq("provider_invoice_id", clean_id).limit(1).execute().data)
    except Exception:
        raise BillingError("BILLING_INVOICES_LOAD_FAILED") from None
    if not rows:
        _record_rejected_event(client, event_key=event_key,
                               error_code="UNKNOWN_PROVIDER_INVOICE",
                               payload_hash_value=None)
        return {"status": "rejected", "error_code": "UNKNOWN_PROVIDER_INVOICE"}
    internal = rows[0]
    organization_id = tenant_context.normalize_uuid(internal.get("organization_id"))
    if organization_id is None:
        raise BillingError("TENANT_CONTEXT_REQUIRED")

    try:
        verification = moyasar.verify_paid_invoice(
            clean_id,
            expected_amount_halalas=int(internal.get("amount_halalas") or 0),
            expected_currency=str(internal.get("currency") or "SAR"),
            expected_organization_id=organization_id,
        )
    except MoyasarError as exc:
        # فشل المزود لا يغيّر الاشتراك ولا يسجل دفعًا.
        return {"status": "provider_error", "error_code": exc.error_code}

    invoice = verification.get("invoice") or {}
    if not verification.get("ok"):
        _record_rejected_event(client, event_key=event_key,
                               error_code=str(verification.get("error_code") or "REJECTED"),
                               payload_hash_value=invoice.get("payload_hash"))
        return {"status": "rejected",
                "error_code": str(verification.get("error_code") or "REJECTED")}
    payment = verification.get("payment")
    if not payment or not payment.get("id"):
        _record_rejected_event(client, event_key=event_key,
                               error_code="PAID_PAYMENT_MISSING",
                               payload_hash_value=invoice.get("payload_hash"))
        return {"status": "rejected", "error_code": "PAID_PAYMENT_MISSING"}

    try:
        response = client.rpc("hirelens_apply_paid_invoice", {
            "p_provider_invoice_id": clean_id,
            "p_provider_payment_id": str(payment.get("id")),
            "p_verified_amount_halalas": invoice.get("amount"),
            "p_verified_currency": invoice.get("currency"),
            "p_payment_method": payment.get("payment_method"),
            "p_card_network": payment.get("card_network"),
            "p_card_last_four": payment.get("card_last_four"),
            "p_paid_at": payment.get("paid_at"),
            "p_raw_payload_hash": invoice.get("payload_hash"),
            "p_event_key": (str(event_key)[:200] if event_key else None),
        }).execute()
    except Exception:
        raise BillingError("BILLING_APPLY_RPC_FAILED") from None
    data = response.data if isinstance(response.data, dict) else {}
    result_status = str(data.get("status") or "")
    if result_status not in ("applied", "already_processed", "duplicate_event", "rejected"):
        raise BillingError("BILLING_APPLY_RESPONSE_INVALID")
    result = {"status": result_status}
    if data.get("error_code"):
        result["error_code"] = str(data.get("error_code"))
    if data.get("organization_id"):
        result["organization_id"] = str(data.get("organization_id"))
    return result


__all__ = [
    "BillingError", "BillingService", "MoyasarClient", "MoyasarError",
    "SUBSCRIPTION_STATUSES", "INVOICE_STATUSES", "BILLING_MANAGER_ROLES",
    "BILLING_TABLES", "SUBSCRIPTION_STATUS_AR", "INVOICE_STATUS_AR",
    "can_view_billing", "can_manage_billing",
    "effective_subscription_status", "subscription_access",
    "halalas_to_sar_text", "load_plans", "load_subscription", "load_invoices",
    "request_hosted_invoice", "handle_payment_redirect",
    "apply_verified_payment",
]
