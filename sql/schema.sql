-- Khởi tạo một lần trong Supabase SQL Editor sau khi xem xét.
-- Không đặt mật khẩu trong SQL Editor. Đặt riêng bằng \password trong psql.
begin;

create role job_hunter_bot login noinherit;
create schema job_hunter;
revoke all on schema job_hunter from public, anon, authenticated, service_role;

create table job_hunter.jobs (
    source text not null check (source in ('ITviec', 'TopDev', 'Glints', 'CareerLink', 'JobsGO')),
    source_job_id text not null check (btrim(source_job_id) <> ''),
    job_id text generated always as (lower(source) || ':' || source_job_id) stored primary key,
    title text not null check (btrim(title) <> ''),
    company text,
    location text,
    url text,
    description text,
    posted_at date,
    salary text,
    employment_level text,
    first_seen_at timestamptz not null default current_timestamp,
    updated_at timestamptz not null default current_timestamp,

    ai_score double precision check (ai_score between 0 and 10),
    ai_reason text check (btrim(ai_reason) <> ''),
    matched_skills text[],
    missing_skills text[],
    scored_at timestamptz,
    processing_status text generated always as
        (case when scored_at is null then 'found' else 'scored' end) stored,
    check (num_nonnulls(ai_score, ai_reason, matched_skills, missing_skills, scored_at) in (0, 5)),

    notified_at timestamptz,
    notification_status text generated always as
        (case when notified_at is null then 'not_sent' else 'sent' end) stored,
    check (notified_at is null or scored_at is not null),

    user_status text check (user_status in ('saved', 'skipped', 'applied')),
    applied_at timestamptz,
    check ((applied_at is not null) = (user_status is not distinct from 'applied'))
);

alter table job_hunter.jobs enable row level security;
revoke all on job_hunter.jobs from public, anon, authenticated, service_role;
grant usage on schema job_hunter to job_hunter_bot;
grant select on job_hunter.jobs to job_hunter_bot;
grant insert (source, source_job_id, title, company, location, url, description,
              posted_at, salary, employment_level) on job_hunter.jobs to job_hunter_bot;
grant update (title, company, location, url, description, posted_at, salary, employment_level,
              updated_at, ai_score, ai_reason, matched_skills, missing_skills, scored_at,
              notified_at, user_status, applied_at) on job_hunter.jobs to job_hunter_bot;

-- Chỉ role của bot có policy. Không cấp quyền DELETE hoặc TRUNCATE.
create policy bot_jobs on job_hunter.jobs for all to job_hunter_bot
    using (current_user = 'job_hunter_bot')
    with check (current_user = 'job_hunter_bot');

-- Giai đoạn 08: với database đã tạo, chỉ chạy khối từ ALTER TABLE dưới đây đến trước COMMIT trong một giao dịch.
alter table job_hunter.jobs
    add column ready_for_scoring boolean not null default false,
    add column last_attempt_at timestamptz,
    add column experience_requirements text,
    add column employment_type text,
    add column eligible boolean,
    add column experience_match text,
    add column education_match text,
    add column hard_requirement_issues text[];
grant insert (experience_requirements, employment_type, ready_for_scoring) on job_hunter.jobs to job_hunter_bot;
grant update (experience_requirements, employment_type, ready_for_scoring, last_attempt_at, eligible, experience_match,
              education_match, hard_requirement_issues) on job_hunter.jobs to job_hunter_bot;

-- Giai đoạn 12: trạng thái scheduler, khóa chống chạy trùng và khôi phục thông báo.
create table job_hunter.scheduler_state (
    id smallint primary key default 1 check (id = 1),
    lock_owner text,
    locked_at timestamptz,
    last_run_at timestamptz,
    last_run_status text check (last_run_status in ('success', 'partial', 'failed')),
    last_run_error text,
    last_success_at timestamptz,
    next_run_at timestamptz,
    consecutive_failures integer not null default 0 check (consecutive_failures >= 0),
    last_sources jsonb not null default '{}'::jsonb,
    last_stats jsonb not null default '{}'::jsonb,
    last_notification_at timestamptz,
    last_notified_ids text[] not null default '{}'::text[],
    pending_notified_ids text[] not null default '{}'::text[],
    updated_at timestamptz not null default current_timestamp
);
alter table job_hunter.scheduler_state enable row level security;
revoke all on job_hunter.scheduler_state from public, anon, authenticated, service_role;
grant select, insert, update on job_hunter.scheduler_state to job_hunter_bot;
create policy bot_scheduler_state on job_hunter.scheduler_state for all to job_hunter_bot
    using (current_user = 'job_hunter_bot')
    with check (current_user = 'job_hunter_bot');
insert into job_hunter.scheduler_state (id) values (1) on conflict (id) do nothing;

commit;
