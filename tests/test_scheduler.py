import asyncio
import json
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from telegram.error import NetworkError

import main
from src import database, pipeline, scheduler as sched
from src.ai import application_assistant, gemini
from src.filters import load_config


BASE_NOW = datetime(2026, 5, 12, 3, 0, tzinfo=timezone.utc)  # 10:00 GMT+7


class FakeSchedulerDB:
    def __init__(self, rows=None):
        self.rows = {r["job_id"]: dict(r) for r in (rows or [])}
        self.state = None
        self.fail_mark_after = None
        self.mark_calls = 0
        self.disconnected = False

    def _check(self):
        if self.disconnected:
            raise RuntimeError("Lỗi PostgreSQL khi mở kết nối: Hết thời gian chờ phản hồi từ PostgreSQL.")

    def get_scheduler_state(self):
        self._check()
        return dict(self.state) if self.state else None

    def acquire_pipeline_lock(self, owner, *, now=None, stale_after=timedelta(minutes=45)):
        self._check()
        now = sched.parse_utc(now) or BASE_NOW
        if self.state is None:
            self.state = {
                "id": 1, "lock_owner": None, "locked_at": None,
                "last_run_at": None, "last_run_status": None, "last_run_error": None,
                "last_success_at": None, "next_run_at": None, "consecutive_failures": 0,
                "last_sources": {}, "last_stats": {}, "last_notification_at": None,
                "last_notified_ids": [], "pending_notified_ids": [],
            }
        locked_at = sched.parse_utc(self.state.get("locked_at"))
        if self.state["lock_owner"] is None or locked_at is None or locked_at < now - stale_after:
            self.state["lock_owner"] = owner
            self.state["locked_at"] = now
            return True
        return False

    def release_pipeline_lock(self, owner, *, now=None):
        self._check()
        if self.state and self.state.get("lock_owner") == owner:
            self.state["lock_owner"] = None
            self.state["locked_at"] = None
            return True
        return False

    def save_scheduler_run(self, *, last_run_at, last_run_status, last_run_error, last_success_at,
                           next_run_at, consecutive_failures, last_sources, last_stats, now=None):
        self._check()
        if self.state is None:
            self.acquire_pipeline_lock("init", now=last_run_at)
            self.release_pipeline_lock("init", now=last_run_at)
        self.state["last_run_at"] = last_run_at
        self.state["last_run_status"] = last_run_status
        self.state["last_run_error"] = last_run_error
        if last_success_at is not None:
            self.state["last_success_at"] = last_success_at
        self.state["next_run_at"] = next_run_at
        self.state["consecutive_failures"] = consecutive_failures
        self.state["last_sources"] = dict(last_sources)
        self.state["last_stats"] = dict(last_stats)
        return dict(self.state)

    def save_notification_state(self, *, notified_at, notified_ids, pending_ids, now=None):
        self._check()
        if self.state is None:
            self.acquire_pipeline_lock("init", now=now or BASE_NOW)
            self.release_pipeline_lock("init", now=now or BASE_NOW)
        if notified_at is not None and notified_ids is not None:
            self.state["last_notification_at"] = notified_at
            self.state["last_notified_ids"] = list(notified_ids)
        self.state["pending_notified_ids"] = list(pending_ids)

    def list_unnotified_qualified_jobs(self, since, today, threshold):
        self._check()
        out = []
        for r in self.rows.values():
            if (r.get("scored_at") and r.get("notified_at") is None and r.get("eligible") is True
                    and type(r.get("ai_score")) in (int, float) and threshold <= r["ai_score"] <= 10
                    and r.get("posted_at") and since <= r["posted_at"] <= today
                    and r.get("user_status") in (None, "saved")):
                out.append(dict(r))
        out.sort(key=lambda r: (-r["ai_score"], r["job_id"]))
        return out

    def mark_notified(self, job_id):
        self._check()
        self.mark_calls += 1
        if self.fail_mark_after is not None and self.mark_calls > self.fail_mark_after:
            raise RuntimeError("Lỗi PostgreSQL khi thực hiện truy vấn: mất kết nối.")
        r = self.rows.get(job_id)
        if not r or not r.get("scored_at") or r.get("notified_at") is not None:
            return False
        r["notified_at"] = BASE_NOW
        return True


