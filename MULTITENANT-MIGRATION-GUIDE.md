# دليل ترحيل HireLens إلى Multi-Tenant

> هذا دليل تشغيل يدوي فقط. وجود ملفات migration في المستودع لا يعني أنها طُبقت. لا ينفّذ التطبيق أو أي سكربت محلي SQL تلقائيًا، ولا يجوز تنفيذ الخطوات أول مرة على قاعدة إنتاج.

## الهدف وحدود الأمان

ينقل هذا المسار HireLens من بيانات مشتركة إلى عزل كل مؤسسة بواسطة `organization_id`، من دون حذف السجلات أو نقل ملفات Storage بطريقة مدمّرة. المسار المعتمد هو:

**Expand → Backfill → Cutover → Validate → Enforce**

- خذ نسخة احتياطية قابلة للاستعادة قبل البدء، واختبر الاستعادة فعليًا على بيئة منفصلة.
- طبّق الترحيل أولًا على نسخة مماثلة للإنتاج، ثم على Staging، ثم الإنتاج في نافذة صيانة.
- لا تستخدم `schema_reset.sql`، ولا `drop table`، ولا `truncate`، ولا تحذف الأعمدة القديمة أثناء هذا الإصدار.
- لا تُعد تشغيل migration نجح جزئيًا قبل مراجعة سجل SQL وتحديد آخر statement مكتمل.
- مفتاح Service Role يبقى في العامل الموثوق فقط. لا يوضع في Streamlit أو المتصفح أو logs.
- لا تبدأ خطوة لاحقة إذا فشل أي **Stop gate** أدناه.

## ملفات الترحيل وترتيبها الإلزامي

| الترتيب | الملف | المرحلة | الغرض | شرط الانتقال |
|---:|---|---|---|---|
| 1 | `migrations/001_add_organizations.sql` | Expand | إنشاء المؤسسات والعضويات والدعوات والتكاملات والفهارس/القيود الأساسية | الجداول موجودة، وRLS مفعّل، ولا توجد صلاحيات عامة غير مقصودة |
| 2 | `migrations/002_backfill_default_organization.sql` | Backfill | إنشاء مؤسسة افتراضية ثابتة وربط المستخدمين الحاليين بها من دون حذف بيانات | كل مستخدم مقصود له عضوية، ويوجد Owner فعّال معروف |
| 3 | `migrations/003_add_organization_columns.sql` | Backfill/Expand | إضافة `organization_id` للجداول التشغيلية، تعبئته، ثم إضافة القيود والفهارس الفريدة داخل المؤسسة | لا توجد قيم NULL أو علاقات عابرة للمؤسسات أو تعارضات unique |
| — | نشر الكود tenant-aware + نسخ Storage | Cutover | استخدام عميل مستخدم بجلسة JWT في Dashboard، وتمرير المؤسسة صراحة للعامل، ونسخ الملفات إلى المسارات الجديدة | الاختبارات المحلية وStaging ناجحة، ومسار كل سجل يشير إلى نسخة متحققة |
| 4 | `migrations/004_tenant_rls_policies.sql` | Enforce | سياسات RLS للعضوية والدور، مع شرط AAL2 التقييدي للإنتاج | اختبار Tenant A/B وAAL1/AAL2 ناجح قبل فتح الخدمة |
| 5 | `migrations/005_storage_tenant_policies.sql` | Enforce | عزل `storage.objects` حسب أول مجلد في المسار ودور العضو | كل الملفات المطلوبة نُسخت وتحققت، والـbucket خاص، واختبارات original/preview ناجحة |

لا تغيّر هذا الترتيب. خصوصًا: لا تطبّق `005` قبل نسخ الملفات القديمة وتحديث مراجعها بأمان، وإلا قد تصبح الملفات موجودة لكن غير قابلة للوصول عبر السياسات الجديدة.

## الجداول المشمولة

تضيف `003` المؤسسة إلى الجداول التشغيلية الحالية التالية:

1. `candidates`
2. `email_logs`
3. `resumes`
4. `jobs`
5. `job_requirements`
6. `candidate_job_matches`
7. `processing_logs`
8. `tags`
9. `candidate_tags`
10. `candidate_status_history`

