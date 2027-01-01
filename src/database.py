import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg.rows import dict_row

from src.models import Job


ROOT = Path(__file__).resolve().parents[1]


def _connect():
    settings = dotenv_values(ROOT / ".env", interpolate=False) | os.environ
    host = settings.get("SUPABASE_DB_HOST") or ""
    user = settings.get("SUPABASE_DB_USER") or ""
    password = settings.get("SUPABASE_DB_PASSWORD")
    pooler = re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", host)
    direct = re.fullmatch(r"db\.[a-z0-9-]+\.supabase\.co", host)
    if not password or password == "<bot-database-password>" or not (
        (pooler and re.fullmatch(r"job_hunter_bot\.[a-z0-9-]+", user))
        or (direct and user == "job_hunter_bot")
    ):
        raise ValueError("Kiểm tra SUPABASE_DB_HOST, SUPABASE_DB_USER và SUPABASE_DB_PASSWORD.")
    ca_file = ROOT / "private/supabase-ca.crt"
    return psycopg.connect(
        host=host, port=5432, dbname="postgres", user=user, password=password,
        sslmode="verify-full", sslrootcert="system" if pooler and not ca_file.exists() else str(ca_file),
        connect_timeout=10, row_factory=dict_row,
    )


def _error_hint(exc: Exception, state: str | None) -> str:
    # Chỉ trả thông báo cố định: lỗi gốc có thể chứa thông tin đăng nhập.
    message = str(exc).casefold()
    if state == "42501" or "permission denied for" in message:
        return "Thiếu quyền PostgreSQL. Kiểm tra USAGE trên schema và quyền trên bảng jobs."
    if state in ("42P01", "3F000"):
        return "Không tìm thấy schema hoặc bảng trong job_hunter (kiểm tra schema.sql và sql/migrations/002_scheduler_state.sql)."
    if "tenant or user not found" in message:
        return "Pooler không nhận diện project hoặc user. Kiểm tra host và hậu tố project-ref của bot."
    if "circuit breaker" in message or "too many authentication" in message:
        return "Pooler tạm chặn đăng nhập. Dừng thử lại và kiểm tra cấu hình tài khoản bot."
    if state in ("28P01", "28000") or "authentication failed" in message or "no password supplied" in message:
        return "Xác thực thất bại. Kiểm tra tên đăng nhập và mật khẩu riêng của bot."
    if "certificate" in message or "sslrootcert" in message:
        return "Không xác minh được chứng chỉ TLS. Kiểm tra hostname và nguồn chứng chỉ CA."
    if "resolve host" in message or "translate host name" in message or "nodename nor servname" in message:
        return "Lỗi DNS. Kiểm tra hostname trong Connect và kết nối mạng."
    if "timeout" in message or "timed out" in message:
        return "Hết thời gian chờ phản hồi từ PostgreSQL."
    if "connection refused" in message or "network is unreachable" in message:
        return "Không tới được máy chủ. Kiểm tra mạng, cổng 5432 và trạng thái project."
    return "Chưa xác định được nguyên nhân."


def _query(sql: str, params: tuple = ()) -> list[dict]:
    stage = "mở kết nối"
    try:
        with _connect() as connection:
            stage = "thực hiện truy vấn"
            return connection.execute(sql, params).fetchall()
    except (psycopg.Error, OSError) as exc:
        state = exc.sqlstate if isinstance(exc, psycopg.Error) else None
        code = f" (SQLSTATE {state})" if state else ""
        raise RuntimeError(f"Lỗi PostgreSQL khi {stage}{code}: {_error_hint(exc, state)}") from None


def check_connection() -> bool:
    _query("select job_id from job_hunter.jobs limit 1")
    return True


