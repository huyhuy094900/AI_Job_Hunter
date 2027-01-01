import argparse
import re
import sys
import time
from collections import Counter
from datetime import date, datetime
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from src.collectors.careerlink import search_careerlink
from src.collectors.common import CollectionReport, _AGENT, _MAX_BYTES, collection_hint
from src.collectors.glints import search_glints
from src.collectors.itviec import load_itviec_jobs, search_itviec
from src.collectors.jobsgo import search_jobsgo
from src.collectors.topdev import search_topdev
from src.filters import Decision, Reason, check_description, filter_jobs, load_config
from src.models import load_jobs
from src.parsers.itviec import VIETNAM, parse_itviec_search
from src.parsers.posting import _json_postings, _microdata, document


ROOT = Path(__file__).resolve().parent
MOCK_JOBS = ROOT / "tests" / "fixtures" / "mock_jobs.json"


def _local(path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError("Cần đường dẫn trong workspace")
    return path


def _with_details(decision: Decision, directory: Path, config: dict, today: date, report: CollectionReport) -> Decision:
    if decision.reason not in (Reason.PASSED, Reason.REVIEW):
        return decision
    job = decision.job
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job.source_job_id):
        return Decision(job, Reason.REVIEW, "mã không phù hợp với tên file JD")
    path = directory / f"{job.source_job_id}.html"
    if not path.is_file() or path.is_symlink():
        return Decision(job, Reason.REVIEW, "chưa có file JD")
    try:
        return report.detail(job, path.read_text(encoding="utf-8-sig"), config, today)
    except PermissionError:
        return Decision(job, Reason.REVIEW, 'trang lỗi hoặc bị từ chối truy cập')
    except (OSError, UnicodeError):
        return Decision(job, Reason.REVIEW, 'không đọc được file JD UTF-8')


def _print_itviec(decision: Decision, label: str = '') -> None:
    job = decision.job
    url = urlsplit(job.url)._replace(query='', fragment='').geturl() if job.url else '—'
    posted = str(job.posted_at) if job.posted_at else '—'
    if job.estimated_posted_at and not job.posted_at:
        posted = f'{job.estimated_posted_at} (ước tính)'
    reason = 'Giữ: đạt bộ lọc và đủ JD' if decision.reason == Reason.PASSED else str(decision.reason)
    if decision.detail:
        reason += f': {decision.detail}'
    print(f"{job.job_id} | {job.title} | {job.company or '—'} | {job.location or '—'} | {url} | "
          f"{label}JD: {len((job.description or '').split())} từ | Ngày đăng: {posted} | {reason}")


_PROBE_DOMAINS = {
    "itviec": "itviec.com",
    "topdev": "topdev.vn",
    "topcv": "topcv.vn",
    "glints": "glints.com",
    "careerlink": "careerlink.vn",
    "jobsgo": "jobsgo.vn",
}


def _probe_get(conn: HTTPSConnection, target: str, accept: str) -> tuple[int, str, str, bytes, bool, str | None]:
    conn.request("GET", target, headers={"User-Agent": _AGENT, "Accept": accept})
    with conn.getresponse() as resp:
        raw = resp.read(_MAX_BYTES + 1)
        truncated = len(raw) > _MAX_BYTES
        return (resp.status, resp.reason or "", resp.getheader("Content-Type") or "—",
                raw[:_MAX_BYTES], truncated, resp.getheader("cf-mitigated"))


