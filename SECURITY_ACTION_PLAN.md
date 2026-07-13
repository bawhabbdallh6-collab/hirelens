# خطة العمل الأمنية — HireLens

آخر تحديث: 2026-07-13 — إصلاحات P0 العاجلة + جولتان من إصلاحات ما بعد مراجعة Codex.

## الجولة 1 — إصلاحات P0 قبل أي تجربة عميل حقيقي

1. **RLS** — `security_hardening.sql` يفعّل RLS على الجداول الـ11 بدون policies
   (service_role يتجاوزه، anon/authenticated يُمنعان بالكامل)، مع استعلام تحقق من خصوصية
   bucket `cvs` (`storage.buckets.public`).
   ⚠️ **يجب إعادة تشغيله يدويًا بعد أي تنفيذ لـ `schema_reset.sql`** — الأخير يحذف الجداول
   ويعيد إنشاءها بدون RLS.
2. **`scripts/check_supabase_security.py`** — فحص قراءة فقط لخصوصية bucket `cvs` وتحقق
   best-effort من RLS.
3. **فحص CV مستقل لكل مرفق (auto mode)** — أُزيل الاختصار الذي كان يقبل أي مرفق بمجرد أن
   الإيميل نفسه يحمل إشارة "طلب توظيف".
4. **`src/file_security.py`** — تحقق موحّد قبل أي تخزين/AI: امتداد، حجم، magic bytes، منع
   path traversal.
5. **تعقيم Excel (جزئي)** — `safe_excel_value()` طُبِّق على ورقتي المرشحين والتفاصيل.
6. **إخفاء PII/أخطاء خام (جزئي)** — `src/safe_log.py` مطبَّق في أجزاء من `pipeline.py`
   ورسائل `st.error` بالداشبورد.
7. **`.gitignore`** — أُضيف `*.xlsx`, `exports/`, `uploads/`, `*.pdf`, `*.docx`.
   **`README_SECURITY.md`** جديد.
8. **`storage.delete_candidate_full`** — أُضيفت أول نسخة (كان بها عيوب أصلحتها الجولة 2 أدناه).

## الجولة 2 — إصلاحات ما بعد مراجعة Codex (هذا التحديث)

راجع Codex نتيجة الجولة 1 ووجد أن بعضها أدخل أعطالًا حرجة أو لم يُغلق الثغرة بالكامل. ما تم:

1. **إصلاح schema mismatch الحرج** — الجولة 1 استخدمت `step="cv_filter"`/`step="file_security"`
   (غير موجودتين في enum `processing_step`) و`status="skipped_not_cv"` (غير موجودة في
   CHECK الخاص بـ `processing_logs.status`). هذا كان يُسقط `insert` بخطأ **خارج** أي
   try/except، فيتوقف `process_message` قبل `set_email_status`، ويبقى صف `email_logs` على
   `pending` إلى الأبد. الإصلاح:
   - `migrations/add_security_pipeline_steps.sql` (جديد) يضيف `'cv_filter'`/`'file_security'`
     لـ enum `processing_step` — **يُلصق يدويًا في SQL Editor**.
   - `schema.sql`/`schema_reset.sql` حُدِّثا ليشملا القيمتين من البداية.
   - `status="skipped_not_cv"` → `"skipped"` (القيمة المسموحة أصلًا — بلا حاجة لتعديل CHECK).
   - `storage.email_already_processed()` لم يعد يعتبر `pending` "معالَجًا" (أُضيف
     `.neq("processing_status", "pending")`) — فقط `processed/no_attachment/duplicate/
     unsupported_format` تمنع إعادة المعالجة.
   - `storage.log_step()` أصبحت مقاومة للفشل (`try/except` داخلي، تحذير آمن بلا PII) —
     فشل تسجيل خطوة تشخيصية لن يوقف معالجة الإيميل بعد الآن مهما كان السبب.
