# دليل إعداد الفوترة — HireLens × Moyasar (Sandbox)

هذا الدليل يفعّل نظام الفواتير والاشتراكات متعدد المؤسسات باستخدام
**Moyasar Hosted Invoices**. لا شيء في هذا المستودع يطبّق SQL أو يتصل بميسر
تلقائيًا — كل خطوة تنفيذية هنا يدوية ومراجَعة.

---

## 1) نظرة عامة على مخطط الدفع

```
[Dashboard: Owner/Admin]                [Supabase Edge]                 [Moyasar]
        │  اشترك الآن (JWT)                     │                            │
        ├──────────────────────────▶ moyasar-create-invoice                  │
        │                              │ 1. يتحقق من JWT + AAL2              │
        │                              │ 2. يتحقق من العضوية والدور (owner/admin)
        │                              │ 3. السعر من billing_plans (لا من العميل)
        │                              │ 4. RPC hirelens_open_billing_invoice│
        │                              │    (فاتورة مفتوحة موجودة؟ أعِدها)   │
        │                              ├──── POST /v1/invoices ─────────────▶│
        │  ◀── hosted_payment_url ─────┤   (metadata: organization_id)       │
        │                              │                                     │
        │  يفتح صفحة دفع ميسر المستضافة (بيانات البطاقة عند ميسر فقط) ──────▶│
        │                                                                    │
        │                               [moyasar-callback]  ◀── callback ────┤
        │                                  │ 1. يستقبل invoice id فقط        │
        │                                  │ 2. GET /v1/invoices/{id} بالمفتاح السري
        │                                  │ 3. تحقق: paid + amount + currency
        │                                  │    + metadata.organization_id   │
        │                                  │    ضد سجل billing_invoices الداخلي
        │                                  │ 4. RPC hirelens_apply_paid_invoice
        │                                  │    (ذرّي + idempotent)          │
        │  «تحديث الحالة» يقرأ الجداول عبر RLS — لا يفعّل شيئًا بنفسه         │
```

- صفحة النجاح/العودة (redirect) **لا تفعّل الاشتراك أبدًا** — التفعيل الوحيد
  عبر `hirelens_apply_paid_invoice` بعد جلب الفاتورة من ميسر بالمفتاح السري.
- المؤسسة تُحدَّد من سجل `billing_invoices` الداخلي، لا من payload العميل.

## 2) حفظ المفاتيح

| المفتاح | مكانه الوحيد | ممنوع في |
|---|---|---|
| `MOYASAR_SECRET_KEY` (sk_test_*) | Supabase Edge Secrets + بيئة الـ worker الموثوق | الداشبورد، JavaScript، Git، `.env` الداشبورد، السجلات |
| `MOYASAR_PUBLISHABLE_KEY` | غير مطلوب في نموذج Hosted Invoices | — |
| `SUPABASE_SERVICE_KEY` | Edge Secrets + worker فقط (قائم) | الداشبورد (يُحذف تلقائيًا من العملية) |

- `src/config.py` يحذف `MOYASAR_SECRET_KEY` من عملية الداشبورد
  (`HIRELENS_PROCESS_ROLE=dashboard`) كما يفعل مع مفتاح الخدمة، وليس ضمن
  allowlist بيئة الداشبورد.
- `src/moyasar_client.py` يرفض العمل بلا مفتاح (Fail-Closed) ولا يطبع المفتاح
  أو أي استجابة خام في أي خطأ (أكواد أخطاء فقط، وبلا exception chaining).

ضبط أسرار Edge (من جهاز المشغّل، ليس من هذا المستودع):

```bash
supabase secrets set MOYASAR_SECRET_KEY=<sk_test_من_لوحة_ميسر>
supabase secrets set BILLING_ALLOWED_ORIGIN=https://<نطاق-الداشبورد>
```

## 3) تطبيق migration الفوترة (يدويًا، بعد المراجعة)

1. راجع `migrations/006_add_billing.sql` — إضافي بالكامل، بلا Drop، ويشترط
   تطبيق 001–005 أولًا (يفشل مبكرًا إن لم تكن مطبقة).