def _probe(source: str, config: dict) -> int:
    options = config.get(source)
    domain = _PROBE_DOMAINS[source]
    if not isinstance(options, dict):
        print(f"{source}: thiếu cấu hình trong config.yaml", file=sys.stderr)
        return 1
    template = options.get("search_url_template")
    interval = options.get("min_interval_seconds", 5)
    if not isinstance(template, str) or template.count("{keyword}") != 1:
        print(f"{source}: search_url_template không hợp lệ", file=sys.stderr)
        return 1
    parts = urlsplit(template)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or host not in (domain, "www." + domain) or parts.fragment:
        print(f"{source}: URL ngoài domain hợp lệ ({domain})", file=sys.stderr)
        return 1
    if type(interval) is not int or interval < 1:
        print(f"{source}: min_interval_seconds phải là số nguyên dương", file=sys.stderr)
        return 1
    term = "ai" if source in ("itviec", "topcv") else "AI"
    search_url = template.replace("{keyword}", quote(term, safe=""))
    search_parts = urlsplit(search_url)
    target = search_parts.path + ("?" + search_parts.query if search_parts.query else "")
    conn = HTTPSConnection(host, timeout=10)
    try:
        r_status, r_reason, r_ct, r_raw, _, r_cf = _probe_get(conn, "/robots.txt", "text/plain")
        if r_status != 200 or r_cf or r_ct.split(";")[0].strip().lower() != "text/plain":
            print(f"robots.txt: HTTP {r_status} {r_reason} | Content-Type: {r_ct} | Dừng: không đọc được robots.txt")
            return 1
        robots = RobotFileParser()
        robots.parse(r_raw.decode("utf-8-sig", "replace").splitlines())
        if not robots.default_entry and not robots.entries:
            print("robots.txt: không có quy tắc hợp lệ — dừng.")
            return 1
        if not robots.can_fetch(_AGENT, search_url):
            print(f"robots.txt: không cho phép truy cập {search_parts.path} — dừng.")
            return 1
        rate = robots.request_rate(_AGENT)
        wait = max(interval, robots.crawl_delay(_AGENT) or 0,
                   rate.seconds / max(1, rate.requests) if rate else 0)
        time.sleep(wait)
        status, reason, ct, raw, truncated, cf_mitigated = _probe_get(conn, target, "text/html")
    except TimeoutError:
        print(f"{source}: HTTP timeout — dừng.", file=sys.stderr)
        return 1
    except (OSError, HTTPException) as exc:
        print(f"{source}: lỗi kết nối ({type(exc).__name__}) — dừng.", file=sys.stderr)
        return 1
    finally:
        conn.close()

    size = f">{_MAX_BYTES} bytes (cắt tại 2 MiB)" if truncated else f"{len(raw)} bytes"
    html = raw.decode("utf-8-sig", "replace")
    soup = BeautifulSoup(html, "html.parser")
    title_tag = soup.find("title")
    title_text = " ".join(title_tag.get_text(" ", strip=True).split())[:120] if title_tag else "—"
    title_text = "".join(ch if ch.isprintable() else " " for ch in title_text).strip() or "—"
    print(f"Nguồn: {source} | HTTP: {status} {reason} | Content-Type: {ct} | Kích thước: {size}")
    print(f"Title: {title_text}")

    if status != 200 or cf_mitigated:
        note = "challenge Cloudflare / kiểm soát truy cập" if (status == 403 or cf_mitigated) else f"HTTP {status}"
        print(f"Kết quả: BỊ CHẶN hoặc lỗi ({note}) — dừng, không thử lại.")
        return 1
    if ct.split(";")[0].strip().lower() != "text/html":
        print("Kết quả: Sai Content-Type (không phải text/html) — không nhận diện được danh sách.")
        return 1
    try:
        page = document(html)
    except PermissionError:
        print("Kết quả: Phát hiện trang challenge / kiểm soát truy cập — dừng, không thử lại.")
        return 1
    jsonld_n = len(list(_json_postings(page)))
    micro_n = len(list(_microdata(page)))
    link_paths = set()
    for a in page.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith("/") and not href.startswith("//"):
            href = f"https://{host}{href}"
        lp = urlsplit(href)
        if lp.scheme != "https" or (lp.hostname or "").lower() not in (domain, "www." + domain):
            continue
        p = lp.path.rstrip("/")
        if p and p != search_parts.path.rstrip("/") and re.search(
            r"^/(?:viec-lam|it-jobs|viec-lam-it|jobs)/[^/]+", p
        ):
            link_paths.add(p)
    found = bool(jsonld_n or micro_n or link_paths)
    verdict = "CÓ" if found else "KHÔNG"
    print(f"Cấu trúc danh sách việc làm: {verdict} "
          f"(JSON-LD JobPosting: {jsonld_n}, microdata: {micro_n}, liên kết tin: {len(link_paths)})")
    return 0 if found else 1


def _collect(source: str, config: dict, today: date) -> int:
    completed = False
    active = (
        ("ITviec", search_itviec),
        ("Glints", search_glints),
        ("CareerLink", search_careerlink),
        ("JobsGO", search_jobsgo),
    )
    selected = (("TopDev", search_topdev),) if source == "topdev" else active
    for name, search in selected:
        if source not in ("all", name.casefold()):
            continue
        report = CollectionReport(on_decision=_print_itviec)
        try:
            jobs = search(config, today=today, report=report)
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"{name}: {collection_hint(exc)}", file=sys.stderr)
            if report.counts['Collected']:
                print(report.diagnostics())
            continue
        completed = True
        status = 'partial — chưa đầy đủ' if report.counts['Partial'] else 'hoàn tất'
        print(f"{name}: {len(jobs)} tin đủ dữ liệu để so khớp | {status} | {report.diagnostics()}")
    return 0 if completed else 1


