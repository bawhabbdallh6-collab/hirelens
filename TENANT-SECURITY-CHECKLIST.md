# قائمة تحقق أمان المؤسسات — HireLens

استخدم هذه القائمة كـrelease gate بعد تطبيق الترحيل يدويًا على Staging ثم الإنتاج. سجل PASS/FAIL/UNKNOWN مع دليل آمن. **UNKNOWN لا يساوي PASS**.

## 1. الموافقة والنطاق

- [ ] تم تثبيت commit وبيئة الاختبار وأسماء migrations الخمسة.
- [ ] لم يُعد بناء المشروع ولم يتغير matcher أو Gemini أو منطق CV إلا في تمرير سياق المؤسسة.
- [ ] لم يتغير `.env` ولم تظهر أسرار في terminal أو Git diff أو التقارير.
- [ ] لم يُطبق SQL تلقائيًا؛ كل migration نُفذ يدويًا بموافقة وفي ترتيبه.
- [ ] توجد خطة تراجع غير مدمّرة ونسخة احتياطية اختُبرت استعادتها.
- [ ] watcher والرفع والكتابة متوقفة أثناء backfill/cutover.

## 2. Schema وBackfill

- [ ] `organizations`, `organization_members`, `organization_invitations`, `organization_integrations` موجودة.
- [ ] PostgreSQL 15+ و`pgcrypto` في schema `extensions`؛ فشل preflight لا يُتجاوز.
- [ ] الجداول الأربعة عليها RLS وقيود roles/status/expiry المناسبة.
- [ ] المؤسسة الافتراضية واحدة وثابتة ومعروفة، ولم تُنشأ مؤسسة افتراضية مختلفة عند إعادة المحاولة.
- [ ] لكل مستخدم مقصود عضوية واحدة صحيحة على الأقل، ولا توجد ترقية آلية غير مراجعة إلى Owner.
- [ ] يوجد Owner فعّال خضع لمراجعة بشرية.
- [ ] الأعمدة `organization_id` موجودة و`NOT NULL` في الجداول التشغيلية العشرة بعد اكتمال backfill.
- [ ] counts قبل/بعد متساوية؛ لا صفوف حُذفت أو اختفت بسبب deduplication.
- [ ] لا قيم `organization_id IS NULL`.
- [ ] لا علاقات cross-tenant بين resumes/candidates أو jobs/requirements أو matches/candidates/jobs أو tags/candidate_tags أو status history.
- [ ] trigger سجل الحالة يكتب `organization_id` الصحيح.
- [ ] unique constraints أصبحت tenant-scoped حيث يلزم: البريد/الهاتف، Gmail message، resume hash، tag، candidate-job match.
- [ ] Gmail الجديد فريد حسب المؤسسة والتكامل والرسالة؛ الصف التاريخي ذو `integration_id is null` محمي بفهرس جزئي ولا يشغّل worker قبل ربطه.
- [ ] المفاتيح المركبة تمنع ربط child في Tenant A بأب في Tenant B حتى عبر Service Role.
- [ ] `profiles.role` ليس مصدر صلاحية المؤسسة بعد cutover.

## 3. حدود User Client وService Client

- [ ] Dashboard لا يستورد أو ينشئ Service Role client ولا يقرأ `SUPABASE_SERVICE_KEY`.
- [ ] بوابة Dashboard ترفض ????? Supabase ??? ?? ????? ????? وJWT ذي `role=service_role` في متغيرات publishable/anon دون طباعة المفتاح.
- [ ] Dashboard ينشئ User Client مرتبطًا بـaccess/refresh token الصحيحين، ولا يشاركه بين جلسات Streamlit.
- [ ] لا يوجد `st.cache_data`/`st.cache_resource` حول tokens أو user client أو profile/membership عالمي.
- [ ] كل query من الواجهة يمر عبر RLS ويقيد `organization_id` أيضًا كدفاع إضافي.
- [ ] العامل الموثوق وحده يستخدم Service Role.
- [ ] كل دالة Service تقبل `organization_id` وسيطًا إلزاميًا؛ missing/فارغ/UUID غير صالح يفشل قبل إنشاء client.
- [ ] كل Service `select/update/delete/upsert` يحتوي filter للمؤسسة.
- [ ] كل Service insert يحقن المؤسسة، ويرفض payload يحمل مؤسسة مختلفة.
- [ ] البحث بمعرف من مؤسسة أخرى يعيد not found/denied، ولا يكشف وجود السجل.
- [ ] لا توجد دالة عامة مثل `db()` تسمح باستعلام Service غير مقيّد.
- [ ] pipeline/watcher/manual upload/rematch/delete تمرر المؤسسة صراحة من مصدر موثوق.
- [ ] لا يوجد fallback إلى default organization في production.

