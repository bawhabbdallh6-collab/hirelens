# قائمة أمان Checkout والاشتراك الذاتي

لا يُفعّل هذا التصميم في الإنتاج قبل تطبيق Migration 009 ونشر Edge Functions
واختبار الرحلة كاملة على staging بمفاتيح اختبارية.

## حدود الثقة والـCheckout

- [ ] تعرض الواجهة خمسة حقول رئيسية فقط قبل الدفع، مع VAT وبريد الفاتورة اختياريين.
- [ ] لا Password أو Gmail أو `integration_email` أو مستند سجل تجاري قبل الدفع.
- [ ] `onboarding-create` يرفض `amount` و`currency` و`organization_id` وأي حقل مؤجل أو مجهول.
- [ ] السعر والعملة والخطة تقرأ خادميًا من `billing_plans`، وEnterprise لا تفتح دفعًا ذاتيًا.
- [ ] بريد الفاتورة الفارغ يستخدم `owner_email` خادميًا؛ لا تستخدم قيم وهمية للحقول المؤجلة.
- [ ] أوقات القبول وإصدارات المستندات القانونية مصدرها الخادم.
- [ ] endpoints العامة عليها body limits وfield allow-list وrate limit وTurnstile في production.
- [ ] Streamlit لا يحمل service role أو سر ميسر أو Google client secret.

## الدفع

- [ ] claim الفاتورة ذري، ويسجل `call_started` قبل POST إلى ميسر.
- [ ] الطلب المكرر يعيد الفاتورة المفتوحة نفسها ولا ينشئ فاتورة ثانية.
- [ ] النتيجة الخارجية الغامضة تنتقل إلى `reconciliation_required` ولا تعاد تلقائيًا.
- [ ] callback يجلب الفاتورة Server-to-Server ويتحقق من provider id والمبلغ والعملة والحجز.
- [ ] redirect وصفحة الحالة لا تكتبان حالة دفع ولا تنشئان user/org/subscription.
- [ ] callback الموثوق يجهز `provisioning_job` ولا ينفذ Provisioning داخله.

## إنشاء الحساب والدعوة والإشعارات

- [ ] لا ينشأ الحساب أو المؤسسة قبل `paid` الموثوقة.
- [ ] job/org/owner/membership/subscription تنشأ مرة واحدة بقيود فريدة.
- [ ] Supabase Auth Invite بلا كلمة مرور، وله حجز دائم وإتمام مؤكد.
- [ ] نتيجة دعوة أو إرسال بريد غامضة تُحجر للمصالحة ولا يعاد الإرسال تلقائيًا.
- [ ] retries محدودة وتستأنف `current_step` ولا تعيد الخطوات الناجحة.
- [ ] logs/events تحفظ codes وshort ids فقط، بلا raw provider payload أو tokens أو PII غير لازمة.

## Gmail وVault

- [ ] OAuth لا يبدأ إلا لمستخدم مسجل Owner/Admin مع AAL2 وعضوية tenant صحيحة.
- [ ] البريد المربوط مصدره Google OAuth، وليس Checkout أو query parameter.
- [ ] refresh token يحفظ في Vault فقط؛ الجداول والواجهة لا تعرض `vault_secret_id` أو token.
- [ ] callback يؤدي إلى `confirmation_required`؛ لا يدعي الاتصال النهائي.
- [ ] المستخدم يؤكد حساب Google ثم يحفظ label و7/30/90 وسياسة `pdf_docx` أو `all`.
- [ ] initial sync لا يُجدول ولا يصبح claimable قبل التأكيد وحفظ الإعدادات.
- [ ] الاشتراك غير النشط أو التكامل غير المتصل يمنع المزامنة.
- [ ] scope هو `gmail.modify` فقط؛ لا `mail.google.com` ولا compose/send.

## البيانات المؤجلة والمستند وAI

- [ ] استكمال الملف اختياري بعد الدفع، ولا يمنع الدخول أو يوقف الاشتراك.
- [ ] حفظ الملف يتم عبر RPC مستخدم مصادق، مع Owner/Admin وAAL2 وtenant check.
- [ ] PDF/JPG/PNG فقط، <=10MB، مع extension + MIME + magic bytes + SHA-256 خادمي.
- [ ] bucket خاص، والمسار tenant-scoped ولا يستخدم filename الأصلي، ولا يعاد URL أو path للعميل.
- [ ] AI لا يعمل إلا بطلب صريح، ويعرض اقتراحات للمراجعة قبل التطبيق.
- [ ] AI لا يملك service role ولا ينشئ حسابًا أو اشتراكًا ولا يدعي تحققًا حكوميًا.
- [ ] فشل AI غير حاجب للحساب المدفوع أو حفظ البيانات يدويًا.

## الجلسة والعزل

- [ ] status lookup يتطلب reference وproof مستقلًا؛ لا يكفي reference وحده.
- [ ] Owner/Admin فقط يرى metadata التكامل، ولا كتابة مباشرة على جدول integrations.
- [ ] كل RPC مصادق يتحقق من AAL2 وعضوية المؤسسة والدور والنشاط.
- [ ] tenant A لا يقرأ أو يكتب Profile/Integration/Storage لـtenant B.
- [ ] بيانات Checkout والملفات المؤقتة تمسح عند logout أو تغير المستخدم/المؤسسة.

## Local Demo

- [ ] Demo يعمل من ذاكرة محلية فقط ولا يستورد عميل Supabase أو HTTP أو Moyasar أو Google.
- [ ] Enterprise غير قابل للدفع والسعر يأتي من كتالوج Demo الداخلي.
- [ ] `LOCAL_CUSTOMER_DEMO_MODE=true` مع `APP_ENV=production` يفشل مغلقًا.
- [ ] لا تحفظ bytes المستند في session state؛ metadata الآمنة فقط في المحاكاة.

## ما قبل الإطلاق

- [ ] راجع migrations 007 ثم 008 ثم 009 يدويًا؛ لا تعدل 001–008.
- [ ] شغّل compileall وجميع اختبارات `scripts/test_*.py` وفحص الجاهزية محليًا.
- [ ] اختبر على staging: callback مكرر، Moyasar timeout، invite timeout، mail timeout، OAuth replay.
- [ ] اختبر عدم بدء initial sync قبل confirmation/preferences.
- [ ] راجع CORS والـredirect allow-lists وTurnstile وprivate bucket وVault grants.
- [ ] راقب `reconciliation_required` وjobs الفاشلة باستخدام codes فقط، بلا PII.
