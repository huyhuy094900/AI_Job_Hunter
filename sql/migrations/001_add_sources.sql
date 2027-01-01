-- Chạy một lần trong Supabase SQL Editor để thêm Glints, CareerLink, JobsGO.
-- Bảo toàn toàn bộ dữ liệu và lịch sử ITviec / TopDev đã có, không xóa bảng.
begin;

alter table job_hunter.jobs
    drop constraint if exists jobs_source_check,
    add constraint jobs_source_check
        check (source in ('ITviec', 'TopDev', 'Glints', 'CareerLink', 'JobsGO'));

commit;
