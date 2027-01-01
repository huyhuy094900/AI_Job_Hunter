"""HTTP có điều kiện và quy trình lọc chung cho các nguồn tuyển dụng."""

import logging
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

from src.filters import Decision, Reason, check_description, filter_jobs, has_description
from src.models import Job
from src.parsers.posting import PostingExpired, PostingMismatch, parse_detail, unique_jobs, validate_url


_AGENT = "JobSearchClient"
_MAX_BYTES = 2 * 1024 * 1024
_LOG = logging.getLogger(__name__)


class CollectionError(RuntimeError):
    """Safe to display: never includes a response body, URL or exception text from a service."""


def _retry_seconds(value: str) -> int:
    if value.isascii() and value.isdigit() and len(value) <= 10:
        return int(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo:
            return max(0, math.ceil(when.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    raise CollectionError("Retry-After không hợp lệ; dừng nguồn, không tự thử lại")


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
            raise CollectionError("Đã hết hạn mức request của lượt này")
        delay = self.next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.remaining -= 1
        self.connection.request("GET", target, headers={"User-Agent": _AGENT, "Accept": content_type})
        with self.connection.getresponse() as response:
            retry = response.getheader("Retry-After")
            if retry is not None:
                seconds = _retry_seconds(retry.strip())
                raise CollectionError(f"HTTP {response.status}: dừng nguồn, chờ ít nhất {seconds} giây trước khi thử lại")
            if response.status != 200:
                raise CollectionError(f"HTTP {response.status}: dừng nguồn, không chuyển hướng hay thử lại")
            if response.headers.get_content_type() != content_type:
                raise CollectionError("Sai kiểu nội dung HTTP")
            raw = response.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise CollectionError("Phản hồi HTTP vượt 2 MiB")
            if response.length:
                raise CollectionError("Phản hồi HTTP bị ngắt trước khi đủ Content-Length")
            self.next_request = time.monotonic() + self.interval
            return raw.decode("utf-8-sig")


def check_detail(job: Job, html: str, config: dict, today: date,
                 parse_detail_fn: Callable[[str, Job, date], Job] | None = None) -> Decision:
    if parse_detail_fn:
        job = parse_detail_fn(html, job, today)
    else:
        job = parse_detail(html, job.source, job, today=today)
    checked = filter_jobs([job], config, today=today)[0]
    return check_description(checked)


@dataclass
class CollectionReport:
    counts: Counter = field(default_factory=Counter)
    rejected: set[str] = field(default_factory=set)
    ready: list[Job] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    matched_details: set[str] = field(default_factory=set)
    on_decision: Callable[[Decision], None] | None = None

    def detail(self, job: Job, html: str, config: dict, today: date,
               parse_detail_fn: Callable[[str, Job, date], Job] | None = None) -> Decision:
        self.counts['Details'] += 1
        try:
            result = check_detail(job, html, config, today, parse_detail_fn=parse_detail_fn)
        except PostingExpired as exc:
            return Decision(job, Reason.OLD, str(exc))
        except PostingMismatch as exc:
            self.counts['Mismatch'] += 1
            if exc.diagnostic:
                _LOG.warning("PostingMismatch: %s", exc.diagnostic)
            return Decision(job, Reason.REVIEW, 'URL/ID không khớp')
        except ValueError:
            self.counts['Parser'] += 1
            return Decision(job, Reason.REVIEW, 'parser không đọc được JobPosting chi tiết')
        self.matched_details.add(job.job_id)
        return result

    def listings(self, jobs: list[Job]) -> list[Job]:
        self.counts['Collected'] += len(jobs)
        new = [j for j in unique_jobs(jobs) if j.job_id not in self.seen]
        self.counts['Duplicates'] += len(jobs) - len(new)
        self.seen.update(j.job_id for j in new)
        return new

    def record(self, result: Decision) -> None:
        if self.on_decision:
            self.on_decision(result)
        job, reason = result.job, result.reason
        if reason == Reason.PASSED:
            self.ready.append(job)
            self.counts['Ready'] += 1
            return
        self.rejected.add(job.job_id)
        if reason == Reason.REVIEW:
            self.counts['Missing Data'] += 1
            self.counts['Missing Date'] += job.posted_at is None
            self.counts['Missing JD'] += not has_description(job)
        else:
            self.counts['Filtered'] += 1
            self.counts[reason] += 1

    def diagnostics(self) -> str:
        c = self.counts
        return (f"Thu thập: {c['Collected']} | Trùng: {c['Duplicates']} | Sai địa điểm: {c[Reason.LOCATION]} | "
                f"Sai cấp độ/kinh nghiệm: {c[Reason.EXPERIENCE]} | Thiếu ngày: {c['Missing Date']} | "
                f"Thiếu JD: {c['Missing JD']} | Lệch URL/ID: {c['Mismatch']} | Lỗi parser JD: {c['Parser']} | "
                f"Đủ điều kiện chấm: {c['Ready']}")


def prepare_jobs(jobs: list[Job], config: dict, today: date, history, report: CollectionReport,
                 client: Client | None = None,
                 parse_detail_fn: Callable[[str, Job, date], Job] | None = None) -> list[Job]:
    """Search cards need a verified detail page. Offline fixtures already contain JDs."""
    stats = report.counts
    for decision in filter_jobs(report.listings(jobs), config, today=today):
        job = decision.job
        if decision.reason not in (Reason.PASSED, Reason.REVIEW):
            report.record(decision)
            continue
        if job.posted_at and (today - job.posted_at).days > config['max_age_days']:
            report.record(Decision(job, Reason.OLD))
            continue
        try:
            previous = history(job.job_id) if history else None
        except (OSError, RuntimeError, ValueError):
            raise CollectionError('Database: không đọc được lịch sử Supabase. Kiểm tra kết nối và quyền SELECT.') from None
        if previous and (previous.get('user_status') or previous.get('notified_at') or previous.get('scored_at')):
            stats['History'] += 1
            continue
        if client is None:
            report.record(check_description(decision))
            continue
        if not job.url or not job.url.startswith(client.prefix):
            stats['Mismatch'] += bool(job.url)
            report.record(Decision(job, Reason.REVIEW, 'URL ngoài phạm vi chi tiết đã duyệt'))
            continue
        report.record(report.detail(job, client.html(job.url), config, today, parse_detail_fn=parse_detail_fn))
    return report.ready


def collection_hint(exc: Exception) -> str:
    if isinstance(exc, CollectionError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return 'HTTP: robots.txt, trang lỗi hoặc kiểm soát truy cập; dừng nguồn'
    if isinstance(exc, TimeoutError):
        return 'HTTP: hết thời gian chờ (timeout)'
    if isinstance(exc, (OSError, HTTPException, UnicodeError)):
        return 'HTTP: lỗi kết nối hoặc phản hồi không hợp lệ'
    if isinstance(exc, ValueError):
        return 'Parser: không đọc được cấu trúc HTML danh sách'
    return 'Lỗi thu thập, chưa xác định được kết quả'


def collect(config: dict, source: str, parse_search: Callable[[str], list[Job]], *,
            today: date | None, history: Callable[[str], dict | None] | None,
            report: CollectionReport | None = None,
            parse_detail_fn: Callable[[str, Job, date], Job] | None = None) -> list[Job]:
    """Finish each keyword before the next request can stop this source."""
    today = today or date.today()
    report = report or CollectionReport()
    try:
        client = Client(source, config.get(source.casefold()))
    except ValueError as exc:
        raise CollectionError(f'Cấu hình: {exc}') from None
    completed_keyword = False
    missing_urls = []
    try:
        client.check_robots()
        for keyword in dict.fromkeys(k.strip() for k in config["search_keywords"]):
            term = "-".join(keyword.lower().split()) if source == "ITviec" else keyword
            url = client.template.replace("{keyword}", quote(term, safe=""))
            html = client.html(url)
            jobs = parse_search(html)
            # A later keyword may supply the missing URL. Defer only cards that cannot be fetched.
            missing_urls.extend(job for job in jobs if not job.url)
            prepare_jobs([job for job in jobs if job.url], config, today, history, report, client,
                         parse_detail_fn=parse_detail_fn)
            completed_keyword = True
    except (OSError, HTTPException, ValueError, RuntimeError, OverflowError) as exc:
        hint = collection_hint(exc)
        if not report.ready and not completed_keyword:
            raise CollectionError(hint) from None
        report.counts['Partial'] += 1
        warnings.warn(f"Dừng {source}: {hint}. Kết quả chưa đầy đủ.", stacklevel=2)
    finally:
        client.connection.close()
    for job in report.listings(missing_urls):
        report.record(Decision(job, Reason.REVIEW, 'thiếu URL công việc'))
    return report.ready