2. نفّذه في SQL Editor على بيئة staging أولًا ثم production ضمن معاملة واحدة.
3. تحقق بعده:
   - `select code, price_halalas from billing_plans order by price_halalas;`
     → starter=120000، business=250000، enterprise=null.
   - RLS مفعّلة على الجداول الخمسة وسياسات SELECT فقط للمستخدمين.
   - `hirelens_apply_paid_invoice` و`hirelens_open_billing_invoice`
     غير قابلة للتنفيذ من `authenticated` (revoked).

## 4) متغيرات البيئة الجديدة (لا تعدّل `.env` إلا يدويًا بنفسك)

```dotenv
# الداشبورد (allowlisted):
BILLING_EDGE_FUNCTION=moyasar-create-invoice   # فارغ = الدفع معطّل Fail-Closed

# الخلفية الموثوقة/worker فقط (ليست في allowlist الداشبورد):
MOYASAR_SECRET_KEY=<sk_test_...>
MOYASAR_API_BASE=https://api.moyasar.com/v1
BILLING_GRACE_DAYS=7
```

## 5) Edge Function ‏1: `moyasar-create-invoice` (تصميم للمراجعة)

TypeScript (Deno) — يُنشأ في `supabase/functions/moyasar-create-invoice/index.ts`
عند التنفيذ الفعلي؛ لا يوجد في المستودع الآن عمدًا حتى تُراجَع الخطة:

```ts
import { createClient } from "npm:@supabase/supabase-js@2";

Deno.serve(async (request) => {
  if (request.method !== "POST") return json({ error_code: "METHOD" }, 405);
  const jwt = (request.headers.get("Authorization") ?? "").replace("Bearer ", "");
  if (!jwt) return json({ error_code: "AUTH_REQUIRED" }, 401);

  const service = createClient(
    Deno.env.get("SUPABASE_URL")!,
    Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!,
  );
  // 1) هوية المستخدم من JWT (لا من الجسم) + اشتراط AAL2
  const { data: userData, error } = await service.auth.getUser(jwt);
  if (error || !userData?.user) return json({ error_code: "AUTH_REQUIRED" }, 401);
  const claims = JSON.parse(atob(jwt.split(".")[1]));
  if (claims.aal !== "aal2") return json({ error_code: "AAL2_REQUIRED" }, 403);

  const body = await request.json().catch(() => ({}));
  const requestedOrg = String(body.organization_id ?? "");
  const planCode = String(body.plan_code ?? "").toLowerCase();

  // 2) العضوية والدور يُحسمان من organization_members وليس من الجسم
  const { data: membership } = await service
    .from("organization_members")
    .select("organization_id, role, is_active")
    .eq("user_id", userData.user.id)
    .eq("organization_id", requestedOrg)
    .eq("is_active", true)
    .maybeSingle();
  if (!membership || !["owner", "admin"].includes(membership.role)) {
    return json({ error_code: "BILLING_ROLE_FORBIDDEN" }, 403);
  }

  // 3) السعر من الكتالوج + فاتورة مفتوحة سابقة تُعاد كما هي (idempotent)
  const { data: opened, error: openError } = await service.rpc(
    "hirelens_open_billing_invoice",
    {
      p_organization_id: membership.organization_id,
      p_plan_code: planCode,
      p_provider_invoice_id: null, p_hosted_payment_url: null,
    },
  );
  let result = opened;
  if (openError?.message === "PROVIDER_INVOICE_REQUIRED" || !result) {
    // لا فاتورة مفتوحة → أنشئ واحدة لدى ميسر ثم سجّلها
    const plan = await service.from("billing_plans")
      .select("price_halalas, currency, name_en, billing_interval")
      .eq("code", planCode).eq("is_active", true).single();
    if (!plan.data?.price_halalas) return json({ error_code: "ENTERPRISE_CONTACT_SALES" }, 400);

    const auth = "Basic " + btoa(`${Deno.env.get("MOYASAR_SECRET_KEY")}:`);
    const created = await fetch("https://api.moyasar.com/v1/invoices", {
      method: "POST",
      headers: { Authorization: auth, "Content-Type": "application/json" },
      body: JSON.stringify({
        amount: plan.data.price_halalas,          // هللات صحيحة من الكتالوج
        currency: plan.data.currency,             // SAR
        description: `HireLens ${plan.data.name_en} (${plan.data.billing_interval})`,
        callback_url: `${Deno.env.get("SUPABASE_URL")}/functions/v1/moyasar-callback`,
        metadata: { organization_id: membership.organization_id, plan_code: planCode },
      }),
      signal: AbortSignal.timeout(15000),
    });
    if (!created.ok) return json({ error_code: "PROVIDER_REQUEST_FAILED" }, 502);
    const invoice = await created.json();
    const recorded = await service.rpc("hirelens_open_billing_invoice", {
      p_organization_id: membership.organization_id,
      p_plan_code: planCode,
      p_provider_invoice_id: invoice.id,
      p_hosted_payment_url: invoice.url,
      p_expires_at: invoice.expired_at ?? null,
    });
    result = recorded.data;
  }
  return json(result, 200);
});

function json(payload: unknown, status: number): Response {
  return new Response(JSON.stringify(payload), {
    status, headers: { "Content-Type": "application/json" },
  });
}
```

