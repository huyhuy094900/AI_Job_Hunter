"""Offline unit tests for Glints, CareerLink, and JobsGO parsers, collectors, and DB/Telegram compatibility."""

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

import main
from src.bot import keyboards
from src.collectors.careerlink import search_careerlink
from src.collectors.common import CollectionReport
from src.collectors.glints import search_glints
from src.collectors.jobsgo import search_jobsgo
from src.filters import Reason, filter_jobs, load_config
from src.models import Job
from src.parsers.careerlink import parse_careerlink_detail, parse_careerlink_search
from src.parsers.glints import parse_glints_detail, parse_glints_search
from src.parsers.jobsgo import parse_jobsgo_detail, parse_jobsgo_search
from src.parsers.posting import PostingExpired, PostingMismatch, source_job


TODAY = date(2026, 5, 12)
UUID_1 = "11111111-2222-3333-4444-555555555555"
UUID_2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
JD = "Phát triển và đánh giá mô hình NLP bằng Python, PyTorch cùng đội ngũ nghiên cứu AI."


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Không được truy cập mạng")
    monkeypatch.setattr("socket.getaddrinfo", deny)
    monkeypatch.setattr("socket.socket.connect", deny)


def _ld(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def _next(props):
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": props}})}</script>'


def test_glints_search_detail_dedup_expiration_and_mismatch():
    item_intern = {
        "id": UUID_1, "title": "AI Intern", "type": "INTERNSHIP",
        "company": {"id": UUID_2, "name": "Demo Labs"},
        "location": {"name": "Cầu Giấy", "parents": [{"name": "Hà Nội"}, {"name": "Vietnam"}]},
        "createdAt": "2026-05-10T07:00:00Z", "minYearsOfExperience": 0, "maxYearsOfExperience": 1,
        "shouldShowSalary": True,
        "salaries": [{"minAmount": 5000000, "maxAmount": 8000000, "CurrencyCode": "VND", "salaryMode": "MONTH"}],
    }
    item_no_exp = item_intern | {"id": UUID_2, "title": "AI Engineer", "type": "FULL_TIME", "minYearsOfExperience": 0}
    search_html = (
        f'<a href="/vn/opportunities/jobs/ai-intern/{UUID_1}">AI Intern</a>'
        f'<a href="/vn/opportunities/jobs/ai-engineer/{UUID_2}">AI Engineer</a>'
        + _next({"initialJobs": {"jobsInPage": [item_intern, item_intern, item_no_exp]}})
    )
    jobs = parse_glints_search(search_html)
    assert [j.job_id for j in jobs] == [f"glints:{UUID_1}", f"glints:{UUID_2}"]
    first, second = jobs
    assert first.employment_level == "Intern" and first.location == "Cầu Giấy, Hà Nội"
    assert first.posted_at == date(2026, 5, 10) and first.salary == "5000000–8000000 VND MONTH"
    # minYearsOfExperience == 0 must NOT imply Intern/Fresher.
    assert second.employment_level is None and second.experience_requirements is None
    assert filter_jobs([second], load_config(), today=TODAY)[0].reason == Reason.REVIEW

    assert parse_glints_search(_next({"initialJobs": {"jobsInPage": []}})) == []
    with pytest.raises(ValueError, match="Glints"):
        parse_glints_search("<main>unexpected</main>")

    # Detail verifies __NEXT_DATA__ id even when JSON-LD identifier holds company UUID and canonical is /id.
    jld = {"@type": "JobPosting", "identifier": {"value": UUID_2}, "title": "AI Intern",
           "datePosted": "2026-05-10T07:00:00Z", "validThrough": "2026-05-20", "description": f"<p>{JD}</p>"}
    detail_html = ('<link rel="canonical" href="https://glints.com/vn/opportunities/jobs/id">'
                   + _next({"initialData": {"data": {"id": UUID_1, "status": "OPEN", "type": "INTERNSHIP"}}})
                   + _ld(jld))
    merged = parse_glints_detail(detail_html, first, today=TODAY)
    assert merged.job_id == first.job_id and merged.description == JD

    # Mismatched UUID raises PostingMismatch; expired or closed raises PostingExpired.
    wrong_id = _next({"initialData": {"data": {"id": UUID_2, "status": "OPEN"}}}) + _ld(jld)
    with pytest.raises(PostingMismatch):
        parse_glints_detail(wrong_id, first, today=TODAY)
    expired = _next({"initialData": {"data": {"id": UUID_1, "status": "OPEN"}}}) + _ld(jld | {"validThrough": "2026-05-01"})
    with pytest.raises(PostingExpired):
        parse_glints_detail(expired, first, today=TODAY)
    closed = _next({"initialData": {"data": {"id": UUID_1, "status": "CLOSED"}}}) + _ld(jld)
    with pytest.raises(PostingExpired):
        parse_glints_detail(closed, first, today=TODAY)


def test_careerlink_search_detail_empty_and_expiration():
    card = """<li data-job-id="3713089">
        <a href="/tim-viec-lam/ai-intern/3713089" title="Mở trong tab mới"></a>
        <a href="/tim-viec-lam/ai-intern/3713089" title="AI Intern">Tuyển gấp AI Intern</a>
        <a href="/viec-lam-cua/demo/1">Demo Corp</a>
        <a href="/tim-viec-lam-tai/ha-noi/HN">Hà Nội</a></li>"""
    jobs = parse_careerlink_search(card + card)
    assert len(jobs) == 1
    job = jobs[0]
    assert job.job_id == "careerlink:3713089" and job.title == "AI Intern"
    assert job.url == "https://www.careerlink.vn/tim-viec-lam/ai-intern/3713089"
    assert job.company == "Demo Corp" and job.location == "Hà Nội"
    assert parse_careerlink_search("<title>0 việc làm AI</title><h2>Không tìm thấy việc phù hợp</h2>") == []
    with pytest.raises(ValueError, match="CareerLink"):
        parse_careerlink_search("<main>changed</main>")

    jld = {"@type": "JobPosting", "identifier": {"value": 3713089}, "title": "AI Intern",
           "datePosted": "2026-05-10", "validThrough": "2026-05-20T23:59:59+07:00", "description": f"<p>{JD}</p>"}
    canon = f'<link rel="canonical" href="{job.url}">'
    merged = parse_careerlink_detail(canon + _ld(jld), job, today=TODAY)
    assert merged.job_id == job.job_id and merged.posted_at == date(2026, 5, 10) and merged.description == JD
    with pytest.raises(PostingMismatch):
        parse_careerlink_detail('<link rel="canonical" href="https://www.careerlink.vn/tim-viec-lam/other/999">' + _ld(jld), job, today=TODAY)
    with pytest.raises(PostingExpired):
        parse_careerlink_detail(canon + _ld(jld | {"validThrough": "2026-05-11T23:59:59+07:00"}), job, today=TODAY)


def test_jobsgo_search_modal_tolerance_requirements_and_expiration():
    modal = ('<div id="loginModal" class="modal"><form><input type="password"></form></div>'
             '<div id="fastApplyOtpModal" class="modal fade"><div data-sitekey="abc"></div></div>')
    card = """<div class="card job-card" data-id="2208784">
        <a href="https://jobsgo.vn/viec-lam/ai-intern-300265.html#rc=job_list__item" title="AI Intern">AI Intern</a>
        <a href="https://jobsgo.vn/tuyen-dung/demo-1.html">Demo AI</a>
        <div><span>Thỏa thuận</span><span>|</span><span>Hà Nội,</span></div>
        <span class="badge">Không yêu cầu</span><span class="badge">1 ngày trước</span></div>"""
    fetched = datetime(2026, 5, 12, 10, tzinfo=timezone.utc)
    job, = parse_jobsgo_search(modal + card + card, collected_at=fetched)
    assert job.job_id == "jobsgo:2208784" and job.url == "https://jobsgo.vn/viec-lam/ai-intern-300265.html"
    assert job.location == "Hà Nội" and job.company == "Demo AI"
    assert job.posted_at is None and job.estimated_posted_at == date(2026, 5, 11)
    assert job.employment_level is None  # "Không yêu cầu" must not become Intern/Fresher.
    assert parse_jobsgo_search("<title>Tuyển dụng 0 việc làm AI</title>") == []
    with pytest.raises(PermissionError):
        parse_jobsgo_search('<form><input type="password"></form>' + card)
    with pytest.raises(PermissionError):
        parse_jobsgo_search('<div data-sitekey="abc"></div>' + card)

    jld = {"@type": "JobPosting", "identifier": {"value": "2208784"}, "title": "AI Intern",
           "datePosted": "2026-05-10T14:53:35+0700", "validThrough": "2026-05-20T00:00:00+0700",
           "description": "<p>Mô tả công việc: nghiên cứu mô hình AI.</p>",
           "responsibilities": "<p>Yêu cầu ứng viên: sinh viên thực tập Python và PyTorch.</p>"}
    canon = f'<link rel="canonical" href="{job.url}">'
    merged = parse_jobsgo_detail(modal + canon + _ld(jld), job, today=TODAY)
    assert "Mô tả công việc" in merged.description and "Yêu cầu ứng viên" in merged.description
    assert merged.posted_at == date(2026, 5, 10)
    with pytest.raises(PostingExpired):
        parse_jobsgo_detail(canon + _ld(jld | {"validThrough": "2026-05-11T00:00:00+0700"}), job, today=TODAY)


def test_collectors_report_missing_jd_expired_and_cli_keyword(monkeypatch):
    config = load_config() | {"search_keywords": ["AI"]}
    for key in ("glints", "careerlink", "jobsgo"):
        config[key] = config[key] | {"access_approved": True}

    def fake_get(self, target, content_type):
        if target == "/robots.txt":
            return "User-agent: *\nAllow: /\n"
        if self.source == "CareerLink":
            if target.startswith("/vieclam/list"):
                return (
                    '<li data-job-id="1"><a href="/tim-viec-lam/ai-intern/1" title="AI Intern">AI Intern</a>'
                    '<a href="/tim-viec-lam-tai/ha-noi/HN">Hà Nội</a></li>'
                    '<li data-job-id="2"><a href="/tim-viec-lam/ai-fresher/2" title="AI Fresher">AI Fresher</a>'
                    '<a href="/tim-viec-lam-tai/ha-noi/HN">Hà Nội</a></li>'
                    '<li data-job-id="3"><a href="/tim-viec-lam/ml-intern/3" title="ML Intern">ML Intern</a>'
                    '<a href="/tim-viec-lam-tai/ha-noi/HN">Hà Nội</a></li>'
                )
            jid = target.rsplit("/", 1)[1]
            post = {"@type": "JobPosting", "identifier": jid, "title": "AI Intern",
                    "datePosted": "2026-05-10", "validThrough": "2026-05-20", "description": JD}
            if jid == "2":
                del post["description"]
            if jid == "3":
                post["validThrough"] = "2026-05-01"
            return f'<link rel="canonical" href="https://www.careerlink.vn{target}">' + _ld(post)
        return "<title>0 việc làm AI</title>"

    monkeypatch.setattr("src.collectors.common.Client._get", fake_get)
    report = CollectionReport()
    jobs = search_careerlink(config, today=TODAY, report=report)
    assert [j.job_id for j in jobs] == ["careerlink:1"]
    assert report.counts["Missing JD"] == 1 and report.counts[Reason.OLD] == 1

    # CLI --keyword works for new sources.
    seen_keywords = []
    monkeypatch.setattr(main, "load_config", lambda: config)
    monkeypatch.setattr(main, "search_glints", lambda cfg, today, report: seen_keywords.extend(cfg["search_keywords"]) or [])
    monkeypatch.setattr(sys, "argv", ["main.py", "collect", "--source", "glints", "--keyword", "AI"])
    assert main.main() == 0 and seen_keywords == ["AI"]


def test_models_telegram_and_sql_support_all_sources():
    for src, url in (
        ("ITviec", "https://itviec.com/viec-lam-it/ai-1"),
        ("Glints", f"https://glints.com/vn/opportunities/jobs/ai/{UUID_1}"),
        ("CareerLink", "https://www.careerlink.vn/tim-viec-lam/ai/1"),
        ("JobsGO", "https://jobsgo.vn/viec-lam/ai-1.html"),
        ("TopDev", "https://topdev.vn/jobs/1"),
    ):
        job = source_job({"source_job_id": "1", "title": "AI Intern", "url": url}, src)
        assert keyboards.listing("k", 0, 1, job)
        with pytest.raises(ValueError):
            source_job({"source_job_id": "1", "title": "AI Intern", "url": "https://evil.example/job/1"}, src)

    root = Path(__file__).resolve().parents[1]
    for rel in ("sql/schema.sql", "sql/migrations/001_add_sources.sql"):
        sql_text = (root / rel).read_text(encoding="utf-8")
        for name in ("'ITviec'", "'TopDev'", "'Glints'", "'CareerLink'", "'JobsGO'"):
            assert name in sql_text