يجب أن تمنع المفاتيح المركبة والقيود علاقة بين سجل أب في مؤسسة وسجل تابع في مؤسسة أخرى. كما يجب أن تصبح القيود الفريدة ذات المعنى التجاري—مثل Gmail message id وresume hash واسم tag ومطابقة المرشح/الوظيفة—فريدة داخل المؤسسة لا عالميًا.

## 0. Preflight قبل أي SQL

نفّذ هذه القائمة يدويًا وسجّل النتيجة من دون نسخ PII أو tokens في دليل التنفيذ:

- [ ] تم تثبيت commit/نسخة التطبيق التي ستُرحّل إليها وتوثيق رقمها.
- [ ] تم أخذ Backup لقاعدة البيانات والـbucket، واختبار Restore في مشروع منفصل.
- [ ] تم إيقاف Gmail watcher وعمليات الرفع والكتابة طوال نافذة backfill/cutover.
- [ ] تم جرد عدد الصفوف في كل جدول من الجداول العشرة وحفظ الأعداد فقط.
- [ ] تم جرد ملفات bucket: المسار، الحجم، وSHA-256 في manifest آمن؛ لا تسجل signed URLs.
- [ ] bucket السير الذاتية `private`، ولا توجد public URL مستخدمة في التطبيق.
- [ ] تم تصدير تعريفات RLS والسياسات الحالية للرجوع إليها، من دون تعطيل RLS.
- [ ] تم تحديد المؤسسة الافتراضية وOwner فعّال لها بمراجعة بشرية.
- [ ] لا توجد حسابات Auth بلا قرار عضوية؛ الحساب غير المؤكد لا يُرقّى إلى Owner تلقائيًا.
- [ ] تم فحص الصفوف اليتيمة والعلاقات المكررة قبل إضافة القيود.
- [ ] تم تجهيز مستخدمين حقيقيين للاختبار: Tenant A وTenant B، ولكل دور مطلوب.
- [ ] تم تجهيز TOTP والتحقق من AAL2 للحسابات الإدارية قبل تفعيل سياسة الإنتاج التقييدية.
- [ ] إصدار PostgreSQL هو 15 أو أحدث، وامتداد `pgcrypto` موجود في schema باسم `extensions` كما يتحقق `001`؛ أي اختلاف يوقف التنفيذ للمراجعة.
- [ ] لا توجد سياسات غير معروفة على جداول tenant أو `storage.objects`. الملفان `004` و`005` يتوقفان عمدًا بدل التعايش مع Policy قد توسّع الوصول.

استعلامات الجرد يجب أن تعيد counts فقط. مثال آمن لكل جدول:

```sql
select count(*) from public.candidates;
```

لا تنسخ نتائج تحتوي أسماء أو بريدًا أو أرقامًا أو نص CV إلى تذكرة النشر.

## 1. Expand — تطبيق 001

من **Supabase Dashboard → SQL Editor** افتح `migrations/001_add_organizations.sql`، راجعه مقابل commit المعتمد، ثم نفّذه مرة واحدة.

تحقق يدويًا:

```sql
select table_name
from information_schema.tables
where table_schema = 'public'
  and table_name in (
    'organizations',
    'organization_members',
    'organization_invitations',
    'organization_integrations'
  )
order by table_name;

select relname, relrowsecurity
from pg_class
where relnamespace = 'public'::regnamespace
  and relname like 'organization%'
order by relname;
```

**Stop gate:** أربعة جداول موجودة، RLS مفعّل حيث يتوقعه الملف، ولا يوجد grant واسع إلى `anon` أو `authenticated` يتجاوز السياسات المقصودة.

## 2. Backfill المؤسسة الافتراضية — تطبيق 002

يضيف `002` مؤسسة افتراضية بطريقة حتمية/قابلة للتدقيق، ثم ينشئ العضويات للمستخدمين الحاليين. لا تعتبر `profiles.role` مصدر الصلاحية بعد cutover؛ مصدر الصلاحية يصبح عضوية المستخدم داخل المؤسسة.

قواعد backfill:

- لا تمنح Owner لحساب غير مراجع.
- الدور غير الصالح أو المفقود يُعامل بأقل صلاحية آمنة أو يوقف الترحيل حسب تحقق الملف؛ لا يُرفع تلقائيًا.
- `is_active=false` يبقى غير فعّال.
- لا تُحذف صفوف `profiles` في هذا الإصدار؛ تبقى مرجعًا انتقاليًا فقط.

تحقق آمن:

