# دليل إعداد Self-Service Onboarding

هذا الدليل للتجهيز والمراجعة على **staging أولًا**. الملفات الموجودة في هذا
الفرع تصميم محلي فقط؛ لم تُطبّق Migration، ولم تُنشر Edge Functions، ولم يتم
الاتصال بخدمات Supabase أو Moyasar أو Google.

## 1. ترتيب التطبيق اليدوي

1. خذ Backup وتحقق من Restore في بيئة معزولة.
2. طبّق migrations `001` إلى `006` بالترتيب وفق `MIGRATIONS-GUIDE.md`.
3. راجع `migrations/007_add_self_service_onboarding.sql` يدويًا، ثم طبّقه على
   staging فقط.
4. تحقق من القيود وRLS والمنح قبل إدخال أي بيانات حقيقية.
5. أنشئ bucket خاصًا باسم `hirelens-onboarding-private`. لا تفعّل `public`،
   ولا تنشئ Public URL. الاسم ثابت لأن Migration وEdge يفشلان مغلقًا عند
   اختلافه.
6. انشر Edge Functions بعد تثبيت الأسرار والـURLs المسموحة.
7. اختبر الرحلة كاملة بمفاتيح Moyasar وGoogle التجريبية قبل الإنتاج.

لا تُستخدم `schema_reset.sql` أو النسخة المؤرشفة كطريقة نشر أو rollback.

## 2. Edge Functions

الوظائف العامة محدودة ببوابات proof/rate limit ولا تحمل `service_role` إلى
المتصفح:

- `onboarding-plans`
- `onboarding-create`
- `onboarding-verify-email`
- `onboarding-create-invoice`
- `onboarding-status`
- `moyasar-callback`

الوظائف التالية موثوقة أو تتطلب جلسة مستخدم وAAL2:

- `provision-customer` — عامل خلفي فقط.
- `notification-worker` — عامل outbox فقط.
- `google-oauth-start` — Owner/Admin مسجل مع AAL2.
- `google-oauth-callback` — Google state أحادي الاستخدام.

لا تجعل وظائف العامل متاحة بجدولة تحمل مفتاحًا في URL. مرّر
`ONBOARDING_WORKER_SECRET` في Authorization header من secret store موثوق؛ لا
تُعطِ الـscheduler مفتاح `service_role`. حدّد مهلة وعدد محاولات، وراقب error
codes فقط.

## 3. أسماء Supabase Secrets المطلوبة

تُضبط القيم عبر Supabase Edge Function Secrets؛ لا توضع في JavaScript العام،
ولا في Streamlit، ولا تُسجل في logs. متغيرات `SUPABASE_*` الثلاثة أدناه
يوفرها Runtime للمشروع تلقائيًا؛ تحقّق من وجودها ولا تحاول إنشاء Secret مخصص
ببادئة Supabase المحجوزة:

### المنصة

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `SUPABASE_ANON_KEY` أو `SUPABASE_PUBLISHABLE_KEY`
- `ONBOARDING_TOKEN_PEPPER`
- `ONBOARDING_RATE_LIMIT_PEPPER`
- `ONBOARDING_WORKER_SECRET`
- `ONBOARDING_ALLOWED_ORIGINS`
- `ONBOARDING_STORAGE_BUCKET` — يجب أن تكون قيمته
  `hirelens-onboarding-private` حرفيًا.

ولّد `ONBOARDING_WORKER_SECRET` عشوائيًا بطول مرتفع (32 بايت على الأقل)، ولا
تعِد استخدام أي مفتاح Supabase أو OAuth أو دفع لهذه الوظيفة.

### الوثائق القانونية والحماية البشرية

- `ONBOARDING_TERMS_VERSION`
- `ONBOARDING_PRIVACY_VERSION`
- `ONBOARDING_DPA_VERSION`
- `ONBOARDING_TERMS_URL`
- `ONBOARDING_PRIVACY_URL`
- `ONBOARDING_DPA_URL`
- `ONBOARDING_TURNSTILE_REQUIRED`
- `TURNSTILE_SECRET_KEY`

