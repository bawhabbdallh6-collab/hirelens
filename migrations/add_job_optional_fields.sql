-- إضافة حقلين اختياريين لجدول الوظائف: وصف الوظيفة + أعلى سنوات خبرة.
-- آمن تمامًا: أعمدة nullable إضافية فقط — لا يحذف بيانات ولا يغيّر أي عمود قائم،
-- ولا يؤثر على منطق المطابقة (matcher يقرأ minimum_years_experience فقط).
--
-- شغّله مرة واحدة في Supabase → SQL Editor لتفعيل حفظ هذين الحقلين من فورم إضافة الوظيفة.
-- قبل تشغيله: الفورم يعمل بشكل كامل لكنه لا يحفظ هذين الحقلين (بلا أي خطأ).

alter table jobs add column if not exists description text;
alter table jobs add column if not exists maximum_years_experience numeric;
