"""72-hour UTC scheduler, cross-process locking, and automatic Telegram notification recovery."""

import asyncio
import json
import logging
import os
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from telegram.error import NetworkError, RetryAfter, TelegramError, TimedOut

from src import database, pipeline
from src.bot import messages
from src.filters import Reason, check_description, filter_jobs, load_config
from src.models import Job
from src.parsers.posting import DOMAINS, VIETNAM_TZ


ACTIVE_SOURCES = ("ITviec", "Glints", "CareerLink", "JobsGO")
DEFAULT_SCHEDULER = {
    "interval_hours": 72,
    "score_limit": 15,
    "run_timeout_seconds": 900,
    "retry_backoff_minutes": [60, 240],
    "poll_check_seconds": 60,
}
NOTIFY_RETRY_BACKOFF_MINUTES = (5, 15)


@dataclass
class CycleOutcome:
    status: str  # 'success' | 'partial' | 'failed' | 'busy' | 'error'
    error: str | None = None
    run_at: datetime | None = None
    next_run_at: datetime | None = None
    sources: dict[str, str] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)
    new_count: int = 0
    highest_score: float | None = None
    notify_status: str = "none"  # 'none' | 'sent' | 'failed' | 'db_mark_failed'
    notified_ids: list[str] = field(default_factory=list)
    pending_mark_ids: list[str] = field(default_factory=list)
    message_id: int | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_utc(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return None


def scheduler_config(config: dict) -> dict:
    raw = config.get("scheduler")
    return DEFAULT_SCHEDULER | (raw if isinstance(raw, dict) else {})


def enabled_sources(config: dict) -> list[str]:
    return [
        name for name in ACTIVE_SOURCES
        if isinstance(config.get(name.casefold()), dict)
        and config[name.casefold()].get("access_approved") is True
    ]


def classify_run(result: pipeline.PipelineResult) -> tuple[str, str | None]:
    if not result.available:
        return "failed", "Không có nguồn tuyển dụng nào hoàn tất tìm kiếm (tất cả nguồn tắt hoặc lỗi)."
    attempted = int(result.stats.get("Attempted", 0))
    failed = int(result.stats.get("Failed", 0))
    if attempted > 0 and failed == attempted:
        return "failed", "Toàn bộ lượt chấm điểm Gemini mới đều thất bại."
    partial_source = any(status in ("error", "partial") for status in result.sources.values())
    if partial_source or bool(result.pending) or failed > 0:
        return "partial", None
    return "success", None


def compute_next_run(now: datetime, status: str, consecutive_failures: int,
                     sched_cfg: dict) -> tuple[datetime, int]:
    now_utc = parse_utc(now) or utc_now()
    interval = timedelta(hours=sched_cfg["interval_hours"])
    if status in ("success", "partial"):
        return now_utc + interval, 0
    failures = max(0, int(consecutive_failures)) + 1
    backoffs = sched_cfg.get("retry_backoff_minutes") or []
    if failures <= len(backoffs):
        return now_utc + timedelta(minutes=backoffs[failures - 1]), failures
    return now_utc + interval, failures


def is_due(state: dict | None, now: datetime, sched_cfg: dict) -> bool:
    now_utc = parse_utc(now) or utc_now()
    if not state:
        return True
    next_run = parse_utc(state.get("next_run_at"))
    if next_run is not None:
        return now_utc >= next_run
    last_run = parse_utc(state.get("last_run_at"))
    if last_run is None:
        return True
    return now_utc >= last_run + timedelta(hours=sched_cfg["interval_hours"])


def pending_file() -> Path:
    directory = database.ROOT / "data"
    target = directory / "pending_notified.json"
    if directory.is_symlink() or target.is_symlink():
        raise ValueError("Đường dẫn pending_notified.json không an toàn.")
    return target


def _read_pending_local() -> list[str]:
    try:
        path = pending_file()
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return list(dict.fromkeys(item for item in data if isinstance(item, str) and item.strip()))


def _write_pending_local(ids: list[str]) -> None:
    clean = list(dict.fromkeys(item for item in ids if isinstance(item, str) and item.strip()))
    path = pending_file()
    if not clean:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete_on_close=False) as tmp:
        json.dump(clean, tmp, ensure_ascii=False)
        tmp.close()
        Path(tmp.name).replace(path)