عند تفعيل Turnstile في production يجب أن يزوّد مكوّن الواجهة المعتمد قيمة
`onboarding_turnstile_token`. غياب السر أو الرمز مع تفعيل الشرط يفشل مغلقًا.

### Moyasar

- `MOYASAR_SECRET_KEY`
- `MOYASAR_API_BASE`
- `MOYASAR_ONBOARDING_CALLBACK_URL`
- `ONBOARDING_PAYMENT_RETURN_URL`

`MOYASAR_ONBOARDING_CALLBACK_URL` يشير إلى Edge callback. صفحة العودة للعرض
فقط ولا تكتب حالة الدفع. لا تُفعّل المؤسسة إلا بعد GET خادمي ومطابقة الفاتورة
الداخلية والمبلغ والعملة والدفع.

### Google OAuth

- `GOOGLE_OAUTH_CLIENT_ID`
- `GOOGLE_OAUTH_CLIENT_SECRET`
- `GOOGLE_OAUTH_REDIRECT_URI`
- `CONNECT_EMAIL_RETURN_URL`
- `OWNER_ACTIVATION_REDIRECT_URL`

أضف `GOOGLE_OAUTH_REDIRECT_URI` حرفيًا إلى Google Cloud Console. الصلاحية
المطلوبة هي `gmail.modify` فقط لأنها الأقل التي تسمح بقراءة السير وإدارة
`CV_Processed/CV_Failed/CV_Skipped` في التنفيذ الحالي؛ لا تطلب `gmail.send`
أو `gmail.compose` في رحلة onboarding.

### البريد المعاملاتي

- `TRANSACTIONAL_EMAIL_API_URL`
- `TRANSACTIONAL_EMAIL_API_KEY`
- `TRANSACTIONAL_EMAIL_FROM`
- `HIRELENS_INTERNAL_ADMIN_EMAIL`
- `HIRELENS_SUPPORT_EMAIL`
- `INTERNAL_ONBOARDING_ADMIN_URL`
- `PUBLIC_ONBOARDING_VERIFY_URL`
- `PUBLIC_ONBOARDING_STATUS_URL`

يجب أن تكون URLs عامة HTTPS على نطاق HireLens المراجع. رابط التحقق يحمل رمزًا
أحادي الاستخدام قصير العمر. رابط الحالة يحمل `public_reference` فقط، ويُرسل
رمز المتابعة منفصلًا ولا يُخزن خامًا في outbox.

## 4. Streamlit

عملية Streamlit تستخدم فقط:

- `SUPABASE_URL`
- `SUPABASE_PUBLISHABLE_KEY`، أو مفتاح anon القديم مؤقتًا إذا كان المشروع ما
  زال يعتمد عليه.

لا تضف `SUPABASE_SERVICE_ROLE_KEY` أو Moyasar secret أو Google client secret إلى
بيئة Dashboard. المسارات العامة هي:

- `?view=plans`
- `?view=onboarding&plan=<PLAN-CODE>`
- `?view=verify-email&token=<ONE-TIME-TOKEN>`
- `?view=onboarding-status&ref=<PUBLIC-REFERENCE>`

وجود query parameter لا يثبت دفعًا أو نشاطًا؛ الصفحة تقرأ الحالة المحدودة من
Edge باستخدام proof منفصل.

## 5. Storage وVault

- bucket `hirelens-onboarding-private` خاص، والحد الأقصى 10MB.
- PDF/JPG/PNG فقط بعد extension + MIME + magic bytes + SHA-256 خادمي.
- المسار المؤقت: `onboarding/{onboarding_id}/cr/{file_uuid}`.
- المسار النهائي: `organizations/{organization_id}/onboarding/cr/{file_uuid}`.
- لا يُستخدم اسم الملف الأصلي في المسار أو logs.
- Refresh Token يُكتب إلى Supabase Vault من RPC خدمة فقط.
- `organization_integrations` يحتفظ بمرجع UUID وmetadata فقط؛ امنع قراءة
  `vault_secret_id` من واجهة العميل.

