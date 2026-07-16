# قائمة تحقق أمان الفوترة — HireLens × Moyasar

تُراجع قبل تفعيل الدفع على أي بيئة، وبعد كل تعديل على مسار الفوترة.

## بيانات البطاقات (PCI)
- [ ] لا يجمع HireLens ولا يخزن رقم بطاقة أو CVV أو تاريخ انتهاء — الدفع كله على
      صفحة ميسر المستضافة (`test_47`, `test_50`).
- [ ] الجداول تخزن `card_last_four` و`card_network` و`payment_method` فقط.
- [ ] لا يظهر أي جزء من بيانات البطاقة في السجلات أو الأخطاء (تعقيم allowlist في
      `moyasar_client._sanitize_*` — `test_08`).

## المفاتيح والأسرار
- [ ] `MOYASAR_SECRET_KEY` في Supabase Edge Secrets وبيئة الـ worker فقط.
- [ ] ليس في allowlist بيئة الداشبورد ويُحذف من عمليتها (`config.py` — `test_48`).
- [ ] لا يظهر في repr/الاستثناءات/السجلات (`test_02`, `test_03`, `test_39`).
- [ ] لا مفتاح سري في Streamlit أو JavaScript أو Git (صفحة الفوترة لا تستورد
      `moyasar_client` إطلاقًا — `test_50`).

## الثقة والتحقق
- [ ] صفحة النجاح/redirect لا تفعّل الاشتراك أبدًا (`handle_payment_redirect` —
      `test_31`).
- [ ] كل تفعيل يمر بجلب الفاتورة من ميسر بالمفتاح السري ثم التحقق من:
      `status=paid` + `amount` + `currency` + `metadata.organization_id`
      مقابل السجل الداخلي (`verify_paid_invoice` — `test_09`–`test_13`).
- [ ] مبلغ غير مطابق لا يفعّل (`test_34`)، عملة غير SAR لا تفعّل (`test_10`,
      `test_30`)، فاتورة مزوّد غير معروفة تُرفض (`test_32`).
- [ ] `organization_id` القادم من أي payload لا يُوثق به — المؤسسة من سجل
      `billing_invoices` الداخلي فقط (`test_33`).
- [ ] السعر يُقرأ من `billing_plans` في الخلفية حصريًا — العميل لا يرسل مبلغًا
      (`hirelens_open_billing_invoice` + `test_41`).
- [ ] رابط الدفع يُقبل فقط إن كان `https://` على نطاق ميسر (`test_28`).

## Idempotency والتكرار
- [ ] callback مكرر لا يكرر الفترة: unique على
      `payment_webhook_events(provider, provider_event_key)` +
      حارس حالة الفاتورة `initiated→paid` مرة واحدة (`test_37`, `test_38`, `test_45`).
- [ ] `payment_transactions.provider_payment_id` فريد عالميًا.
- [ ] إعادة طلب «اشترك الآن» تعيد الفاتورة المفتوحة نفسها بدل إنشاء جديدة
      (`test_40`).
- [ ] فشل ميسر يبقي الاشتراك دون أي تغيير (`test_35`).

## العزل بين المؤسسات (RLS)
- [ ] RLS مفعّلة على جداول الفوترة الخمسة (`test_43`).
- [ ] Tenant A لا يرى فواتير/اشتراك/حركات Tenant B: سياسات
      `is_organization_member` / `has_organization_role(owner,admin)` + رفض
      الصفوف الأجنبية في الكود (`test_21`, `test_22`).
- [ ] لا سياسة ولا grant كتابة للمستخدمين على أي جدول دفع — تغيير
      `paid/status` عبر RPC الخدمة فقط (`test_44`, `test_46`).
- [ ] `payment_webhook_events` بلا أي وصول مستخدمين.
- [ ] سياسة AAL2 المقيدة مطبقة على جداول الفوترة كبقية جداول المستأجر.
- [ ] عمليات الخدمة تتطلب `organization_id` صريحًا وتفشل مغلقًا
      (`BillingService` — `test_24`, `test_25`).

## RBAC
- [ ] صفحة الفوترة و«اشترك الآن» وتغيير الباقة: Owner/Admin فقط
      (`MANAGE_ORGANIZATION` + `can_manage_billing` — `test_15`, `test_16`).
- [ ] Recruiter/Viewer بلا إنشاء فواتير أو تغيير باقة (RLS تمنع حتى القراءة
      للفواتير).
- [ ] مصفوفة RBAC المجمّدة لم تُعدَّل (بند إنتاجي قائم).

## دورة الحياة
- [ ] `past_due` تتحول `suspended` بعد فترة السماح (7 أيام) — `test_18`,
      `test_19`.
- [ ] `suspended` تمنع رفع السير وإنشاء الوظائف (`subscription_access` —
      `test_20`).
- [ ] Enterprise لا يُدفع ذاتيًا — «تواصل مع المبيعات» (`test_27`, `test_42`).
- [ ] `BILLING_EDGE_FUNCTION` فارغ ⇒ الدفع معطّل Fail-Closed (`test_26`).

## التشغيل
- [ ] كل المبالغ هللات كأعداد صحيحة من الطلب حتى القاعدة (`test_05`, `test_49`).
- [ ] Timeout ‏15 ثانية وRetry محدود (GET فقط، مرتان) — `test_04`.
- [ ] `raw_payload_hash` sha256 للتدقيق بدل تخزين الاستجابة الخام.
- [ ] migration 006 مطبق يدويًا بعد مراجعة، على staging قبل production.
