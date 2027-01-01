import json
import sys
from datetime import date, datetime, timezone
from http.client import HTTPResponse
from io import BytesIO
from unittest.mock import Mock

import pytest

import main
from src.collectors.common import CollectionReport
from src.collectors.itviec import search_itviec
from src.collectors.topdev import search_topdev
from src.filters import load_config
from src.models import Job
from src.parsers.itviec import parse_itviec_search
from src.parsers.topdev import parse_topdev_detail, parse_topdev_search


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def deny(*args, **kwargs):
        pytest.fail("Không được truy cập mạng")
    monkeypatch.setattr("socket.getaddrinfo", deny)
    monkeypatch.setattr("socket.socket.connect", deny)


def posting(number, title="AI Intern", city="Hà Nội"):
    return {
        "id": number, "job_category_id": 7, "title": title,
        "detail_url": f"https://topdev.vn/jobs/{number}", "company": {"display_name": "Mây"},
        "published": {"date": "18-09-2026"}, "addresses": {"address_region_array": [city]},
        "salary": {"value": "5 triệu", "is_negotiable": False},
    }


def results(*rows):
    sidebar = {"jobs": [{"id": 99, "title": "AI Intern"}]}
    payload = "3:" + json.dumps({"sidebar": sidebar, "jobs": rows}, separators=(",", ":"))
    cut = payload.rindex('"jobs"') + 3
    return "".join(f"<script>self.__next_f.push([1,{json.dumps(chunk)}])</script>"
                   for chunk in (payload[:cut], payload[cut:]))


def test_topdev_chunked_results_ignore_sidebar():
    row = posting(42, 'AI Intern [NLP] – xử lý ký tự "]"')
    row["addresses"] = {"collection_addresses": [{"province": {"value": "Hà Nội"}}]}
    job, = parse_topdev_search(results(row))
    assert job.job_id == "topdev:42" and job.url == "https://topdev.vn/jobs/42"
    assert (job.title, job.company, job.salary) == (row["title"], "Mây", "5 triệu")
    assert job.location == "Hà Nội" and job.posted_at == date(2026, 9, 18)


def test_topdev_empty_unknown_and_challenge():
    assert parse_topdev_search(results()) == []
    with pytest.raises(ValueError):
        parse_topdev_search("<main>AI Intern</main>")
    with pytest.raises(PermissionError):
        parse_topdev_search("<title>Just a moment...</title>" + results(posting(1)))


def test_collect_all_without_approval(monkeypatch, capsys):
    config = load_config()
    for key in ("itviec", "glints", "careerlink", "jobsgo"):
        config[key] = config[key] | {"access_approved": False}
    monkeypatch.setattr(main, "load_config", lambda: config)
    monkeypatch.setattr(sys, "argv", ["main.py", "collect", "--source", "all"])
    assert main.main() == 1
    lines = "\n".join(capsys.readouterr()).splitlines()
    for name in ("ITviec", "Glints", "CareerLink", "JobsGO"):
        assert any(name in line and "chưa xác nhận quyền" in line.lower() for line in lines)


def test_topdev_filters_and_deduplicates_before_detail(monkeypatch):
    config = load_config()
    config["search_keywords"] = ["AI", "NLP"]
    config["topdev"] = {
        "access_approved": True, "search_url_template": "https://topdev.vn/jobs/search?keyword={keyword}",
        "detail_url_prefix": "https://topdev.vn/jobs/", "max_requests": 10, "min_interval_seconds": 1,
    }
    calls = []
    jd = "Dùng Python để huấn luyện mô hình phân loại ảnh."

    def fake(self, target, content_type):
        calls.append(target)
        if target == "/robots.txt":
            return "User-agent: *\nAllow: /\n"
        if target.startswith("/jobs/search?"):
            first = posting(1)
            if target.endswith('=AI'):
                first.pop('detail_url')
            return results(first, posting(2), posting(3, "Backend Intern"),
                           posting(4, city="Đà Nẵng"), posting(5, "Senior AI Engineer"),
                           posting(6) | {'detail_url': None})
        number = target.rsplit("/", 1)[1]
        data = {"@type": "JobPosting", "identifier": number, "title": "AI Intern",
                "description": jd.removeprefix("Dùng ") if number == "2" else jd}
        return f'<script type="application/ld+json">{json.dumps(data)}</script>'

    monkeypatch.setattr("src.collectors.common.Client._get", fake)
    report = CollectionReport()
    job, = search_topdev(config, today=date(2026, 9, 20), report=report)
    assert calls == ["/robots.txt", "/jobs/search?keyword=AI", "/jobs/2", "/jobs/search?keyword=NLP", "/jobs/1"]
    assert report.counts['Collected'] == 12 and report.counts['Duplicates'] == 6 and not report.counts['Partial']
    assert report.counts['Wrong location'] == report.counts['Wrong experience'] == 1
    assert report.counts['Missing Data'] == report.counts['Missing JD'] == 2
    assert 'topdev:6' in report.rejected and 'topdev:1' not in report.rejected
    assert isinstance(job, Job) and job.job_id == "topdev:1"
    assert job.title == "AI Intern" and job.location == "Hà Nội" and job.description == jd


