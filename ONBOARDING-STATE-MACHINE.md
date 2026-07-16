# آلة حالات Self-Service Onboarding

هذا الملف يصف مصدر الحقيقة الحتمي للرحلة. لا يغيّر redirect أو واجهة Streamlit
أي حالة حساسة؛ الانتقالات تتم في PostgreSQL عبر RPCs خدمة محددة ومراجعة.

## رحلة الطلب

```text
email_verification_pending
        │ email token صالح + أحادي الاستخدام
        ▼
email_verified
        │ claim داخلي + سعر من billing_plans + فاتورة Moyasar محفوظة
        ▼
invoice_created
        │ callback → GET موثوق من Moyasar → مبلغ/عملة/حالة مطابقة
        ▼
paid
        │ hirelens_prepare_customer_provisioning(onboarding_id)
        ▼
provisioning ──────── bounded retry ────────┐
        │                                   │
        ▼                                   ▼
account_created                          failed
        │
        ▼
waiting_integration
        │ OAuth state صالح + Gmail test ناجح + Vault reference محفوظ
        ▼
active
```

الحالات `expired` و`canceled` نهائية. حالة `failed` لا تعني حذف المؤسسة أو إعادة
بداية الرحلة؛ إعادة المحاولة تستأنف `current_step` نفسه فقط وبحد أقصى محدد.

## سلطة كل انتقال

| من | إلى | الجهة الوحيدة المخولة | دليل الانتقال |
|---|---|---|---|
| pending | email_verified | `onboarding-verify-email` | hash مطابق، غير مستخدم، غير منتهٍ |
| email_verified | invoice_created | `onboarding-create-invoice` | status proof + claim + خطة داخلية قابلة للدفع |
| invoice_created | paid | `moyasar-callback` | جلب Server-to-Server ومطابقة invoice/amount/currency |
| paid | provisioning | RPC التحضير | فاتورة داخلية مدفوعة ومربوطة حصريًا بالطلب والخطة |
| provisioning | account_created | العامل الموثوق | المؤسسة والملف والمالك والعضوية والاشتراك أُنشئت idempotently |
| account_created | waiting_integration | العامل الموثوق | الإعدادات والحدود وstub والإشعارات جُهزت |
| waiting_integration | active | `google-oauth-callback` | state one-time + بريد مطابق + Vault + Gmail test |

## آلة فاتورة onboarding

```text
none → creating → initiated → paid
          │
          └─ stale/ambiguous → reconciliation_required
```

- إعادة الطلب أثناء `creating` لا تنشئ فاتورة ثانية.
- إذا انقطع التنفيذ بعد نداء ميسر وقبل حفظ النتيجة، ينتقل الطلب إلى مراجعة؛ لا
  يُعاد إنشاء فاتورة تلقائيًا لأن Hosted Invoices لا يُفترض أنها توفر مفتاح
  idempotency مضمونًا.
- `success_url` للعرض فقط. callback الموثوق هو بوابة الدفع الوحيدة.

## خطوات Provisioning القابلة للاستئناف

1. إنشاء المؤسسة بمعرف/slug حتمي أو إعادة استخدامها.
2. إنشاء `organization_profile`.
3. دعوة المالك من Supabase Admin دون كلمة مرور.
4. إنشاء عضوية owner واحدة.
5. إنشاء/ربط اشتراك واحد بالخطة المدفوعة.
6. تثبيت حدود الباقة والإعدادات.
7. اعتماد Storage prefix الذي يبدأ بـ`organization_id`.
8. إنشاء integration stub بحالة `pending`.
9. إدراج رسالتي الترحيب والتنبيه الداخلي بمفتاحي dedupe.
10. الانتقال إلى `waiting_integration`.

`provisioning_jobs.current_step` لا يتقدم إلا بعد نجاح الخطوة. القفل له مهلة،
والمحاولات exponential ومحدودة، وكل فشل يخزن `error_code` آمنًا فقط.

## OAuth وGmail

```text
pending/error/revoked
        │ Owner/Admin + AAL2 + state hash one-time (10 دقائق)
        ▼
OAuth callback → code exchange server-side → email/scopes check
        │
        ├─ mismatch → لا اتصال؛ يتطلب تأكيدًا منفصلًا
        ├─ test failed → error، والطلب يبقى waiting_integration
        └─ success → refresh token في Vault، metadata connected، onboarding active
```

المزامنة مسموحة فقط عندما يكون الاشتراك `active` والتكامل `connected`. نجاح
OAuth يدرج مهمة initial sync واحدة في `integration_sync_jobs`؛ عامل المزامنة
الموثوق هو الذي يستهلكها، وليس صفحة callback أو event وصفيًا فقط.

## Idempotency invariants

- `customer_onboarding.create_idempotency_hash` فريد.
- فاتورة onboarding واحدة مفتوحة/مدفوعة مرتبطة بطلب واحد.
- `provisioning_jobs.onboarding_id` و`idempotency_key` فريدان.
- المؤسسة والعضوية والاشتراك والتكامل لها قيود فريدة tenant-scoped.
- OAuth state hash أحادي الاستخدام.
- `notification_outbox.dedupe_key` فريد.
- callback event key وprovider payment id فريدان.