def make_row(key, score=8.5, *, source="ITviec", status=None, notified=False, posted_at=None, eligible=True):
    domains = {"ITviec": "itviec.com", "Glints": "glints.com",
               "CareerLink": "careerlink.vn", "JobsGO": "jobsgo.vn"}
    return {
        "source": source,
        "source_job_id": key,
        "job_id": f"{source.lower()}:{key}",
        "title": f"AI Intern {key}",
        "company": "Hanoi AI Lab",
        "location": "Hà Nội",
        "url": f"https://{domains[source]}/jobs/{key}",
        "description": "Tham gia xây dựng và huấn luyện mô hình xử lý ngôn ngữ tự nhiên bằng Python và PyTorch.",
        "posted_at": posted_at or date(2026, 5, 10),
        "eligible": eligible,
        "scored_at": BASE_NOW,
        "notified_at": BASE_NOW if notified else None,
        "ai_score": score,
        "ai_reason": "Phù hợp tốt với kỹ năng Python và PyTorch.",
        "matched_skills": ["Python", "PyTorch"],
        "missing_skills": ["Docker"],
        "hard_requirement_issues": [],
        "user_status": status,
    }


def make_result(*, sources=None, stats=None, pending=None):
    res = pipeline.PipelineResult()
    res.sources = sources or {"ITviec": "ok", "Glints": "ok", "CareerLink": "ok", "JobsGO": "ok"}
    res.stats = Counter(stats or {"Collected": 12, "Scored": 4, "Qualified": 2, "Failed": 0, "Pending": 0})
    res.pending = pending or {}
    return res


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def deny(*a, **kw):
        pytest.fail("Không được truy cập mạng, Gemini hay PostgreSQL thật")

    monkeypatch.setattr("socket.getaddrinfo", deny)
    monkeypatch.setattr("socket.socket.connect", deny)
    monkeypatch.setattr(database, "_connect", deny)
    monkeypatch.setattr(database, "ROOT", tmp_path)
    monkeypatch.setattr(gemini, "ROOT", tmp_path)
    monkeypatch.setattr(gemini, "generate_json", deny)
    monkeypatch.setattr(application_assistant, "generate_application_content", deny)


def test_zero_matching_jobs_is_success_and_no_spam():
    db = FakeSchedulerDB(rows=[])
    notifier = AsyncMock(return_value=101)
    runner = Mock(return_value=make_result(stats={"Collected": 10, "Scored": 3, "Qualified": 0, "Failed": 0}))
    outcome = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=notifier,
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: BASE_NOW, notify_retry_delay=0,
    ))
    assert outcome.status == "success" and outcome.new_count == 0 and outcome.notify_status == "none"
    notifier.assert_not_called()
    assert db.state["last_success_at"] == BASE_NOW
    assert db.state["next_run_at"] == BASE_NOW + timedelta(hours=72)


def test_one_source_error_or_budget_partial_keeps_valid_results():
    # 1 nguồn lỗi + 1 nguồn hết ngân sách (partial), 2 nguồn ok -> vẫn thông báo tin hợp lệ
    db = FakeSchedulerDB(rows=[make_row("j1", 8.5, source="ITviec"), make_row("j2", 7.5, source="CareerLink")])
    notifier = AsyncMock(return_value=201)
    runner = Mock(return_value=make_result(
        sources={"ITviec": "ok", "Glints": "error", "CareerLink": "partial", "JobsGO": "ok"},
        stats={"Collected": 25, "Scored": 2, "Qualified": 2, "Failed": 0},
    ))
    outcome = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=notifier,
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: BASE_NOW, notify_retry_delay=0,
    ))
    assert outcome.status == "partial" and outcome.notify_status == "sent" and outcome.new_count == 2
    assert db.state["last_success_at"] is None  # partial tách biệt với full success
    assert db.state["next_run_at"] == BASE_NOW + timedelta(hours=72)
    text, ranked = notifier.call_args.args
    assert "Glints: ❌ Lỗi truy cập" in text and "CareerLink: ⚠️ Một phần" in text
    assert [jid for jid, _ in ranked] == ["itviec:j1", "careerlink:j2"]
    assert db.rows["itviec:j1"]["notified_at"] is not None