def upsert_job(job: Job, *, ready_for_scoring: bool = False) -> dict:
    """Only verified details can replace an existing JD or queue a job for scoring."""
    rows = _query("""
        insert into job_hunter.jobs (source, source_job_id, title, company, location, url,
                                     description, posted_at, salary, employment_level,
                                     experience_requirements, employment_type, ready_for_scoring)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (job_id) do update set
            title = excluded.title,
            company = coalesce(excluded.company, jobs.company),
            location = coalesce(excluded.location, jobs.location),
            url = coalesce(excluded.url, jobs.url),
            description = case when excluded.ready_for_scoring then excluded.description
                               else coalesce(jobs.description, excluded.description) end,
            ready_for_scoring = jobs.ready_for_scoring or excluded.ready_for_scoring,
            posted_at = coalesce(excluded.posted_at, jobs.posted_at),
            salary = coalesce(excluded.salary, jobs.salary),
            employment_level = coalesce(excluded.employment_level, jobs.employment_level),
            experience_requirements = coalesce(excluded.experience_requirements, jobs.experience_requirements),
            employment_type = coalesce(excluded.employment_type, jobs.employment_type),
            updated_at = current_timestamp
        returning *
    """, (job.source, job.source_job_id, job.title, job.company, job.location, job.url,
          job.description, job.posted_at, job.salary, job.employment_level,
          job.experience_requirements, job.employment_type, ready_for_scoring))
    return rows[0]


def job_exists(job_id: str) -> bool:
    return bool(_query("select 1 from job_hunter.jobs where job_id = %s", (job_id,)))


def get_job(job_id: str) -> dict | None:
    rows = _query("select * from job_hunter.jobs where job_id = %s", (job_id,))
    return rows[0] if rows else None


def list_qualified_jobs(since, today, threshold: float, ids: list[str] | None = None) -> list[dict]:
    if ids == []:
        return []
    sql = """
        select * from job_hunter.jobs
        where scored_at is not null and eligible is true and ai_score between %s and 10
          and posted_at between %s and %s and (user_status is null or user_status = 'saved')
    """
    params = (threshold, since, today)
    if ids is not None:
        sql += ' and job_id = any(%s)'
        params += (ids,)
    return _query(sql + ' order by ai_score desc, job_id', params)


def list_unnotified_qualified_jobs(since, today, threshold: float) -> list[dict]:
    """Lấy cả tin mới chấm lẫn tin đã chấm trước đó nhưng chưa gửi Telegram thành công."""
    return _query("""
        select * from job_hunter.jobs
        where scored_at is not null and notified_at is null
          and eligible is true and ai_score between %s and 10
          and posted_at between %s and %s
          and (user_status is null or user_status = 'saved')
        order by ai_score desc, job_id
    """, (threshold, since, today))


def count_queue_status(since, today, threshold: float) -> dict[str, int]:
    rows = _query("""
        select
            count(*) filter (
                where ready_for_scoring and scored_at is null
                  and notified_at is null and user_status is null
                  and posted_at between %s and %s
            ) as pending_score,
            count(*) filter (
                where scored_at is not null and notified_at is null
                  and eligible is true and ai_score between %s and 10
                  and posted_at between %s and %s
                  and (user_status is null or user_status = 'saved')
            ) as pending_notify
        from job_hunter.jobs
    """, (since, today, threshold, since, today))
    row = dict(rows[0]) if rows else {}
    return {key: int(row.get(key) or 0) for key in ("pending_score", "pending_notify")}


def list_pending_jobs(since, today) -> list[dict]:
    return _query("""
        select * from job_hunter.jobs
        where ready_for_scoring and scored_at is null and notified_at is null and user_status is null
          and posted_at between %s and %s
        order by last_attempt_at nulls first, first_seen_at, job_id
    """, (since, today))


def update_pending(job_id: str, *, retry: bool) -> None:
    _query("""
        update job_hunter.jobs set ready_for_scoring = %s,
            last_attempt_at = case when %s then current_timestamp else last_attempt_at end
        where job_id = %s and ready_for_scoring and scored_at is null
          and notified_at is null and user_status is null returning job_id
    """, (retry, retry, job_id))


