# دليل Migrations — HireLens

المرجع الوحيد لترتيب وتشغيل ملفات SQL. كل التنفيذ يدوي عبر **Supabase → SQL Editor**.

## القواعد الأربع

1. **قاعدة جديدة فارغة** → شغّل `schema_current.sql` **فقط**، ثم الخطوة اليدوية
   (bucket `cvs` خاص)، ثم فحوصات التحقق في نهايته. **لا تشغّل أي migration بعده** —
   كلها مدمجة فيه.
2. **قاعدة موجودة** (أُنشئت من `schema.sql` القديم) → شغّل migrations **بالترتيب**
   المذكور في الجدول أدناه، مع تحقق كل خطوة.
3. **لا تعاد migrations المدمجة** على قاعدة أُنشئت من `schema_current.sql`
   (بعضها سيفشل بأمان — مثل إنشاء profiles الموجود — وبعضها يتكرر بلا ضرر، لكن لا داعي).
4. **لا يُشغَّل `schema_reset.sql` ولا النسخة المؤرشفة على قاعدة عميل أبدًا.**
   النسخة الرئيسية الآن آمنة (تفشل عمدًا)، والمدمرة في
   `archive/development/schema_reset_unsafe.sql` للتطوير المحلي حصريًا.

## جدول الملفات

| الملف | الغرض | ترتيب التنفيذ (قاعدة موجودة) | مطلوب لقاعدة جديدة؟ | مدمج في schema_current؟ | إعادة تشغيل آمنة؟ | Destructive؟ | التحقق بعد التطبيق | Rollback | المخاطر |
|---|---|---|---|---|---|---|---|---|---|
| `schema.sql` | الإنشاء الأصلي (تاريخي) | — (لا يُعاد على قاعدة موجودة) | لا — استُبدل بـ schema_current | جزئيًا (أساسه) | **لا** (create بلا if-not-exists → يفشل على الموجود) | لا | — | — | تشغيله على قاعدة موجودة يفشل بضجيج؛ يحتوي seed تجريبيًا (وظيفة محاسب) |
| `migrations/add_job_optional_fields.sql` | `jobs.description` + `jobs.maximum_years_experience` | **1** | لا | ✅ نعم | ✅ نعم (`add column if not exists`) | لا | `select description, maximum_years_experience from jobs limit 1;` | `alter table jobs drop column ...` (يفقد بيانات العمودين) | منخفضة |
| `migrations/add_security_pipeline_steps.sql` | قيم enum: `cv_filter`, `file_security` | **2** | لا | ✅ نعم | ✅ نعم (`add value if not exists`) | لا | `select unnest(enum_range(null::processing_step));` | لا يوجد (Postgres لا يحذف قيم enum بسهولة) | منخفضة |
| `migrations/add_email_skipped_status.sql` | قيمة enum: `skipped` لحالة الإيميل | **3** | لا | ✅ نعم | ✅ نعم (`add value if not exists`) | لا | `select unnest(enum_range(null::email_processing_status));` | لا يوجد | منخفضة |
| `security_hardening.sql` | تفعيل RLS على 11 جدولًا (بلا policies) + تثبيت search_path للدوال + استعلامات تحقق | **4** | لا (مكافئه مدمج) | ✅ نعم (بصيغة مباشرة) | ✅ نعم (فحص وجود + alter idempotent) | لا | استعلاما `rowsecurity` و`storage.buckets` في آخره | `alter table ... disable row level security` (غير منصوح) | **يجب إعادته بعد أي إنشاء جداول جديد خارج schema_current** |
| `migrations/add_auth_profiles.sql` | `public.profiles` + RLS/select-own + grants/revokes + triggers (إنشاء profile وupdated_at) + backfill viewer | **5** | لا | ✅ نعم (كاملًا) | **لا** (`create table` بلا if-not-exists — التشغيل الثاني يفشل بأمان دون ضرر) | لا | `select * from pg_policies where tablename='profiles';` + إنشاء مستخدم Auth تجريبي → يظهر صف viewer | موثق في نهايته (drop triggers/functions/table — يمسح صفوف profiles فقط) | تشغيل rollback يمسح الأدوار المخصصة |
| `migrations/delete_candidate_full_rpc.sql` | دالة RPC ذرية لحذف مرشح كاملًا + REVOKE من anon/authenticated | **اختياري — لم يُعتمد بعد** (الكود يرفض الحذف الحقيقي حتى مراجعتها) | لا | ❌ لا (عمدًا — تُراجع قبل الاعتماد) | ✅ نعم (`create or replace`) | **الدالة نفسها حذفية عند استدعائها** | `select proname from pg_proc where proname='delete_candidate_full';` + التأكد أن anon لا يستطيع استدعاءها | `drop function delete_candidate_full(uuid);` | استدعاؤها يحذف بيانات مرشح نهائيًا |
| `schema_current.sql` | **المرجع الكامل لقاعدة جديدة** (كل ما سبق مدمجًا، بلا seed) | — | ✅ **نعم — هو الوحيد** | — | **لا** (create بلا if-not-exists — للقاعدة الفارغة فقط) | لا | الاستعلامان في نهايته (RLS + bucket) | إسقاط المشروع/القاعدة بالكامل | تشغيله على قاعدة موجودة يفشل بضجيج (لا يخرب) |
| `schema_reset.sql` | **درع أمان**: يفشل عمدًا برسالة واضحة | لا يُشغَّل | لا | — | ✅ (يفشل دائمًا بلا أثر) | **لا** (هذا هو الغرض) | ظهور رسالة `Destructive reset is disabled...` | — | لا شيء |
| `archive/development/schema_reset_unsafe.sql` | التصفير المدمر القديم (تطوير محلي فقط) | **لا يُشغَّل على قاعدة عميل أبدًا** | لا | — | نعم تقنيًا | **نعم — DROP CASCADE لكل شيء** | — | لا يوجد — البيانات تُفقد | **فقدان كامل للبيانات + إزالة RLS وprofiles** |

## ملاحظات صدق مهمة

- عمود «إعادة تشغيل آمنة» أعلاه مبني على قراءة نص SQL فعليًا (وجود
  `if not exists`/`create or replace` من عدمه) — لا يوجد ادعاء idempotency بلا دليل.
- `add_auth_profiles.sql` **ليست** idempotent: التشغيل الثاني يفشل عند
  `create table public.profiles` قبل أي كتابة — فشل آمن لكنه مزعج؛ لا تعده.
- بعد تشغيل أي migration على قاعدة العميل: شغّل
  `venv\Scripts\python.exe scripts\check_supabase_security.py` +
  استعلام `rowsecurity` للتأكد أن RLS لم يتراجع.
- هذا الدليل فُحص فحصًا **ساكنًا** (من الملفات) — لم يُنفَّذ أي SQL أثناء إعداده.