```sql
select role, is_active, count(*)
from public.organization_members
group by role, is_active
order by role, is_active;

select count(*) as users_without_membership
from auth.users u
where not exists (
  select 1
  from public.organization_members m
  where m.user_id = u.id
);

select count(*) as active_owners
from public.organization_members
where role = 'owner' and is_active is true;
```

**Stop gate:** `users_without_membership = 0` للحسابات التي يجب أن تدخل التطبيق، و`active_owners >= 1` بعد مراجعة هوية الـOwner يدويًا.

## 3. إضافة المؤسسة للبيانات — تطبيق 003

يشمل هذا الملف مرحلتين داخل ترتيب آمن: إضافة الأعمدة وهي قابلة للتعبئة، ثم backfill، ثم التحقق، ثم القيود والفهارس. راجع أن trigger سجل تغيّر حالة المرشح ينسخ `organization_id` من السجل الأصلي قبل فرض `NOT NULL`.

هذا الملف معاملة واحدة كبيرة للمراجعة الحالية، وليس migration online بلا توقف. قد تحمل عمليات backfill والفهارس والقيود أقفالًا طويلة؛ لذلك يجب تشغيله في نافذة صيانة بعد إيقاف كل الكتابات، وعلى نسخة Staging مماثلة وقياس زمنه أولًا. إذا كان حجم البيانات كبيرًا، قسّمه تشغيليًا إلى Expand/Backfill/Validate/Cutover بعد مراجعة DBA مع الحفاظ على الترتيب نفسه.

تفرد Gmail للصفوف الجديدة يكون `(organization_id, integration_id, gmail_message_id)` لعزل صناديق البريد المتعددة. الصفوف التاريخية غير المربوطة بتكامل تحميها فهرسة جزئية `(organization_id, gmail_message_id) where integration_id is null`. لا يبدأ العامل حتى يُربط كل mailbox بـ`integration_id` فعّال ومراجع.

تحقق من اكتمال backfill:

```sql
select 'candidates' as table_name, count(*) as missing
from public.candidates where organization_id is null
union all
select 'email_logs', count(*) from public.email_logs where organization_id is null
union all
select 'resumes', count(*) from public.resumes where organization_id is null
union all
select 'jobs', count(*) from public.jobs where organization_id is null
union all
select 'job_requirements', count(*) from public.job_requirements where organization_id is null
union all
select 'candidate_job_matches', count(*) from public.candidate_job_matches where organization_id is null
union all
select 'processing_logs', count(*) from public.processing_logs where organization_id is null
union all
select 'tags', count(*) from public.tags where organization_id is null
union all
select 'candidate_tags', count(*) from public.candidate_tags where organization_id is null
union all
select 'candidate_status_history', count(*) from public.candidate_status_history where organization_id is null;
```

تحقق من العلاقات العابرة للمؤسسات. المثال التالي يُكرر لبقية العلاقات:

```sql
select count(*) as cross_tenant_resumes
from public.resumes r
join public.candidates c on c.id = r.candidate_id
where r.organization_id <> c.organization_id;

select count(*) as cross_tenant_matches
from public.candidate_job_matches m
join public.candidates c on c.id = m.candidate_id
join public.jobs j on j.id = m.job_id
where m.organization_id <> c.organization_id
   or m.organization_id <> j.organization_id;
```

ثم قارن counts بعد الترحيل مع جرد Preflight. لا يكفي أن يكون عدد NULL صفرًا؛ يجب أن تبقى أعداد الصفوف ثابتة وأن تمر كل المفاتيح المركبة.

**Stop gate:** كل `missing = 0`، وكل cross-tenant count يساوي صفرًا، ولا يوجد نقص في counts أو duplicate يخفيه قيد جديد.

## 4. Cutover التطبيق

نفّذ cutover كتغيير مستقل قبل enforcement النهائي:

1. انشر النسخة tenant-aware في Staging.
2. Dashboard يستخدم publishable/anon client مرتبطًا بجلسة المستخدم وRLS؛ ممنوع Service Role.
   بوابة التشغيل ترفض صراحة مفاتيح ????? Supabase ??? ?? ????? ????? وJWT ذي `role=service_role` إذا وُضع أي منهما خطأً في خانة المفتاح العام، وتفشل مغلقًا في production عند صيغة غير معروفة.
