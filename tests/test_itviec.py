import json
from datetime import date
from pathlib import Path

import pytest

from src.collectors.itviec import load_itviec_jobs, parse_itviec_job
from src.models import Job


FIXTURE = Path(__file__).parent / "fixtures/itviec.json"
SAMPLE = {"title": "AI Intern", "source_job_id": "001"}


def test_import_and_deduplicate_keywords():
    jobs, issues = load_itviec_jobs(FIXTURE)
    first, partial = jobs
    assert issues == ["Tin #2: trùng job_id"]
    assert isinstance(first, Job)
    assert first.job_id == "itviec:demo-001"
    assert first.title == "AI Intern" and first.company == "Phòng Lab Mẫu"
    assert first.location == "Hà Nội" and first.posted_at == date(2026, 5, 10)
    assert first.employment_level == "Intern" and "Python" in first.description
    assert partial.job_id == "itviec:demo-002"
    assert partial.location is partial.url is partial.description is None
    assert partial.salary is partial.posted_at is partial.employment_level is None
    assert load_itviec_jobs(FIXTURE) == (jobs, issues)


def test_stable_id_independent_of_url_title_and_keyword():
    # URL giả để kiểm tra cú pháp, không phải đường dẫn lấy dữ liệu.
    url = "https://itviec.com/example-only?ref=demo"
    job = parse_itviec_job(SAMPLE | {"url": url, "keyword": "AI", "salary": "Thỏa thuận"})
    changed = parse_itviec_job(SAMPLE | {"title": "NLP Intern", "keyword": "NLP"})
    assert job.url == url and job.salary == "Thỏa thuận"
    assert job.job_id == changed.job_id == "itviec:001"
    assert parse_itviec_job(SAMPLE | {"source_job_id": 1}).job_id == "itviec:1"


@pytest.mark.parametrize("url", [
    "http://itviec.com/demo", "https://itviec.com.invalid/demo", "https://itviec.com@invalid.test/demo",
    "https://itviec.com:8080/demo", "javascript:alert(1)", "https://itviec.com/", "https://itviec.com/%xy",
    "https://itviec.com/demo\\page", "https://itviec.com/a\nb",
])
def test_invalid_url(url):
    with pytest.raises(ValueError, match="url"):
        parse_itviec_job(SAMPLE | {"url": url})


def test_bad_rows_do_not_discard_valid_jobs(tmp_path):
    path = tmp_path / "batch.json"
    rows = [None, {"title": "AI Intern"}, SAMPLE | {"source": "Indeed"},
            SAMPLE | {"posted_at": "hôm qua"}, SAMPLE | {"unknown": True},
            SAMPLE | {"title": "AI\x1b[2J"}, SAMPLE, SAMPLE | {"source_job_id": "002"}]
    path.write_text(json.dumps(rows), encoding="utf-8-sig")
    jobs, issues = load_itviec_jobs(path)
    assert [job.job_id for job in jobs] == ["itviec:001", "itviec:002"]
    assert len(issues) == 6
    assert "Tin #2" in issues[1] and "source_job_id" in issues[1]
    assert "Tin #5" in issues[4] and "unknown" in issues[4]


@pytest.mark.parametrize("content", ["{", "{}", "null"])
def test_bad_file_is_not_an_empty_result(tmp_path, content):
    path = tmp_path / "batch.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        load_itviec_jobs(path)