2. **فلترة مستقلة في label mode أيضًا** — حُذف فرع `if not apply_filter: return True, ...`
   من `_detect_cv_attachment` (`pipeline.py`). الآن auto وlabel كلاهما يمران بنفس تسلسل
   الفحص لكل مرفق على حدة (اسم → تنزيل محدود + تحقق أمني + نص) قبل أي إرسال لـ Gemini.
3. **`delete_candidate_full` أُعيدت كتابتها**: `dry_run=True` افتراضي (كان `False`)، الحذف
   الحقيقي أصبح DB أولًا ثم Storage. ⚠️ **تجاوزتها الجولة 3 أدناه** — تبيّن أن هذا الأسلوب
   (استعلامات REST منفصلة) ليس ذريًا، فأُلغي الحذف الحقيقي كليًا لصالح RPC مُعدَّة للمراجعة.
4. **`check_supabase_security.py` أُعيدت كتابته لإزالة false-positive PASS**: كل استثناء
   كان يُطبع كـ "PASS (best-effort)" (بما فيه فشل `select("id")` على `candidate_tags` التي
   لا تملك عمود `id` أصلًا)، و`bool(public)` كان يحوّل `None` إلى `False` (= PASS خاطئ). الآن
   كل فحص يُرجع `PASS|FAIL|UNKNOWN` صراحة، وأي حالة غير مؤكَّدة (استثناء، قيمة مجهولة، جدول
   فارغ بلا دليل قاطع) تُصنَّف `UNKNOWN` ولا تُحتسب أبدًا كـ PASS. فحص RLS عبر anon key **لا
   يمكنه فعليًا إعطاء PASS** بهذا الأسلوب (استجابة فارغة قد تعني RLS يعمل أو جدول فارغ فقط،
   فلا فرق من طرف العميل) — الفحص الموثوق الوحيد يبقى استعلام `rowsecurity` اليدوي في
   `security_hardening.sql`.
5. **تعقيم Excel اكتمل**: `safe_excel_value()` طُبِّق أيضًا على ورقة "ملخص الوظيفة"
   (`job_title`/`location`/`status`/`specialization` وبطاقات KPI) التي كانت مفقودة من
   الجولة 1.
6. **PII في logs — نقاط إضافية أُغلقت**:
   - `pipeline.py`: لم يعد يطبع اسم الملف كاملًا (يُستبدل برقم ترتيب المرفق أو hash قصير)،
     ولا `NOTIFY_EMAIL` كاملًا (يُموَّه).
   - `dashboard/app.py`: جدول "آخر السير الواردة" وصفحة `page_logs` (والـ expander وخطوات
     المعالجة) تعرض الآن `sender_email` مموَّهًا و`subject`/`failure_reason`/`error_message`
     مقتطعة — بدل الخام الكامل (لا يوجد RBAC حاليًا يبرر عرضها الكامل).
   - `ai_parser.py`: رسائل `AIParseError` من Gemini/Anthropic لم تعد تضمّن نص استثناء SDK
     الخام — فقط نوع الاستثناء/حالة HTTP.
7. **إزالة `.doc` من الواجهة + توضيح 15MB**: `dashboard/app.py` رافع الملفات اليدوي أصبح
   `type=["pdf","docx"]` والنص "الحد الأقصى للملف: 15MB"، و`.streamlit/config.toml` أضيف له
   `server.maxUploadSize = 15` (دفاع إضافي عند الواجهة — الأساس يبقى `file_security.py`).
8. **بيئة Python**: تحقّقتُ فعليًا (قراءة فقط) أن `venv/Scripts/python.exe` ومُفسِّر Python
   الأساسي كلاهما موجودان ويعملان على هذا الجهاز (نجح `--version` واستيراد
   streamlit/supabase/openpyxl/google.genai عبر PowerShell). لم تُلمس venv — ملاحظة Codex
   الخاصة بعطل venv لم تتأكد هنا (غالبًا انعكاس بيئة فحص مختلفة).

## الجولة 3 — آخر المشاكل الحرجة (هذا التحديث)

