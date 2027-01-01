import json
import sqlite3
import traceback
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from unittest.mock import Mock

import psycopg
import pytest

from src import database as db
from src.models import Job


JOB = Job("ITviec", "mock-01", "AI Intern", company="Demo's Lab", location="Hà Nội",
          posted_at=date(2026, 5, 10), salary="Thỏa thuận")


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    # Không đọc .env thật và không cho phép mở kết nối PostgreSQL trong bất kỳ test nào.
    monkeypatch.setattr(db, "ROOT", tmp_path)
    for name in ("SUPABASE_DB_HOST", "SUPABASE_DB_USER", "SUPABASE_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    connect = Mock(side_effect=AssertionError("Không được kết nối PostgreSQL thật"))
    monkeypatch.setattr(db.psycopg, "connect", connect)
    return connect


@pytest.fixture
def memory(monkeypatch):
    # Chạy câu lệnh của ứng dụng trên SQLite trong RAM, không mô phỏng quyền hay RLS.
    with_db = sqlite3.connect(":memory:")
    with_db.row_factory = sqlite3.Row
    with_db.execute("attach database ':memory:' as job_hunter")
    with_db.execute("""
        create table job_hunter.jobs (
            source text, source_job_id text, title text, company text, location text,
            url text, description text, posted_at text, salary text, employment_level text,
            job_id text generated always as (lower(source) || ':' || source_job_id) stored unique,
            first_seen_at text default current_timestamp, updated_at text default current_timestamp,
            ai_score real, ai_reason text, matched_skills text, missing_skills text,
            ready_for_scoring integer, last_attempt_at text,
            experience_requirements text, employment_type text, eligible integer,
            experience_match text, education_match text, hard_requirement_issues text,
            scored_at text, notified_at text, user_status text, applied_at text
        )
    """)

    def execute(sql, params):
        values = [json.dumps(v) if isinstance(v, list) else v.isoformat() if isinstance(v, date) else v
                  for v in params]
        return with_db.execute(sql.replace("%s", "?"), values)

    connection = Mock(execute=execute)

    @contextmanager
    def connect():
        with with_db:
            yield connection

    monkeypatch.setattr(db, "_connect", connect)
    try:
        yield connection
    finally:
        with_db.close()


def test_duplicate_and_separate_sources(memory):
    assert db.check_connection()
    assert not db.job_exists(JOB.job_id)
    assert db.get_job(JOB.job_id) is None
    for _ in range(3):
        assert db.upsert_job(JOB)["job_id"] == JOB.job_id
    assert db.job_exists(JOB.job_id)
    other = replace(JOB, source="TopDev")
    db.upsert_job(other)
    assert db.job_exists(other.job_id)
    assert not db.job_exists("' OR true --")
    assert db.save_job(JOB.job_id)
    assert [row["job_id"] for row in db.list_saved_jobs()] == [JOB.job_id]
    assert db.get_job(other.job_id)["user_status"] is None


@pytest.mark.parametrize(("status", "action"), [
    ("saved", db.save_job), ("skipped", db.skip_job), ("applied", db.mark_applied),
])
def test_refresh_preserves_state(memory, status, action):
    key = JOB.job_id
    db.upsert_job(JOB)
    assert not db.mark_notified(key)
    assert db.save_ai_result(key, 8.5, "Phù hợp", ["Python"], ["SQL"])
    assert db.mark_notified(key)
    assert not db.mark_notified(key)
    assert action(key)
    before = db.get_job(key)
    after = db.upsert_job(replace(JOB, title="AI Intern (NLP)", company=None, salary=None))
    assert after["title"] == "AI Intern (NLP)"
    assert after["user_status"] == status
    assert after["ai_score"] == 8.5 and after["notified_at"]
    assert json.loads(after["matched_skills"]) == ["Python"]
    assert json.loads(after["missing_skills"]) == ["SQL"]
    for field in ("company", "salary", "first_seen_at", "scored_at", "ai_reason", "notified_at", "applied_at"):
        assert after[field] == before[field]


def test_pending_keeps_full_description_and_match_inputs(memory):
    from src.ai.job_matcher import Match

    full = replace(JOB, description='Dùng Python để huấn luyện mô hình phân loại ảnh.',
                   experience_requirements='Intern', employment_type='Part-time')
    db.upsert_job(full, ready_for_scoring=True)
    db.upsert_job(replace(JOB, description='Dùng Python...' * 10))
    row, = db.list_pending_jobs(JOB.posted_at, JOB.posted_at)
    assert row['description'] == full.description
    assert row['experience_requirements'] == 'Intern' and row['employment_type'] == 'Part-time'
    result = Match(job_id=JOB.job_id, score=9, reason='Thiếu chứng chỉ', eligible=True,
                   matched_skills=[], missing_skills=[], experience_match='Đạt',
                   education_match='Đạt', hard_requirement_issues=['Thiếu chứng chỉ'])
    assert db.save_ai_result(**result.model_dump())
    assert not db.list_pending_jobs(JOB.posted_at, JOB.posted_at)
    stored = db.get_job(JOB.job_id)
    assert stored['eligible'] == 0 and stored['notified_at'] is None
    assert json.loads(stored['hard_requirement_issues']) == result.hard_requirement_issues


def test_bot_query_orders_eligible_jobs_and_preserves_notifications(memory):
    for key, score, eligible in [('b', 9, True), ('a', 9, True), ('c', 6.5, True),
                                 ('d', 10, False), ('e', 6.4, True), ('f', 10, True)]:
        job = replace(JOB, source_job_id=key)
        db.upsert_job(job)
        db.save_ai_result(job.job_id, score, 'Đánh giá giả', [], [], eligible=eligible)
    db.skip_job('itviec:f')
    db.mark_notified('itviec:b')
    rows = db.list_qualified_jobs(JOB.posted_at, JOB.posted_at, 6.5)
    assert [r['source_job_id'] for r in rows] == ['a', 'b', 'c']
    assert rows[1]['notified_at'] and rows[0]['notified_at'] is None
    assert db.list_qualified_jobs(JOB.posted_at, JOB.posted_at, 6.5, []) == []


def test_pending_priority_and_rejection(memory):
    for key in 'abc':
        db.upsert_job(replace(JOB, source_job_id=key), ready_for_scoring=True)
    db.update_pending('itviec:a', retry=True)
    db.update_pending('itviec:b', retry=False)
    rows = db.list_pending_jobs(JOB.posted_at, JOB.posted_at)
    assert [r['source_job_id'] for r in rows] == ['c', 'a']
    assert rows[-1]['last_attempt_at'] and not rows[-1]['scored_at']


def test_lists_and_terminal_applied_state(memory):
    key = JOB.job_id
    assert not db.mark_applied(key)
    db.upsert_job(JOB)
    assert db.save_job(key) and db.skip_job(key)
    assert db.list_saved_jobs() == db.list_applied_jobs() == []
    assert db.save_job(key) and db.mark_applied(key)
    assert not db.mark_applied(key) and not db.skip_job(key) and not db.save_job(key)
    assert not db.list_saved_jobs()
    applied, = db.list_applied_jobs()
    assert applied["job_id"] == key and applied["applied_at"] is not None


@pytest.mark.parametrize("score", [-1, 10.1, float("nan"), True, "7.0"])
def test_invalid_ai_result(score):
    with pytest.raises(ValueError, match="0 đến 10"):
        db.save_ai_result(JOB.job_id, score, "Demo", [], [])


def test_failed_write_rolls_back(memory, monkeypatch):
    db.upsert_job(JOB)
    db.save_job(JOB.job_id)
    execute = memory.execute

    def fail_after_update(sql, params):
        execute(sql, params)
        raise psycopg.OperationalError("connection lost")

    with monkeypatch.context() as patch:
        patch.setattr(memory, "execute", fail_after_update)
        with pytest.raises(RuntimeError, match="PostgreSQL"):
            db.upsert_job(replace(JOB, title="Không được lưu"))
    row = db.get_job(JOB.job_id)
    assert row["title"] == JOB.title and row["user_status"] == "saved"


def test_pooler_uses_project_ca_when_present(offline, tmp_path, monkeypatch):
    monkeypatch.setenv("SUPABASE_DB_HOST", "aws-0-demo.pooler.supabase.com")
    monkeypatch.setenv("SUPABASE_DB_USER", "job_hunter_bot.demo")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "mock-only")
    offline.side_effect = None
    db._connect()
    assert offline.call_args.kwargs["sslrootcert"] == "system"
    ca = tmp_path / "private/supabase-ca.crt"
    ca.parent.mkdir()
    ca.touch()
    db._connect()
    assert offline.call_args.kwargs["sslrootcert"] == str(ca)
    assert offline.call_args.kwargs["sslmode"] == "verify-full"


