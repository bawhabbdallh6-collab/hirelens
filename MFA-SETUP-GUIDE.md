# دليل إعداد TOTP MFA وAAL2 في HireLens

> هذا الدليل لا يحتوي أي secret ولا يطلب طباعته. لا تضع TOTP secret أو QR payload أو access/refresh token في logs أو screenshots أو tickets أو Git.

## نموذج الحماية

تسجيل الدخول بكلمة المرور ينشئ عادة جلسة بمستوى `aal1`. لا تفتح بيانات المؤسسة في الإنتاج حتى يصبح المستوى الفعلي `aal2` بعد التحقق من عامل TOTP موثّق. إخفاء الصفحة في Streamlit وحده ليس حاجزًا أمنيًا؛ يجب أن يفرض RLS شرط AAL2 أيضًا.

التسلسل المسموح:

```text
Password sign-in
  → session AAL check
  → verified TOTP factor exists?
      نعم: challenge → verify → refresh/set session → AAL2
      لا: enroll → show QR locally → challenge → verify → clear enrollment state → AAL2
  → load organization memberships
  → select active organization
  → render authorized dashboard
```

يسمح قبل بوابة MFA بقراءة صف `profiles` الذاتي فقط للتحقق من هوية الحساب و`is_active` وحالة الملف؛ لا يُستخدم `profiles.role` للصلاحيات. لا تُجلب العضويات أو بيانات المؤسسة قبل AAL2، وبعد التحقق يصبح الدور من `organization_members.role` فقط.

## متطلبات ما قبل التفعيل

- [ ] Supabase Auth هو موفر الدخول في بيئة الإنتاج؛ legacy login معطل.
- [ ] HTTPS ووقت الخادم/الهاتف متزامنان.
- [ ] تطبيق Authenticator معتمد متاح لكل مستخدم.
- [ ] حسابان Owner موثوقان على الأقل إن سمحت سياسة المؤسسة، لتجنب قفل إداري أحادي.
- [ ] مسار دعم واسترداد هوية خارج التطبيق معتمد وموثق.
- [ ] Tenant memberships وRLS مختبران في Staging.
- [ ] نسخة التطبيق التي تعرض enrollment/challenge منشورة قبل enforcement.
- [ ] المستخدمون الإداريون أتموا enrollment قبل تفعيل restrictive policy في الإنتاج.
- [ ] تم تحديد نافذة انتهاء جلسات AAL1 القديمة وإجبار إعادة التحقق.

## إعداد Supabase Dashboard يدويًا

قد تتغير أسماء القوائم قليلًا حسب إصدار Dashboard:

1. افتح **Authentication → Multi-Factor Authentication / MFA**.
2. فعّل عامل **TOTP** للمشروع المطلوب.
3. راجع إعدادات session/JWT وانتهاء الجلسة بما يتوافق مع سياسة العميل.
4. لا تخزن TOTP seeds في جدول `profiles` أو metadata أو Vault خاص بالتطبيق؛ Supabase Auth يدير العامل.
5. أنشئ مستخدم اختبار غير إنتاجي، وأكمل enrollment من التطبيق، ثم تحقق أن AAL أصبح `aal2`.
6. من **SQL Editor** اختبر RLS بحساب AAL1 ثم AAL2، ولا تستخدم Service Role في الاختبار لأنه يتجاوز RLS.
7. بعد اكتمال enrollment والإثبات، نفّذ `migrations/004_tenant_rls_policies.sql` وفق دليل الترحيل.
8. راجع **Database → Policies** وتأكد أن شرط AAL2 ظهر كسياسة `RESTRICTIVE` على الجداول المحمية.

## Enrollment آمن

1. بعد password sign-in، افحص `get_authenticator_assurance_level()` و`list_factors()`.
2. إذا لم يوجد عامل TOTP verified، استدعِ enroll مرة واحدة، وخزّن factor id مؤقتًا في session فقط.
3. اعرض QR داخل جلسة المستخدم الحالية. لا ترسل QR إلى خدمة تحليل، ولا تحفظه كملف دائم.
4. لا تعرض secret النصي إلا إذا كان قرار المنتج يسمح بإدخال يدوي؛ والأفضل QR فقط. في كل الأحوال لا تسجله.
5. يكتب المستخدم الكود الحالي، ثم ينفذ التطبيق challenge+verify للعامل نفسه.
6. بعد نجاح verify، استخدم access/refresh tokens الناتجة لتحديث جلسة Supabase client قبل أي query.
7. أعد فحص AAL؛ يجب أن تكون `current_level = aal2`.
8. امسح فورًا QR/URI/secret المؤقت، كود المستخدم، challenge id، وأي رسالة خطأ داخلية من session state.
9. عند الإلغاء أو timeout أو logout، امسح الحالة المؤقتة أيضًا. العامل غير المكتمل لا يمنح دخولًا.

لا تستخدم `st.cache_data` أو `st.cache_resource` لحفظ client المستخدم أو tokens أو factor/challenge state.

## التحدي عند كل جلسة جديدة

1. امسح أي role/organization/AAL قديم قبل بدء sign-in جديد.
2. بعد password sign-in اضبط جلسة client بالتوكنات الحالية.
3. إذا كانت `current_level=aal1` و`next_level=aal2`، اعرض شاشة TOTP فقط ولا تعرض Dashboard خلفها.
4. اختر عاملًا verified فقط، أنشئ challenge، وتحقق من كود رقمي صالح بالشكل والطول المتوقعين.
5. تعامل مع الكود الخاطئ/المنتهي برسالة عامة؛ لا تعرض raw exception.
6. طبّق rate limit/backoff مناسبًا ولا تكشف إن كان factor id صالحًا.
7. بعد verify، حدّث الجلسة أولًا ثم اقرأ العضويات، وأعد الفحص أن AAL2 فعلي.
8. عند refresh أو restore، أعد `set_session` ثم تحقق من AAL بدل الاعتماد على flag قديم في Streamlit.