3. بعد تسجيل الدخول، يقرأ التطبيق عضويات المستخدم، يختار مؤسسة واحدة، ويخزن `organization_id` والدور من العضوية الحالية.
4. عند تبديل المؤسسة يعاد التحقق من العضوية وتُمسح caches والاختيارات والروابط المؤقتة الخاصة بالمؤسسة السابقة.
5. كل عملية Service worker تتطلب `organization_id` صريحًا؛ غيابه يفشل قبل إنشاء client أو query.
6. كل `select/update/delete/upsert` في العامل يفلتر المؤسسة، وكل insert يحقنها ويرفض payload متعارضًا.
7. لا يوجد fallback إلى المؤسسة الافتراضية في production.
8. نفّذ اختبار Tenant A/B قبل متابعة RLS.

إذا لم يُنشر cutover بعد `003`، اترك الخدمة في وضع صيانة. لا تفتح Dashboard قديمًا يستخدم Service Role على schema جديد.

## 5. ترحيل Storage بطريقة Copy-only

السكربت المتوقع هو `scripts/migrate_storage_to_tenants.py`. راجعه قبل الاستخدام. يجب أن تكون حالته الافتراضية `dry-run`، وألا يحذف أي object قديم تحت أي flag ضمن هذا الإصدار.

### Manifest إلزامي

أنشئ manifest في موقع محمي خارج Git يحتوي فقط ما يلزم للتدقيق:

- resume id وorganization id وcandidate id.
- old object path وnew tenant-prefixed path.
- الحجم وSHA-256 قبل النسخ وبعده.
- حالة: planned / copied / verified / db_updated / failed.
- error code آمن، لا raw exception ولا signed URL.

لا يحتوي manifest حقول اسم مرشح أو بريد أو نص CV أو token منفصلة. لكن مسارات الملفات القديمة قد تتضمن اسمًا تاريخيًا؛ لذلك صُنّف الملف نفسه كسجل حساس، خزّنه بموقع مقيد الصلاحيات خارج Git، ولا ترفقه بتذكرة أو log.

### التسلسل

1. **Dry-run:** يبني الخطة ويكشف المسارات غير الصالحة والتعارضات، بلا upload أو update.
2. **Copy:** يقرأ object القديم ويكتب نسخة جديدة بمسار يبدأ بـ`organization_id/` وفق مولّد المسار المعتمد في الكود. لا يستخدم اسم الملف الخام وحده.
3. **Verify:** يقارن الحجم وSHA-256، ويتأكد أن المسار الجديد يقع في المؤسسة الصحيحة ولا يحتوي `..` أو مسارًا مطلقًا.
4. **Update reference:** بعد نجاح copy+hash فقط، يحدّث سجل resume داخل المؤسسة نفسها إلى المسار الجديد.
5. **Manifest reconciliation:** كل سجل DB يجب أن يطابق object متحققًا؛ وأي فشل يبقى على المسار القديم ويُعاد لاحقًا بأمان.
6. **Retention:** تبقى objects القديمة. حذفها يحتاج مهمة مستقلة، موافقة صريحة، backup صالحًا، ومدة احتفاظ متفقًا عليها.

المسارات المعتمدة تفصل الأصل عن preview مشتق، مثل:

```text
{organization_id}/{candidate_id}/{hash}_{safe_filename}
{organization_id}/{candidate_id}/previews/{resume_id}/page_{n}.png
```

لا يمكن منح Viewer preview آمنًا مع منعه من تنزيل original إذا كان الاثنان object نفسه. Viewer يقرأ previews مشتقة فقط؛ الأصل يبقى لأدوار التنزيل المسموحة.

إنشاء previews محصور في worker موثوق يستخدم `service_role` مع `organization_id` صريح؛ لا ينشئها JWT المستخدم. لذلك الرفع اليدوي يحفظ الأصل بأمان، لكنه لن يعرض Viewer حتى تنفذ مهمة موثوقة اشتقاق preview وتحدّث `preview_paths`.

**Stop gate قبل 005:** لا توجد مراجع جديدة بلا object متحقق، وكل object جديد يبدأ بمؤسسة السجل، والـbucket ما زال private.

## 6. Enforce قاعدة البيانات — تطبيق 004

طبّق `migrations/004_tenant_rls_policies.sql` في Staging أولًا. السياسات يجب أن تعتمد على عضوية `auth.uid()` الفعّالة في المؤسسة وعلى الدور داخلها، لا على البريد ولا `profiles.role` ولا metadata قابلة لتعديل المستخدم.