def flush_pending_notifications(*, db=database, now: datetime | None = None) -> list[str]:
    """Đẩy lại các job_id đã gửi Telegram nhưng lỗi khi cập nhật notified_at trước đó."""
    ids = list(_read_pending_local())
    try:
        state = db.get_scheduler_state()
        if state:
            ids.extend(state.get("pending_notified_ids") or [])
    except (RuntimeError, OSError, ValueError):
        pass
    unique = list(dict.fromkeys(item for item in ids if isinstance(item, str) and item.strip()))
    if not unique:
        return []
    still_pending = []
    for idx, job_id in enumerate(unique):
        try:
            db.mark_notified(job_id)
        except (RuntimeError, OSError, ValueError):
            still_pending.extend(unique[idx:])
            break
    try:
        _write_pending_local(still_pending)
    except (OSError, ValueError):
        pass
    try:
        db.save_notification_state(notified_at=None, notified_ids=None, pending_ids=still_pending, now=now)
    except (RuntimeError, OSError, ValueError):
        pass
    return still_pending


def _valid_notifiable_job(row: dict, config: dict, today: date) -> Job | None:
    if not row or row.get("source") not in DOMAINS or row.get("eligible") is not True:
        return None
    if row.get("notified_at") is not None or not row.get("scored_at"):
        return None
    if row.get("user_status") not in (None, "saved"):
        return None
    score = row.get("ai_score")
    if (type(score) not in (float, int)
            or not max(6.5, config["score_threshold"]) <= score <= 10
            or row.get("hard_requirement_issues") != []
            or not isinstance(row.get("ai_reason"), str) or not row["ai_reason"].strip()):
        return None
    if not all(isinstance(row.get(key), list) and all(isinstance(s, str) for s in row[key])
               for key in ("matched_skills", "missing_skills")):
        return None
    try:
        job = pipeline.stored_job(row)
    except ValueError:
        return None
    if not job.url:
        return None
    checked = check_description(filter_jobs([job], config, today=today)[0])
    return job if checked.reason == Reason.PASSED else None


def select_unnotified_jobs(config: dict, today: date, *, exclude_ids=(),
                           db=database) -> list[tuple[Job, dict]]:
    threshold = max(6.5, config["score_threshold"])
    since = today - timedelta(days=config["max_age_days"])
    rows = db.list_unnotified_qualified_jobs(since, today, threshold)
    excluded = set(exclude_ids)
    selected = []
    for row in rows:
        if row.get("job_id") in excluded:
            continue
        job = _valid_notifiable_job(row, config, today)
        if job:
            selected.append((job, row))
    selected.sort(key=lambda pair: (-pair[1]["ai_score"], pair[0].job_id))
    return selected