@pytest.mark.parametrize(("message", "hint"), [
    ("SSL error: certificate verify failed", "chứng chỉ TLS"),
    ("FATAL: Tenant or user not found", "project-ref"),
    ("FATAL: password authentication failed for user", "Xác thực thất bại"),
    ("Circuit breaker open: too many authentication errors", "tạm chặn"),
    ("failed to resolve host", "DNS"),
    ("connection timeout expired", "Hết thời gian"),
    ("Connection refused", "cổng 5432"),
    ("other driver failure", "Chưa xác định"),
])
def test_credentials_and_connection_failure(offline, tmp_path, caplog, capsys, message, hint):
    with pytest.raises(ValueError, match="SUPABASE_DB"):
        db.check_connection()
    offline.assert_not_called()
    secret = "mock-only-${DEMO}-password"
    (tmp_path / ".env").write_text(
        "SUPABASE_DB_HOST=aws-0-demo.pooler.supabase.com\n"
        "SUPABASE_DB_USER=job_hunter_bot.demo\n"
        f"SUPABASE_DB_PASSWORD='{secret}'\n", encoding="utf-8"
    )
    offline.side_effect = psycopg.OperationalError(f"{message} password={secret}")
    with pytest.raises(RuntimeError, match=f"mở kết nối.*{hint}") as error:
        db.check_connection()
    assert offline.call_args.kwargs["password"] == secret
    assert offline.call_args.kwargs["sslmode"] == "verify-full"
    out, err = capsys.readouterr()
    assert secret not in out + err + caplog.text + "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize(("failure", "hint"), [
    (psycopg.errors.InsufficientPrivilege, "42501.*Thiếu quyền"),
    (psycopg.errors.UndefinedTable, "42P01.*Không tìm thấy"),
])
def test_query_failure_after_login(memory, failure, hint):
    memory.execute = Mock(side_effect=failure("private server details"))
    with pytest.raises(RuntimeError, match=f"thực hiện truy vấn.*{hint}") as error:
        db.check_connection()
    assert "private server details" not in str(error.value)