راجع منح `vault.decrypted_secrets` يدويًا وتأكد أنها غير متاحة لـ`anon` أو
`authenticated`.

التنفيذ الحالي يقبل حتى 10MB، لكن Supabase توصي بـTUS Resumable Upload عندما
يتجاوز الملف 6MB لتحسين الاعتمادية. اختبر الحد الأعلى على staging؛ وإذا ظهرت
مهلات فاعتمد upload session خاصًا/موقعًا عبر Edge بدل زيادة حجم JSON:
<https://supabase.com/docs/guides/storage/uploads/standard-uploads>.

## 6. العمال والجدولة — التشغيل الآلي الكامل (migrations/008)

النظام يعمل الآن دون أي تدخل بشري عبر طبقتين متكافئتين — اختر واحدة على الأقل
لكل بيئة (وفي production شغّل الاثنتين: pg_cron أساسيًا وعامل المضيف احتياطًا):

### (أ) الجدولة داخل Supabase — pg_cron + pg_net (الأساس في Staging/Production)

1. فعّل الامتدادين من لوحة Supabase: `pg_cron` و`pg_net`
   (‏Database → Extensions). ‏`008` يفشل مبكرًا بدونهما.
2. ضع سرّي الإرسال في Vault (مرة واحدة لكل مشروع):
   ```sql
   select vault.create_secret(
     'https://<PROJECT>.supabase.co/functions/v1/onboarding-dispatcher',
     'hirelens/dispatch/url');
   select vault.create_secret('<ONBOARDING_WORKER_SECRET نفسه>',
     'hirelens/dispatch/secret');
   ```
3. طبّق `migrations/008_add_worker_automation.sql` (بعد 007). يسجّل جدولتين:
   - `hirelens-onboarding-dispatch` كل دقيقة → HTTP إلى `onboarding-dispatcher`
     الذي يفرّغ التجهيز والإشعارات والمزامنة (القفل الذري داخل RPCs
     ‏FOR UPDATE SKIP LOCKED — لا مهمة تُعالج مرتين حتى مع نداءين متزامنين).
   - `hirelens-onboarding-reconcile` كل 5 دقائق → مصالحة SQL خالصة تعمل حتى
     لو تعطلت طبقة Edge كاملة.

### (ب) عامل مضيف موثوق — `scripts/run_onboarding_workers.py`

```powershell
# دورة واحدة (مناسبة لـ Windows Task Scheduler / cron كل دقيقة):
venv\Scripts\python.exe scripts\run_onboarding_workers.py --once
# أو حلقة مقيمة:
venv\Scripts\python.exe scripts\run_onboarding_workers.py --interval 60
# تشخيص مكوّن واحد:
venv\Scripts\python.exe scripts\run_onboarding_workers.py --once --component sync
```

- نسخة واحدة فقط (قفل OS-level في `.runtime/onboarding_workers.lock`).
- يتطلب في بيئة العامل: `SUPABASE_SERVICE_KEY` و`ONBOARDING_WORKER_SECRET`
  (نفس سر Edge) و`GOOGLE_OAUTH_CLIENT_ID/SECRET` لمنفذ المزامنة — كلها تُحذف
  تلقائيًا من عملية الداشبورد ولا تدخل allowlist بيئتها.
- يرفض العمل بلا هذه الإعدادات أو داخل عملية الداشبورد (fail-closed).

### المصالحة الذاتية `hirelens_reconcile_onboarding_jobs()`

تعمل idempotent وتُصلح تلقائيًا: طلبًا مدفوعًا بلا `provisioning_job`
(callback ضائع) عبر نفس RPC التحضير الرسمي · مهام `processing` تجاوز قفلها
10 دقائق → `queued` فورًا (الخطوات نفسها idempotent فلا يتكرر عمل منجز) ·
رسائل `sending` تجاوزت 15 دقيقة → `pending` (أو `failed` بعد سقف المحاولات) ·
مهام مزامنة عالقة → `queued`.

### مزامنة Gmail التلقائية