استثناء الخصوصية المقصود هو جدول `resumes`: دور Viewer لا يملك `SELECT` مباشرًا على صفوفه كي لا يستطيع طلب `raw_text` أو `extracted_json` عبر REST. يحصل فقط على metadata محدودة ومسارات preview مصفّاة عبر `list_tenant_resume_previews`، بينما يبقى الأصل والمحتوى الخاص للأدوار المخولة.

إنشاء الوظيفة ومتطلباتها يستخدم RPC باسم `create_tenant_job` يعمل بصلاحية المستخدم (`SECURITY INVOKER`) داخل معاملة PostgreSQL واحدة؛ لا تستبدله في الواجهة بكتابتي REST منفصلتين. تعديل وظيفة موجودة ما زال يستخدم تحققًا وتعويضًا best-effort عبر PostgREST، لذلك يجب اختبار فشل الكتابة الثانية في Staging قبل اعتماد التعديل المتزامن عالي الحساسية.

سياسة AAL2 الإنتاجية يجب أن تكون `AS RESTRICTIVE` حتى تُضاف كشرط إلى سياسات العضوية بدل أن توسعها. لا تفعّل enforcement في الإنتاج قبل اكتمال حملة TOTP كما يشرح `MFA-SETUP-GUIDE.md`.

تحقق من السياسات:

```sql
select schemaname, tablename, policyname, permissive, roles, cmd
from pg_policies
where schemaname = 'public'
order by tablename, policyname;
```

**Stop gate:** مستخدم AAL1 مرفوض من البيانات المحمية، مستخدم AAL2 يصل فقط إلى مؤسسته وبحسب دوره، وTenant A لا يستطيع قراءة/تعديل أي UUID من Tenant B.

## 7. Enforce Storage — تطبيق 005

بعد نجاح نسخ Storage واختبارات RLS، طبّق `migrations/005_storage_tenant_policies.sql` يدويًا. تحقق أن السياسات على `storage.objects` تقيد bucket والمسار وأن أول مجلد يساوي مؤسسة عضوية المستخدم.

تحقق دون عرض أسماء objects:

```sql
select policyname, permissive, roles, cmd
from pg_policies
where schemaname = 'storage' and tablename = 'objects'
order by policyname;

select name, public
from storage.buckets
where name = 'cvs';
```

**Stop gate:** bucket خاص؛ Tenant A لا يقرأ مسار Tenant B؛ Viewer لا يقرأ original ولا ينشئ signed URL له؛ Viewer يستطيع عرض preview مشتق مسموح؛ الدور المخول فقط يستطيع upload/download/delete بحسب السياسة.

## 8. Gmail والتكاملات متعددة المؤسسات

`organization_integrations` يخزن الإعدادات غير السرية و`secret_reference` فقط. لا تخزن OAuth refresh token أو client secret أو Gmail credentials كنص صريح في الجدول أو `.env` المشترك.

الخطة قبل تفعيل Gmail multi-tenant:

1. اعتماد Supabase Vault أو Secret Manager خارجي مع encryption at rest، IAM محدود، audit وrotation/revocation.
2. يكون `secret_reference` معرفًا معتمًا ضمن namespace إلزامي بالشكل `tenant-secret://{organization_id}/...`؛ العامل الموثوق وحده يحله بعد أن يستلم `organization_id` صريحًا، ويرفض أي مرجع لا يبدأ بمعرف المؤسسة نفسها.
3. لا يقبل العامل default organization في production ولا token عالميًا مشتركًا بين العملاء.
4. لكل تكامل lock/checkpoint/Gmail labels مستقلة، وفشل مؤسسة لا يوقف البقية.
5. logs تسجل معرفات قصيرة وerror codes فقط، بلا sender/subject/filename/token.
6. لا تُنفذ OAuth متعدد العملاء ولا ترحّل `token.json` حتى تُراجع خطة الأسرار ويُعتمد مزودها ودورة الاسترداد/الإلغاء.

**هذه المرحلة مؤجلة عمدًا للمراجعة الأمنية؛ لا يُعد إنشاء جدول integrations إذنًا لتشغيل Gmail multi-tenant.**