def save_ai_result(job_id: str, score: float, reason: str,
                   matched_skills: list[str], missing_skills: list[str], *,
                   eligible: bool | None = None, experience_match: str | None = None,
                   education_match: str | None = None, hard_requirement_issues: list[str] | None = None) -> bool:
    if type(score) not in (float, int) or not 0 <= score <= 10:
        raise ValueError("Điểm AI phải là số từ 0 đến 10.")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Cần lý do chấm điểm.")
    for skills in (matched_skills, missing_skills):
        if not isinstance(skills, list) or not all(isinstance(s, str) and s.strip() for s in skills):
            raise ValueError("Kỹ năng phải là danh sách các chuỗi không trống.")
    return bool(_query("""
        update job_hunter.jobs set ai_score = %s, ai_reason = %s,
            matched_skills = %s, missing_skills = %s,
            eligible = %s, experience_match = %s, education_match = %s, hard_requirement_issues = %s,
            ready_for_scoring = false, scored_at = current_timestamp, updated_at = current_timestamp
        where job_id = %s and user_status is null and notified_at is null and scored_at is null
        returning job_id
    """, (score, reason.strip(), matched_skills, missing_skills, eligible, experience_match,
          education_match, hard_requirement_issues, job_id)))


def mark_notified(job_id: str) -> bool:
    """Chỉ gọi sau khi Telegram xác nhận gửi thành công."""
    return bool(_query("""
        update job_hunter.jobs set notified_at = current_timestamp, updated_at = current_timestamp
        where job_id = %s and scored_at is not null and notified_at is null returning job_id
    """, (job_id,)))


def _set_status(job_id: str, status: str) -> bool:
    return bool(_query("""
        update job_hunter.jobs set user_status = %s, updated_at = current_timestamp,
            applied_at = case when %s = 'applied' then current_timestamp else null end
        where job_id = %s and applied_at is null
          and (user_status is null or user_status <> 'applied')
        returning job_id
    """, (status, status, job_id)))


def save_job(job_id: str) -> bool:
    return _set_status(job_id, "saved")


def unsave_job(job_id: str) -> bool:
    return bool(_query("""
        update job_hunter.jobs set user_status = null, updated_at = current_timestamp
        where job_id = %s and user_status = 'saved' and applied_at is null
        returning job_id
    """, (job_id,)))


def skip_job(job_id: str) -> bool:
    return _set_status(job_id, "skipped")


def mark_applied(job_id: str) -> bool:
    return _set_status(job_id, "applied")


def list_saved_jobs() -> list[dict]:
    return _query("select * from job_hunter.jobs where user_status = 'saved' order by first_seen_at desc, job_id")


def list_applied_jobs() -> list[dict]:
    return _query("select * from job_hunter.jobs where user_status = 'applied' order by applied_at desc, job_id")


def get_stats(threshold: float = 6.5) -> dict[str, int]:
    if type(threshold) not in (float, int) or not 0 <= threshold <= 10:
        raise ValueError("Ngưỡng điểm phải là số từ 0 đến 10.")
    rows = _query("""
        select
            count(*) as total,
            count(*) filter (
                where scored_at is not null and eligible is true and ai_score between %s and 10
            ) as qualified,
            count(*) filter (where notified_at is not null) as notified,
            count(*) filter (where user_status = 'saved') as saved,
            count(*) filter (where user_status = 'applied') as applied,
            count(*) filter (where user_status = 'skipped') as skipped
        from job_hunter.jobs
    """, (threshold,))
    row = dict(rows[0]) if rows else {}
    return {key: int(row.get(key) or 0) for key in ("total", "qualified", "notified", "saved", "applied", "skipped")}