async def deliver_notification(
    items: list[tuple[Job, dict]],
    *,
    run_at: datetime,
    stats: dict,
    sources: dict,
    status: str,
    send_notification,
    db=database,
    now_fn=utc_now,
    retry_delay: float = 2.0,
) -> tuple[str, int | None, list[str]]:
    """Gửi một tin nhắn tổng hợp Telegram; chỉ cập nhật notified_at sau khi gửi thành công."""
    if not items or send_notification is None:
        return "none", None, []
    ranked = [(job.job_id, row["ai_score"]) for job, row in items]
    highest = ranked[0][1]
    digest_text = messages.auto_digest(
        run_at=run_at,
        collected=stats.get("Collected"),
        scored=stats.get("Scored"),
        new_count=len(ranked),
        highest=highest,
        sources=sources,
        status=status,
    )

    message_id = None
    for attempt in range(2):
        try:
            message_id = await send_notification(digest_text, ranked)
            break
        except RetryAfter as exc:
            if attempt:
                return "failed", None, []
            wait = min(float(getattr(exc, "retry_after", retry_delay)), 5.0)
            if retry_delay > 0 and wait > 0:
                await asyncio.sleep(wait)
        except (TimedOut, NetworkError, OSError):
            if attempt:
                return "failed", None, []
            if retry_delay > 0:
                await asyncio.sleep(retry_delay)
        except TelegramError:
            return "failed", None, []

    sent_ids = [job_id for job_id, _ in ranked]
    failed_mark: list[str] = []

    def _mark_all():
        for idx, job_id in enumerate(sent_ids):
            try:
                db.mark_notified(job_id)
            except (RuntimeError, OSError, ValueError):
                failed_mark.extend(sent_ids[idx:])
                break

    await asyncio.to_thread(_mark_all)
    now = now_fn()
    if failed_mark:
        existing = _read_pending_local()
        combined = list(dict.fromkeys([*existing, *failed_mark]))
        try:
            _write_pending_local(combined)
        except (OSError, ValueError):
            pass
        try:
            await asyncio.to_thread(
                db.save_notification_state,
                notified_at=now, notified_ids=sent_ids, pending_ids=combined, now=now,
            )
        except (RuntimeError, OSError, ValueError):
            pass
        return "db_mark_failed", message_id, combined

    try:
        await asyncio.to_thread(
            db.save_notification_state,
            notified_at=now, notified_ids=sent_ids, pending_ids=[], now=now,
        )
    except (RuntimeError, OSError, ValueError):
        pass
    return "sent", message_id, []


async def retry_pending_notifications(
    config: dict,
    *,
    send_notification,
    db=database,
    now_fn=utc_now,
    retry_delay: float = 2.0,
) -> tuple[str, int, list[str]]:
    """Gửi lại các Job đã chấm chưa thông báo mà không cần chạy lại collector hoặc Gemini."""
    now = now_fn()
    still_pending = await asyncio.to_thread(flush_pending_notifications, db=db, now=now)
    try:
        state = await asyncio.to_thread(db.get_scheduler_state)
    except (RuntimeError, OSError, ValueError):
        state = None
    today_vn = now.astimezone(VIETNAM_TZ).date()
    try:
        items = await asyncio.to_thread(
            select_unnotified_jobs, config, today_vn, exclude_ids=still_pending, db=db,
        )
    except (RuntimeError, OSError, ValueError):
        return "failed", 0, still_pending
    if not items:
        return "none", 0, still_pending
    run_at = parse_utc((state or {}).get("last_run_at")) or now
    stats = (state or {}).get("last_stats") or {}
    sources = (state or {}).get("last_sources") or {}
    status = (state or {}).get("last_run_status") or "success"
    notify_status, _, pending_after = await deliver_notification(
        items, run_at=run_at, stats=stats, sources=sources, status=status,
        send_notification=send_notification, db=db, now_fn=now_fn, retry_delay=retry_delay,
    )
    return notify_status, len(items), pending_after


