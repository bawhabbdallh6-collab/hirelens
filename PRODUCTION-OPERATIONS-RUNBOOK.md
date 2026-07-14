# Runbook تشغيل HireLens — عميل واحد

المرجع اليومي لتشغيل النظام وصيانته والتعافي من أعطاله. كل الأوامر من جذر المشروع.
لا يحتوي هذا الملف أي مفاتيح أو روابط حقيقية.

## 1) تشغيل النظام
```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_dashboard.ps1        # الداشبورد (localhost)
powershell -ExecutionPolicy Bypass -File scripts\start_watcher.ps1          # الـ watcher (عملية منفصلة)
```
- كل سكربت يشغّل `client_preflight` أولًا (وبـ `--production` تلقائيًا عندما
  `APP_ENV=production`) ويرفض البدء عند أي FAIL.
- الداشبورد على `http://127.0.0.1:8501` افتراضيًا (`-Port` لتغييره). لا يفتح على الشبكة.
- الداشبورد **لا** يشغّل الـ watcher تلقائيًا — تشغيلهما قراران منفصلان.

## 2) إيقاف النظام
```powershell
powershell -ExecutionPolicy Bypass -File scripts\stop_watcher.ps1     # الـ watcher أولًا
powershell -ExecutionPolicy Bypass -File scripts\stop_dashboard.ps1   # ثم الداشبورد
```
- الإيقاف آمن: السكربت يتحقق أن الـ PID يعود فعلًا لعملية هذا المشروع (سطر الأوامر عبر
  CIM) قبل الإيقاف — لن يوقف أي Python أخرى. أقفال OS تتحرر تلقائيًا بموت العملية.

## 3) إعادة التشغيل
إيقاف (§2) ثم تشغيل (§1). لتحديث كود: راجع §8 أولًا.

## 4) فحص الصحة
```powershell
venv\Scripts\python.exe scripts\local_health_check.py
```
يفحص: عملية الداشبورد (عبر PID)، استجابة المنفذ المحلي، كتابة `.runtime` والسجلات،
مساحة القرص، حالة القفلين، استيراد الحزم، وقواعد أمان البيئة — **بلا أي اتصال خارجي
وبلا قراءة بيانات مستخدمين**. (فحص الخدمات الخارجية خيار مؤجل غير مفعّل.)

## 5) السجلات
- `.runtime\logs\dashboard.out.log` / `dashboard.err.log`
- `.runtime\logs\watcher.out.log` / `watcher.err.log`
- السجلات مموّهة بالتصميم (لا بريد كامل/موضوع/اسم ملف — رموز وhashات فقط).
  إن ظهرت PII في سجل فهذا خلل يُبلَّغ عنه (§17).

## 6) ملف PID قديم (stale)
عرَض: `local_health_check` يعرض "ملف PID قديم". السبب: انطفاء غير نظيف.
العلاج: سكربتات start/stop تنظفه تلقائيًا؛ يدويًا: احذف `.runtime\dashboard.pid`
أو `.runtime\watcher.pid` **بعد** التأكد من `tasklist` أن العملية غير موجودة.

## 7) قفل ingestion قديم
القفل الفعلي على مستوى نظام التشغيل ويتحرر بموت العملية — **ملف قفل متبقٍ بعد crash
لا يمنع التشغيل** (مثبت باختبار). `local_health_check` يميز "ملف قديم غير مانع" عن
"محجوز فعليًا". لا تحذف ملف قفل والدورة نشطة (الحالة held).

## 8) تحديث الكود بأمان
```powershell
powershell -File scripts\stop_watcher.ps1
powershell -File scripts\stop_dashboard.ps1
git branch backup/pre-update-<التاريخ>          # نسخة رجوع قبل أي تحديث — إلزامي
git pull                                         # أو git switch <الفرع الجديد>
venv\Scripts\python.exe -m pip install -r requirements.lock
venv\Scripts\python.exe scripts\production_readiness_check.py --production
powershell -File scripts\start_dashboard.ps1
powershell -File scripts\start_watcher.ps1
```

## 9) الرجوع لنسخة سابقة — Rollback (بلا reset مدمر)
```powershell
git log --oneline
git switch -c rollback/<وصف> <commit-or-backup-branch>
venv\Scripts\python.exe -m pip install -r requirements.lock
venv\Scripts\python.exe scripts\production_readiness_check.py --production
```
ثم أعد التشغيل. **ممنوع** `git reset --hard` / `checkout --force` / `clean` على بيئة العميل.
(Git يرجع الكود فقط — القاعدة راجع §10-12.)