## Enforcement في RLS

سياسات العضوية هي التي تسمح بالوصول، وسياسة AAL2 التقييدية تضيف شرطًا إلزاميًا. الشكل المرجعي:

```sql
create policy require_aal2
on public.some_protected_table
as restrictive
for all
to authenticated
using ((select auth.jwt() ->> 'aal') = 'aal2')
with check ((select auth.jwt() ->> 'aal') = 'aal2');
```

استخدم التعريف الفعلي الموجود في `004`، ولا تنشئ policy يدويًا باسم عشوائي فوقه. تحقق من `pg_policies.permissive = 'RESTRICTIVE'`.

قواعد التفعيل:

- في Staging: فعّل مبكرًا واختبر AAL1 denial/AAL2 allow.
- في الإنتاج: انشر واجهة MFA أولًا، أكمل enrollment للحسابات المطلوبة، أعلن نافذة enforcement، ثم طبّق `004`.
- إذا بقي مستخدم بلا عامل، يبقى خارج البيانات المحمية حتى يكمل enrollment؛ لا تضف bypass بالبريد أو الدور.
- Service Role لا يصلح لإثبات نجاح MFA/RLS لأنه يتجاوز السياسات.

## إدارة العوامل والإزالة

- صفحة «الأمان» متاحة لكل مستخدم لحسابه فقط، ولا تعرض factor secrets.
- عرض العامل يقتصر على اسم آمن، حالة verified، وتاريخ غير حساس إن توفر.
- unenroll يتطلب جلسة AAL2 حديثة وإعادة تأكيد واضحة.
- لا تسمح بإزالة آخر عامل إذا كانت سياسة الإنتاج ستقفل الحساب، إلا عبر مسار استرداد معتمد.
- استرداد حساب Owner عملية دعم عالية الخطورة: تحقق هوية مزدوج، سجل تدقيق، موافقة ثانية، ثم إلغاء العامل عبر قناة إدارية موثوقة. لا ترسل seed أو token بالبريد.
- بعد الاسترداد، ألغِ الجلسات القديمة واطلب enrollment جديدًا، ثم راجع audit log.

## حالات الواجهة الآمنة

| الحالة | السلوك |
|---|---|
| لا توجد جلسة | صفحة تسجيل الدخول فقط |
| AAL1 + عامل verified | شاشة إدخال TOTP فقط |
| AAL1 + لا عامل | شاشة enrollment QR فقط |
| enrollment/challenge error | رسالة آمنة وإعادة المحاولة، بلا raw error |
| factor غير verified | لا يُعامل كعامل جاهز للدخول |
| AAL2 + عضوية واحدة | اختيار المؤسسة تلقائيًا بعد تحقق حديث |
| AAL2 + عضويات متعددة | شاشة اختيار مؤسسة من العضويات الفعالة فقط |
| AAL2 + لا عضوية | رفض مغلق ورسالة تواصل مع الإدارة |
| العضوية inactive | رفض الدخول للمؤسسة، بلا fallback لدور Viewer |
| logout/انتهاء الجلسة | مسح tokens وMFA state وtenant cache ثم العودة للدخول |

## خطة اختبار MFA

نفّذ في Staging بمستخدمين مخصصين، ولا تضع الأكواد في تقارير الاختبار:

- [ ] مستخدم بلا factor يرى enrollment ولا يرى بيانات المؤسسة.
- [ ] QR ينشئ عاملًا يمكن التحقق منه، ولا يبقى في session بعد النجاح/الإلغاء.
- [ ] كود صحيح يرفع الجلسة من AAL1 إلى AAL2.
- [ ] كود خاطئ/منتهي يفشل برسالة عامة ولا يفتح Dashboard.
- [ ] عامل unverified لا يسمح بالتحدي كعامل دخول موثوق.
- [ ] restore session يعيد `set_session` ويفحص AAL قبل query.
- [ ] refresh بعد verify يحتفظ بجلسة صحيحة ولا يعيد role قديمًا.
- [ ] AAL1 يُرفض مباشرة من REST/RLS حتى لو أخفى المستخدم CSS.
- [ ] AAL2 يصل إلى Tenant A بحسب الدور فقط.
- [ ] AAL2 في Tenant A لا يصل إلى Tenant B.
- [ ] logout يمسح كل MFA/tenant state ولا يسمح بزر Back بإظهار بيانات.
- [ ] unenroll يحتاج AAL2 وتأكيدًا، ومسار الاسترداد خضع لمراجعة شخصين.
- [ ] logs وerror monitoring لا تحتوي QR/secret/code/token/raw exception.

## Gate فتح الإنتاج

لا تفتح HireLens إذا كان أي مما يلي صحيحًا:

- يوجد Dashboard path يصل للبيانات عند AAL1.
- شرط AAL2 permissive بدل restrictive.
- يوجد fallback من خطأ MFA/ملف صلاحيات إلى Viewer.
- client أو tokens مخزنة في cache مشتركة.
- لا يوجد Owner قادر على AAL2 أو مسار استرداد معتمد.
- اختبارات Tenant A/B لم تُنفذ بمفاتيح مستخدم authenticated حقيقية.