1. **حالة الإيميل متعدد المرفقات مُصلَحة**: `process_message` (`pipeline.py`) كان يفحص
   `"processed" in results` **قبل** فحص وجود أي فشل، فإذا نجح مرفق CV وفشل آخر فعليًا،
   يُوسم الإيميل `CV_Processed` بالكامل ويُستبعد من كل الدورات القادمة — فالمرفق الفاشل لا
   يُعاد أبدًا. الآن: **أي فشل حقيقي واحد ولو مع نجاح مرفق آخر ⇒ `status="failed"` +
   `failure_reason="one_or_more_attachments_failed"` + `CV_Failed`**، بلا `CV_Processed`.
   `processed` يُعتمد فقط إن لم يوجد أي فشل. `skipped_not_cv` يبقى كما كان (منفصل تمامًا عن
   `results`، لا يُعتبر فشلًا إطلاقًا). عدّادات جديدة: `processed_attachments`,
   `failed_attachments`, `skipped_attachments` في `stats`/ملخص الدورة/القيمة المُرجَعة.
2. **`src/safe_log.py`**: دوال جديدة `mask_filename` (→ `file_<hash8>.<ext>`)،
   `mask_subject` (→ `subject_<hash8>`)، `short_id`. `mask_email` عُدِّلت لتطابق المثال
   المطلوب حرفيًا (`abdullah@example.com` → `a***@example.com`). **`safe_error_text` أُعيدت
   تسميتها `safe_error` وغيّرت سلوكها**: بدل اسم نوع الاستثناء الخام، تُرجع أحد رموز ثابتة
   (`AI_PARSE_ERROR`, `SUPABASE_UPLOAD_ERROR`, `GMAIL_DOWNLOAD_ERROR`, `FILE_VALIDATION_ERROR`,
   `UNKNOWN_ERROR`).
3. **لم يعد يُخزَّن أي نص استثناء خام في DB**: الجولتان 1-2 كانتا تُبقيان `str(e)` كاملة في
   `processing_logs.error_message`/`email_logs.failure_reason` "لمراجعة الأدمن" — الآن
   `pipeline.py` يستخدم `safe_log.safe_error(e)` (رمز فقط) في كل مكان كان يستخدم `str(e)`،
   واسم المرفق في سجلات `cv_filter`/فشل المعالجة يمر عبر `safe_log.mask_filename()`.
   الاستثناء الوحيد المتبقّي: رسائل `file_security.py` (مثل "صيغة غير مسموحة: .exe") —
   ليست استثناءات خامة بل نصوص ثابتة من عندنا، لا تحمل PII.
4. **`ai_parser.py`**: رسائل `AIParseError` من Gemini/Anthropic أصبحت نصًا ثابتًا واحدًا
   `"AI provider error [AI_PARSE_ERROR]"` بلا أي جزء ديناميكي (لا HTTP status ولا نوع
   الاستثناء) — تشديد أكثر من الجولة 2.
5. **`dashboard/app.py`**: عمود "الموضوع" في جدول "آخر السير الواردة" و`page_logs` والـ
   expander يستخدم الآن `safe_log.mask_subject()` (تعمية كاملة) بدل الاقتطاع فقط.
6. **`delete_candidate_full` — الحذف الحقيقي معطّل عمدًا الآن**: أُزيل تمامًا منطق الحذف غير
   الذري من الجولة 2 (كان يحذف عبر استعلامات REST منفصلة — عرضة لحذف جزئي عند فشل منتصف
   الطريق). `dry_run=True` يبقى يعمل للمعاينة فقط؛ `dry_run=False` يرمي الآن
   `NotImplementedError("Real delete requires DB transaction/RPC.")` فورًا بلا أي حذف.
   البديل الآمن مُعَد في **`migrations/delete_candidate_full_rpc.sql`** (جديد، لم يُنفَّذ):
   دالة `plpgsql` تحذف بالترتيب الصحيح داخل معاملة واحدة ذرية (استدعاء دالة = transaction
   تلقائيًا في Postgres)، مع `REVOKE`/`GRANT` صريحين لمنع anon/authenticated من استدعائها عبر
   `POST /rpc/delete_candidate_full` (PostgREST يعرض أي دالة SQL تلقائيًا كنقطة API قابلة
   للاستدعاء لأي دور له صلاحية EXECUTE ما لم تُسحب صراحة). غير مربوطة بالكود ولا بالواجهة.
