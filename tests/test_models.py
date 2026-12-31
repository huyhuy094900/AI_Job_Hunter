import json
from datetime import date
from pathlib import Path

import pytest

from src.models import Job, load_jobs


FIXTURES = Path(__file__).parent / "fixtures"
SAMPLE = {"source": "ITviec", "source_job_id": 101, "title": "AI Intern"}


def test_mock_jobs():
    jobs = load_jobs(FIXTURES / "mock_jobs.json")
    assert len(jobs) == 18
    assert all(isinstance(job, Job) for job in jobs)
    assert jobs[0].location == jobs[2].location == "Hà Nội"
    assert jobs[0].posted_at == date(2026, 5, 10)
    assert jobs[0] == jobs[14]  # Giữ nguyên tin trùng trong giai đoạn này.
    assert jobs[0].job_id == "itviec:101"
    assert jobs[1].job_id == "topdev:101"
    assert jobs[5].employment_level is None
    assert jobs[11].location == "Remote"
    assert jobs[15].company is jobs[15].location is jobs[15].url is None
    assert jobs[17].job_id == "indeed:0081"
    assert jobs[17].title == "LLM Engineer"
    assert jobs[17].salary is None


def test_stable_id_when_text_changes(tmp_path):
    path = tmp_path / "jobs.json"
    edited = {"source": " itVIEC ", "source_job_id": "101", "title": "AI Intern (NLP)"}
    path.write_text(json.dumps([SAMPLE, edited]), encoding="utf-8")
    original, updated = load_jobs(path)
    assert original.job_id == updated.job_id
    assert updated.source == "ITviec"
    assert updated.posted_at is None


@pytest.mark.parametrize(("content", "error"), [
    ("[{", "dòng 1, cột 3"),
    ("{}", "danh sách"),
    ("[null]", "Tin #1:.*đối tượng"),
    ("[{}]", "Tin #1:.*source"),
])
def test_invalid_json_structure(tmp_path, content, error):
    path = tmp_path / "jobs.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        load_jobs(path)


@pytest.mark.parametrize(("key", "value"), [
    ("source", "unknown"),
    ("source_job_id", None),
    ("source_job_id", True),
    ("title", "  "),
    ("salary", [100, 200]),
    ("posted_at", "2026-02-29"),
    ("posted_at", "20260510"),
    ("url", "javascript:alert(1)"),
    ("url", "https://jobs.example:abc/101"),
    ("job_id", "forced-id"),
])
def test_invalid_job_names_record_and_field(tmp_path, key, value):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps([SAMPLE, SAMPLE | {key: value}]), encoding="utf-8")
    with pytest.raises(ValueError, match=f"Tin #2:.*{key}"):
        load_jobs(path)
