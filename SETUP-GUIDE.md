# دليل الإعداد — مهامك أنت (مرة واحدة فقط)

أكمل هذه الخطوات الأربع، وبعدها نكمل بناء بقية النظام. المدة التقديرية: 30-45 دقيقة.

---

## الخطوة 1: إنشاء مشروع Supabase (10 دقائق)

1. ادخل https://supabase.com وأنشئ حسابًا مجانيًا (بإيميلك أو GitHub).
2. اضغط **New Project**:
   - Name: `resume-screening`
   - Database Password: كلمة مرور قوية — **احفظها**
   - Region: اختر الأقرب (مثل `Frankfurt` أو `Mumbai`)
3. انتظر دقيقتين حتى يجهز المشروع.
4. من القائمة الجانبية → **SQL Editor** → New query → **الصق محتوى ملف `schema.sql` كاملًا** → اضغط **Run**. يجب أن ترى "Success".
   - إذا ظهرت أخطاء "already exists" (تنفيذ سابق) استخدم `schema_reset.sql` بدلًا منه — ⚠️ يحذف كل الجداول والبيانات ويعيد إنشاءها.
5. من القائمة الجانبية → **Storage** → **New bucket**:
   - Name: `cvs`
   - Public bucket: **مطفأ** (Private — مهم لخصوصية المتقدمين)
6. اجمع المفاتيح: من **Project Settings → API**:
   - انسخ `Project URL` → ضعه في `.env` عند `SUPABASE_URL`
   - انسخ `service_role` key (وليس anon) → ضعه عند `SUPABASE_SERVICE_KEY`

> ⚠️ مفتاح service_role يعطي صلاحية كاملة — لا تشاركه ولا ترفعه على Git.

---

## الخطوة 2: مفتاح مزوّد الذكاء الاصطناعي (5 دقائق)

النظام يدعم مزوّدين — اختر واحدًا عبر `AI_PROVIDER` في `.env`.

### الخيار أ — Google Gemini (الافتراضي، الموصى به)
1. ادخل https://aistudio.google.com/apikey (Google AI Studio) بحسابك في Google.
2. اضغط **Create API Key** → انسخه.
3. في `.env` ضع:
   ```
   AI_PROVIDER=gemini
   GEMINI_API_KEY=مفتاحك_هنا
   GEMINI_MODEL=gemini-2.5-flash
   ```
4. اختبر: `python scripts/test_gemini_parser.py`

### الخيار ب — Anthropic Claude
1. ادخل https://console.anthropic.com وأنشئ حسابًا، ومن **Billing** أضف رصيدًا.
2. من **API Keys** → **Create Key** → انسخه فورًا.
3. في `.env` ضع:
   ```
   AI_PROVIDER=anthropic
   ANTHROPIC_API_KEY=مفتاحك_هنا
   CLAUDE_MODEL=claude-sonnet-5
   ```

> التبديل بين المزوّدين لاحقًا = تغيير سطر `AI_PROVIDER` فقط ثم إعادة تشغيل النظام. لا حاجة لأي تعديل في الكود.

---

## الخطوة 3: تفعيل Gmail API (15 دقيقة — أطول خطوة)

هذا يسمح للنظام بقراءة إيميل استقبال السير **بحسابك أنت وبموافقتك**.

1. ادخل https://console.cloud.google.com **بنفس حساب Gmail الذي تصل عليه السير**.
2. أنشئ مشروعًا جديدًا: أعلى الصفحة → New Project → اسمه `resume-screening`.
3. فعّل الـ API: من البحث اكتب **Gmail API** → Enable.
4. شاشة الموافقة: **APIs & Services → OAuth consent screen**:
   - User Type: **External** → Create
   - App name: `resume-screening` + إيميلك في الحقلين المطلوبين → Save
   - في صفحة **Audience/Test users**: أضف إيميل استقبال السير كـ Test user
5. أنشئ Credentials: **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app**
   - Create → **Download JSON**
6. أعد تسمية الملف المنزّل إلى `credentials.json` وضعه داخل مجلد المشروع `resume-screening/`.