7. **بيئة Python**: أعدت التحقق بالأوامر المطلوبة تحديدًا (`py --version`، `py -0p`) — كلاهما
   يؤكدان مفسّرًا صحيًا واحدًا (`Python 3.12.10` على نفس مسار `Python312\python.exe` الذي
   تُبنى عليه venv). لم تُعَد إنشاء venv لأنها ليست مكسورة فعليًا على هذا الجهاز.

## ما لم يُلمس عمدًا (خارج النطاق)
- `config.ALLOWED_EXTENSIONS` و`cv_detect.ALLOWED_EXTENSIONS` ما زالا يتضمنان `.doc`
  (تُستخدمان في تجميع مرفقات Gmail والكشف المبدئي فقط) — الرفض الفعلي لـ `.doc` يحدث في
  بوابة `file_security.py` قبل أي تخزين أو AI، فالنتيجة العملية واحدة.

## ما تبقى — غير جاهز لعميل حقيقي بعد
- **Supabase Auth حقيقي**: التطبيق يستخدم اسم مستخدم/كلمة مرور واحدة (`DASHBOARD_USERNAME`/
  `PASSWORD`) بدل مستخدمين فعليين بصلاحيات.
- **RBAC**: لا فرق بين الأدوار (admin/recruiter/viewer رغم وجود عمود `role` في جدول `users`) —
  كل من يدخل الداشبورد له نفس الصلاحيات الكاملة، بما فيها رؤية سجلات كاملة غير موجودة الآن
  لأننا اضطررنا لتمويهها بدل الاعتماد على صلاحيات غير موجودة.
- **Audit logs**: لا يوجد سجل "من فعل ماذا ومتى" لتغييرات الحالة/الحذف.
- **Tenant isolation**: النظام أحادي المستأجر — بيانات كل الشركات ستكون في نفس القاعدة إن
  استُخدم لأكثر من عميل، بلا عزل.
- **Retention policy**: لا حذف تلقائي للسير القديمة/المرفوضة بعد مدة معينة.
- **Malware scanning**: لا فحص فيروسات لملفات PDF/DOCX المرفوعة (فقط تحقق صيغة/حجم/magic bytes).
- **Lockfile**: `requirements.txt` بإصدارات دنيا (`>=`) بلا تثبيت دقيق أو hashes.
- **RLS آليًا غير مؤكَّد**: `check_supabase_security.py` لا يستطيع إثبات RLS يعمل فعليًا بلا
  `SUPABASE_ANON_KEY` (وحتى معه، النتيجة القصوى الممكنة منه FAIL أو UNKNOWN، ليس PASS قاطعًا).
  التأكيد الوحيد الموثوق: تشغيل `security_hardening.sql` يدويًا ومراجعة استعلام `rowsecurity`
  في نهايته.

## ما تبقى — قبل التحول لـ SaaS متعدد العملاء
- Tenant isolation فعلي (schema-per-tenant أو row-level tenant_id + RLS مبني عليه).
- RBAC كامل مبني على عمود `users.role` الموجود أصلًا لكن غير مفعَّل في منطق التطبيق.
- Audit trail شامل (من عدّل/حذف ماذا ومتى) لأغراض الامتثال.
- سياسة استبقاء بيانات وحذف تلقائي متوافقة مع تشريعات حماية البيانات المحلية.
- فحص فيروسات/malware على مستوى الملف قبل التخزين، لا الاكتفاء بـ magic bytes.
- lockfile مثبَّت الإصدارات + خط CI يشغّل `compileall`/فحوصات أمنية آليًا قبل أي نشر.
