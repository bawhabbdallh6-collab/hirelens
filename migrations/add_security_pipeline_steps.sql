-- ============================================================
-- إضافة قيمتي step جديدتين لخطوات الأمان في processing_logs
-- آمن لإعادة التشغيل (IF NOT EXISTS) — بلا DROP، بلا تغيير بيانات
-- الصقه في: Supabase → SQL Editor → Run
-- ============================================================

alter type processing_step add value if not exists 'cv_filter';
alter type processing_step add value if not exists 'file_security';