def test_itviec_cards_and_detail_validation(monkeypatch):
    card = """<article data-search--job-selection-job-slug-value='ai-1'>
        <h3 data-search--job-selection-target='jobTitle'><a href='https://itviec.com/viec-lam-it/ai-1?lab_feature=x'>AI Engineer</a></h3>
        <a href='/nha-tuyen-dung/demo'><img></a><a href='/nha-tuyen-dung/demo'>Mây &amp; Lá</a>
        <svg><use xlink:href='#map-pin'></use></svg><span title='Ha Noi'>HN</span>
        <span>Posted 2 days ago</span>Hạn ứng tuyển: <time datetime="2026-09-19">19/9</time></article>"""
    listing, = parse_itviec_search(card)
    assert listing.job_id == "itviec:ai-1" and listing.posted_at is None
    assert listing.company == "Mây & Lá" and listing.location == "Hà Nội"
    assert listing.url == 'https://itviec.com/viec-lam-it/ai-1' and listing.estimated_posted_at is None
    fetched = datetime(2026, 9, 19, 19, tzinfo=timezone.utc)  # 02:00 ngày 20 tại Hà Nội
    for label, day in [('Posted 2 days ago', 18), ('14 hours ago', 19), ('Đăng\n21 giờ trước', 19)]:
        job, = parse_itviec_search(card.replace('Posted 2 days ago', label), collected_at=fetched)
        assert job.posted_at is None and job.estimated_posted_at == date(2026, 9, day)
    config = load_config()
    config["itviec"]["access_approved"] = True
    config["search_keywords"] = ["Machine Learning"]
    calls = []

    def fake(self, target, content_type):
        calls.append(target)
        if target == "/robots.txt":
            return "User-agent: *\nAllow: /"
        if target == "/viec-lam-it/machine-learning":
            return "".join(card.replace("ai-1", f"ai-{n}") for n in range(1, 6))
        post = {"@type": "JobPosting", "url": target, "experienceRequirements": "Fresher",
                "datePosted": "2026-09-18", "description": "Phát triển và kiểm thử mô hình ngôn ngữ tiếng Việt."}
        if target.endswith("2"):
            post["description"] += " Yêu cầu 2 năm kinh nghiệm."
        if target.endswith("3"):
            del post["description"]
        if target.endswith("4"):
            del post["datePosted"]
        return f'<script type="application/ld+json">{json.dumps(post)}</script>'

    monkeypatch.setattr("src.collectors.common.Client._get", fake)
    report = CollectionReport()
    job, = search_itviec(config, today=date(2026, 9, 20), report=report,
                         history={"itviec:ai-5": {"user_status": "saved"}}.get)
    assert report.counts['Missing Date'] == report.counts['Missing JD'] == 1
    assert job.job_id == listing.job_id and job.employment_level == "Fresher"
    assert job.posted_at == date(2026, 9, 18) and job.estimated_posted_at is None
    assert '/viec-lam-it/ai-5' not in calls


