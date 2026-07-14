# نظام فلترة السير الذاتية بالذكاء الاصطناعي (HireLens)

يسحب السير الذاتية من Gmail تلقائيًا → يحللها بالذكاء الاصطناعي (Gemini/Claude) → يطابقها مع الوظائف المفتوحة → يعرضها في داشبورد عربي. الترشيح مبدئي دائمًا والقرار النهائي للموظف المسؤول.

> **التشغيل الأساسي الآن من رابط واحد:** `streamlit run dashboard/app.py` ثم افتح http://localhost:8501
> قبل تسجيل الدخول يظهر **الموقع التعريفي العام**، وبعد الدخول يظهر **الداشبورد الكامل**.
> مجلد `website/` بقي كنسخة static اختيارية قديمة — لم يعد لازمًا تشغيله (`python -m http.server 8502 --directory website`).

## هيكل المشروع

```
resume-screening/
├── src/
│   ├── config.py         # الإعدادات (يقرأ .env)
│   ├── gmail_client.py   # سحب الرسائل والمرفقات + التنبيهات
│   ├── extract_text.py   # PDF/DOCX + كشف السير المصورة (OCR)
│   ├── ai_parser.py      # تحليل السيرة بـ Claude → JSON متحقق منه
│   ├── matcher.py        # حساب التوافق من 100 (حتمي، بدون AI)
│   ├── storage.py        # Supabase: قاعدة بيانات + ملفات + منع تكرار
│   └── pipeline.py       # ★ نقطة التشغيل الرئيسية
├── dashboard/app.py      # داشبورد Streamlit (عربي RTL)
├── prompts/              # extract_prompt.txt + (اختياري) synonyms.json
├── schema.sql            # الإنشاء الأول — ينفَّذ مرة واحدة في Supabase SQL Editor
├── schema_reset.sql      # تنظيف + إنشاء — آمن لإعادة التشغيل (يحذف البيانات!)
├── SETUP-GUIDE.md        # دليل إعداد الحسابات خطوة بخطوة
├── run_pipeline.bat / run_dashboard.bat
├── requirements.txt
├── .gitignore
└── .env.example          # انسخه إلى .env وعبّئه
```

## التشغيل (بعد إكمال SETUP-GUIDE.md)

```powershell
cd resume-screening
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.lock   # الإصدارات الدقيقة المختبرة (للمطورين: requirements.txt)
copy .env.example .env     # ثم عبّئ القيم

# معالجة السير (دورة واحدة — أول مرة سيفتح المتصفح لموافقة Gmail)
python src\pipeline.py

# أو تشغيل مستمر كل 5 دقائق
python src\pipeline.py --loop

# الداشبورد (نافذة PowerShell ثانية)
streamlit run dashboard\app.py
```

أو استخدم `run_pipeline.bat` و `run_dashboard.bat` بنقرة مزدوجة.

## كيف يعمل منع التكرار
- نفس الملف (SHA-256) → يُتجاهل ويُسجل duplicate.
- نفس الإيميل أو الجوال بملف جديد → يُحدَّث المرشح نفسه وتُضاف السيرة كنسخة أحدث (بدون تغيير الحالة التي حددها الموظف).

## معادلة التوافق (من 100)
30 مهارات مطلوبة | 20 خبرة | 15 تخصص | 10 شهادات | 10 موقع | 10 لغة | 5 إضافية.
شرط إلزامي (must_have) فاشل → السقف 40 مع ذكر السبب. كل نتيجة معها breakdown وشرح عربي.

## ملاحظات مهمة
- `service_role` key و `credentials.json` و `token.json` و `.env` = أسرار. لا ترفعها على Git (أضفها لـ .gitignore).
- الجنسية/العمر/الجنس لا تدخل في حساب التوافق إطلاقًا — تُعرض كمعلومة فقط.
- سيرة بثقة استخراج < 60% → حالتها تلقائيًا "بحاجة مراجعة".
- التكلفة التقريبية: أقل من سنت واحد لكل سيرة (Claude Sonnet).
- لإضافة مرادفات مهارات خاصة بمجالك: أنشئ `prompts/synonyms.json` بنفس صيغة القاموس في matcher.py.

## التطوير لاحقًا
Embeddings للمطابقة الدلالية (pgvector) • React بدل Streamlit • ردود تلقائية للمتقدمين • صفحة تصحيح يدوي للحقول المستخرجة.
