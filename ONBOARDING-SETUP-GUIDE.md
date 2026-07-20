# دليل إعداد Checkout المبسط

هذا دليل تجهيز ومراجعة على **staging أولًا**. التغييرات الموجودة في الفرع محلية
فقط: لم تُطبّق migrations، ولم تُنشر Edge Functions، ولم يُجر اتصال حقيقي بميسر
أو Google أو Supabase أثناء الاختبارات المحلية.

## 1. ترتيب التطبيق اليدوي

1. خذ Backup واختبر Restore في بيئة معزولة.
2. طبّق migrations `001` إلى `006` بالترتيب وفق `MIGRATIONS-GUIDE.md`.
3. راجع ثم طبّق `007_add_self_service_onboarding.sql`.
4. راجع ثم طبّق `008_add_worker_automation.sql` بعد تفعيل متطلباته.
5. راجع ثم طبّق `009_simplify_customer_checkout.sql`؛ لا تعدل 001–008.
6. نفّذ فحوص SQL/RLS والعزل على staging قبل نشر Edge Functions.
7. انشر Edge Functions من نفس revision ثم اختبر الرحلة كاملة بمفاتيح اختبارية.

Migration 009 ينقل الطلب الجديد مباشرة إلى `checkout_ready`، يجعل بيانات الملف
المؤجلة nullable/defaulted بأمان، ويضيف عقود تأكيد Gmail وإعدادات المزامنة ورفع
السجل بعد الدفع وحالات المصالحة للعمليات الخارجية الغامضة. لا يشغّل SQL تلقائيًا.

### مصالحة عقود 007 القديمة

الطلبات القديمة التي دُفعت قبل وجود لقطة الاستحقاقات تُعزل برمز
`ENTITLEMENT_SNAPSHOT_REQUIRED`. بعد التحقق التشغيلي من مدة الباقة وحدودها وقت
الدفع، يستخدم مسؤول موثوق فقط RPC
`hirelens_resolve_entitlement_reconciliation` لإدخال القيم التاريخية وإعادة
التجهيز. لا تُستنتج القيم من الكتالوج الحالي، ولا يملك `authenticated` أو
`anon` صلاحية استدعاء RPC المصالحة.

## 2. Edge Functions

الرحلة العامة:

- `onboarding-plans`: كتالوج الخطط العام المحدود.
- `onboarding-create`: Checkout المختصر فقط؛ لا سعر/عملة/مؤسسة من العميل.
- `onboarding-create-invoice`: إنشاء أو إعادة استخدام Hosted Invoice.
- `moyasar-callback`: إثبات الدفع Server-to-Server وتجهيز job فقط.
- `onboarding-status`: حالة عامة محدودة باستخدام reference وproof.

العامل الخلفي:

- `provision-customer`: إنشاء الموارد وإرسال دعوة Auth بعد الدفع فقط.
- `notification-worker`: رسائل deduplicated، مع مصالحة عند النتيجة الغامضة.
- `integration-sync-worker`: مزامنة أولية بعد التأكيد والإعدادات فقط.
- `onboarding-dispatcher`: تفريغ الأعمال الموثوقة؛ لا يوضع سره في URL.

ما بعد تسجيل الدخول:

- `google-oauth-start`: Owner/Admin + AAL2.
- `google-oauth-callback`: state أحادي الاستخدام، بريد من Google، token إلى Vault.
- `google-oauth-confirm`: تأكيد صريح للحساب المخول قبل إعداد المزامنة.
- `company-profile-cr-upload`: رفع اختياري بعد الدفع إلى bucket خاص tenant-scoped.

`onboarding-verify-email` يبقى للتوافق مع روابط الطلبات القديمة فقط؛ الرحلة الجديدة
لا تنشئ رابط تحقق ولا تعرض هذه الصفحة.

## 3. أسماء إعدادات Edge المطلوبة

اضبط القيم في Supabase Edge Function Secrets، لا في JavaScript العام أو Streamlit
أو Git. هذه قائمة **أسماء فقط** دون قيم.