> عند أول تشغيل للنظام سيفتح المتصفح ليطلب موافقتك على قراءة البريد — توافق مرة واحدة ويُحفظ `token.json` تلقائيًا.

7. (اختياري الآن) داخل Gmail أنشئ Labels: `CV_Processed` و `CV_Failed`.

---

## الخطوة 4: تجهيز بايثون على جهازك (10 دقائق)

1. ثبّت Python 3.11+ من https://python.org (فعّل خيار **Add to PATH** أثناء التثبيت).
2. افتح PowerShell داخل مجلد `resume-screening` ونفّذ:
   ```powershell
   python -m venv venv
   .\venv\Scripts\activate
   pip install -r requirements.lock
   ```
   (`requirements.lock` = الإصدارات الدقيقة المختبرة؛ `requirements.txt` قائمة المطورين المباشرة)
3. انسخ `.env.example` باسم `.env` وعبّئ القيم التي جمعتها في الخطوات 1-3.

---

## ⚙️ التحكم بسرعة ونطاق سحب الإيميلات

كل الإعدادات التالية تُقرأ من ملف `.env` — عدّل القيمة ثم أعد تشغيل الـ pipeline (لا حاجة لأي تعديل في الكود):

```
GMAIL_FAST_MODE=true
GMAIL_MAX_MESSAGES=10
GMAIL_SEARCH_QUERY=in:inbox has:attachment newer_than:1d -label:CV_Processed -label:CV_Failed
POLL_INTERVAL_MINUTES=5
```

| الإعداد | ماذا يفعل |
|---|---|
| `GMAIL_SEARCH_QUERY` | يتحكم في **نطاق البحث داخل Gmail** — بنفس صيغة البحث في واجهة Gmail. الجزء `newer_than:1d` يعني آخر يوم فقط، وغيّره إلى `newer_than:7d` لآخر 7 أيام (أو `30d` لآخر شهر). الجزء `-label:CV_Processed -label:CV_Failed` يستثني ما عولج سابقًا حتى لا يُعاد فحصه أبدًا. |
| `GMAIL_MAX_MESSAGES` | **عدد الرسائل الأقصى في كل تشغيل** — ارفعه عند تراكم السير (مثل 50) وأنزله للتجربة السريعة. |
| `GMAIL_FAST_MODE` | `true` = المرفق الغامض (اسم لا يوحي بسيرة ولا إشارة في العنوان/النص) **يُتجاهل دون تنزيله** — أسرع وأوفر. `false` = يُنزَّل ويُفحص نصه محليًا قبل الحكم (أشمل وأبطأ). |
| `POLL_INTERVAL_MINUTES` | **يُستخدم فقط مع التشغيل التلقائي**: `python src/pipeline.py --loop` (يفحص كل N دقيقة)، أو كمرجع لفاصل التكرار عند الجدولة عبر Windows Task Scheduler. التشغيل اليدوي العادي يتجاهله. |

> ملاحظة: مهما كان الاستعلام، الرسائل المعلَّمة `CV_Processed` أو `CV_Failed` لا تدخل المعالجة مرة أخرى (الاستثناء يُضاف تلقائيًا حتى لو نسيته في الاستعلام). لإعادة محاولة رسالة فشلت لسبب مؤقت: أزل عنها label ‏`CV_Failed` من Gmail وستُلتقط في الدورة القادمة.

بعد كل تشغيل يطبع الـ pipeline ملخصًا في الترمنال يشمل: الاستعلام المستخدم، وضع المسح، حد الرسائل، عدد الرسائل المفحوصة، نداءات Gemini، والوقت المستغرق.

---

## ✅ قائمة التحقق النهائية

- [ ] مشروع Supabase منشأ + schema.sql منفذ بنجاح + bucket باسم `cvs` (خاص)
- [ ] `SUPABASE_URL` و `SUPABASE_SERVICE_KEY` في ملف `.env`
- [ ] `ANTHROPIC_API_KEY` في ملف `.env`
- [ ] ملف `credentials.json` داخل مجلد المشروع
- [ ] Python مثبت + `pip install -r requirements.lock` نجح

عند إكمالها أخبرني: **"جاهز"** — وننتقل لبناء: Gmail client → AI parser → Matching → Dashboard.
