# أمان HireLens — تعليمات سريعة

## عند مشاركة المشروع (ZIP أو أي طريقة أخرى)
احذف هذه الملفات **قبل** المشاركة — تحتوي أسرارًا فعلية حاليًا في هذا المشروع:
- `.env`
- `.env.backup`
- `token.json`
- `credentials.json`

لا ترسل مجلد المشروع كاملًا لأي جهة (بما فيها أدوات ذكاء اصطناعي أو دعم فني) بدون حذف هذه الملفات أولًا.

## مفاتيح لا تُرفع أبدًا
- `SUPABASE_SERVICE_KEY` (مفتاح service_role) — يتجاوز كل قيود RLS، ووصوله يعني وصولًا كاملًا لكل بيانات المرشحين.
- `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`
- `credentials.json` و `token.json` (Gmail OAuth)

## Supabase Storage
- تأكد أن bucket `cvs` **خاص (Private)** وليس عامًا — تحقّق عبر:
  ```
  python scripts/check_supabase_security.py
  ```
- لا تُنشئ رابطًا عامًا (public URL) لأي ملف سيرة ذاتية — النظام يستخدم روابط موقّعة (signed URLs) صالحة 15 دقيقة فقط عبر `storage.signed_url()`.

## RLS (Row Level Security)
- شغّل `security_hardening.sql` في Supabase → SQL Editor بعد أي إنشاء أو إعادة تهيئة لقاعدة البيانات (`schema.sql` أو `schema_reset.sql`) — الأخير يحذف كل الجداول ويعيد إنشاءها **بدون** RLS، فالتفعيل يدوي دائمًا بعده.

## قبل أي تجربة مع عميل حقيقي
راجع `SECURITY_ACTION_PLAN.md` لمعرفة ما تم إصلاحه وما تبقى (Supabase Auth حقيقي، RBAC، audit logs، عزل بيانات كل عميل، سياسة احتفاظ بالبيانات، فحص فيروسات للملفات المرفوعة).