### المنصة والعامل

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `SUPABASE_ANON_KEY` أو `SUPABASE_PUBLISHABLE_KEY`
- `ONBOARDING_TOKEN_PEPPER`
- `ONBOARDING_RATE_LIMIT_PEPPER`
- `ONBOARDING_WORKER_SECRET`
- `ONBOARDING_ALLOWED_ORIGINS`
- `ONBOARDING_STORAGE_BUCKET` — يجب أن يساوي `hirelens-onboarding-private`.

### المستندات القانونية وTurnstile

- `ONBOARDING_TERMS_VERSION`
- `ONBOARDING_PRIVACY_VERSION`
- `ONBOARDING_DPA_VERSION`
- `ONBOARDING_TERMS_URL`
- `ONBOARDING_PRIVACY_URL`
- `ONBOARDING_DPA_URL`
- `ONBOARDING_TURNSTILE_REQUIRED`
- `TURNSTILE_SECRET_KEY`

فعّل `ONBOARDING_TURNSTILE_REQUIRED=true` في production. غياب السر أو الرمز عند
تفعيل الشرط يجب أن يفشل مغلقًا.

### Moyasar

- `MOYASAR_SECRET_KEY`
- `MOYASAR_API_BASE`
- `MOYASAR_ONBOARDING_CALLBACK_URL`
- `ONBOARDING_PAYMENT_RETURN_URL`

صفحة العودة للعرض فقط. لا تنشأ المؤسسة إلا بعد callback موثوق وجلب الفاتورة من
ميسر ومطابقة provider id والمبلغ والعملة وبيانات الحجز الداخلية.

### Google OAuth

- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `GOOGLE_OAUTH_REDIRECT_URI`
- `CONNECT_EMAIL_RETURN_URL`
- `OWNER_ACTIVATION_REDIRECT_URL`

أضف redirect URI حرفيًا إلى Google Cloud Console. الصلاحية المطلوبة هي
`gmail.modify` فقط للقراءة وإدارة وسوم المعالجة؛ لا تطلب `gmail.send` أو
`gmail.compose`. البريد المربوط يؤخذ من Google، ويظهر للتأكيد بعد callback.

### البريد المعاملاتي

- `TRANSACTIONAL_EMAIL_API_URL`
- `TRANSACTIONAL_EMAIL_API_KEY`
- `TRANSACTIONAL_EMAIL_FROM`
- `HIRELENS_INTERNAL_ADMIN_EMAIL`
- `HIRELENS_SUPPORT_EMAIL`
- `INTERNAL_ONBOARDING_ADMIN_URL`
- `PUBLIC_ONBOARDING_VERIFY_URL` — توافق قديم فقط.
- `PUBLIC_ONBOARDING_STATUS_URL`

لا ترسل كلمة مرور أو access/refresh token. دعوة التفعيل تأتي من Supabase Auth.
إذا لم يمكن إثبات نتيجة إرسال دعوة أو إشعار، انقلها للمصالحة ولا تعاود تلقائيًا.

## 4. Streamlit والروابط

Dashboard العام يحتاج فقط:

- `SUPABASE_URL`
- `SUPABASE_PUBLISHABLE_KEY` أو anon key القديم مؤقتًا.

لا تضف service role أو أسرار ميسر/Google إلى عملية Dashboard. الروابط العامة:

- `?view=plans`
- `?view=plan-details&plan=<PLAN-CODE>`
- `?view=onboarding&plan=<PLAN-CODE>`
- `?view=onboarding-status&ref=<PUBLIC-REFERENCE>`

`?view=verify-email` للتوافق مع طلبات قديمة فقط. رابط الحالة لا يثبت الدفع؛ proof
المستقل مطلوب ويجب ألا يخزن خامًا في قاعدة البيانات.

بعد تفعيل دعوة Auth، يظهر للمالك/المدير:

- `ربط بريد التوظيف`: OAuth → تأكيد الحساب → label/7-30-90/policy.
- `إكمال بيانات المنشأة`: خطوة اختيارية يمكن تخطيها والعودة إليها لاحقًا.

## 5. Storage وVault وAI