## 4. Tenant Session وRBAC

- [ ] بعد AAL2 تُجلب العضويات بواسطة `auth.uid()` لا البريد.
- [ ] عضوية واحدة تُختار تلقائيًا؛ عضويات متعددة تعرض selector؛ صفر عضويات يفشل مغلقًا.
- [ ] تبديل المؤسسة يعيد التحقق من عضوية فعّالة حديثة.
- [ ] تبديل المؤسسة يمسح caches، IDs المحددة، previews، downloads، signed URLs، widgets ونتائج Excel للمؤسسة السابقة.
- [ ] الدور النشط من `organization_members.role` فقط ومطبّع إلى owner/admin/recruiter/viewer.
- [ ] role مفقود/غير صالح/profile error لا يتحول بصمت إلى Viewer.
- [ ] العضوية inactive تمنع الدخول ولا تُستبدل بعضوية افتراضية.
- [ ] الصفحة والأزرار وعمليات backend تطبق مصفوفة الصلاحيات نفسها؛ إخفاء الزر ليس authorization.
- [ ] لا يستطيع Admin ترقية نفسه/غيره إلى Owner أو إزالة آخر Owner خلاف سياسة معتمدة.

## 5. RLS وعزل Tenant A/B

اختبر بمستخدم JWT حقيقي، لا Service Role. استخدم UUID معروفًا من الطرف الآخر في الطلب المباشر، وسجل status/count فقط:

- [ ] Anonymous لا يقرأ أي جدول tenant.
- [ ] Tenant A owner يرى صفوف A فقط ولا يرى صفوف B.
- [ ] Tenant B owner يرى B فقط ولا يرى A.
- [ ] Tenant A لا يستطيع insert يحمل `organization_id` الخاص بـB.
- [ ] Tenant A لا يستطيع update/delete سجل B حتى إذا عرف UUID.
- [ ] Tenant A لا يستطيع إنشاء match يربط candidate A بـjob B.
- [ ] Viewer يستطيع عمليات القراءة المسموحة فقط.
- [ ] Recruiter يستطيع عمليات التوظيف المسموحة ولا يدير Owners/integrations دون إذن.
- [ ] Admin يدير الأعضاء ضمن السياسة ولا يتجاوز المؤسسة.
- [ ] Owner يدير المؤسسة الحالية فقط.
- [ ] helpers ذات `SECURITY DEFINER` لها `search_path` ثابت، execute grants محدودة، ولا تقبل org مزيفًا بلا تحقق عضوية.
- [ ] لا توجد policy تستخدم البريد أو user-editable metadata كمصدر trust.
- [ ] سياسة AAL2 تظهر `RESTRICTIVE` لا `PERMISSIVE`.
- [ ] Security Advisor لا يعرض جدولًا tenant بلا RLS أو function definer غير محمية.

### مصفوفة إثبات مختصرة

| السيناريو | المتوقع | النتيجة |
|---|---|---|
| A يقرأ A | حسب الدور | ☐ |
| A يقرأ B | 0 صف/رفض | ☐ |
| A يكتب B | رفض | ☐ |
| B يقرأ A | 0 صف/رفض | ☐ |
| Anonymous | رفض | ☐ |
| AAL1 authenticated | رفض للبيانات المحمية | ☐ |
| AAL2 authenticated | حسب العضوية والدور | ☐ |

## 6. Storage

- [ ] bucket `cvs` private؛ لا public URL ولا policy عامة.
- [ ] كل مسار جديد يبدأ بـ`organization_id/` مطابق لسجل resume.
- [ ] مولّد المسار يرفض المسار المطلق و`..` والفواصل غير المسموحة وUUID غير صالح.
- [ ] الأسماء الخام/PII لا تستخدم وحدها كمسار؛ الاسم آمن ومحدود ويقترن hash/ID.
- [ ] سكربت `scripts/migrate_storage_to_tenants.py` افتراضيًا dry-run.
- [ ] الترحيل Copy-only؛ لم ينفذ move/delete للـobjects القديمة.
- [ ] manifest يحوي IDs/paths/size/hash/status فقط ولا signed URLs أو حقول PII منفصلة؛ يُعامل كسجل حساس لأن legacy path قد يتضمن اسم ملف تاريخيًا.
- [ ] DB path لا يُحدث إلا بعد تطابق الحجم وSHA-256 للنسخة.
- [ ] فشل object واحد لا يحدث مرجعه ولا يمنع استئناف البقية.
- [ ] Tenant A لا list/read/upload/update/delete مسار B.
- [ ] Viewer لا يقرأ original ولا ينشئ signed URL له.
- [ ] Viewer يعرض preview مشتقًا فقط من prefix مخصص.
- [ ] Viewer لا يستطيع REST SELECT على صفوف `resumes` ولا `raw_text`/`extracted_json`؛ metadata المعاينة تأتي من RPC ضيقة فقط.
- [ ] previews ينشئها worker موثوق فقط؛ الرفع اليدوي لا يمنح Viewer الأصل كحل بديل عند غياب preview.
- [ ] مستخدم authenticated لا يستطيع تعديل `raw_text`/`extracted_json`/مسار الأصل/`preview_paths` بعد إنشاء سجل السيرة.
- [ ] دور مخول يستطيع الأصل وفق السياسة، وsigned URL قصير العمر ولا يُسجل.
- [ ] `005` طُبق بعد نجاح النسخ والتحقق فقط.
- [ ] objects القديمة بقيت خلال مدة الاحتفاظ؛ حذفها مهمة مستقلة بموافقة صريحة.

