# قائمة تحقق Client Hardening — قبل تسليم HireLens لعميل ببيانات حقيقية

## الهوية والصلاحيات
- [ ] Supabase Auth مفعّل ويعمل (تسجيل دخول/خروج ناجح).
- [ ] `APP_ENV=production` في `.env` الخاص بالعميل.
- [ ] `AUTH_PROVIDER=supabase`.
- [ ] Legacy معطّل فعليًا (تجربة `AUTH_PROVIDER=legacy` توقف التطبيق برسالة أمان).
- [ ] لا وجود لـ `DASHBOARD_USERNAME`/`DASHBOARD_PASSWORD` في ملف production.
- [ ] حساب Owner أُنشئ ورُفع دوره يدويًا عبر SQL (ليس من metadata).
- [ ] حساب Viewer اختُبر: لا رفع، لا Excel، لا تحميل CV، لا سجل إيميلات، لا تعديل حالات.

## قاعدة البيانات والتخزين
- [ ] RLS متحقق منه على كل جداول public (استعلام rowsecurity = RLS OK للجميع).
- [ ] سياسة `profiles_select_own` موجودة ولا سياسات كتابة للمستخدمين على profiles.
- [ ] Bucket ‏`cvs` خاص (private) — تحقق SQL + `check_supabase_security.py`.
- [ ] روابط التحميل الموقعةصلاحيتها 15 دقيقة (القيمة الافتراضية في `storage.signed_url`).
- [ ] `SUPABASE_SERVICE_KEY` على الخادم فقط — لم يُشارك ولم يظهر في أي واجهة.

## القنوات الخارجية
- [ ] Gmail OAuth يعمل (`token.json` أُنشئ محليًا بعد الموافقة الأولى).
- [ ] مفتاح Gemini مضبوط في `.env` (بلا عرضه) ودورة سحب تجريبية نجحت.

## التشغيل والأقفال
- [ ] قفل الـ watcher مُختبر (تشغيل نسخة ثانية يطبع Watcher already running).
- [ ] قفل ingestion مُختبر (زر السحب أثناء دورة watcher يعرض رسالة الانتظار العربية).

## الملفات والخصوصية
- [ ] حد الرفع 15MB مطبق (واجهة + backend `file_security`).
- [ ] فحص magic bytes يعمل (ملف مموه الامتداد يُرفض).
- [ ] السجلات مموهة (الطرفية وسجل الإيميلات: بريد مموه، subject مرمز، أخطاء بأكواد).

## الاستمرارية
- [ ] النسخ الاحتياطي مفعل وموثق (قاعدة + bucket + أسرار خارج Git).
- [ ] قرار الاحتفاظ بالبيانات (Retention) موثق مع العميل (مدة بقاء السير والمرفوضين).
- [ ] خطة الرجوع جاهزة (فرع Git معروف + نسخة قاعدة قابلة للاستعادة — دليل النشر §17/§23).

## الحزم والفحوص النهائية
- [ ] التثبيت تم من `requirements.lock` (وليس requirements.txt).
- [ ] `client_preflight.py --production` = PASS بلا أي FAIL.
- [ ] `schema_reset.sql` الرئيسي محمي (يفشل عمدًا) والنسخة المدمرة في الأرشيف فقط.
- [ ] Migrations موثقة ومطبقة بالترتيب (MIGRATIONS-GUIDE.md) أو قاعدة جديدة من schema_current.
- [ ] Git نظيف (`git status --short` فارغ) على فرع النشر.
- [ ] `.env` متجاهل وغير متتبع (وكذلك token.json/credentials.json).
- [ ] حزمة الاختبارات المحلية كلها نجحت (rbac / auth_session / job_validation /
      ingestion_lock / cv_detect / client_hardening + compileall).
