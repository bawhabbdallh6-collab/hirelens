# قائمة التحقق النهائي قبل نشر HireLens — Production Validation

تُستكمل بندًا بندًا في بيئة العميل قبل التسليم. لا تسليم مع أي بند ناقص بلا قرار موثق.

## Git والكود
- [ ] فرع/وسم Git للنشر معروف ومسجل (اسم الفرع + آخر commit hash).
- [ ] `git status --short` فارغ (working tree نظيفة).
- [ ] لا أسرار متتبعة: `.env` / `token.json` / `credentials.json` غير موجودة في `git ls-files`.
- [ ] درع schema_reset فعال (تشغيله يفشل عمدًا بلا أي حذف).

## البيئة والإعدادات
- [ ] `APP_ENV=production` في `.env` العميل.
- [ ] `AUTH_PROVIDER=supabase`.
- [ ] لا وجود لـ `DASHBOARD_USERNAME`/`DASHBOARD_PASSWORD` (Legacy credentials).
- [ ] `venv\Scripts\python.exe scripts\client_preflight.py --production` → **PASS**.
- [ ] `venv\Scripts\python.exe scripts\production_readiness_check.py --production` → **PASS**.

## الاختبارات
- [ ] حزم الاختبارات السبع كلها OK (rbac / auth_session / job_validation /
      ingestion_lock / cv_detect / client_hardening / production_validation).
- [ ] `compileall src dashboard scripts` بلا أخطاء.

## Supabase
- [ ] RLS متحقق منه (استعلام rowsecurity: كل جداول public = RLS OK).
- [ ] Storage bucket ‏`cvs` خاص (private) — متحقق بالاستعلام وبـ check_supabase_security.
- [ ] حساب Owner أُنشئ ورُفع دوره يدويًا وتُحقق من دخوله وشارة «المالك».
- [ ] حساب Viewer اختُبر (لا رفع/Excel/تحميل/سجل إيميلات/تعديل حالات).

## التشغيل
- [ ] `start_dashboard.ps1` يبدأ بنجاح (preflight ثم PID ثم المنفذ يستجيب) — **PASS**.
- [ ] `stop_dashboard.ps1` يوقف بنجاح ويُنظف PID — **PASS**.
- [ ] تشغيل نسخة ثانية من الداشبورد يُرفض (single-instance) — متحقق.
- [ ] تشغيل نسخة ثانية من الـ watcher يُرفض (PID + قفل العملية) — متحقق.
- [ ] إجراءات تشغيل/إيقاف الـ watcher موثقة ومجربة (start_watcher/stop_watcher).
- [ ] قفل الـ watcher وقفل ingestion مختبران (زر السحب أثناء دورة → رسالة الانتظار).
- [ ] `local_health_check.py` → **PASS**.

## السجلات
- [ ] `.runtime\logs\` قابلة للكتابة والسجلات تُكتب فعلًا.
- [ ] عينة من السجلات خالية من PII (بريد/موضوع/اسم ملف خام) — رموز وhashات فقط.

## الاستمرارية
- [ ] النسخ الاحتياطي للقاعدة مفعّل (يومي) + تصدير خارجي أسبوعي مجدول.
- [ ] نسخ Storage bucket مجدول.
- [ ] الاستعادة (Restore) اختُبرت مرة على بيئة منفصلة ووُثقت مدتها.
- [ ] الرجوع (Rollback) اختُبر: فرع backup + `git switch -c` + إعادة تثبيت + preflight.

## البنية الخارجية
- [ ] DNS / TLS / reverse proxy (إن لزم الوصول عبر اسم نطاق): **مسؤولية بيئة النشر
      الخارجية** — الداشبورد يعمل على localhost ويُنشر خلف طبقة العميل الآمنة، ولا
      يُفتح على 0.0.0.0 مباشرة.

## التسليم
- [ ] `PRODUCTION-OPERATIONS-RUNBOOK.md` سُلّم وشُرح للمشغّل.
- [ ] **Sign-off**: الاسم/التاريخ/التوقيع لمن اعتمد النشر: ______________________
