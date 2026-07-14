-- ============================================================
-- HireLens — schema_reset (النسخة الآمنة)
--
-- إعادة التهيئة المدمرة معطّلة عمدًا في هذا الملف (Client Hardening):
-- تشغيله بالخطأ لا يحذف أي شيء — يفشل فورًا بالرسالة أدناه.
--
-- - لقاعدة جديدة نظيفة:      schema_current.sql
-- - لتحديث قاعدة موجودة:     MIGRATIONS-GUIDE.md (بالترتيب الموثق)
-- - النسخة المدمرة القديمة:  archive/development/schema_reset_unsafe.sql
--   (للتطوير المحلي حصريًا، وبعد مراجعة صريحة — لا تُشغَّل أبدًا على قاعدة عميل)
-- ============================================================

do $$
begin
  raise exception 'Destructive reset is disabled. Use the archived development-only file after explicit review.';
end $$;
