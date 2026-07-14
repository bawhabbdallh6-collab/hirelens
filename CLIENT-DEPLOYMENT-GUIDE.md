# دليل نشر HireLens لعميل واحد

> هذا النظام **لعميل واحد** (Single-Tenant): كل تثبيت يخدم شركة واحدة بقاعدة Supabase
> خاصة بها. ليس SaaS متعدد العملاء — لا تشغّل أكثر من شركة على نفس القاعدة. (بند 24)

لا يحتوي هذا الدليل أي روابط أو مفاتيح أو كلمات مرور حقيقية — كل القيم تُملأ من مصادر
العميل الخاصة ولا تُشارك.

## 1-2) متطلبات النظام ونسخة Python
- Windows 10/11 أو Linux حديث، ‏8GB RAM+، اتصال إنترنت للخدمات (Supabase/Gmail/Gemini).
- **Python 3.11 أو أحدث** (المختبر: 3.12). على Windows فعّل "Add to PATH".
- Git (للنشر والتراجع)، وTesseract اختياري لـ OCR السير المصورة.

## 3-4) البيئة الافتراضية والتثبيت المثبّت
```powershell
cd resume-screening
python -m venv venv
.\venv\Scripts\activate
python -m pip install -r requirements.lock
```
`requirements.lock` = الإصدارات الدقيقة المختبرة. لا تستخدم `requirements.txt` عند العميل.

## 5-7) ملف البيئة
```powershell
copy .env.example .env
```
ثم حرّر `.env` **يدويًا** وعبّئ القيم من مصادر العميل، وتأكد من:
```
APP_ENV=production
AUTH_PROVIDER=supabase
DEBUG_DASHBOARD=false
```
**(7)** لا تُضِف `DASHBOARD_USERNAME` أو `DASHBOARD_PASSWORD` إطلاقًا في ملف production —
وجود أي منهما يوقف التطبيق كاملًا (Fail-Closed) بتصميم مقصود.

## 8) قاعدة بيانات جديدة
مشروع Supabase جديد → SQL Editor → الصق **`schema_current.sql` كاملًا** → Run →
راجع استعلامَي التحقق في نهايته (كل الجداول `RLS OK`). ثم من واجهة Storage أنشئ bucket
باسم `cvs` واجعله **Private**.

## 9) قاعدة موجودة
اتبع `MIGRATIONS-GUIDE.md` بالترتيب الموثق حصريًا. لا تشغّل `schema_current.sql` عليها.

## 10-11) تحقق الأمان بعد التجهيز
- RLS: استعلام `rowsecurity` (موجود نهاية schema_current/security_hardening) —
  كل جداول public يجب أن تكون `RLS OK`.
- Bucket: `select id, public from storage.buckets where id='cvs';` → `public = false`،
  ومحليًا: `venv\Scripts\python.exe scripts\check_supabase_security.py` → bucket PASS.

## 12) أول مستخدم Owner
1. Supabase → Authentication → Add user (بريد العميل + كلمة مرور مؤقتة قوية).
2. سيُنشأ صف `profiles` تلقائيًا بدور `viewer` (least-privilege).
3. ارفع الدور يدويًا من SQL Editor:
   `update public.profiles set role='owner' where email = lower('<بريد-المالك>');`
4. سجّل دخولًا وتحقق أن الشارة في القائمة الجانبية تعرض «المالك».

## 13) Preflight قبل التشغيل
```powershell
venv\Scripts\python.exe scripts\client_preflight.py --production
```
يجب أن تكون النتيجة النهائية **PASS بلا أي FAIL**. لا يعرض السكربت أي قيمة سرية.

## 14-15) التشغيل
```powershell
# الداشبورد
venv\Scripts\python.exe -m streamlit run dashboard/app.py
# الـ watcher كعملية منفصلة (نافذة/خدمة ثانية) — محمي بقفل عملية + قفل ingestion مشترك
venv\Scripts\python.exe scripts\watch_gmail.py
```
أول تشغيل لسحب Gmail سيفتح متصفحًا لموافقة OAuth مرة واحدة (ينشئ `token.json` محليًا).

## 16) النسخ الاحتياطي
- **القاعدة**: نسخ Supabase التلقائية اليومية (خطة Pro)؛ وإضافةً: تصدير أسبوعي يدوي
  عبر ميزة Backups/`pg_dump` يُحفظ خارج الخادم.
- **Storage (`cvs`)**: نسخ دوري لمحتوى الـ bucket (تصدير عبر أداة Supabase أو سكربت
  تنزيل خادمي) إلى تخزين آمن منفصل.
- **الإعدادات**: نسخة آمنة **خارج Git** من `.env` و`credentials.json` و`token.json`
  في خزنة أسرار/قرص مشفر.

## 17) الاستعادة
1. أوقف الداشبورد والـ watcher (§18).
2. استعد القاعدة من نسخة Supabase (Point-in-time أو dump) ثم ملفات bucket.
3. أعد `.env`/ملفات OAuth من الخزنة.
4. شغّل preflight ثم النظام، وتحقق من صفحة «سجل الإيميلات» أن آخر السجلات سليمة.

## 18) الإيقاف الآمن
1. أغلق نافذة الـ watcher أولًا (Ctrl+C — يحرر قفليه تلقائيًا).
2. ثم أوقف Streamlit (Ctrl+C). لا عمليات كتابة معلقة تُفقد: كل كتابة إما اكتملت أو
   ستُعاد في الدورة القادمة (dedupe بالـ hash يمنع التكرار).

## 19) منع reset نهائيًا
`schema_reset.sql` الرئيسي **يفشل عمدًا** ولا يحذف شيئًا. النسخة المدمرة معزولة في
`archive/development/` بتحذير صريح — **لا تُنسخ ولا تُشغَّل على قاعدة العميل أبدًا**.

## 20-21) الأسرار
- **(20)** `SUPABASE_SERVICE_KEY` يبقى على خادم التشغيل فقط — لا يُرسل بالبريد/المحادثات،
  ولا يوضع في أي واجهة أو متصفح.
- **(21)** لا secrets داخل Git: `.env`, `.env.backup`, `token.json`, `credentials.json`
  متجاهلة أصلًا — لا تتجاوز `.gitignore` بـ `git add -f` أبدًا.

## 22) قائمة تحقق بعد النشر
استخدم `CLIENT-HARDENING-CHECKLIST.md` بندًا بندًا ولا تسلّم قبل اكتمالها.

## 23) الرجوع لنسخة سابقة (بلا أوامر مدمرة)
```powershell
git log --oneline            # حدد الكوميت/الفرع الجيد
git switch -c rollback/<اسم> <commit>   # فرع جديد من النقطة الجيدة — بلا reset/checkout مدمر
venv\Scripts\python.exe -m pip install -r requirements.lock
venv\Scripts\python.exe scripts\client_preflight.py --production
```
ثم أعد تشغيل الداشبورد والـ watcher. (قاعدة البيانات لا يرجعها Git — راجع §17.)

## 24) حدود النظام
تثبيت واحد = شركة واحدة. تعدد العملاء يتطلب مشروع Supabase منفصلًا لكل عميل
حتى يُبنى Multi-Tenant رسميًا.