def _decode_json_field(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return default
        return decoded if isinstance(decoded, type(default)) else default
    return value if isinstance(value, type(default)) else default


def _normalize_state(row: dict | None) -> dict | None:
    if not row:
        return None
    data = dict(row)
    data["last_sources"] = _decode_json_field(data.get("last_sources"), {})
    data["last_stats"] = _decode_json_field(data.get("last_stats"), {})
    data["last_notified_ids"] = _decode_json_field(data.get("last_notified_ids"), [])
    data["pending_notified_ids"] = _decode_json_field(data.get("pending_notified_ids"), [])
    data["consecutive_failures"] = int(data.get("consecutive_failures") or 0)
    return data


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _ensure_scheduler_row() -> None:
    _query("insert into job_hunter.scheduler_state (id) values (1) on conflict (id) do nothing returning id")


def get_scheduler_state() -> dict | None:
    rows = _query("select * from job_hunter.scheduler_state where id = 1")
    return _normalize_state(rows[0]) if rows else None


def acquire_pipeline_lock(owner: str, *, now: datetime | None = None,
                          stale_after: timedelta = timedelta(minutes=45)) -> bool:
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError("owner không hợp lệ.")
    now_utc = _utc(now or datetime.now(timezone.utc))
    stale_before = now_utc - stale_after
    _ensure_scheduler_row()
    return bool(_query("""
        update job_hunter.scheduler_state
        set lock_owner = %s, locked_at = %s, updated_at = %s
        where id = 1 and (lock_owner is null or locked_at is null or locked_at < %s)
        returning id
    """, (owner.strip(), now_utc, now_utc, stale_before)))


def release_pipeline_lock(owner: str, *, now: datetime | None = None) -> bool:
    now_utc = _utc(now or datetime.now(timezone.utc))
    return bool(_query("""
        update job_hunter.scheduler_state
        set lock_owner = null, locked_at = null, updated_at = %s
        where id = 1 and lock_owner = %s
        returning id
    """, (now_utc, owner)))


def save_scheduler_run(*, last_run_at: datetime, last_run_status: str, last_run_error: str | None,
                       last_success_at: datetime | None, next_run_at: datetime,
                       consecutive_failures: int, last_sources: dict, last_stats: dict,
                       now: datetime | None = None) -> dict:
    if last_run_status not in ("success", "partial", "failed"):
        raise ValueError("Trạng thái chạy scheduler không hợp lệ.")
    now_utc = _utc(now or last_run_at)
    _ensure_scheduler_row()
    rows = _query("""
        update job_hunter.scheduler_state set
            last_run_at = %s,
            last_run_status = %s,
            last_run_error = %s,
            last_success_at = coalesce(%s, last_success_at),
            next_run_at = %s,
            consecutive_failures = %s,
            last_sources = %s,
            last_stats = %s,
            updated_at = %s
        where id = 1
        returning *
    """, (
        _utc(last_run_at),
        last_run_status,
        last_run_error,
        _utc(last_success_at),
        _utc(next_run_at),
        max(0, int(consecutive_failures)),
        json.dumps(last_sources, ensure_ascii=False),
        json.dumps(last_stats, ensure_ascii=False),
        now_utc,
    ))
    return _normalize_state(rows[0])


def save_notification_state(*, notified_at: datetime | None, notified_ids: list[str] | None,
                            pending_ids: list[str], now: datetime | None = None) -> None:
    now_utc = _utc(now or datetime.now(timezone.utc))
    _ensure_scheduler_row()
    if notified_at is not None and notified_ids is not None:
        _query("""
            update job_hunter.scheduler_state set
                last_notification_at = %s,
                last_notified_ids = %s,
                pending_notified_ids = %s,
                updated_at = %s
            where id = 1
            returning id
        """, (_utc(notified_at), list(notified_ids), list(pending_ids), now_utc))
    else:
        _query("""
            update job_hunter.scheduler_state set
                pending_notified_ids = %s,
                updated_at = %s
            where id = 1
            returning id
        """, (list(pending_ids), now_utc))
