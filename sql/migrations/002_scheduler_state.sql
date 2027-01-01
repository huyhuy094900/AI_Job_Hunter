-- Chạy một lần trong Supabase SQL Editor cho Giai đoạn 12 (Scheduler & Final Integration).
-- Giữ nguyên bảng job_hunter.jobs và toàn bộ lịch sử tìm việc/ứng tuyển (bao gồm TopDev).
-- Không xóa hay reset dữ liệu. Giữ RLS và quyền tối thiểu cho job_hunter_bot.
begin;

create table if not exists job_hunter.scheduler_state (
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

drop policy if exists bot_scheduler_state on job_hunter.scheduler_state;
create policy bot_scheduler_state on job_hunter.scheduler_state for all to job_hunter_bot
    using (current_user = 'job_hunter_bot')
    with check (current_user = 'job_hunter_bot');

insert into job_hunter.scheduler_state (id) values (1) on conflict (id) do nothing;

commit;