def test_all_sources_failed_or_all_gemini_failed_preserves_summary_and_backs_off(tmp_path):
    summary_file = tmp_path / "data" / "latest_search.json"
    summary_file.parent.mkdir(exist_ok=True)
    summary_file.write_text('{"collected": 9, "ids": ["itviec:old"], "partial": false}')

    db = FakeSchedulerDB()
    save_spy = Mock()
    clock = [BASE_NOW]

    # Lần 1: tất cả nguồn đều lỗi -> backoff 60 phút
    all_err = Mock(return_value=make_result(
        sources={"ITviec": "error", "Glints": "error", "CareerLink": "error", "JobsGO": "error"},
    ))
    out1 = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=AsyncMock(),
        db=db, run_fn=all_err, save_summary_fn=save_spy, now_fn=lambda: clock[0],
    ))
    assert out1.status == "failed" and db.state["consecutive_failures"] == 1
    assert db.state["next_run_at"] == BASE_NOW + timedelta(minutes=60)
    save_spy.assert_not_called()

    # Lần 2: toàn bộ lượt chấm Gemini thất bại -> backoff 240 phút
    clock[0] = BASE_NOW + timedelta(minutes=60)
    gemini_err = Mock(return_value=make_result(
        stats={"Collected": 5, "Attempted": 3, "Scored": 0, "Failed": 3, "Qualified": 0},
    ))
    out2 = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=AsyncMock(),
        db=db, run_fn=gemini_err, save_summary_fn=save_spy, now_fn=lambda: clock[0],
    ))
    assert out2.status == "failed" and db.state["consecutive_failures"] == 2
    assert db.state["next_run_at"] == clock[0] + timedelta(minutes=240)

    # Lần 3: vẫn thất bại -> dừng retry sớm, chờ đủ 72 giờ (không retry vô hạn)
    clock[0] = clock[0] + timedelta(minutes=240)
    out3 = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=AsyncMock(),
        db=db, run_fn=all_err, save_summary_fn=save_spy, now_fn=lambda: clock[0],
    ))
    assert out3.status == "failed" and db.state["consecutive_failures"] == 3
    assert db.state["next_run_at"] == clock[0] + timedelta(hours=72)
    assert json.loads(summary_file.read_text())["collected"] == 9


def test_telegram_failure_keeps_unnotified_and_retries_without_collectors_or_gemini():
    # Khôi phục cả tin đã chấm từ trước chưa thông báo; loại bỏ tin đã thông báo, skipped, applied
    db = FakeSchedulerDB(rows=[
        make_row("prev-unnotified", 9.0),
        make_row("already-sent", 9.5, notified=True),
        make_row("skipped-job", 9.5, status="skipped"),
        make_row("applied-job", 9.5, status="applied"),
    ])
    failing_telegram = AsyncMock(side_effect=NetworkError("api.telegram.org unreachable"))
    runner = Mock(return_value=make_result(stats={"Collected": 5, "Scored": 0, "Qualified": 0}))
    clock = [BASE_NOW]

    scheduler = sched.JobScheduler(
        config_loader=load_config, send_notification=failing_telegram,
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: clock[0], notify_retry_delay=0,
    )
    out = asyncio.run(scheduler.tick())
    assert out.status == "success" and out.notify_status == "failed" and out.new_count == 1
    assert db.rows["itviec:prev-unnotified"]["notified_at"] is None  # Chưa được đánh dấu
    assert runner.call_count == 1

    # 5 phút sau: Telegram hồi phục -> gửi lại bản tin mà KHÔNG gọi collector hay Gemini
    clock[0] = BASE_NOW + timedelta(minutes=6)
    ok_telegram = AsyncMock(return_value=303)
    scheduler.send_notification = ok_telegram
    assert asyncio.run(scheduler.tick()) is None  # Chưa tới chu kỳ 72h mới nhưng đã retry gửi thông báo!
    assert runner.call_count == 1  # Không chạy lại pipeline
    ok_telegram.assert_awaited_once()
    assert [jid for jid, _ in ok_telegram.call_args.args[1]] == ["itviec:prev-unnotified"]
    assert db.rows["itviec:prev-unnotified"]["notified_at"] is not None

    # Chạy lại lần sau không gửi trùng tin đã thông báo
    ok_telegram.reset_mock()
    clock[0] = BASE_NOW + timedelta(hours=73)
    out2 = asyncio.run(scheduler.tick())
    assert out2.new_count == 0 and out2.notify_status == "none"
    ok_telegram.assert_not_called()


def test_telegram_sent_but_db_mark_failed_recovers_without_duplicate_send():
    db = FakeSchedulerDB(rows=[make_row("j1", 9.0), make_row("j2", 8.0)])
    db.fail_mark_after = 1  # j1 mark OK, j2 mark lỗi DB
    notifier = AsyncMock(return_value=404)
    runner = Mock(return_value=make_result())

    out = asyncio.run(sched.execute_search_cycle(
        trigger="scheduler", config=load_config(), send_notification=notifier,
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: BASE_NOW, notify_retry_delay=0,
    ))
    assert out.notify_status == "db_mark_failed"
    assert out.pending_mark_ids == ["itviec:j2"]
    assert sched.pending_file().is_file()
    assert db.rows["itviec:j1"]["notified_at"] is not None
    assert db.rows["itviec:j2"]["notified_at"] is None

    # Database hồi phục -> flush tự đánh dấu j2 và KHÔNG gửi trùng tin nhắn Telegram
    db.fail_mark_after = None
    notifier.reset_mock()
    status, count, still = asyncio.run(sched.retry_pending_notifications(
        load_config(), send_notification=notifier, db=db, now_fn=lambda: BASE_NOW + timedelta(minutes=10),
    ))
    assert status == "none" and count == 0 and still == []
    assert db.rows["itviec:j2"]["notified_at"] is not None
    assert not sched.pending_file().exists()
    notifier.assert_not_called()


