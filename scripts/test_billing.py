"""Offline billing security tests (Moyasar hosted invoices).

In-memory fakes only: no Streamlit, no Supabase, no Moyasar, no ``.env``
values are used for any operation. The Moyasar secret used here is a marker
string that must never appear in any output, repr, or exception.
"""
from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# Prevent these offline tests from loading the project's real ``.env``.
_previous_config = sys.modules.get("config")
_fake_config = ModuleType("config")
_fake_config.SUPABASE_URL = "https://unit.test"
_fake_config.SUPABASE_SERVICE_KEY = "service-test"
_fake_config.SUPABASE_PUBLISHABLE_KEY = "public-test"
_fake_config.SUPABASE_ANON_KEY = ""
_fake_config.SUPABASE_STORAGE_BUCKET = "cvs-test"
_fake_config.APP_ENV = "development"
_fake_config.STRONG_MATCH_THRESHOLD = 75
_fake_config.INVITATION_EDGE_FUNCTION = ""
_fake_config.BILLING_EDGE_FUNCTION = "moyasar-create-invoice"
_fake_config.BILLING_GRACE_DAYS = 7
SECRET_MARKER = "MARKER-moyasar-secret-91c4e7aa"
_fake_config.MOYASAR_SECRET_KEY = SECRET_MARKER
_fake_config.MOYASAR_API_BASE = "https://api.moyasar.com/v1"
sys.modules["config"] = _fake_config

import billing  # noqa: E402
import moyasar_client  # noqa: E402
from moyasar_client import MoyasarClient, MoyasarError  # noqa: E402

if _previous_config is not None:
    sys.modules["config"] = _previous_config
else:
    sys.modules.pop("config", None)

ORG_A = "11111111-1111-4111-8111-111111111111"
ORG_B = "22222222-2222-4222-8222-222222222222"
INVOICE_PROVIDER_ID = "inv_0123456789abcdef"
PAYMENT_PROVIDER_ID = "pay_0123456789abcdef"


def _paid_invoice_payload(*, amount=120000, currency="SAR",
                          organization_id=ORG_A, status="paid"):
    return {
        "id": INVOICE_PROVIDER_ID,
        "status": status,
        "amount": amount,
        "currency": currency,
        "description": "HireLens Starter (monthly)",
        "url": "https://invoice.moyasar.com/" + INVOICE_PROVIDER_ID,
        "created_at": "2026-07-16T10:00:00Z",
        "expired_at": None,
        "metadata": {"organization_id": organization_id, "plan_code": "starter"},
        "payments": [{
            "id": PAYMENT_PROVIDER_ID,
            "status": "paid" if status == "paid" else "failed",
            "amount": amount,
            "currency": currency,
            "source": {"type": "creditcard", "company": "mada",
                       "number": "4111-11XX-XXXX-1234"},
            "paid_at": "2026-07-16T10:05:00Z",
        }],
    }


