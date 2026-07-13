# HireLens — خطة النشر (لا تنفَّذ الآن — مرجع جاهز عند القرار)

## 1) البنية المقترحة للنطاقات
| النطاق | المحتوى | التقنية | من يصل إليه |
|---|---|---|---|
| `hirelens.sa` | الموقع التعريفي (مجلد `website/`) | Static hosting | الجميع (عام) |
| `app.hirelens.sa` | داشبورد العملاء (Streamlit) | VM / خدمة استضافة تطبيقات | العملاء فقط — خلف Login |
| `demo.hirelens.sa` | نسخة الديمو ببيانات وهمية فقط | نفس الداشبورد بمشروع Supabase منفصل | أنت + من تعرضه عليهم |

القاعدة الذهبية: **الموقع عام، التطبيق محمي، والديمو معزول تمامًا عن أي بيانات حقيقية.**

## 2) نشر الموقع الرسمي (website/)
الموقع static خالص (HTML/CSS/JS، بلا أسرار ولا backend) — انشره مجانًا على أي من:
- **Cloudflare Pages** (الموصى به: مجاني، سريع في السعودية، HTTPS تلقائي): اربط مستودع Git أو ارفع المجلد مباشرة → اربط `hirelens.sa` من إعدادات Custom Domains.
- بدائل مكافئة: Netlify أو Vercel أو GitHub Pages.

خطوات عامة: احجز النطاق (لـ `.sa` عبر مسجّل معتمد من هيئة الاتصالات) → أنشئ مشروع Pages → ارفع `website/` → وجّه DNS → تحقق أن HTTPS يعمل (تلقائي في كل هذه المنصات).

## 3) نشر الداشبورد (app.hirelens.sa)
الخيار الموصى به للبداية: **VM صغير** (مثل Hetzner/DigitalOcean بـ ~5$ شهريًا، أو مزود سعودي إن لزم للعميل):
1. Ubuntu + Python 3.12 + نسخ المشروع + `pip install -r requirements.txt`.
2. تشغيل Streamlit كخدمة systemd (يعيد التشغيل تلقائيًا):
   `streamlit run dashboard/app.py --server.port 8501 --server.headless true`
3. **Caddy** أو Nginx كـ reverse proxy أمامه — Caddy أبسط: سطران في Caddyfile يعطيانك HTTPS تلقائيًا (Let's Encrypt):
   ```
   app.hirelens.sa {
       reverse_proxy localhost:8501
   }
   ```
4. الـ pipeline يعمل على نفس الـ VM عبر cron أو systemd timer كل 5 دقائق (`python src/pipeline.py`)، أو `--loop` كخدمة.
5. لا تفتح أي منفذ غير 80/443 (جدار ناري ufw).

بديل أسرع بلا سيرفر: Streamlit Community Cloud — لكنه أقل احترافية للعملاء (نطاق streamlit.app) ولا يشغّل الـ pipeline؛ مناسب للديمو فقط.

## 4) أين تُحفظ الأسرار (.env)
- **محليًا:** كما هو الآن — `.env` داخل مجلد المشروع، محمي بـ `.gitignore`.
- **على السيرفر:** ملف `.env` بصلاحيات `chmod 600` يملكه مستخدم الخدمة فقط، أو Environment variables في systemd unit (`EnvironmentFile=`).
- **النسخة الأصلية من مفاتيح كل عميل:** في مدير كلمات مرور (Bitwarden) — أبدًا ليس في Excel أو واتساب أو الإيميل.
- `credentials.json` و`token.json`: تُنقل للسيرفر عبر SCP فقط، بنفس صلاحيات 600.
- عند أي شك بتسريب مفتاح: دوّره فورًا (Supabase → Reset، Anthropic → Revoke + Create).

## 5) HTTPS
- الموقع: تلقائي من منصة الاستضافة.
- الداشبورد: تلقائي عبر Caddy (أو certbot مع Nginx). **لا يُعرض الداشبورد أبدًا عبر http أو IP مباشر** — كلمة المرور تمر في الطلب.

## 6) Backup
| ماذا | كيف | متى |
|---|---|---|
| قاعدة البيانات | Supabase Dashboard → Database → Backups (الخطة المدفوعة: يومي تلقائي) + `pg_dump` يدوي | أسبوعيًا يدويًا + قبل أي تحديث |
| ملفات CVs | تنزيل bucket `cvs` (سكربت بسيط أو من الواجهة) | أسبوعيًا |
| الكود | Git repo خاص (GitHub private) — تأكد أن أول commit بعد `.gitignore` | مع كل تغيير |
| الأسرار | مدير كلمات المرور | عند كل إضافة |
اختبر **الاستعادة** فعليًا مرة كل ربع سنة — نسخة احتياطية لم تُختبر = غير موجودة.

## 7) تجربة النظام قبل أي عرض (Pre-flight)
1. `run_dashboard.bat` → صفحة الدخول تظهر → دخول ناجح.
2. رفع CV تجريبي من صفحة "رفع CV يدويًا" → يكتمل حتى بطاقة المرشح (يتحقق ضمنيًا من رصيد Anthropic وSupabase).
3. تفاصيل وظيفة → القائمة مرتبة → تصدير Excel وفتحه.
4. `python src/pipeline.py` → دورة نظيفة بلا أخطاء.
5. سجل الإيميلات → لا حالات فشل غير مفهومة.

## 8) ترتيب التنفيذ عند اتخاذ قرار النشر
1. حجز `hirelens.sa` + إنشاء إيميل `contact@hirelens.sa` (Google Workspace أو Zoho)
2. نشر `website/` على Cloudflare Pages وربط النطاق
3. تجهيز VM + نشر نسخة demo (`demo.hirelens.sa`) بمشروع Supabase منفصل وبيانات `seed_demo_data.py` فقط
4. أول عميل → VM أو نفس الـ VM بعملية منفصلة + مشروع Supabase مستقل له → `app.hirelens.sa` (أو نطاق فرعي باسم العميل)
