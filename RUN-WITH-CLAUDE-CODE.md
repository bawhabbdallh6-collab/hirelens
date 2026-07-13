# تشغيل المشروع بمساعدة Claude Code

هذا الملف يشرح كيف تستخدم Claude Code لتشغيل النظام أو تطويره.

## المتطلبات قبل أي شيء
أكمل خطوات `SETUP-GUIDE.md` أولًا (Supabase + Anthropic + Gmail + Python).

## أوامر جاهزة تطلبها من Claude Code

- **الإعداد الأولي:**
  > "أنشئ venv وثبّت requirements.txt وانسخ .env.example إلى .env"
- **تشغيل المعالجة:**
  > "شغّل python src/pipeline.py وأعطني ملخص النتائج"
- **تشغيل الداشبورد:**
  > "شغّل streamlit run dashboard/app.py"
- **تشخيص خطأ:**
  > الصق رسالة الخطأ واطلب: "أصلح هذا الخطأ"

## ما لا يستطيع Claude Code فعله نيابة عنك
- إنشاء حسابات Supabase / Anthropic / Google Cloud.
- الموافقة على شاشة Gmail OAuth في المتصفح (أول تشغيل فقط).
- وضع المفاتيح السرية في `.env` — عبّئها بنفسك ولا تلصقها في المحادثة.

## قواعد أمان
- لا تشارك `service_role` key أو `credentials.json` أو `token.json` في أي محادثة.
- ملف `.gitignore` مجهز مسبقًا لمنع رفع الأسرار.