def test_failure_does_not_stop_other_source(monkeypatch, capsys):
    config = load_config()
    for key in ("itviec", "glints", "careerlink", "jobsgo"):
        config[key] = config[key] | {"access_approved": True}
    monkeypatch.setattr(main, "load_config", lambda: config)
    monkeypatch.setattr(sys, "argv", ["main.py", "collect", "--source", "all"])

    def fail(self, target, content_type):
        raise TimeoutError("timeout")

    monkeypatch.setattr("src.collectors.common.Client._get", fail)
    monkeypatch.setattr(main, "search_glints", lambda config, today, report: [])
    assert main.main() == 0
    out, err = capsys.readouterr()
    assert "ITviec" in err and "timeout" in err
    assert "Glints: 0 tin" in out and "ITviec: 0 tin" not in out


def test_detail_must_match_listing_url():
    job, = parse_topdev_search(results(posting(42)))
    post = {"@type": "JobPosting", "identifier": 42, "url": "/jobs/99"}
    with pytest.raises(ValueError, match="không khớp"):
        parse_topdev_detail(f'<script type="application/ld+json">{json.dumps(post)}</script>', job)


@pytest.mark.parametrize(('status', 'hint'), [
    (b'200 OK', 'Content-Length'), (b'403 Forbidden', 'HTTP 403'),
    (b'429 Too Many Requests\r\nRetry-After: 60', 'HTTP 429.*60 giây'),
])
def test_incomplete_robots_stops_before_search(monkeypatch, status, hint):
    config = load_config()
    config["itviec"]["access_approved"] = True
    sock = Mock()
    sock.makefile.return_value = BytesIO(b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain\r\n"
                                       b"Content-Length: 80\r\n\r\nUser-agent: *\nAllow: /\n")
    response = HTTPResponse(sock)
    response.begin()
    conn = Mock()
    conn.getresponse.return_value = response
    monkeypatch.setattr("src.collectors.common.HTTPSConnection", lambda *args, **kwargs: conn)
    with pytest.raises(RuntimeError, match=hint):
        search_itviec(config)
    assert conn.request.call_count == 1


def test_probe_topcv_single_request_200_and_403(monkeypatch, capsys):
    calls = []

    def make_fake(search_resp):
        def fake_get(conn, target, accept):
            calls.append(target)
            if target == "/robots.txt":
                return (200, "OK", "text/plain; charset=utf-8", b"User-agent: *\nDisallow: /private/\n", False, None)
            return search_resp
        return fake_get

    monkeypatch.setattr(main.time, "sleep", lambda _: None)
    monkeypatch.setattr(main, "HTTPSConnection", lambda *a, **k: Mock())
    cfg = load_config() | {"topcv": {
        "access_approved": False, "search_url_template": "https://www.topcv.vn/tim-viec-lam-{keyword}",
        "detail_url_prefix": None, "max_requests": 4, "min_interval_seconds": 5,
    }}
    monkeypatch.setattr(main, "load_config", lambda: cfg)
    monkeypatch.setattr(sys, "argv", ["main.py", "probe", "--source", "topcv"])

    ok_html = (b"<title>AI Jobs</title><a href='https://www.topcv.vn/viec-lam/ai-intern/123.html'>AI</a>"
               b"<p>SECRET_PAGE_BODY</p>")
    monkeypatch.setattr(main, "_probe_get", make_fake((200, "OK", "text/html; charset=UTF-8", ok_html, False, None)))
    assert main.main() == 0
    out = capsys.readouterr().out
    assert calls == ["/robots.txt", "/tim-viec-lam-ai"]
    assert "HTTP: 200 OK" in out and "Title: AI Jobs" in out and "Cấu trúc danh sách việc làm: CÓ" in out
    assert "SECRET_PAGE_BODY" not in out

    calls.clear()
    cf_html = b"<title>Just a moment...</title><p>SECRET_CF_BODY</p>"
    monkeypatch.setattr(main, "_probe_get", make_fake((403, "Forbidden", "text/html; charset=UTF-8", cf_html, False, "challenge")))
    assert main.main() == 1
    out = capsys.readouterr().out
    assert calls == ["/robots.txt", "/tim-viec-lam-ai"]
    assert "HTTP: 403 Forbidden" in out and "Title: Just a moment..." in out and "BỊ CHẶN" in out
    assert "SECRET_CF_BODY" not in out