def test_restart_preserves_schedule_and_missed_schedule_runs_once():
    db = FakeSchedulerDB()
    clock = [BASE_NOW]
    runner = Mock(return_value=make_result(stats={"Collected": 4, "Scored": 0, "Qualified": 0}))

    # Phiên 1 chạy lần đầu lúc T0 -> next_run_at = T0 + 72h
    s1 = sched.JobScheduler(
        config_loader=load_config, send_notification=AsyncMock(),
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: clock[0],
    )
    assert asyncio.run(s1.tick()).status == "success"
    assert runner.call_count == 1

    # Restart bot sau 20 giờ -> KHÔNG reset lịch, KHÔNG chạy sớm
    clock[0] = BASE_NOW + timedelta(hours=20)
    s2 = sched.JobScheduler(
        config_loader=load_config, send_notification=AsyncMock(),
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: clock[0],
    )
    assert asyncio.run(s2.tick()) is None and runner.call_count == 1

    # MacBook tắt 10 ngày (bỏ lỡ 3 chu kỳ) rồi mở lại -> chạy bù ĐÚNG 1 LẦN, không chạy dồn
    clock[0] = BASE_NOW + timedelta(days=10)
    s3 = sched.JobScheduler(
        config_loader=load_config, send_notification=AsyncMock(),
        db=db, run_fn=runner, save_summary_fn=Mock(), now_fn=lambda: clock[0],
    )
    assert asyncio.run(s3.tick()).status == "success" and runner.call_count == 2
    assert db.state["next_run_at"] == clock[0] + timedelta(hours=72)
    # Kiểm tra ngay sau đó -> không chạy bù lần 2
    clock[0] = clock[0] + timedelta(minutes=2)
    assert asyncio.run(s3.tick()) is None and runner.call_count == 2


def test_concurrent_scheduler_and_manual_search_never_overlap():
    db = FakeSchedulerDB()
    started = asyncio.Event()
    release = asyncio.Event()

    def slow_pipeline(*args, **kwargs):
        # Chạy trên thread riêng: chờ event release
        loop.call_soon_threadsafe(started.set)
        fut = asyncio.run_coroutine_threadsafe(release.wait(), loop)
        fut.result(timeout=5)
        return make_result(stats={"Collected": 2, "Scored": 0, "Qualified": 0})

    async def scenario():
        nonlocal loop
        loop = asyncio.get_running_loop()
        s = sched.JobScheduler(
            config_loader=load_config, send_notification=AsyncMock(),
            db=db, run_fn=slow_pipeline, save_summary_fn=Mock(), now_fn=lambda: BASE_NOW,
        )
        t1 = asyncio.create_task(s.run_once(trigger="scheduler"))
        await started.wait()
        # Khi scheduler đang chạy, /search bị từ chối ngay (busy)
        out2 = await s.run_once(trigger="manual")
        assert out2.status == "busy"
        release.set()
        out1 = await t1
        assert out1.status == "success"

    loop = None
    asyncio.run(scenario())


def test_supabase_disconnect_never_crashes_scheduler_tick():
    db = FakeSchedulerDB()
    db.disconnected = True
    s = sched.JobScheduler(
        config_loader=load_config, send_notification=AsyncMock(),
        db=db, run_fn=Mock(), save_summary_fn=Mock(), now_fn=lambda: BASE_NOW,
    )
    assert asyncio.run(s.tick()) is None


def test_cli_schedule_requires_confirm_services_and_mock_offline(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "bot", "--schedule"])
    with pytest.raises(SystemExit, match="confirm-services"):
        main.main()

    # --mock chạy hoàn toàn offline (mọi socket/DB/Gemini đều bị chặn trong fixture autouse)
    monkeypatch.setattr(sys, "argv", ["main.py", "run", "--mock"])
    assert main.main() == 0


def test_sensitive_files_not_tracked_by_git():
    tracked = subprocess.check_output(
        ["git", "ls-files"], text=True, cwd=main.ROOT,
    ).splitlines()
    for path in tracked:
        assert not path.startswith(("data/", "private/"))
        assert path != ".env" and not path.endswith(".pdf")
        assert not ("profile" in path.lower() and path.endswith(".json") and path != "tests/fixtures/mock_profile.json")
