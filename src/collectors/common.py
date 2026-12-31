"""HTTP có điều kiện và quy trình lọc chung cho ITviec, TopDev."""

import math
import time
import warnings
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote, urlsplit
from urllib.robotparser import RobotFileParser

from src.filters import Decision, Reason, check_description, filter_jobs
from src.models import Job
from src.parsers.posting import parse_detail, validate_url


_AGENT = "JobSearchClient"
_MAX_BYTES = 2 * 1024 * 1024


def _retry_seconds(value: str) -> int:
    if value.isascii() and value.isdigit() and len(value) <= 10:
        return int(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo:
            return max(0, math.ceil(when.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    raise ConnectionError("Retry-After không hợp lệ; dừng nguồn, không tự thử lại")


class Client:
    """Một kết nối HTTPS cho mỗi lượt tìm, chỉ GET trên host đã duyệt."""

    def __init__(self, source: str, options: dict | None):
        if not isinstance(options, dict) or options.get("access_approved") is not True:
            raise ValueError("đang tắt: chưa xác nhận quyền thu thập tự động")
        self.source = source
        template = options.get("search_url_template")
        prefix = options.get("detail_url_prefix")
        if not isinstance(template, str) or template.count("{keyword}") != 1 or not isinstance(prefix, str):
            raise ValueError("Cần URL tìm kiếm có {keyword} và tiền tố URL chi tiết đã xác minh")
        validate_url(template, source)
        validate_url(prefix, source)
        search, detail = urlsplit(template), urlsplit(prefix)
        if (search.hostname != detail.hostname or search.fragment or detail.fragment or detail.query
                or not prefix.endswith("/") or "{" in prefix or "{" in template.replace("{keyword}", "")):
            raise ValueError("URL danh sách và thư mục chi tiết phải cùng host và không chứa fragment")
        self.remaining = options.get("max_requests")
        self.interval = options.get("min_interval_seconds")
        if type(self.remaining) is not int or not 1 <= self.remaining <= 50:
            raise ValueError("max_requests phải là số nguyên từ 1 đến 50")
        if type(self.interval) is not int or self.interval < 1:
            raise ValueError("min_interval_seconds phải là số nguyên dương")
        self.template = template
        self.prefix = prefix
        self.connection = HTTPSConnection(search.hostname, timeout=10)
        self.next_request = 0.0
        self.robots = RobotFileParser()

    def check_robots(self):
        text = self._get("/robots.txt", "text/plain")
        self.robots.parse(text.splitlines())
        if not self.robots.default_entry and not self.robots.entries:
            raise PermissionError("Không đọc được quy tắc robots.txt")
        rate = self.robots.request_rate(_AGENT)
        self.interval = max(self.interval, self.robots.crawl_delay(_AGENT) or 0,
                            rate.seconds / max(1, rate.requests) if rate else 0)
        self.next_request = time.monotonic() + self.interval

    def html(self, url: str) -> str:
        validate_url(url, self.source)
        parts = urlsplit(url)
        if parts.hostname != self.connection.host or not self.robots.can_fetch(_AGENT, url):
            raise PermissionError("Ngoài host hoặc phạm vi robots.txt cho phép")
        return self._get(parts.path + ("?" + parts.query if parts.query else ""), "text/html")

    def _get(self, target: str, content_type: str) -> str:
        if not self.remaining:
            raise ConnectionError("Đã hết hạn mức request của lượt này")
        delay = self.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.remaining -= 1
        self.connection.request("GET", target, headers={"User-Agent": _AGENT, "Accept": content_type})
        with self.connection.getresponse() as response:
            retry = response.getheader("Retry-After")
            if retry is not None:
                seconds = _retry_seconds(retry.strip())
                raise ConnectionError(f"HTTP {response.status}: dừng nguồn, chờ ít nhất {seconds} giây trước khi thử lại")
            if response.status != 200:
                raise ConnectionError(f"HTTP {response.status}: dừng nguồn, không chuyển hướng hay thử lại")
            if response.headers.get_content_type() != content_type:
                raise ValueError("Sai kiểu nội dung HTTP")
            raw = response.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise ValueError("Phản hồi vượt 2 MiB")
            if response.length:
                raise ConnectionError("Phản hồi HTTP bị ngắt trước khi đủ Content-Length")
            self.next_request = time.monotonic() + self.interval
            return raw.decode("utf-8-sig")


def check_detail(job: Job, html: str, config: dict, today: date) -> Decision:
    job = parse_detail(html, job.source, job)
    checked = filter_jobs([job], config, today=today)[0]
    return check_description(checked)


@dataclass
class CollectionReport:
    counts: Counter = field(default_factory=Counter)
    rejected: set[str] = field(default_factory=set)


def prepare_jobs(jobs: list[Job], config: dict, today: date, history, report: CollectionReport,
                 client: Client | None = None) -> list[Job]:
    """Search cards need a verified detail page. Offline fixtures already contain JDs."""
    stats = report.counts
    stats['Collected'] += len(jobs)
    unique = {}
    for job in jobs:
        if job.job_id not in unique or not unique[job.job_id].url:
            unique[job.job_id] = job
    stats['Duplicates'] += len(jobs) - len(unique)
    ready = []
    for decision in filter_jobs(list(unique.values()), config, today=today):
        job = decision.job
        if (decision.reason not in (Reason.PASSED, Reason.REVIEW)
                or job.posted_at and (today - job.posted_at).days > config['max_age_days']):
            stats['Filtered'] += 1
            report.rejected.add(job.job_id)
            continue
        previous = history(job.job_id) if history else None
        if previous and (previous.get('user_status') or previous.get('notified_at') or previous.get('scored_at')):
            stats['History'] += 1
            continue
        if client is None:
            result = check_description(decision)
        else:
            if not job.url or not job.url.startswith(client.prefix):
                stats['Missing Data'] += 1
                report.rejected.add(job.job_id)
                continue
            try:
                html = client.html(job.url)
                stats['Details'] += 1
                try:
                    result = check_detail(job, html, config, today)
                except ValueError:
                    stats['Missing Data'] += 1
                    report.rejected.add(job.job_id)
                    continue
            except (OSError, HTTPException, ValueError, RuntimeError, OverflowError) as exc:
                if not ready:
                    raise
                stats['Partial'] += 1
                warnings.warn(f"Dừng {client.source}: {exc}. Kết quả chưa đầy đủ.", stacklevel=2)
                break
        if result.reason == Reason.PASSED:
            ready.append(result.job)
        else:
            stats['Missing Data' if result.reason == Reason.REVIEW else 'Filtered'] += 1
            report.rejected.add(job.job_id)
    return ready


def collect(config: dict, source: str, parse_search: Callable[[str], list[Job]], *,
            today: date | None, history: Callable[[str], dict | None] | None,
            report: CollectionReport | None = None) -> list[Job]:
    """One page per keyword. Optional history accepts database.get_job, never opens the DB by default."""
    today = today or date.today()
    client = Client(source, config.get(source.casefold()))
    try:
        client.check_robots()
        jobs = []
        for keyword in dict.fromkeys(k.strip() for k in config["search_keywords"]):
            term = "-".join(keyword.lower().split()) if source == "ITviec" else keyword
            url = client.template.replace("{keyword}", quote(term, safe=""))
            jobs.extend(parse_search(client.html(url)))
        return prepare_jobs(jobs, config, today, history, report or CollectionReport(), client)
    except (OSError, HTTPException, ValueError, RuntimeError, OverflowError) as exc:
        raise RuntimeError(f"dừng thu thập: {exc}") from exc
    finally:
        client.connection.close()