async def execute_search_cycle(
    *,
    trigger: str,
    config: dict,
    limit: int | None = None,
    send_notification=None,
    in_process_lock: asyncio.Lock | None = None,
    db=database,
    run_fn=None,
    save_summary_fn=None,
    now_fn=utc_now,
    notify_retry_delay: float = 2.0,
) -> CycleOutcome:
    """Chạy một chu kỳ tìm việc có khóa chống trùng, timeout, lưu lịch UTC và gửi thông báo."""
    if in_process_lock is not None and in_process_lock.locked():
        return CycleOutcome(status="busy", error="Đang có một lượt tìm kiếm khác đang chạy.")

    async def _run_locked() -> CycleOutcome:
        sched_cfg = scheduler_config(config)
        effective_limit = sched_cfg["score_limit"] if limit is None else limit
        owner = f"{trigger}:{os.getpid()}:{secrets.token_hex(4)}"
        started = now_fn()
        try:
            acquired = await asyncio.to_thread(db.acquire_pipeline_lock, owner, now=started)
        except (RuntimeError, OSError, ValueError) as exc:
            return CycleOutcome(status="error", error=str(exc), run_at=started)
        if not acquired:
            return CycleOutcome(status="busy", error="Đang có một lượt tìm kiếm khác giữ khóa database.")

        try:
            still_pending = await asyncio.to_thread(flush_pending_notifications, db=db, now=started)
            try:
                prev_state = await asyncio.to_thread(db.get_scheduler_state)
            except (RuntimeError, OSError, ValueError):
                prev_state = None
            prev_failures = int((prev_state or {}).get("consecutive_failures") or 0)

            today_vn = started.astimezone(VIETNAM_TZ).date()
            runner = pipeline.run_pipeline if run_fn is None else run_fn
            summary_saver = pipeline.save_summary if save_summary_fn is None else save_summary_fn

            result = None
            run_status = "failed"
            run_error = None
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(
                        runner, config, today=today_vn, limit=effective_limit,
                        mock=False, confirm_services=True,
                    ),
                    timeout=float(sched_cfg["run_timeout_seconds"]),
                )
            except TimeoutError:
                run_error = "Quá thời gian chờ cho lượt tìm kiếm tự động."
            except (RuntimeError, ValueError, OSError) as exc:
                run_error = str(exc)

            finished = now_fn()
            sources: dict[str, str] = {}
            stats: dict[str, int] = {}
            if result is not None:
                run_status, run_error = classify_run(result)
                sources = dict(result.sources)
                stats = {key: int(result.stats.get(key, 0)) for key in pipeline.METRICS}
                if run_status in ("success", "partial"):
                    try:
                        await asyncio.to_thread(summary_saver, result)
                    except (OSError, ValueError):
                        pass

            next_run, new_failures = compute_next_run(finished, run_status, prev_failures, sched_cfg)
            try:
                await asyncio.to_thread(
                    db.save_scheduler_run,
                    last_run_at=finished,
                    last_run_status=run_status,
                    last_run_error=run_error,
                    last_success_at=finished if run_status == "success" else None,
                    next_run_at=next_run,
                    consecutive_failures=new_failures,
                    last_sources=sources,
                    last_stats=stats,
                    now=finished,
                )
            except (RuntimeError, OSError, ValueError) as exc:
                return CycleOutcome(
                    status="error", error=str(exc), run_at=finished,
                    next_run_at=next_run, sources=sources, stats=stats,
                )

            outcome = CycleOutcome(
                status=run_status, error=run_error, run_at=finished,
                next_run_at=next_run, sources=sources, stats=stats,
            )

            # Ngay cả khi lượt này chỉ partial hoặc khôi phục sau lỗi Telegram trước đó,
            # truy vấn tất cả công việc đạt chuẩn chưa thông báo từ Supabase.
            if send_notification is not None and run_status in ("success", "partial"):
                try:
                    unnotified = await asyncio.to_thread(
                        select_unnotified_jobs, config, today_vn, exclude_ids=still_pending, db=db,
                    )
                except (RuntimeError, OSError, ValueError) as exc:
                    outcome.notify_status = "failed"
                    outcome.error = outcome.error or str(exc)
                    return outcome
                outcome.new_count = len(unnotified)
                outcome.highest_score = unnotified[0][1]["ai_score"] if unnotified else None
                if unnotified:
                    notify_status, mid, pending_after = await deliver_notification(
                        unnotified,
                        run_at=finished,
                        stats=stats,
                        sources=sources,
                        status=run_status,
                        send_notification=send_notification,
                        db=db,
                        now_fn=now_fn,
                        retry_delay=notify_retry_delay,
                    )
                    outcome.notify_status = notify_status
                    outcome.message_id = mid
                    outcome.notified_ids = [job.job_id for job, _ in unnotified]
                    outcome.pending_mark_ids = pending_after
            return outcome
        finally:
            try:
                await asyncio.to_thread(db.release_pipeline_lock, owner, now=now_fn())
            except (RuntimeError, OSError, ValueError):
                pass

    if in_process_lock is None:
        return await _run_locked()
    async with in_process_lock:
        return await _run_locked()