نجاح OAuth يدرج مهمة `initial` في `integration_sync_jobs`؛ يلتقطها
`integration-sync-worker` (أو منفذ Python) بقفل lease، يقرأ Refresh Token
من Vault عبر `hirelens_integration_sync_material` (مقيد بالـ lease الحالي،
‏service_role فقط)، يبدّله بـ Access Token في الذاكرة، ويجري جرد رسائل
المرفقات ويحدّث `last_sync_at`. الالتقاط نفسه يرفض أي تكامل غير `connected`
أو مؤسسة/اشتراك غير `active` — الموقوف لا يُزامَن. سحب السير الكامل
(تنزيل/تحليل) يستهلك نفس عقود الالتقاط من pipeline متعدد المستأجرين.

### التعطيل والمراقبة وإعادة التشغيل الآمن

- **تعطيل مؤقت**: `select cron.unschedule(jobid) from cron.job where jobname
  like 'hirelens-onboarding-%';` (وإيقاف مهمة Task Scheduler إن وُجدت).
  إعادة التفعيل بإعادة تطبيق قسم الجدولة من 008.
- **مراقبة**: `cron.job_run_details` لآخر تشغيلات الجدولة ·
  `provisioning_jobs`/`notification_outbox`/`integration_sync_jobs` بحالة
  `failed` أو `attempts` مرتفعة · `onboarding_events` للأثر الكامل ·
  ملخصات الـ dispatcher أعداد فقط (آمنة للسجلات).
- **إعادة تشغيل مهمة فاشلة بأمان** (بعد معالجة سبب `last_error_code`):
  ```sql
  update provisioning_jobs
    set status = 'queued', attempts = 0, next_retry_at = now(),
        locked_at = null, locked_by = null, lease_token_hash = null,
        last_error_code = null
    where id = '<JOB_ID>' and status = 'failed';
  ```
  الدورة التالية تلتقطها وتستأنف من `current_step` نفسه — لا تُكرر خطوات
  منجزة ولا تُنشأ مؤسسة/مستخدم ثانٍ (كل خطوة idempotent بقيود فريدة).
- راقب `failed`, `next_retry_at`, `last_error_code` فقط؛ لا تسجل payload أو PII.

## 7. فحوص staging الإلزامية

1. تعديل السعر/العملة/`organization_id` من المتصفح يُرفض.
2. لا فاتورة قبل التحقق، ولا Checkout لخطة سعرها غير ذاتي.
3. token منتهي/مستخدم، OAuth state replay، وemail mismatch تُرفض.
4. callback مكرر ينشئ job واحدًا فقط، والعامل المكرر لا ينشئ owner أو اشتراكًا
   ثانيًا.
5. فشل Gmail يبقي الحالة `waiting_integration`؛ نجاح backend فقط يجعلها active.
6. المؤسسة A لا تقرأ Profile/Integration/Storage للمؤسسة B.
7. لا token/secret/PII في Edge logs أو `safe_payload` أو outbox غير الضروري.
8. bucket يبقى خاصًا، وكل signed URL — إن استخدم إداريًا — قصير العمر.

## 8. الفحص المحلي قبل التسليم

```powershell
.\venv\Scripts\python.exe -m compileall src dashboard scripts
.\venv\Scripts\python.exe -m unittest discover -s scripts -p "test_*.py" -v
.\venv\Scripts\python.exe scripts\production_readiness_check.py
git diff --check
```

هذه الأوامر محلية ولا تشغّل Streamlit أو pipeline أو watcher. لا تنشر أو تطبق
أي Migration تلقائيًا نتيجة نجاحها.

## 9. Rollback

- أوقف endpoints العامة والـworkers أولًا.
- لا تحذف منظمة أو مستخدمًا أنشئ بعد دفع موثوق؛ حوّل الحالة إلى suspended وراجع
  يدويًا.
- احتفظ بسجلات الدفع والأحداث للتدقيق.
- تراجع عن Edge deployment قبل أي SQL rollback.
- SQL rollback لـ007 يحتاج Script منفصلًا مراجعًا بعد التأكد من عدم وجود بيانات؛
  لا تستخدم DROP تلقائيًا في هذا المستودع.