ملاحظات إلزامية عند التنفيذ:
- المفتاح السري من `Deno.env` فقط، ولا يُسجَّل الطلب/الاستجابة الخام.
- الدالة لا تقبل مبلغًا أو عملة من العميل إطلاقًا.
- `verify_jwt = true` في إعداد الدالة (افتراضي Supabase).

## 6) Edge Function ‏2: `moyasar-callback` (تصميم للمراجعة — المفضل على FastAPI)

لماذا Edge Function وليس Streamlit؟ ‏Streamlit جلسة تفاعلية ولا يصلح
لاستقبال Webhooks عامة؛ وEdge Function تعمل بجوار القاعدة وبأسرار Supabase
نفسها وبلا خادم إضافي (بديل FastAPI موثق في نهاية القسم).

```ts
Deno.serve(async (request) => {
  if (request.method !== "POST") return new Response(null, { status: 405 });
  const body = await request.json().catch(() => ({}));
  // 1) لا نثق إلا بمعرّف الفاتورة — كل ما عداه يُتجاهل.
  const invoiceId = String(body.id ?? body.invoice_id ?? "");
  if (!/^[A-Za-z0-9\-_]{8,120}$/.test(invoiceId)) {
    return new Response(null, { status: 400 });
  }
  // 2) جلب الفاتورة من ميسر بالمفتاح السري (المصدر الوحيد للحقيقة)
  const auth = "Basic " + btoa(`${Deno.env.get("MOYASAR_SECRET_KEY")}:`);
  const fetched = await fetch(
    `https://api.moyasar.com/v1/invoices/${invoiceId}`,
    { headers: { Authorization: auth }, signal: AbortSignal.timeout(15000) },
  );
  if (!fetched.ok) return new Response(null, { status: 502 });
  const invoice = await fetched.json();

  const service = createClient(
    Deno.env.get("SUPABASE_URL")!,
    Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!,
  );
  // 3) السجل الداخلي يحدد المؤسسة والمبلغ المتوقعين
  const { data: internal } = await service.from("billing_invoices")
    .select("organization_id, amount_halalas, currency")
    .eq("provider", "moyasar").eq("provider_invoice_id", invoiceId)
    .maybeSingle();
  const paidPayment = (invoice.payments ?? []).find(
    (p: { status: string }) => p.status === "paid");
  const verified = internal
    && invoice.status === "paid"
    && invoice.amount === internal.amount_halalas
    && invoice.currency === internal.currency
    && invoice.metadata?.organization_id === internal.organization_id
    && paidPayment;

  // 4) قرار واحد ذرّي idempotent — event_key = معرف الفاتورة+الدفعة
  const eventKey = `moyasar:${invoiceId}:${paidPayment?.id ?? "none"}`;
  if (!verified) {
    await service.rpc("hirelens_apply_paid_invoice", {
      p_provider_invoice_id: invoiceId,
      p_provider_payment_id: paidPayment?.id ?? "unverified-0000",
      p_verified_amount_halalas: -1,           // يضمن الرفض وتسجيل الحدث
      p_verified_currency: "NONE",
      p_event_key: eventKey,
    }).catch(() => null);
    return new Response(null, { status: 200 }); // لا إعادة محاولة من المزود
  }
  const digest = await crypto.subtle.digest("SHA-256",
    new TextEncoder().encode(JSON.stringify(invoice)));
  await service.rpc("hirelens_apply_paid_invoice", {
    p_provider_invoice_id: invoiceId,
    p_provider_payment_id: paidPayment.id,
    p_verified_amount_halalas: invoice.amount,
    p_verified_currency: invoice.currency,
    p_payment_method: paidPayment.source?.type ?? null,
    p_card_network: paidPayment.source?.company ?? null,
    p_card_last_four: (paidPayment.source?.number ?? "").replace(/[^0-9]/g, "").slice(-4) || null,
    p_paid_at: paidPayment.paid_at ?? null,
    p_raw_payload_hash: [...new Uint8Array(digest)]
      .map((b) => b.toString(16).padStart(2, "0")).join(""),
    p_event_key: eventKey,
  });
  return new Response(null, { status: 200 });
});
```

خصائص محققة: idempotent عبر `payment_webhook_events` (unique event key)
وحالة الفاتورة (initiated→paid مرة واحدة)؛ يرفض أي عدم تطابق؛ لا يسجّل PII
ولا بطاقة ولا Token؛ لا يعيد للمزود إلا 200/4xx/5xx بلا تفاصيل.

نشر الدالتين (يدويًا):

```bash
supabase functions deploy moyasar-create-invoice
supabase functions deploy moyasar-callback --no-verify-jwt
```

> `moyasar-callback` تُستدعى من ميسر بلا JWT — أمانها من كون معرف الفاتورة
> عديم القيمة بدون تطابق كامل مع السجل الداخلي وتحقق ميسر server-side.

**بديل FastAPI** (إن رُفض خيار Edge): خدمة صغيرة خلف نفس النطاق تستقبل
`POST /moyasar/callback` وتستدعي حرفيًا
`billing.apply_verified_payment(MoyasarClient(), provider_invoice_id=..., event_key=...)` —
المنطق البرمجي المرجعي موجود ومختبر في `src/billing.py`.

## 7) المطابقة الدورية (شبكة أمان إن ضاع callback)

من بيئة worker موثوقة (يدويًا أو مجدولة):

```python
from moyasar_client import MoyasarClient
import billing
result = billing.apply_verified_payment(
    MoyasarClient(), provider_invoice_id="<invoice-id>")