class JobScheduler:
    """Asyncio scheduler gắn với vòng lặp polling của Telegram Bot."""

    def __init__(
        self,
        *,
        config_loader=load_config,
        send_notification=None,
        send_alert=None,
        limit_override: int | None = None,
        db=database,
        run_fn=None,
        save_summary_fn=None,
        now_fn=utc_now,
        notify_retry_delay: float = 2.0,
    ):
        self.config_loader = config_loader
        self.send_notification = send_notification
        self.send_alert = send_alert
        self.limit_override = limit_override
        self.db = db
        self.run_fn = run_fn
        self.save_summary_fn = save_summary_fn
        self.now_fn = now_fn
        self.notify_retry_delay = notify_retry_delay
        self.lock = asyncio.Lock()
        self._notify_retry_at: datetime | None = None
        self._notify_retries = 0

    @property
    def is_running(self) -> bool:
        return self.lock.locked()

    async def run_once(self, *, trigger: str = "manual") -> CycleOutcome:
        config = await asyncio.to_thread(self.config_loader)
        outcome = await execute_search_cycle(
            trigger=trigger,
            config=config,
            limit=self.limit_override,
            send_notification=self.send_notification,
            in_process_lock=self.lock,
            db=self.db,
            run_fn=self.run_fn,
            save_summary_fn=self.save_summary_fn,
            now_fn=self.now_fn,
            notify_retry_delay=self.notify_retry_delay,
        )
        if outcome.notify_status == "failed":
            self._schedule_notify_retry()
        elif outcome.notify_status in ("sent", "none"):
            self._notify_retry_at = None
            self._notify_retries = 0
        return outcome

    def _schedule_notify_retry(self) -> None:
        if self._notify_retries < len(NOTIFY_RETRY_BACKOFF_MINUTES):
            delay = NOTIFY_RETRY_BACKOFF_MINUTES[self._notify_retries]
            self._notify_retry_at = self.now_fn() + timedelta(minutes=delay)
            self._notify_retries += 1
        else:
            self._notify_retry_at = None

    async def tick(self) -> CycleOutcome | None:
        if self.lock.locked():
            return None
        try:
            config = await asyncio.to_thread(self.config_loader)
            sched_cfg = scheduler_config(config)
            now = self.now_fn()
            await asyncio.to_thread(flush_pending_notifications, db=self.db, now=now)

            if self._notify_retry_at is not None and now >= self._notify_retry_at:
                status, _, _ = await retry_pending_notifications(
                    config,
                    send_notification=self.send_notification,
                    db=self.db,
                    now_fn=self.now_fn,
                    retry_delay=self.notify_retry_delay,
                )
                if status == "failed":
                    self._schedule_notify_retry()
                else:
                    self._notify_retry_at = None
                    self._notify_retries = 0

            state = await asyncio.to_thread(self.db.get_scheduler_state)
            if not is_due(state, now, sched_cfg):
                return None
            outcome = await self.run_once(trigger="scheduler")
            if outcome.status == "failed" and self.send_alert is not None:
                try:
                    await self.send_alert(messages.scheduler_error(outcome))
                except TelegramError:
                    pass
            elif outcome.notify_status == "db_mark_failed" and self.send_alert is not None:
                try:
                    await self.send_alert(messages.DB_MARK_WARN)
                except TelegramError:
                    pass
            return outcome
        except Exception as exc:
            logging.getLogger(__name__).error("Lỗi scheduler (%s).", type(exc).__name__)
            return None

    async def loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await self.tick()
            try:
                config = await asyncio.to_thread(self.config_loader)
                wait = float(scheduler_config(config)["poll_check_seconds"])
            except Exception:
                wait = 60.0
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=max(1.0, wait))
            except TimeoutError:
                continue