كذلك لا تصبح دعوات المستخدمين قابلة للإرسال بمجرد وجود الجدول. يجب نشر ومراجعة Edge Function/موصل بريد يطابق `INVITATION_EDGE_FUNCTION`، يقبل الـtoken مرة واحدة عبر قناة TLS، ولا يسجله، ويتحقق من `invitation_id` ولا يستخدم Service Role داخل Streamlit. بقاء الإعداد فارغًا يعطل إنشاء الدعوة Fail Closed.

مصادقة `legacy` لا تحمل JWT صالحًا لـRLS؛ لذلك تظل متاحة للتطوير التاريخي فقط، لكنها لا تفتح بيانات tenant في Dashboard الجديد. الإنتاج يجب أن يستخدم Supabase Auth، وأي محاولة للوصول متعدد المؤسسات بلا JWT تفشل مغلقًا بدل الرجوع إلى Service Role.

## Rollback غير مدمّر

لا يوجد rollback آمن عام بواسطة `DROP` بعد إدخال بيانات المؤسسات. استخدم الترتيب التالي:

1. أوقف الواجهة والـworkers فورًا للحفاظ على نقطة ثابتة.
2. لا تحذف المؤسسات أو العضويات أو أعمدة `organization_id` أو objects الجديدة.
3. إذا فشل cutover قبل `004/005`، ارجع نسخة التطبيق فقط، وأبق الخدمة في maintenance إلى أن تصبح النسخة القديمة متوافقة مع schema؛ لا تسمح لها بالكتابة بخدمة مشتركة.
4. إذا كانت سياسة RLS خاطئة، استرجع تعريف policy السابق المحفوظ في Preflight أو أصلح policy المعنية. لا تعطّل RLS عالميًا، ولا تمنح `authenticated` وصولًا عامًا كحل مؤقت.
5. إذا فشل Storage، أعد مراجع DB للسجلات المتأثرة إلى المسارات القديمة المتحققة من manifest فقط؛ لا تحذف النسخ الجديدة أو القديمة أثناء الحادث.
6. إذا حدث فساد بيانات، استخدم PITR/backup الذي تم اختبار استعادته إلى مشروع منفصل، ثم نفّذ cutover مخططًا. لا تكتب فوق الإنتاج قبل مقارنة counts/hashes.
7. دوّن سبب التراجع، آخر migration ناجح، counts، ونتائج العزل من دون PII.

## خطوات Supabase Dashboard اليدوية

1. **Database → Backups:** تحقق من النسخ وPITR ونفّذ restore تجريبيًا في مشروع منفصل.
2. **SQL Editor:** نفّذ الملفات واحدًا واحدًا بالترتيب أعلاه؛ لا تلصق أكثر من migration في run واحد.
3. **Table Editor:** راجع الجداول والأعمدة بصريًا فقط؛ استخدم SQL counts للتحقق الحقيقي.
4. **Authentication → Users:** تحقق من الحسابات المقصودة، ثم راجع membership/role من جدول العضويات لا من البريد.
5. **Authentication → MFA:** فعّل TOTP، نفّذ enrollment، ثم اختبر AAL2 قبل تطبيق `004` إنتاجيًا.
6. **Storage → Buckets:** تأكد أن `cvs` private؛ لا تستخدم زر Make public.
7. **Database → Policies:** راجع public و`storage.objects` بعد `004/005`، وتأكد أن سياسة AAL2 restrictive.
8. **Vault/Secrets:** أنشئ مراجع أسرار Gmail بعد اعتماد الخطة فقط؛ لا تلصق القيم في SQL logs أو جدول integrations.
9. **Advisors/Logs:** راجع Security Advisor وPostgres logs بحثًا عن أخطاء policy/constraint من دون نسخ payloads الحساسة.
10. افتح الخدمة فقط بعد اكتمال `TENANT-SECURITY-CHECKLIST.md` وتوقيع مسؤول تقني ومسؤول أمان.

## دليل الإثبات المطلوب بعد الترحيل

احتفظ خارج المستودع بتقرير لا يحتوي PII يتضمن:

- commit والتوقيت والبيئة ومن نفذ كل migration.
- counts قبل/بعد لكل جدول ونتيجة null/cross-tenant checks.
- عدد objects وحصيلة size/hash في manifest.
- أسماء السياسات ونتائج الاختبارات لا بيانات الصفوف.
- مصفوفة Tenant A/B والأدوار وAAL1/AAL2 (PASS/FAIL فقط).
- قرار فتح الخدمة أو rollback وأسماء الموافقين.
