# آلة حالات الاشتراك الذاتي

هذا الملف يصف رحلة Checkout المختصرة بعد `migrations/009_simplify_customer_checkout.sql`.
واجهة Streamlit وصفحة العودة من الدفع للعرض فقط؛ انتقالات الثقة الحساسة تتم عبر
PostgreSQL RPCs وEdge Functions الخادمية.

## رحلة العميل

```text
اختيار الباقة
    ↓
Checkout مختصر (خمسة حقول رئيسية + موافقتان قانونيتان)
    ↓
checkout_ready
    ↓ إنشاء/إعادة استخدام فاتورة Hosted من ميسر
invoice_created
    ↓ callback موثوق + جلب Server-to-Server + مطابقة السعر والعملة والربط
paid
    ↓ job خلفي قابل للاستئناف
provisioning
    ↓ مؤسسة + اشتراك + مالك + دعوة تفعيل، مرة واحدة
account_created
    ↓
waiting_integration ───── الحساب قابل للدخول والملف التعريفي اختياري
    ↓ OAuth ثم تأكيد حساب Google ثم حفظ إعدادات الاستيراد
active
```

لا توجد صفحة تحقق بريد منفصلة في الرحلة الجديدة، ولا يُطلب Password أو Gmail أو
مستند السجل التجاري قبل الدفع. تبقى حالات التحقق القديمة مقروءة فقط للطلبات
المنشأة قبل Migration 009.

`expired` و`canceled` حالتان نهائيتان. `failed` لا يحذف موارد ناجحة، بل يتطلب
استئناف الخطوة الفاشلة ضمن حد محاولات معلوم. `reconciliation_required` تعني أن
نتيجة عملية خارجية غير مؤكدة، ولذلك لا يجوز تكرارها تلقائيًا.

## سلطة الانتقالات

| الانتقال | الجهة المخولة | الدليل المطلوب |
|---|---|---|
| إنشاء `checkout_ready` | `onboarding-create` | allow-list مختصرة، قبول قانوني، خطة داخلية قابلة للدفع، idempotency |
| `checkout_ready` → `invoice_created` | `onboarding-create-invoice` | status proof، claim ذري، سعر وعملة من `billing_plans` |
| `invoice_created` → `paid` | `moyasar-callback` | GET خادمي موثوق ومطابقة provider id والمبلغ والعملة وبيانات الحجز |
| `paid` → `provisioning` | `hirelens_prepare_customer_provisioning` | فاتورة داخلية مدفوعة ومرتبطة حصريًا بالطلب والخطة |
| `provisioning` → `account_created` | العامل الموثوق | إنشاء الموارد idempotently وحجز/إتمام دعوة المالك |
| `account_created` → `waiting_integration` | العامل الموثوق | اكتمال المؤسسة والاشتراك والإعدادات والإشعارات المؤكدة |
| OAuth → `confirmation_required` | Google callback | state أحادي الاستخدام + code exchange + هوية Google + refresh token في Vault |
| `confirmation_required` → `preferences_required` | `google-oauth-confirm` | جلسة مستخدم، AAL2، Owner/Admin، وعضوية tenant صحيحة |
| `preferences_required` → `connected` | `hirelens_update_gmail_sync_preferences` | تأكيد 7/30/90 يومًا وسياسة المرفقات والتصنيف |

## فاتورة Hosted وعدم اليقين

```text
لا فاتورة → creating/call_started → initiated → paid
                     └────────────→ reconciliation_required
```

- يسجَّل `call_started` قبل POST إلى ميسر.
- التكرار أثناء أو بعد نتيجة غامضة لا ينشئ فاتورة ثانية تلقائيًا.
- الفاتورة المفتوحة المؤكدة يعاد استخدامها عند تكرار الطلب.
- `success_url` لا يثبت الدفع ولا ينشئ حسابًا؛ callback الموثوق هو بوابة الدفع.

## Provisioning والدعوة والإشعارات

الخطوات الداخلية قابلة للاستئناف، ويحمل كل مورد قيدًا فريدًا tenant-scoped.
إنشاء المؤسسة والاشتراك والعضوية لا يتكرر. دعوة Supabase Auth تمر بحجز دائم قبل
النداء الخارجي؛ إذا تعذر إثبات النتيجة تنتقل إلى المصالحة بدل إرسال دعوة أخرى.
وينطبق المبدأ نفسه على تأكيد الدفع والإشعارات: نتيجة الإرسال الغامضة لا تعاد
تلقائيًا، ولا تُرسل أو تُخزن كلمة مرور.

## Gmail

```text
pending/error/revoked
    ↓ Owner/Admin + AAL2 + OAuth state أحادي الاستخدام
Google callback
    ↓ البريد يأتي من Google، والـrefresh token يذهب إلى Vault فقط
confirmation_required
    ↓ تأكيد المستخدم للحساب المعروض من metadata موثوقة
preferences_required
    ↓ اختيار label + 7/30/90 + pdf_docx/all
connected + initial sync job واحد
```

نجاح callback وحده لا يجعل مهمة المزامنة قابلة للاستهلاك. لا تُجدول المزامنة
الأولى إلا بعد تأكيد الحساب وحفظ إعدادات الاستيراد. إيقاف الاشتراك يمنع claim
المزامنة حتى لو كان التكامل متصلًا.

## استكمال ملف المنشأة

بعد تسجيل الدخول يمكن للمالك أو المدير إدخال البيانات المؤجلة ورفع PDF/JPG/PNG
إلى bucket خاص ومسار يبدأ بـ`organization_id`. تحليل AI اختياري واقتراحي فقط؛
لا يكتب البيانات تلقائيًا، ولا يدعي تحققًا حكوميًا، وفشله لا يعطل الحساب المدفوع.

## ثوابت Idempotency

- `customer_onboarding.create_idempotency_hash` فريد.
- فاتورة مفتوحة/مدفوعة واحدة لكل onboarding، مع claim دائم قبل النداء الخارجي.
- `provisioning_jobs.onboarding_id` و`idempotency_key` فريدان.
- المؤسسة والعضوية والاشتراك والتكامل مقيدة بمفاتيح tenant-scoped.
- دعوة المالك والإشعارات لها حالات حجز/إتمام ومفاتيح dedupe دائمة.
- OAuth state hash أحادي الاستخدام ومقيد بالمؤسسة والمستخدم والتكامل.
- `integration_sync_jobs` يمنع تكرار مهمة initial لنفس التكامل.
