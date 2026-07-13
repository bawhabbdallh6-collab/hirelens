-- ============================================================
-- RPC آمن (ذري) لحذف مرشح بالكامل — للمراجعة اليدوية فقط، لم يُنفَّذ ولم يُربَط بالكود بعد
-- الصقه في: Supabase → SQL Editor → Run (بعد المراجعة)
--
-- لماذا RPC: استدعاء دالة PL/pgSQL واحدة هو معاملة (transaction) واحدة تلقائيًا في
-- Postgres — فشل أي DELETE داخلها يُرجع كل شيء بلا أثر (بعكس عدة استعلامات REST منفصلة
-- من بايثون، التي قد تنجح جزئيًا ثم تفشل).
--
-- الاستخدام لاحقًا من بايثون (بعد المراجعة والتفعيل):
--   db().rpc("delete_candidate_full", {"p_candidate_id": candidate_id}).execute()
--   ثم عند النجاح فقط: db().storage.from_(bucket).remove([مسارات النتيجة])
-- ============================================================

create or replace function delete_candidate_full(p_candidate_id uuid)
returns table(storage_path text)
language plpgsql
set search_path = public
as $$
begin
  -- التقاط مسارات الملفات قبل حذف صفوف resumes (وإلا تضيع)
  return query
    select r.file_url from resumes r
    where r.candidate_id = p_candidate_id and r.file_url is not null;

  delete from candidate_job_matches where candidate_id = p_candidate_id;
  delete from candidate_status_history where candidate_id = p_candidate_id;
  delete from candidate_tags where candidate_id = p_candidate_id;
  delete from resumes where candidate_id = p_candidate_id;
  delete from candidates where id = p_candidate_id;
end;
$$;

-- ============ تحصين إلزامي: منع استدعاء anon/authenticated لدالة الحذف ============
-- PostgREST يعرض أي دالة SQL كنقطة POST /rpc/<name> قابلة للاستدعاء تلقائيًا لأي دور
-- يملك صلاحية EXECUTE. بدون هذا الحظر الصريح تصبح دالة حذف خطرة قابلة للاستدعاء من anon.
revoke all on function delete_candidate_full(uuid) from public;
revoke all on function delete_candidate_full(uuid) from anon;
revoke all on function delete_candidate_full(uuid) from authenticated;
grant execute on function delete_candidate_full(uuid) to service_role;
