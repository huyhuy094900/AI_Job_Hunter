"""Synthetic HTML only: no live selectors or network calls."""

import json
import socket
import sys
from datetime import date
from pathlib import Path

import pytest

from main import main
from src.collectors.common import CollectionReport
from src.filters import Reason, filter_jobs, load_config
from src.models import Job
from src.parsers.itviec import parse_itviec_detail, parse_itviec_search
from src.parsers.posting import PostingMismatch


FIXTURES = Path(__file__).parent / "fixtures"
SEARCH = (FIXTURES / "itviec_search.html").read_text(encoding="utf-8")
DETAILS = FIXTURES / "itviec_details"
DETAIL = (DETAILS / "demo-001.html").read_text(encoding="utf-8")
POST = {"@type": "JobPosting", "identifier": "007", "title": "AI Engineer"}
TODAY = date(2026, 5, 12)


def script(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def test_search_microdata_and_deduplication():
    jobs = parse_itviec_search(SEARCH)
    assert len(jobs) == 4
    first, fresher, senior, partial = jobs
    assert isinstance(first, Job) and first.job_id == "itviec:demo-001"
    assert first.title == "AI Intern" and first.company == "Mây & Lá"
    assert first.location == fresher.location == "Hà Nội"
    assert first.url == "https://itviec.com/example-only/demo-001"
    assert first.posted_at == date(2026, 5, 10)
    assert first.salary == "5 triệu VND/tháng" and first.employment_level == "Intern"
    assert fresher.title == "AI Fresher" and fresher.url is None
    assert senior.title == "Senior AI Engineer" and partial.location is None
    assert [d.reason for d in filter_jobs(jobs, load_config(), today=TODAY)] == [
        Reason.PASSED, Reason.PASSED, Reason.EXPERIENCE, Reason.REVIEW,
    ]


def test_search_empty_unknown_and_incomplete_are_distinct():
    assert parse_itviec_search('<main data-job-results="empty">Không có kết quả</main>') == []
    with pytest.raises(ValueError, match="cấu trúc"):
        parse_itviec_search('<section class="changed">AI Intern</section>')
    with pytest.raises(ValueError, match="identifier"):
        parse_itviec_search(script({"@type": "JobPosting", "title": "AI Intern"}))
    with pytest.warns(UserWarning, match="tin #1"):
        jobs = parse_itviec_search(script([POST | {"title": " "}, POST]))
    assert [job.job_id for job in jobs] == ["itviec:007"]


@pytest.mark.parametrize("page", [
    "<title>Just a moment...</title>", "<h1>403 Forbidden</h1>", "<title>502 Bad Gateway</title>",
    '<form id="challenge-form"></form>', '<h1>Access denied</h1>',
])
def test_errors_take_precedence_over_stale_data(page):
    for parse in (parse_itviec_search, parse_itviec_detail):
        with pytest.raises(PermissionError, match="truy cập"):
            parse(page + script(POST))


@pytest.mark.parametrize("data", [
    POST, [POST], {"@graph": [POST]}, [{"@graph": [{"@type": "WebSite"}, POST]}],
    POST | {"@type": ["Thing", "JobPosting"]}, POST | {"@type": "https://schema.org/JobPosting"},
])
def test_json_ld_shapes_and_missing_jd(data):
    job = parse_itviec_detail(script(data))
    assert job.job_id == "itviec:007" and job.description is None
    assert job.salary is job.posted_at is job.employment_level is None


def test_invalid_json_or_no_posting():
    broken = '<script type="application/ld+json">{bad json}</script>'
    with pytest.warns(UserWarning, match="JSON-LD"), pytest.raises(ValueError, match="JobPosting"):
        parse_itviec_detail(broken)
    with pytest.raises(ValueError, match="JobPosting"):
        parse_itviec_detail(script({"@type": "Organization", "name": "Demo"}))
    with pytest.warns(UserWarning, match="JSON-LD"):
        job = parse_itviec_detail(broken + script({"@type": "WebPage"}) + script(POST))
    assert job.job_id == "itviec:007"


def test_detail_merge_and_list_text():
    first = parse_itviec_search(SEARCH)[0]
    job = parse_itviec_detail(DETAIL, first)
    assert first.description is None
    assert job.job_id == first.job_id and job.employment_level == "Intern"
    assert job.employment_type == "FULL_TIME" and job.experience_requirements.startswith("Sinh viên")
    assert job.description == "Phân loại văn bản tiếng Việt.\n- Python & SQL\n- Đánh giá mô hình NLP."
    assert job.company == "Mây & Lá" and job.location == "Hà Nội"
    assert job.posted_at == date(2026, 5, 10) and job.salary == "5000000 VND MONTH"


def test_typed_experience_changes_filter_decision():
    first = parse_itviec_search(SEARCH)[0]
    job = parse_itviec_detail(script({
        "@type": "JobPosting", "identifier": first.source_job_id,
        "employmentType": ["FULL_TIME", "CONTRACTOR"], "description": "<p>Python</p>",
        "experienceRequirements": {"@type": "OccupationalExperienceRequirements", "monthsOfExperience": 36},
    }), first)
    assert job.experience_requirements == "36 tháng kinh nghiệm"
    assert job.employment_type == "FULL_TIME, CONTRACTOR"
    assert filter_jobs([job], load_config(), today=TODAY)[0].reason == Reason.EXPERIENCE
    assert parse_itviec_detail(script(POST | {"employmentType": "INTERN"})).employment_level is None


def test_salary_range_and_multiple_locations():
    job = parse_itviec_detail(script(POST | {
        "jobLocation": [{"address": {"addressLocality": "Da Nang"}}, {"address": "ha noi"}],
        "baseSalary": {"currency": "USD", "value": {"minValue": 500, "maxValue": 800, "unitText": "MONTH"}},
    }))
    assert job.location == "Đà Nẵng, Hà Nội" and job.salary == "500–800 USD MONTH"


def test_numeric_identifier_needs_full_posting_url_and_preserves_slug():
    base = Job('ITviec', 'demo-001', POST['title'], url='https://itviec.com/viec-lam-it/demo-001',
               estimated_posted_at=TODAY)
    post = POST | {'identifier': {'value': 42}, 'url': '/it-jobs/demo-001?lab_feature=x',
                   'datePosted': '2026-05-10', 'description': 'Python & SQL'}
    job = parse_itviec_detail(script([POST, post]), base)
    assert job.job_id == base.job_id and job.url == base.url and job.description == 'Python & SQL'
    assert job.posted_at == date(2026, 5, 10) and job.estimated_posted_at is None
    for bad in ({'url': None}, {'url': '/it-jobs/another-001'}, {'url': 'https://other.example/it-jobs/demo-001'},
                {'identifier': 'different-slug'}):
        with pytest.raises(ValueError):
            parse_itviec_detail(script(post | bad), base)
    canonical = f'<link rel="canonical" href="{base.url}">'
    assert parse_itviec_detail(canonical + script(post | {'url': None}), base).job_id == base.job_id
    with pytest.raises(ValueError):
        parse_itviec_detail(canonical + script(post | {'url': None, 'title': 'Other'}), base)
    with pytest.raises(ValueError):
        parse_itviec_detail(canonical.replace('demo-001', 'another-001') + script(post), base)
    with pytest.raises(ValueError, match='duy nhất'):
        parse_itviec_detail(script([post, post | {'identifier': 43}]), base)


def test_itviec_missing_url_matches_apply_action_or_canonical_normalized_title():
    base = Job('ITviec', 'demo-001', 'AI Engineer (AI Agent, LLM)',
               url='https://itviec.com/viec-lam-it/demo-001')
    canonical = '<link rel="canonical" href="https://itviec.com/viec-lam-it/demo-001">'
    no_id = {'@type': 'JobPosting', 'title': 'AI Engineer AI Agent, LLM',
             'datePosted': '2026-05-10', 'description': 'Xây dựng hệ thống AI Agent bằng Python và LLM.'}
    apply_action = {'@type': 'ApplyAction',
                    'target': 'https://itviec.com/job/demo-001/job_applications/new'}
    # Real ITviec shape: no url/identifier, parentheses stripped in title, ApplyAction carries exact slug.
    job = parse_itviec_detail(canonical + script(no_id | {'potentialAction': apply_action}), base)
    assert job.job_id == base.job_id and job.url == base.url and job.posted_at == date(2026, 5, 10)
    # Relative target, trailing slash, tracking query, and multiple postings on the same page.
    other = no_id | {'title': 'Other', 'potentialAction': {'@type': 'ApplyAction',
                     'target': '/job/another-002/job_applications/new'}}
    rel_action = {'@type': 'ApplyAction', 'target': '/job/demo-001/job_applications/new/?utm_source=x'}
    assert parse_itviec_detail(script([other, no_id | {'potentialAction': rel_action}]), base).job_id == base.job_id
    # Numeric identifier + ApplyAction without url still preserves slug.
    assert parse_itviec_detail(script(no_id | {'identifier': 42, 'potentialAction': apply_action}), base).job_id == base.job_id
    # Canonical fallback with punctuation-normalized title, /it-jobs/, trailing slash, tracking params.
    alt_canon = '<link rel="canonical" href="https://www.itviec.com/it-jobs/demo-001/?utm_source=x">'
    assert parse_itviec_detail(alt_canon + script(no_id), base).job_id == base.job_id
    # Reject conflicting/external ApplyAction, external canonical, unrelated title, or multi-posting without url.
    for html in (
        canonical + script(no_id | {'potentialAction': {'@type': 'ApplyAction',
                           'target': 'https://itviec.com/job/another-002/job_applications/new'}}),
        canonical + script(no_id | {'potentialAction': {'@type': 'ApplyAction',
                           'target': 'https://other.example/job/demo-001/job_applications/new'}}),
        canonical + script(no_id | {'identifier': 'different-slug', 'potentialAction': apply_action}),
        '<link rel="canonical" href="https://other.example/viec-lam-it/demo-001">' + script(no_id),
        canonical + script([no_id, no_id | {'title': 'Second'}]),
    ):
        with pytest.raises(PostingMismatch):
            parse_itviec_detail(html, base)


def test_posting_mismatch_diagnostic_is_minimal_and_safe(caplog):
    base = Job('ITviec', 'demo-001', 'AI Engineer (AI Agent, LLM)',
               url='https://itviec.com/viec-lam-it/demo-001')
    html = (
        '<link rel="canonical" href="https://itviec.com/viec-lam-it/another-002?token=secret123">'
        + script({'@type': 'JobPosting', 'title': 'Other Role',
                  'url': 'https://itviec.com/it-jobs/another-002?token=secret456',
                  'description': '<p>SECRET_JD_BODY_TEXT</p>'})
    )
    report = CollectionReport()
    with caplog.at_level('WARNING', logger='src.collectors.common'):
        decision = report.detail(base, html, load_config(), TODAY)
    assert decision.reason == Reason.REVIEW and decision.detail == 'URL/ID không khớp'
    assert report.counts['Mismatch'] == 1
    msg = '\n'.join(caplog.messages)
    for field in ('listing_id=demo-001', 'listing_path=/viec-lam-it/demo-001',
                  'jsonld_id=—', 'jsonld_path=/it-jobs/another-002 (?query)',
                  'canonical_path=/viec-lam-it/another-002 (?query)', 'postings=1', 'reason='):
        assert field in msg
    assert 'secret123' not in msg and 'secret456' not in msg and 'SECRET_JD_BODY_TEXT' not in msg


def test_unrelated_or_ambiguous_details():
    first = parse_itviec_search(SEARCH)[0]
    with pytest.raises(ValueError, match="không khớp"):
        parse_itviec_detail(script(POST), first)
    with pytest.raises(ValueError, match="duy nhất"):
        parse_itviec_detail(script(POST) + DETAIL)
    assert parse_itviec_detail(script(POST) + DETAIL, first).job_id == first.job_id
    with pytest.raises(ValueError, match="không khớp"):
        parse_itviec_detail(script({"@type": "JobPosting", "title": "Another job", "url": "/other"}), first)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://itviec.com.invalid/x", "//other.example/x",
                                 "https://itviec.com:8080/demo", "/path\ninvalid", "/%xy"])