## 7. MFA وAAL2

- [ ] TOTP مفعل في Supabase Auth.
- [ ] password sign-in لا يفتح Dashboard عند AAL1.
- [ ] مستخدم بلا factor يرى enrollment فقط.
- [ ] QR/secret/URI/code لا يحفظ في DB/cache/log/screenshot.
- [ ] عامل verified يتطلب challenge+verify في جلسة جديدة.
- [ ] verify يحدّث tokens/session ثم يفحص `current_level=aal2`.
- [ ] restore/refresh يعيد set_session ويفحص AAL؛ لا يعتمد على flag قديم.
- [ ] خطأ/timeout/إلغاء/logout يمسح MFA state المؤقت.
- [ ] أكواد خاطئة لا تعرض raw error وتخضع لـrate limiting مناسب.
- [ ] policy الإنتاجية AAL2 restrictive ومختبرة REST مباشرة.
- [ ] unenroll يتطلب AAL2 وتأكيدًا ولا يترك Owner بلا مسار استرداد.
- [ ] مسار استرداد Owner موثق بمراجعة هوية وموافقة مزدوجة وإبطال جلسات.

## 8. الدعوات وإدارة العضويات

- [ ] invitation مرتبطة بمؤسسة ودور وصلاحية زمنية وحالة واضحة.
- [ ] token الدعوة عشوائي قوي؛ المخزن hash فقط، والقيمة الخام لا تظهر إلا في قناة التسليم.
- [ ] token لا يظهر في logs أو analytics أو referrer؛ صفحة القبول تنظف URL بعد الاستهلاك.
- [ ] الدعوة single-use؛ expired/revoked/accepted لا يعاد استخدامها.
- [ ] البريد يطبّع للمقارنة ولا يُستخدم بدل user id بعد القبول.
- [ ] قبول الدعوة داخل transaction/RPC آمن ويتحقق من المستخدم والمؤسسة والدور.
- [ ] لا يمكن لدعوة Tenant A إنشاء عضوية في B.
- [ ] recruiter/viewer لا يدعوان أو يرفعان أدوارًا خارج المصفوفة.
- [ ] لا يمكن حذف/تعطيل آخر Owner فعّال.
- [ ] إرسال الدعوة عبر مزود موثوق؛ لا Service Role داخل Dashboard.
- [ ] `INVITATION_EDGE_FUNCTION` منشورة ومراجعة ولا تسجل token؛ إذا كانت غير مهيأة يبقى إنشاء الدعوات معطلًا Fail Closed.
- [ ] audit يسجل actor/action/org/وقت/error code بلا token أو PII زائد.

## 9. Gmail والتكاملات

- [ ] `organization_integrations` يخزن `secret_reference` فقط، لا OAuth token أو client secret صريحًا.
- [ ] كل `secret_reference` يطابق `tenant-secret://{organization_id}/...` والعامل يرفض مرجع مؤسسة أخرى.
- [ ] مزود الأسرار (Vault/Secret Manager) معتمد، مشفر، محدود IAM، وله rotation/revocation/audit.
- [ ] العامل يحل المرجع بعد التحقق من `organization_id` الصريح والتكامل الفعّال.
- [ ] لا global `token.json` ولا default organization في production multi-tenant.
- [ ] لكل تكامل checkpoint/labels/lock مستقلة.
- [ ] duplicate Gmail message/hash scoped للمؤسسة.
- [ ] فشل Tenant A لا يوقف B ولا يطبع بيانات A.
- [ ] sender/subject/filename/query خام/tokens لا تظهر في logs.
- [ ] لم يُفعّل OAuth متعدد العملاء قبل مراجعة واعتماد خطة إدارة الأسرار.
- [ ] جدول integrations وحده لا يُعد جاهزية تشغيل؛ الاختبار مؤجل حتى اعتماد الخطة.