class _FakeHttpResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeTransport:
    """Captures every outgoing request; returns queued responses."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, *, method, url, json, headers, timeout):
        self.calls.append({"method": method, "url": url, "json": json,
                           "headers": dict(headers), "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected extra provider request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client_with(responses):
    transport = _FakeTransport(responses)
    client = MoyasarClient(SECRET_MARKER, transport=transport,
                           sleeper=lambda _seconds: None)
    return client, transport


class _FakeQuery:
    def __init__(self, table, recorder):
        self._table = table
        self._recorder = recorder
        self._filters = {}
        self._op = "select"
        self._payload = None

    def select(self, *_args, **_kwargs):
        self._op = "select"
        return self

    def upsert(self, payload, **kwargs):
        self._op = "upsert"
        self._payload = payload
        self._recorder.append(("upsert", self._table, payload, kwargs))
        return self

    def insert(self, payload, **kwargs):
        self._op = "insert"
        self._payload = payload
        self._recorder.append(("insert", self._table, payload, kwargs))
        return self

    def eq(self, column, value):
        self._filters[column] = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def execute(self):
        self._recorder.append(("execute", self._table, self._op,
                               dict(self._filters)))
        rows = self._rows_provider(self._table, self._op, self._filters)
        return SimpleNamespace(data=rows)

    _rows_provider = staticmethod(lambda table, op, filters: [])


class _FakeServiceClient:
    """Supabase-shaped fake: table rows + rpc results are injectable."""

    def __init__(self, *, rows_by_table=None, rpc_results=None):
        self.rows_by_table = rows_by_table or {}
        self.rpc_results = rpc_results or {}
        self.rpc_calls = []
        self.writes = []

    def table(self, name):
        query = _FakeQuery(name, self.writes)

        def provider(table, op, filters):
            rows = self.rows_by_table.get(table, [])
            result = []
            for row in rows:
                if all(str(row.get(column)) == str(value)
                       for column, value in filters.items()):
                    result.append(dict(row))
            return result

        query._rows_provider = provider
        return query

    def rpc(self, name, params):
        self.rpc_calls.append((name, dict(params)))
        result = self.rpc_results.get(name)
        if isinstance(result, Exception):
            raise result

        class _Rpc:
            def __init__(self, data):
                self.data = data

            def execute(self):
                return self

        return _Rpc(result)


class _FakeFunctions:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def invoke(self, name, invoke_options=None):
        self.calls.append((name, invoke_options))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _FakeUserClient(_FakeServiceClient):
    def __init__(self, *, functions_result=None, **kwargs):
        super().__init__(**kwargs)
        self.functions = _FakeFunctions(functions_result)


class _Context(SimpleNamespace):
    pass


# =====================================================================
# 1) عميل Moyasar — أسرار، تحقق، Retry، تعقيم
# =====================================================================
class MoyasarClientTests(unittest.TestCase):
    def test_01_secret_key_required_fail_closed(self):
        with self.assertRaises(MoyasarError) as ctx:
            MoyasarClient("")
        self.assertEqual(ctx.exception.error_code, "MOYASAR_SECRET_KEY_REQUIRED")

    def test_02_secret_never_in_repr_or_errors(self):
        client, transport = _client_with([_FakeHttpResponse(500, {})] * 3)
        self.assertNotIn(SECRET_MARKER, repr(client))
        self.assertNotIn(SECRET_MARKER, str(client))
        with self.assertRaises(MoyasarError) as ctx:
            client.fetch_invoice(INVOICE_PROVIDER_ID)
        self.assertNotIn(SECRET_MARKER, str(ctx.exception))
        self.assertNotIn(SECRET_MARKER, repr(ctx.exception.args))

    def test_03_transport_exception_not_chained(self):
        boom = RuntimeError("Authorization: Basic " + SECRET_MARKER)
        client, _ = _client_with([boom, boom, boom])
        with self.assertRaises(MoyasarError) as ctx:
            client.fetch_invoice(INVOICE_PROVIDER_ID)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertNotIn(SECRET_MARKER, str(ctx.exception))

    def test_04_get_retries_bounded_and_post_never_retries(self):
        client, transport = _client_with([
            _FakeHttpResponse(500, {}), _FakeHttpResponse(500, {}),
            _FakeHttpResponse(500, {})])
        with self.assertRaises(MoyasarError):
            client.fetch_invoice(INVOICE_PROVIDER_ID)
        self.assertEqual(len(transport.calls), 3)  # 1 + 2 retries فقط

        client2, transport2 = _client_with([_FakeHttpResponse(500, {})])
        with self.assertRaises(MoyasarError):
            client2.create_invoice(
                amount_halalas=120000, currency="SAR", description="x",
                organization_id=ORG_A, plan_code="starter")
        self.assertEqual(len(transport2.calls), 1)  # POST بلا أي إعادة

    def test_05_amount_must_be_positive_integer_halalas(self):
        client, _ = _client_with([])
        for bad in ("1200", 120.5, 0, -5, True, None):
            with self.assertRaises(MoyasarError):
                client.create_invoice(
                    amount_halalas=bad, currency="SAR", description="x",
                    organization_id=ORG_A, plan_code="starter")

    def test_06_currency_not_sar_rejected_before_any_request(self):
        client, transport = _client_with([])
        with self.assertRaises(MoyasarError) as ctx:
            client.create_invoice(
                amount_halalas=120000, currency="USD", description="x",
                organization_id=ORG_A, plan_code="starter")
        self.assertEqual(ctx.exception.error_code, "CURRENCY_NOT_ALLOWED")
        self.assertEqual(transport.calls, [])

    def test_07_create_invoice_carries_tenant_metadata(self):
        client, transport = _client_with(
            [_FakeHttpResponse(201, _paid_invoice_payload(status="initiated"))])
        client.create_invoice(
            amount_halalas=120000, currency="SAR", description="d",
            organization_id=ORG_A, plan_code="starter")
        sent = transport.calls[0]["json"]
        self.assertEqual(sent["metadata"]["organization_id"], ORG_A)
        self.assertEqual(sent["amount"], 120000)

    def test_08_sanitized_invoice_has_no_raw_card_number(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload())])
        invoice = client.fetch_invoice(INVOICE_PROVIDER_ID)
        text = str(invoice)
        self.assertNotIn("4111-11XX", text)
        self.assertEqual(invoice["payments"][0]["card_last_four"], "1234")
        self.assertEqual(invoice["payments"][0]["card_network"], "mada")
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", invoice["payload_hash"]))

    def test_09_verify_rejects_amount_mismatch(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload(amount=99))])
        result = client.verify_paid_invoice(
            INVOICE_PROVIDER_ID, expected_amount_halalas=120000,
            expected_currency="SAR", expected_organization_id=ORG_A)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "AMOUNT_MISMATCH")

    def test_10_verify_rejects_wrong_currency_payload(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload(currency="USD"))])
        result = client.verify_paid_invoice(
            INVOICE_PROVIDER_ID, expected_amount_halalas=120000,
            expected_currency="SAR", expected_organization_id=ORG_A)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "CURRENCY_MISMATCH")

    def test_11_verify_rejects_foreign_organization_metadata(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload(organization_id=ORG_B))])
        result = client.verify_paid_invoice(
            INVOICE_PROVIDER_ID, expected_amount_halalas=120000,
            expected_currency="SAR", expected_organization_id=ORG_A)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "METADATA_ORGANIZATION_MISMATCH")

    def test_12_verify_rejects_unpaid_invoice(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload(status="initiated"))])
        result = client.verify_paid_invoice(
            INVOICE_PROVIDER_ID, expected_amount_halalas=120000,
            expected_currency="SAR", expected_organization_id=ORG_A)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVOICE_NOT_PAID")

    def test_13_verify_accepts_exact_match_only(self):
        client, _ = _client_with(
            [_FakeHttpResponse(200, _paid_invoice_payload())])
        result = client.verify_paid_invoice(
            INVOICE_PROVIDER_ID, expected_amount_halalas=120000,
            expected_currency="SAR", expected_organization_id=ORG_A)
        self.assertTrue(result["ok"])
        self.assertEqual(result["payment"]["id"], PAYMENT_PROVIDER_ID)

    def test_14_invoice_id_format_validated(self):
        client, transport = _client_with([])
        with self.assertRaises(MoyasarError):
            client.fetch_invoice("../../etc/passwd")
        with self.assertRaises(MoyasarError):
            client.fetch_payment("x")
        self.assertEqual(transport.calls, [])


# =====================================================================
# 2) الأدوار وحالة الاشتراك وقواعد الوصول
# =====================================================================
class SubscriptionRulesTests(unittest.TestCase):
    def test_15_viewer_and_recruiter_cannot_manage_billing(self):
        self.assertTrue(billing.can_manage_billing("owner"))
        self.assertTrue(billing.can_manage_billing("admin"))
        self.assertFalse(billing.can_manage_billing("recruiter"))
        self.assertFalse(billing.can_manage_billing("viewer"))
        self.assertFalse(billing.can_manage_billing(None))
        self.assertFalse(billing.can_manage_billing("OWNER; drop"))

    def test_16_viewer_cannot_request_invoice(self):
        client = _FakeUserClient()
        for role in ("viewer", "recruiter", None, ""):
            with self.assertRaises(billing.BillingError) as ctx:
                billing.request_hosted_invoice(
                    client, organization_id=ORG_A, organization_role=role,
                    plan_code="starter")
            self.assertEqual(ctx.exception.error_code, "BILLING_ROLE_FORBIDDEN")
        self.assertEqual(client.functions.calls, [])

    def test_17_past_due_within_grace_stays_past_due(self):
        now = datetime(2026, 7, 16, tzinfo=timezone.utc)
        subscription = {
            "status": "past_due",
            "current_period_end": (now - timedelta(days=2)).isoformat(),
        }
        self.assertEqual(
            billing.effective_subscription_status(subscription, now), "past_due")

    def test_18_past_due_becomes_suspended_after_grace(self):
        now = datetime(2026, 7, 16, tzinfo=timezone.utc)
        subscription = {
            "status": "past_due",
            "current_period_end": (now - timedelta(days=9)).isoformat(),
        }
        self.assertEqual(
            billing.effective_subscription_status(subscription, now), "suspended")

    def test_19_active_past_period_end_beyond_grace_suspends(self):
        now = datetime(2026, 7, 16, tzinfo=timezone.utc)
        subscription = {
            "status": "active",
            "current_period_end": (now - timedelta(days=30)).isoformat(),
        }
        self.assertEqual(
            billing.effective_subscription_status(subscription, now), "suspended")

    def test_20_suspended_blocks_upload_and_job_creation(self):
        access = billing.subscription_access("suspended")
        self.assertFalse(access["can_upload_cv"])
        self.assertFalse(access["can_create_job"])
        self.assertTrue(access["read_only"])
        active = billing.subscription_access("active")
        self.assertTrue(active["can_upload_cv"])
        self.assertFalse(active["read_only"])


# =====================================================================
# 3) قراءات الداشبورد — العزل بين المؤسسات
# =====================================================================
class TenantIsolationTests(unittest.TestCase):
    def test_21_load_invoices_always_scopes_to_organization(self):
        client = _FakeUserClient(rows_by_table={"billing_invoices": []})
        billing.load_invoices(client, ORG_A)
        execute = [entry for entry in client.writes if entry[0] == "execute"][-1]
        self.assertEqual(execute[3].get("organization_id"), ORG_A)

    def test_22_cross_tenant_row_in_response_rejected(self):
        foreign_row = {"id": "x", "organization_id": ORG_B,
                       "amount_halalas": 1, "currency": "SAR",
                       "status": "paid", "created_at": "2026-07-16"}
        client = _FakeUserClient(rows_by_table={"billing_invoices": [foreign_row]})
        # يتجاوز الفلتر عمدًا لمحاكاة استجابة شاذة: العميل يرفضها محليًا أيضًا.
        client.rows_by_table["billing_invoices"][0]["organization_id"] = ORG_B

        def provider(table, op, filters):
            return [dict(foreign_row)]

        original_table = client.table

        def table(name):
            query = original_table(name)
            query._rows_provider = provider
            return query

        client.table = table
        with self.assertRaises(billing.BillingError) as ctx:
            billing.load_invoices(client, ORG_A)
        self.assertEqual(ctx.exception.error_code, "CROSS_TENANT_RESPONSE_REJECTED")

    def test_23_missing_organization_fails_closed(self):
        client = _FakeUserClient()
        for bad in (None, "", "not-a-uuid", 123):
            with self.assertRaises(billing.BillingError) as ctx:
                billing.load_subscription(client, bad)
            self.assertEqual(ctx.exception.error_code, "TENANT_CONTEXT_REQUIRED")

    def test_24_billing_service_requires_organization(self):
        with self.assertRaises(billing.BillingError) as ctx:
            billing.BillingService(None, client_factory=lambda *_: _FakeServiceClient())
        self.assertEqual(ctx.exception.error_code, "TENANT_CONTEXT_REQUIRED")
        with self.assertRaises(billing.BillingError):
            billing.BillingService("", client_factory=lambda *_: _FakeServiceClient())
        with self.assertRaises(billing.BillingError):
            billing.BillingService(
                "00000000-0000-0000-0000-000000000000",
                client_factory=lambda *_: _FakeServiceClient())

    def test_25_billing_service_queries_carry_organization(self):
        fake = _FakeServiceClient(rows_by_table={"organization_subscriptions": []})
        service = billing.BillingService(ORG_A, client_factory=lambda *_: fake)
        service.current_subscription()
        execute = [entry for entry in fake.writes if entry[0] == "execute"][-1]
        self.assertEqual(execute[3].get("organization_id"), ORG_A)


# =====================================================================
# 4) إنشاء الفاتورة من الداشبورد (Edge) — بلا أسرار وبلا ثقة عمياء
# =====================================================================
class HostedInvoiceRequestTests(unittest.TestCase):
    def _ok_edge_response(self, **overrides):
        response = {
            "status": "created", "invoice_id": "a" * 32,
            "hosted_payment_url": "https://invoice.moyasar.com/x123",
            "amount_halalas": 120000, "currency": "SAR",
        }
        response.update(overrides)
        return response

    def test_26_edge_disabled_fails_closed(self):
        client = _FakeUserClient(functions_result=self._ok_edge_response())
        with self.assertRaises(billing.BillingError) as ctx:
            billing.request_hosted_invoice(
                client, organization_id=ORG_A, organization_role="owner",
                plan_code="starter", edge_function="")
        self.assertEqual(ctx.exception.error_code, "BILLING_DISABLED")
        self.assertEqual(client.functions.calls, [])

    def test_27_enterprise_is_contact_sales_not_payment(self):
        client = _FakeUserClient(functions_result=self._ok_edge_response())
        with self.assertRaises(billing.BillingError) as ctx:
            billing.request_hosted_invoice(
                client, organization_id=ORG_A, organization_role="owner",
                plan_code="enterprise", edge_function="fn")
        self.assertEqual(ctx.exception.error_code, "ENTERPRISE_CONTACT_SALES")

    def test_28_hosted_url_must_be_moyasar_https(self):
        for bad_url in ("http://invoice.moyasar.com/x",
                        "https://evil.example.com/x",
                        "https://moyasar.com.evil.com/x",
                        "javascript:alert(1)"):
            client = _FakeUserClient(functions_result=self._ok_edge_response(
                hosted_payment_url=bad_url))
            with self.assertRaises(billing.BillingError) as ctx:
                billing.request_hosted_invoice(
                    client, organization_id=ORG_A, organization_role="admin",
                    plan_code="starter", edge_function="fn")
            self.assertEqual(ctx.exception.error_code, "HOSTED_URL_INVALID")

    def test_29_valid_edge_response_accepted(self):
        client = _FakeUserClient(functions_result=self._ok_edge_response())
        result = billing.request_hosted_invoice(
            client, organization_id=ORG_A, organization_role="owner",
            plan_code="starter", edge_function="fn")
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["amount_halalas"], 120000)
        name, options = client.functions.calls[0]
        self.assertEqual(name, "fn")
        self.assertEqual(options["body"]["organization_id"], ORG_A)

    def test_30_non_sar_currency_from_edge_rejected(self):
        client = _FakeUserClient(functions_result=self._ok_edge_response(
            currency="USD"))
        with self.assertRaises(billing.BillingError) as ctx:
            billing.request_hosted_invoice(
                client, organization_id=ORG_A, organization_role="owner",
                plan_code="starter", edge_function="fn")
        self.assertEqual(ctx.exception.error_code, "CURRENCY_NOT_ALLOWED")


# =====================================================================
# 5) redirect / callback / idempotency — لا تفعيل بلا تحقق خادم
# =====================================================================
class PaymentActivationTests(unittest.TestCase):
    def _internal_invoice_row(self):
        return {"id": "row-1", "organization_id": ORG_A,
                "amount_halalas": 120000, "currency": "SAR",
                "status": "initiated", "provider": "moyasar",
                "provider_invoice_id": INVOICE_PROVIDER_ID}

    def test_31_success_redirect_alone_never_activates(self):
        outcome = billing.handle_payment_redirect({
            "id": INVOICE_PROVIDER_ID, "status": "paid", "message": "APPROVED"})
        self.assertEqual(outcome["status"], "verification_pending")
        self.assertFalse(outcome["activated"])

    def test_32_unknown_provider_invoice_rejected(self):
        service = _FakeServiceClient(rows_by_table={"billing_invoices": []})
        moyasar, transport = _client_with([])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            event_key="evt_00000001", service_client=service)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["error_code"], "UNKNOWN_PROVIDER_INVOICE")
        self.assertEqual(transport.calls, [])          # لا نداء للمزود
        self.assertEqual(service.rpc_calls, [])        # ولا أي تفعيل

    def test_33_payload_organization_is_never_trusted(self):
        """metadata تدّعي مؤسسة أخرى — السجل الداخلي هو الحكم فيُرفض."""
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]})
        moyasar, _ = _client_with([_FakeHttpResponse(
            200, _paid_invoice_payload(organization_id=ORG_B))])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            event_key="evt_00000002", service_client=service)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["error_code"], "METADATA_ORGANIZATION_MISMATCH")
        self.assertEqual(service.rpc_calls, [])

    def test_34_amount_tamper_does_not_activate(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]})
        moyasar, _ = _client_with([_FakeHttpResponse(
            200, _paid_invoice_payload(amount=100))])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            service_client=service)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["error_code"], "AMOUNT_MISMATCH")
        self.assertEqual(service.rpc_calls, [])

    def test_35_provider_failure_keeps_subscription_untouched(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]})
        moyasar, _ = _client_with([
            _FakeHttpResponse(500, {}), _FakeHttpResponse(500, {}),
            _FakeHttpResponse(500, {})])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            service_client=service)
        self.assertEqual(result["status"], "provider_error")
        self.assertEqual(service.rpc_calls, [])
        self.assertEqual(
            [w for w in service.writes if w[0] in ("insert", "upsert")], [])

    def test_36_verified_payment_calls_atomic_rpc_once(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]},
            rpc_results={"hirelens_apply_paid_invoice": {
                "status": "applied", "organization_id": ORG_A}})
        moyasar, _ = _client_with([_FakeHttpResponse(200, _paid_invoice_payload())])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            event_key="evt_00000003", service_client=service)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["organization_id"], ORG_A)
        self.assertEqual(len(service.rpc_calls), 1)
        name, params = service.rpc_calls[0]
        self.assertEqual(name, "hirelens_apply_paid_invoice")
        self.assertEqual(params["p_provider_payment_id"], PAYMENT_PROVIDER_ID)
        self.assertEqual(params["p_verified_amount_halalas"], 120000)
        self.assertEqual(params["p_card_last_four"], "1234")
        self.assertNotIn("organization_id", str(params.get("p_event_key")))

    def test_37_duplicate_callback_is_idempotent(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]},
            rpc_results={"hirelens_apply_paid_invoice": {
                "status": "duplicate_event"}})
        moyasar, _ = _client_with([_FakeHttpResponse(200, _paid_invoice_payload())])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            event_key="evt_00000003", service_client=service)
        self.assertEqual(result["status"], "duplicate_event")

    def test_38_already_paid_invoice_reports_already_processed(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]},
            rpc_results={"hirelens_apply_paid_invoice": {
                "status": "already_processed", "organization_id": ORG_A}})
        moyasar, _ = _client_with([_FakeHttpResponse(200, _paid_invoice_payload())])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            service_client=service)
        self.assertEqual(result["status"], "already_processed")

    def test_39_secret_marker_never_leaks_from_activation_path(self):
        service = _FakeServiceClient(
            rows_by_table={"billing_invoices": [self._internal_invoice_row()]},
            rpc_results={"hirelens_apply_paid_invoice": {"status": "applied"}})
        moyasar, _ = _client_with([_FakeHttpResponse(200, _paid_invoice_payload())])
        result = billing.apply_verified_payment(
            moyasar, provider_invoice_id=INVOICE_PROVIDER_ID,
            service_client=service)
        self.assertNotIn(SECRET_MARKER, str(result))
        self.assertNotIn(SECRET_MARKER, str(service.rpc_calls))
        self.assertNotIn(SECRET_MARKER, str(service.writes))


# =====================================================================
# 6) BillingService.initiate_invoice — السعر من الكتالوج وidempotency
# =====================================================================
class InitiateInvoiceTests(unittest.TestCase):
    _PLAN_ROW = {"id": "plan-1", "code": "starter", "name_ar": "الأساسي",
                 "name_en": "Starter", "price_halalas": 120000,
                 "currency": "SAR", "billing_interval": "monthly",
                 "cv_limit": 200, "user_limit": 2, "is_active": True}

    def test_40_existing_open_invoice_is_reused_without_provider_call(self):
        open_row = {"id": "row-1", "organization_id": ORG_A,
                    "status": "initiated", "provider_invoice_id": INVOICE_PROVIDER_ID,
                    "hosted_payment_url": "https://invoice.moyasar.com/x",
                    "amount_halalas": 120000, "currency": "SAR",
                    "expires_at": None, "created_at": "2026-07-16"}
        fake = _FakeServiceClient(rows_by_table={
            "billing_invoices": [open_row],
            "billing_plans": [dict(self._PLAN_ROW)],
        })
        service = billing.BillingService(ORG_A, client_factory=lambda *_: fake)
        moyasar, transport = _client_with([])
        result = service.initiate_invoice(moyasar, plan_code="starter")
        self.assertEqual(result["status"], "existing")
        self.assertEqual(transport.calls, [])
        self.assertEqual(fake.rpc_calls, [])

    def test_41_new_invoice_uses_catalog_price_and_records_via_rpc(self):
        fake = _FakeServiceClient(
            rows_by_table={
                "billing_invoices": [],
                "billing_plans": [dict(self._PLAN_ROW)],
            },
            rpc_results={"hirelens_open_billing_invoice": {
                "status": "created", "invoice_id": "db-1",
                "provider_invoice_id": INVOICE_PROVIDER_ID,
                "hosted_payment_url": "https://invoice.moyasar.com/x",
                "amount_halalas": 120000, "currency": "SAR"}})
        service = billing.BillingService(ORG_A, client_factory=lambda *_: fake)
        moyasar, transport = _client_with([_FakeHttpResponse(
            201, _paid_invoice_payload(status="initiated"))])
        result = service.initiate_invoice(moyasar, plan_code="starter")
        self.assertEqual(result["status"], "created")
        sent = transport.calls[0]["json"]
        self.assertEqual(sent["amount"], 120000)   # السعر من الكتالوج حصريًا
        self.assertEqual(sent["metadata"]["organization_id"], ORG_A)
        name, params = fake.rpc_calls[0]
        self.assertEqual(name, "hirelens_open_billing_invoice")
        self.assertEqual(params["p_organization_id"], ORG_A)

    def test_42_enterprise_plan_never_creates_invoice(self):
        enterprise = dict(self._PLAN_ROW)
        enterprise.update({"code": "enterprise", "price_halalas": None})
        fake = _FakeServiceClient(rows_by_table={
            "billing_invoices": [], "billing_plans": [enterprise]})
        service = billing.BillingService(ORG_A, client_factory=lambda *_: fake)
        moyasar, transport = _client_with([])
        with self.assertRaises(billing.BillingError) as ctx:
            service.initiate_invoice(moyasar, plan_code="enterprise")
        self.assertEqual(ctx.exception.error_code, "ENTERPRISE_CONTACT_SALES")
        self.assertEqual(transport.calls, [])


# =====================================================================
# 7) فحوص ملفات ثابتة — migration 006 والوثائق وconfig
# =====================================================================
class StaticFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.migration = (ROOT / "migrations" / "006_add_billing.sql").read_text(
            encoding="utf-8")
        cls.config_text = (ROOT / "src" / "config.py").read_text(encoding="utf-8")

    def test_43_migration_enables_rls_on_all_billing_tables(self):
        for table in ("billing_plans", "organization_subscriptions",
                      "billing_invoices", "payment_transactions",
                      "payment_webhook_events"):
            self.assertIn(
                f"alter table public.{table} enable row level security",
                self.migration, table)

    def test_44_no_user_write_policies_on_payment_state(self):
        # لا سياسة insert/update/delete للمستخدمين على جداول الدفع.
        self.assertNotRegex(
            self.migration,
            r"create policy[^;]*for (insert|update|delete)[^;]*to authenticated")
        # ولا أي grant كتابة على جداول الفوترة لدور authenticated.
        self.assertNotRegex(
            self.migration,
            r"grant[^;]*(insert|update|delete)[^;]*to authenticated")

    def test_45_unique_constraints_for_idempotency(self):
        self.assertIn("unique (provider, provider_invoice_id)", self.migration)
        self.assertIn("payment_transactions_provider_payment_id_key unique",
                      self.migration)
        self.assertIn("unique (provider, provider_event_key)", self.migration)
        self.assertIn("organization_subscriptions_organization_id_key unique",
                      self.migration)

    def test_46_apply_rpc_is_service_only_and_definer_hardened(self):
        self.assertIn("hirelens_apply_paid_invoice", self.migration)
        self.assertRegex(
            self.migration,
            r"revoke all on function public\.hirelens_apply_paid_invoice[\s\S]{0,200}"
            r"from public, anon, authenticated")
        self.assertIn("security definer", self.migration)
        self.assertIn("set search_path = ''", self.migration)

    def test_47_no_card_pan_or_cvv_columns(self):
        # يفحص كود SQL الفعلي فقط (بلا أسطر التعليقات التوثيقية).
        sql_only = "\n".join(
            line for line in self.migration.lower().splitlines()
            if not line.strip().startswith("--"))
        for forbidden in ("card_number", "cvv", "cvc", "pan ", "card_holder"):
            self.assertNotIn(forbidden, sql_only)
        self.assertIn("card_last_four", sql_only)

    def test_48_dashboard_process_strips_moyasar_secret(self):
        self.assertIn('os.environ.pop("MOYASAR_SECRET_KEY", None)',
                      self.config_text)
        self.assertNotIn('"MOYASAR_SECRET_KEY",\n', self.config_text.split(
            "_DASHBOARD_ENV_ALLOWLIST")[1].split("})")[0])
        allowlist_block = self.config_text.split(
            "_DASHBOARD_ENV_ALLOWLIST")[1].split("})")[0]
        self.assertNotIn("MOYASAR_SECRET_KEY", allowlist_block)
        self.assertIn("BILLING_EDGE_FUNCTION", allowlist_block)

    def test_49_amounts_are_integer_halalas_in_schema(self):
        self.assertIn("price_halalas integer", self.migration)
        self.assertIn("amount_halalas integer not null", self.migration)
        self.assertNotIn("numeric(", self.migration.lower())
        self.assertNotIn("float", self.migration.lower())

    def test_50_billing_page_never_touches_secret_key(self):
        page_text = (ROOT / "dashboard" / "billing_page.py").read_text(
            encoding="utf-8")
        self.assertNotIn("MOYASAR_SECRET_KEY", page_text)
        self.assertNotIn("moyasar_client", page_text)
        self.assertNotIn("SUPABASE_SERVICE_KEY", page_text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