- bucket `hirelens-onboarding-private` خاص، والحد الأقصى 10MB.
- PDF/JPG/PNG فقط بعد extension + MIME + magic bytes + SHA-256 خادمي.
- المسار النهائي `organizations/{organization_id}/onboarding/cr/{file_uuid}`.
- لا يستخدم الاسم الأصلي في المسار أو logs، ولا يعاد path أو URL للعميل.
- Refresh Token يكتب إلى Vault من RPC خدمة فقط؛ الجداول العامة تحمل UUID/metadata.
- AI اختياري ولا يعمل إلا عند ضغط زر الاستخراج. النتيجة اقتراحات يراجعها العميل،
  وليست تحققًا حكوميًا. فشله لا يمنع استخدام الحساب أو حفظ البيانات يدويًا.

## 6. العمال والمزامنة

استخدم pg_cron/pg_net من Migration 008 أو العامل المضيف الموثوق:

```powershell
venv\Scripts\python.exe scripts\run_onboarding_workers.py --once
venv\Scripts\python.exe scripts\run_onboarding_workers.py --interval 60
```

العامل المضيف يتطلب secrets في بيئته المعزولة، ويحظر تشغيله داخل Dashboard.
OAuth callback لا يجدول مزامنة قابلة للاستهلاك. `google-oauth-confirm` يثبت اختيار
الحساب، ثم `hirelens_update_gmail_sync_preferences` يحفظ label و7/30/90 وpolicy
ويجدول initial sync واحدًا. سحب/تحليل السير الكامل يستهلك نفس عقود pipeline
متعدد المستأجرين؛ worker الحالي يجري bootstrap/inventory الآمن ولا يوسع الصلاحيات.

## 7. Local Demo

`LOCAL_CUSTOMER_DEMO_MODE=true` يعرض رحلة محلية في الذاكرة:

```text
الباقة → Checkout → محاكاة الدفع/الحساب → محاكاة Gmail → ملف اختياري
```

لا يتصل Demo بـSupabase أو Moyasar أو Google. لا تستخدمه في production؛
`APP_ENV=production` مع تفعيله يوقف التشغيل بوضوح.

## 8. فحوص staging الإلزامية

1. حقن amount/currency/organization_id أو حقل مؤجل في Checkout يُرفض.
2. Enterprise لا ينشئ فاتورة، والسعر الفعلي يأتي من الخطة الداخلية.
3. callback مكرر ينشئ job واحدًا، وredirect منفرد لا ينشئ حسابًا.
4. timeout بعد POST لميسر ينتقل للمصالحة ولا يعيد POST تلقائيًا.
5. timeout لدعوة Auth أو البريد لا يؤدي إلى دعوة/رسالة ثانية تلقائيًا.
6. حساب/مؤسسة/اشتراك واحد عند إعادة العامل.
7. OAuth replay يفشل، والبريد يأتي من Google، وrefresh token لا يظهر خارج Vault.
8. initial sync لا يُلتقط قبل تأكيد الحساب وحفظ الإعدادات.
9. tenant A لا يقرأ/يكتب Profile/Integration/Storage لـtenant B.
10. فشل AI لا يمنع الحساب المدفوع ولا خطوة التخطي.

## 9. الفحص المحلي قبل التسليم

```powershell
.\venv\Scripts\python.exe -m compileall src dashboard scripts
.\venv\Scripts\python.exe -m unittest discover -s scripts -p "test_*.py" -v
.\venv\Scripts\python.exe scripts\production_readiness_check.py
git diff --check
```

هذه الأوامر لا تشغّل Streamlit أو pipeline أو watcher، ولا تطبق SQL أو تنشر Edge.

## 10. Rollback

- أوقف endpoints العامة والـworkers أولًا.
- لا تحذف مؤسسة أو مستخدمًا أنشئ بعد دفع موثوق؛ علّق الاشتراك وراجع يدويًا.
- احتفظ بسجلات الدفع والأحداث للتدقيق دون raw payload أو PII زائد.
- تراجع عن Edge deployment قبل أي SQL rollback.
- Migration rollback يحتاج script منفصلًا ومراجعة بيانات؛ لا تستخدم DROP تلقائيًا.