## 10. الخصوصية والسجلات والـCache

- [ ] لا اسم كامل/بريد كامل/جوال/subject/filename يحتوي PII في terminal أو dashboard logs.
- [ ] لا raw AI/Auth/Supabase/Gmail exception؛ error codes ورسائل عامة فقط.
- [ ] لا signed URLs ولا JWT ولا API keys ولا factor ids الحساسة في monitoring.
- [ ] `email_logs` tenant-scoped وتحتوي قيمًا masked/error_code فقط.
- [ ] cache keys تشمل user id وorganization id والدور حيث يلزم، أو لا تستخدم cache للبيانات الحساسة.
- [ ] logout/switch tenant يبطل المحتوى السابق ولا يمكن استرجاعه بزر Back أو download قديم.
- [ ] Excel export وملفات temp لا تمزج مؤسسات، وتُمسح وفق retention.
- [ ] telemetry/crash reports لا ترسل CV text أو secrets.

## 11. اختبارات الفشل والاستئناف

- [ ] Service operation بلا organization يفشل مغلقًا.
- [ ] organization غير صالح/غير نشط يفشل بلا fallback.
- [ ] DB timeout لا يتحول إلى Viewer ولا يعيد query غير مقيدة.
- [ ] RLS denial يظهر كرسالة آمنة ولا يجرب Service Role من الواجهة.
- [ ] Storage copy interruption يستأنف من manifest ولا يعيد objects المتحققة.
- [ ] hash mismatch يوقف تحديث DB.
- [ ] MFA challenge منتهي يعاد بأمان من دون جلسة مخلوطة.
- [ ] دعوة مستهلكة بالتوازي تُقبل مرة واحدة فقط.
- [ ] worker مزدوج تحكمه locks tenant-aware ولا يعالج نفس الرسالة مرتين داخل المؤسسة.
- [ ] إغلاق وظيفة يمنع matches جديدة كما كان قبل الترحيل.

## 12. تحقق Supabase Dashboard

- [ ] **Database → Backups:** backup/PITR صالح واختبار restore موثق.
- [ ] **SQL Editor:** سجل نجاح `001` إلى `005` بالترتيب، كل ملف في run مستقل.
- [ ] **Database → Tables:** organization columns/constraints/indexes موجودة.
- [ ] **Database → Policies:** public policies tenant-aware وAAL2 restrictive.
- [ ] **Authentication → Users/MFA:** الحسابات المقصودة وTOTP/AAL2 متحقق منها.
- [ ] **Storage → Buckets:** `cvs` private والسياسات tenant/path-aware.
- [ ] **Vault/Secrets:** مراجع Gmail فقط بعد اعتماد الخطة؛ لا قيم في الجداول.
- [ ] **Advisors:** مراجعة Security/Performance Advisor وأي تحذير مصنف PASS/FAIL/UNKNOWN.
- [ ] **Logs:** لا أخطاء constraint/policy متكررة ولا payload حساس.

## 13. دليل الاختبارات المحلية

- [ ] اختبارات multi-tenancy تغطي context، missing org، query scoping، payload mismatch، tenant switch وcache clearing.
- [ ] اختبارات MFA تغطي enroll/challenge/verify/restore/logout من دون اتصال حقيقي أو أسرار.
- [ ] اختبارات RLS الحقيقية منفصلة وموسومة integration وتعمل على مشروع Staging فقط.
- [ ] اختبارات Storage الحقيقية تستخدم ملفات synthetic لا سيرًا ذاتية حقيقية.
- [ ] `python -m compileall src dashboard scripts` نجح في بيئة Python سليمة.
- [ ] لا pipeline ولا watcher ولا Streamlit شُغّل ضمن فحص البناء الآلي غير المصرح.
- [ ] `git status --short` لا يعرض `.env` أو tokens/credentials.
- [ ] `git diff --stat` يطابق ملفات المرحلة فقط.

## قرار الإصدار

لا يعتمد الإصدار إلا إذا:

- كل بند حرج في Schema/RLS/Storage/MFA = PASS.
- لا يوجد UNKNOWN في عزل Tenant A/B أو سرية Service Role أو bucket privacy.
- counts/hashes مكتملة، ولا حذف بيانات أو objects قديمة.
- خطة Gmail secrets إما معتمدة ومختبرة أو التكامل multi-tenant معطل بوضوح.
- مسؤول تقني ومسؤول أمان راجعا الأدلة ووافقا على فتح الخدمة.

القرار النهائي: ☐ آمن للـStaging فقط  ☐ آمن للإنتاج  ☐ موقوف — يحتاج إصلاح