# idempotent: already_processed إن سبق تطبيقها
```

## 8) دورة حياة الاشتراك (v1)

| الحالة | الوصول |
|---|---|
| trialing / active | كامل حسب الباقة |
| past_due | كامل + تحذير — فترة سماح `BILLING_GRACE_DAYS` (7 أيام) |
| suspended | قراءة محدودة؛ منع رفع السير وإنشاء الوظائف (`billing.subscription_access`) |
| canceled | قراءة مؤقتة حسب سياسة الاحتفاظ |
| enterprise | لا دفع ذاتي — «تواصل مع المبيعات» |

- v1: فاتورة واحدة لكل دورة، والتجديد بفاتورة جديدة، **بلا خصم تلقائي**.
- التحضير للـ Tokenization لاحقًا: البنية تخزن `provider_payment_id`
  و`payment_method` فقط — إضافة token مستقبلًا تكون مرجعًا لدى ميسر
  (`secret_reference` كما في نمط `organization_integrations`) وليس بيانات بطاقة.

## 9) اختبار Sandbox يدويًا

1. فعّل الحساب التجريبي في ميسر وخذ `sk_test_...`.
2. اضبط الأسرار والدوال كما أعلاه على مشروع staging.
3. من الداشبورد بحساب Owner: «الباقات والفوترة» → «اشترك الآن» → أكمل الدفع
   ببطاقة الاختبار الموثقة لدى ميسر.
4. تحقق: الفاتورة `paid`، صف في `payment_transactions`، الاشتراك `active`
   بفترة شهر، وتكرار الـ callback لا يمدد الفترة مرة ثانية.
