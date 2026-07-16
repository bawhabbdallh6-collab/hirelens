# قائمة أمان Self-Service Onboarding

لا يُفعل الإنتاج قبل مراجعة كل بند على بيئة staging مع مفاتيح تجريبية.

## حدود الثقة

- [ ] لا يحتوي Streamlit على service role أو Moyasar secret أو Google client secret.
- [ ] مفاتيح Edge السرية في Supabase Secrets فقط، وليست في Git أو `.env` المشترك.
- [ ] كل Endpoint عام عليه rate limit، حدود body، allow-list حقول، وأخطاء عامة.
- [ ] Turnstile مفعّل كشرط في production (`ONBOARDING_TURNSTILE_REQUIRED=true`).
- [ ] لا يؤخذ `organization_id` أو مبلغ أو عملة أو status من العميل كمصدر حقيقة.
- [ ] السعر والحدود واشتراط المستند تقرأ من `billing_plans` داخليًا.

## البريد والتوكنات

- [ ] email verification token غير قابل للتخمين ومشتق بـHMAC، ويُخزن hash فقط،
  بمهلة واستخدام واحد.
- [ ] status proof منفصل، hash فقط، ولا يكفي `public_reference` وحده.
- [ ] OAuth state عشوائي، hash فقط، tenant/user/integration-bound، استخدام واحد.
- [ ] لا raw token في `customer_onboarding`, events, outbox, logs أو query diagnostics.
- [ ] دعوة Supabase ترسل رابط تعيين كلمة المرور؛ لا كلمة مرور مولدة أو مرسلة.

## الدفع

- [ ] لا تنشأ فاتورة قبل `email_verified`.
- [ ] Enterprise يعرض المبيعات ولا يفتح Checkout.
- [ ] claim إنشاء الفاتورة يمنع التنفيذ المتوازي والمكرر.
- [ ] الحالة الغامضة لا تعيد إنشاء فاتورة؛ تنتقل إلى reconciliation.
- [ ] callback يعيد جلب الفاتورة من Moyasar بالمفتاح السري.
- [ ] `provider_invoice_id`, amount, currency, paid payment وinvoice binding متطابقة.
- [ ] redirect لا يكتب DB ولا ينشئ user/org/subscription.
- [ ] callback يسجل الدفع ويجهز job فقط؛ لا ينفذ provisioning داخله.

## Provisioning والعزل

- [ ] `hirelens_prepare_customer_provisioning` يقبل `onboarding_id` فقط.
- [ ] طلب واحد لا يمكنه إنشاء أكثر من job/org/owner/subscription.
- [ ] القفل atomic وله expiry، وretry محدود مع `next_retry_at`.
- [ ] الفشل يستأنف `current_step` ولا يعيد الخطوات الناجحة.
- [ ] المالك ينشأ عبر Admin API من worker فقط.
- [ ] كل بيانات العميل بعد الإنشاء تحمل `organization_id` موثوقًا.
- [ ] `organization_integrations` لا يقبل كتابة مباشرة من authenticated.
- [ ] Owner/Admin فقط يرى metadata؛ `vault_secret_id` محجوب عن العميل.
- [ ] provisioning/outbox/events الحساسة service-only.
- [ ] اختبارات RLS تثبت أن المؤسسة A لا ترى B.

## Gmail وVault

- [ ] scope هو `gmail.modify` فقط لأنه الأقل الذي يحقق القراءة وCV labels في
  `gmail_client.py` الحالي؛ لا `compose` أو `send` أو صلاحيات أوسع.
- [ ] code exchange واختبار Gmail يتمان من الخادم.
- [ ] البريد المفوض يطابق `integration_email` أو يتوقف للتأكيد.
- [ ] refresh token يخزن في Vault بتشفير، والجدول العام يحتفظ UUID فقط.
- [ ] صلاحيات `vault.decrypted_secrets` لا تمنح لـanon/authenticated.
- [ ] فشل Gmail يبقي الطلب `waiting_integration` ولا يدعي نشاطًا.
- [ ] المزامنة تمنع عند subscription suspended أو integration غير connected.
- [ ] نجاح OAuth يُنشئ `integration_sync_jobs` واحدة قابلة للاستهلاك؛ event
  وحده لا يُعد تشغيلًا للمزامنة.

## Storage والملفات

- [ ] bucket `hirelens-onboarding-private` خاص (`public=false`) والاسم مطابق
  بين Migration وEdge secret.
- [ ] PDF/JPG/PNG فقط مع تحقق extension + MIME + magic bytes + <=10MB.
- [ ] اسم الملف الأصلي لا يستخدم في المسار ولا السجلات.
- [ ] SHA-256 يحسب في الخادم ويطابق المرسل إن وجد.
- [ ] المسار المؤقت يبدأ `onboarding/{onboarding_id}/...`.
- [ ] المسار النهائي يبدأ `organizations/{organization_id}/onboarding/...`.
- [ ] لا signed URL طويل العمر ولا public URL.

## السجلات والإشعارات وAI

- [ ] logs تحتوي request id/error code/short ids فقط؛ لا PII أو payload خام.
- [ ] DB يرفض مفاتيح token/password/card/secret داخل safe JSON recursively.
- [ ] outbox له dedupe، claim، retry محدود، ولا يخزن روابط سرية.
- [ ] رسالة العميل لا تحتوي كلمة مرور أو access/refresh/OAuth token؛ رموز
  التحقق والمتابعة المخصصة للعميل هي Bearer proofs محدودة الغرض ولا تُخزن
  خامًا في قاعدة البيانات أو outbox.
- [ ] البريد الداخلي لا يحتوي card/provider payload/secrets.
- [ ] AI اختياري واقتراحي فقط، بلا DB/service role/secret capabilities.
- [ ] فشل أو انخفاض ثقة AI يسجل warning ولا يوقف عميلًا مدفوعًا.

## ما قبل الإطلاق

- [ ] راجع migration 007 يدويًا ولا تطبقها آليًا.
- [ ] شغّل كل الاختبارات المحلية بلا اتصالات حقيقية.
- [ ] اختبر callback مكرر وworker مكرر وOAuth state replay على staging.
- [ ] دوّر مفاتيح الاختبار قبل الإنتاج.
- [ ] راجع URLs المسموحة وredirects وCORS وTurnstile.
- [ ] راقب outbox/jobs الفاشلة دون طباعة PII.