## 10) نسخ Supabase الاحتياطي (قاعدة البيانات)
> ⚠️ النسخ الاحتياطي **إجراء يجب تفعيله في بيئة العميل** — ليس مفعّلًا تلقائيًا من المشروع.
- فعّل نسخ Supabase التلقائية اليومية (متوفرة في الخطط المدفوعة) وتحقق أنها تعمل.
- إضافةً: تصدير أسبوعي (Dashboard → Database → Backups، أو `pg_dump` عبر connection
  string العميل) يُحفظ مشفرًا خارج خادم التشغيل.

## 11) نسخ Storage الاحتياطي (bucket cvs)
- نسخ دوري لمحتوى الـ bucket إلى تخزين آمن منفصل (أداة Supabase CLI أو سكربت تنزيل
  خادمي يعمل بمفتاح service على الخادم فقط). يُفعَّل عند العميل ويُوثق موعده.

## 12) اختبار الاستعادة (Restore)
مرة كل ربع سنة على الأقل، وعلى **مشروع Supabase منفصل** (وليس قاعدة العميل الحية):
استعد dump القاعدة + عينة من ملفات bucket → شغّل النظام عليه ببيئة test →
تحقق من فتح مرشح وعرض سيرته. وثّق مدة الاستعادة الفعلية (تغذي §14).

## 13) جدول النسخ والاحتفاظ (مقترح — يُقر مع العميل)
| العنصر | التكرار | الاحتفاظ |
|---|---|---|
| قاعدة Supabase (تلقائي) | يومي | 7-30 يومًا |
| Dump خارجي | أسبوعي | 8 أسابيع |
| Storage bucket | أسبوعي | 8 أسابيع |
| أسرار (.env/OAuth) في خزنة | عند كل تغيير | آخر نسختين |

## 14) أهداف التعافي (مقترحة — تُقر مع العميل)
- **RPO** (أقصى فقد بيانات مقبول): 24 ساعة (يحدّه النسخ اليومي).
- **RTO** (أقصى زمن عودة للخدمة): 4 ساعات عمل (استعادة قاعدة + تشغيل + فحص).

## 15) أعطال شائعة
| العطل | التشخيص | العلاج |
|---|---|---|
| Streamlit توقف/تجمد | `local_health_check` (PID/المنفذ) + `dashboard.err.log` | `stop_dashboard` ثم `start_dashboard` — لا بيانات تُفقد |
| الـ watcher توقف | `watcher.err.log` | `stop_watcher` ثم `start_watcher`؛ الرسائل غير المعالجة تُلتقط في الدورة التالية (لا تكرار — dedupe بالـ hash واللابلات) |
| انتهاء Gmail token | `watcher.err.log` يظهر GMAIL_DOWNLOAD_ERROR متكررًا | أوقف الـ watcher، احذف `token.json`، شغّل `python src\pipeline.py` مرة واحدة **يدويًا** لإعادة موافقة OAuth بالمتصفح، ثم أعد الـ watcher |
| توقف مزود AI (Gemini) | فشل ai_parse برمز AI_PARSE_ERROR | لا إجراء غالبًا — retries مدمجة والرسائل الفاشلة تُعاد تلقائيًا لأنها موسومة CV_Failed؛ إن طال العطل راجع حالة المزود أو بدّل `AI_PROVIDER` مؤقتًا بعد موافقة المالك |
| امتلاء Storage | تنبيه حجم من Supabase أو فشل رفع SUPABASE_UPLOAD_ERROR | راجع خطة Supabase/وسّعها؛ راجع سياسة الاحتفاظ (§13) وقرار حذف القديم مع العميل — لا حذف يدوي بلا اتفاق |
| امتلاء قرص الخادم | `local_health_check` (مساحة القرص) | نظّف `.runtime\logs` القديمة وأرشفها |

## 16) ممنوعات دائمة
- **لا تشغّل `schema_reset.sql`** على قاعدة العميل أبدًا — النسخة الرئيسية تفشل عمدًا،
  والنسخة المدمرة (`archive/development/schema_reset_unsafe.sql`) للتطوير المحلي حصريًا.
- لا مشاركة لـ `SUPABASE_SERVICE_KEY` أو `token.json` أو `credentials.json` خارج الخادم.
- لا `git add -f` لأي ملف يتجاهله `.gitignore`.

## 17) تصعيد المشكلة
1. التقط: ناتج `local_health_check` + آخر 50 سطرًا من السجل المعني (السجلات مموّهة أصلًا).
2. عطل تشغيل → المشغّل الفني للنظام. عطل بيانات/أمان → مالك النظام فورًا + إيقاف
   المكوّن المتأثر (§2) حتى القرار.
3. لا تشارك `.env` أو أي مفتاح في أي بلاغ — أسماء الإعدادات تكفي.