def test_url_validation(url):
    with pytest.raises(ValueError, match="url"):
        parse_itviec_detail(script(POST | {"url": url}))


def test_no_script_execution_or_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Network access")

    monkeypatch.setattr(socket, "socket", forbidden)
    html = '<script src="https://invalid.example/js"></script><img src="/x">'
    description = '<style>bad</style><p>Yêu cầu:</p><ul><li>SQL &amp; ML</li></ul><iframe src="/x">bad</iframe>'
    job = parse_itviec_detail(html + script(POST | {"description": description}))
    assert job.description == "Yêu cầu:\n- SQL & ML"
    assert len(parse_itviec_search(html + SEARCH)) == 4


def test_cli_offline_flow(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "--itviec-html", str(FIXTURES / "itviec_search.html"),
                                     "--details-dir", str(DETAILS), "--as-of", TODAY.isoformat()])
    main()
    output = capsys.readouterr().out
    assert "Total jobs: 4" in output and "Passed filters: 1" in output
    assert "Wrong experience: 1" in output and "Need more information: 2" in output
    assert "- Python & SQL" not in output and "chưa có file JD" in output
    assert "Chi tiết khớp | JD: 16 từ" in output and "Thu thập: 5 | Trùng: 1" in output
    assert "Thiếu JD: 2" in output and "Đủ điều kiện chấm: 1" in output