def main():
    parser = argparse.ArgumentParser(description="Tạo hồ sơ, thu thập và lọc tin tuyển dụng.")
    commands = parser.add_subparsers(dest="command")
    bot_cmd = commands.add_parser("bot", help="Chạy bot Telegram cá nhân bằng polling")
    bot_cmd.add_argument("--schedule", action="store_true",
                         help="Bật lịch tìm việc tự động mỗi 72 giờ (cần --confirm-services)")
    bot_cmd.add_argument("--confirm-services", action="store_true",
                         help="Cho phép /search và scheduler gọi nguồn đã duyệt, Gemini và Supabase")
    bot_cmd.add_argument("--limit", type=int, default=None,
                         help="Ghi đè giới hạn số tin chấm mới mỗi lượt tự động/thủ công")
    run = commands.add_parser("run", help="Tìm, đánh giá và lưu tin, không gửi Telegram")
    run.add_argument("--limit", type=int, default=30, help="Số tin chấm mới tối đa (mặc định 30)")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="Chạy hoàn toàn ngoại tuyến với dữ liệu giả")
    mode.add_argument("--confirm-services", action="store_true",
                      help="Cho phép truy cập nguồn đã duyệt, Supabase và gửi hồ sơ/JD tới Gemini")
    collect = commands.add_parser("collect", help="Thu thập từ nguồn đã được phép")
    collect.add_argument("--source", choices=("itviec", "glints", "careerlink", "jobsgo", "topdev", "all"), default="all")
    collect.add_argument("--keyword", help="Chỉ kiểm tra một từ khóa có trong search_keywords")
    probe = commands.add_parser("probe", help="Kiểm tra nhanh một nguồn (1 robots.txt + 1 tìm kiếm AI)")
    probe.add_argument("--source", choices=tuple(_PROBE_DOMAINS), required=True)
    profile = commands.add_parser("profile", help="Gửi PDF cho Gemini để tạo data/profile.json")
    profile.add_argument("--resume", type=Path, required=True, help="PDF trong workspace sẽ được gửi tới Google")
    parser.add_argument("--as-of", type=date.fromisoformat,
                        metavar="YYYY-MM-DD", help="Ngày đối chiếu, mặc định là hôm nay")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--itviec-file", type=Path, metavar="FILE.json", help="Nhập JSON ITviec")
    inputs.add_argument("--itviec-html", type=Path, metavar="FILE.html", help="Đọc HTML danh sách ITviec")
    parser.add_argument("--details-dir", type=Path, help="Thư mục JD ngoại tuyến: <source_job_id>.html")
    args = parser.parse_args()
    if args.details_dir and not args.itviec_html:
        parser.error("--details-dir cần --itviec-html")
    if args.command and (args.itviec_html or args.itviec_file):
        parser.error(f"{args.command} không dùng chung với đầu vào ngoại tuyến")
    if args.command == "bot":
        try:
            from src.bot.handlers import run_bot
            run_bot(schedule=args.schedule, confirm_services=args.confirm_services, limit=args.limit)
        except ImportError:
            raise SystemExit("Thiếu thư viện. Cài đặt từ requirements.txt.") from None
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from None
        return 0
    if args.command == "profile":
        try:
            from src.ai.resume_parser import parse_resume

            parse_resume(args.resume)
        except ImportError:
            raise SystemExit("Không tải được thư viện Gemini/PDF. Kiểm tra requirements.txt.") from None
        except OSError:
            raise SystemExit("Không thể đọc CV hoặc lưu hồ sơ. Kiểm tra quyền và dung lượng đĩa.") from None
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(f"Chưa tạo hồ sơ: {exc}") from None
        print("Đã lưu data/profile.json. Hãy đối chiếu với CV trước khi sử dụng.")
        return 0
    try:
        config = load_config()
        if args.command == "run":
            import os
            import secrets
            from src import database, scheduler as sched
            from src.pipeline import METRICS, run_pipeline, save_summary

            lock_owner = None
            if not args.mock and args.confirm_services:
                candidate = f"cli:{os.getpid()}:{secrets.token_hex(4)}"
                try:
                    acquired = database.acquire_pipeline_lock(candidate, now=sched.utc_now())
                except RuntimeError as exc:
                    if "42P01" in str(exc) or "3F000" in str(exc):
                        print("Cảnh báo: chưa có bảng job_hunter.scheduler_state; hãy chạy sql/migrations/002_scheduler_state.sql.",
                              file=sys.stderr)
                        acquired = None
                    else:
                        raise SystemExit(f"Pipeline dừng: {exc}") from None
                if acquired is False:
                    raise SystemExit("Pipeline dừng: đang có lượt tìm việc khác chạy (scheduler hoặc /search).")
                if acquired is True:
                    lock_owner = candidate

            try:
                try:
                    result = run_pipeline(config, today=args.as_of, mock=args.mock, limit=args.limit,
                                          confirm_services=args.confirm_services)
                except (RuntimeError, ValueError, OSError) as exc:
                    raise SystemExit(f"Pipeline dừng: {exc}") from None
                for job, match in result.ready:
                    print(f"{match.score:g}/10 | {job.job_id} | {job.title} | {job.company or '—'} | {job.url}")
                run_status, run_error = sched.classify_run(result)
                if lock_owner is not None:
                    now_utc = sched.utc_now()
                    try:
                        prev = database.get_scheduler_state()
                        prev_failures = int((prev or {}).get("consecutive_failures") or 0)
                        next_run, failures = sched.compute_next_run(
                            now_utc, run_status, prev_failures, sched.scheduler_config(config),
                        )
                        database.save_scheduler_run(
                            last_run_at=now_utc,
                            last_run_status=run_status,
                            last_run_error=run_error,
                            last_success_at=now_utc if run_status == "success" else None,
                            next_run_at=next_run,
                            consecutive_failures=failures,
                            last_sources=dict(result.sources),
                            last_stats={k: int(result.stats.get(k, 0)) for k in METRICS},
                            now=now_utc,
                        )
                    except (RuntimeError, OSError, ValueError):
                        pass
                if result.stats['Attempted'] > 0 and result.stats['Failed'] == result.stats['Attempted']:
                    print('Gemini: toàn bộ lượt chấm mới thất bại. Tin vẫn chờ chấm lại.', file=sys.stderr)
                    return 1
                if run_status in ("success", "partial") and not args.mock:
                    save_summary(result)
                return 0 if result.available else 1
            finally:
                if lock_owner is not None:
                    try:
                        database.release_pipeline_lock(lock_owner, now=sched.utc_now())
                    except (RuntimeError, OSError, ValueError):
                        pass
        if args.command == "probe":
            return _probe(args.source, config)
        if args.command == "collect":
            if args.keyword is not None:
                if args.keyword not in config['search_keywords']:
                    parser.error('--keyword cần là một từ khóa trong search_keywords của config.yaml')
                config = config | {'search_keywords': [args.keyword]}
            return _collect(args.source, config, args.as_of or datetime.now(VIETNAM).date())
        args.as_of = args.as_of or date.today()
        if args.itviec_html:
            path = _local(args.itviec_html)
            if path.suffix.lower() != ".html" or not path.is_file():
                parser.error("Cần file danh sách .html trong workspace")
            if args.details_dir:
                args.details_dir = _local(args.details_dir)
                if not args.details_dir.is_dir():
                    parser.error("Không tìm thấy thư mục chứa JD")
            report = CollectionReport()
            jobs = report.listings(parse_itviec_search(path.read_text(encoding="utf-8-sig"), deduplicate=False))
            print(f"ITviec HTML: {len(jobs)} tin duy nhất sau khi loại trùng")
        elif args.itviec_file:
            path = _local(args.itviec_file)
            if path.suffix.lower() != ".json":
                parser.error("Cần file .json trong workspace")
            jobs, issues = load_itviec_jobs(path)
            for issue in issues:
                print(f"ITviec — {issue!r}", file=sys.stderr)
            print(f"ITviec: đọc {len(jobs) + len(issues)} bản ghi, bỏ qua {len(issues)}, chuyển {len(jobs)} tin sang bộ lọc.")
            if not jobs and issues:
                raise SystemExit("ITviec: không có bản ghi hợp lệ.")
        else:
            jobs = load_jobs(MOCK_JOBS)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Không thể đọc cấu hình hoặc dữ liệu: {exc}") from exc

    decisions = filter_jobs(jobs, config, today=args.as_of)
    if args.itviec_html:
        decisions = [_with_details(d, args.details_dir, config, args.as_of, report) if args.details_dir
                     else check_description(d) for d in decisions]
    print(f"AI Job Hunter — {args.as_of} | Tối đa {config['max_age_days']} ngày")
    for number, decision in enumerate(decisions, start=1):
        job = decision.job
        detail = f": {decision.detail}" if decision.detail else ""
        if args.itviec_html:
            report.record(decision)
            label = 'Chi tiết khớp' if job.job_id in report.matched_details else 'Danh sách'
            _print_itviec(decision, f'{label} | ')
        else:
            print(f"{number:02}. {job.job_id} | {job.title} | {job.company or '—'} | "
                  f"{job.location or '—'} | {decision.reason}{detail}")
    if args.itviec_html:
        print(report.diagnostics())

    counts = Counter(d.reason for d in decisions)
    print(f"\nTotal jobs: {len(jobs)}")
    for reason in Reason:
        if (args.itviec_file or args.itviec_html) and reason == Reason.DUPLICATE:
            continue  # Các ID trùng đã bị loại khi nhập file.
        print(f"{reason}: {counts[reason]}")


if __name__ == "__main__":
    raise SystemExit(main())
