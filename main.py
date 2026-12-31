import argparse
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from src.collectors.common import check_detail
from src.collectors.itviec import load_itviec_jobs, search_itviec
from src.collectors.topdev import search_topdev
from src.filters import Decision, Reason, filter_jobs, load_config
from src.models import load_jobs
from src.parsers.itviec import parse_itviec_search


ROOT = Path(__file__).resolve().parent
MOCK_JOBS = ROOT / "tests" / "fixtures" / "mock_jobs.json"


def _local(path: Path) -> Path:
    path = path.resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError("Cần đường dẫn trong workspace")
    return path


def _with_details(decision: Decision, directory: Path, config: dict, today: date) -> Decision:
    if decision.reason not in (Reason.PASSED, Reason.REVIEW):
        return decision
    job = decision.job
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job.source_job_id):
        return Decision(job, Reason.REVIEW, "mã không phù hợp với tên file JD")
    path = directory / f"{job.source_job_id}.html"
    if not path.is_file() or path.is_symlink():
        return Decision(job, Reason.REVIEW, "chưa có file JD")
    try:
        return check_detail(job, path.read_text(encoding="utf-8"), config, today)
    except (OSError, ValueError) as exc:
        return Decision(job, Reason.REVIEW, f"không đọc được JD: {exc}")


def _collect(source: str, config: dict, today: date) -> int:
    completed = False
    for name, search in (("ITviec", search_itviec), ("TopDev", search_topdev)):
        if source not in ("all", name.casefold()):
            continue
        try:
            jobs = search(config, today=today)
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            continue
        completed = True
        print(f"{name}: {len(jobs)} tin đủ dữ liệu để so khớp")
        for job in jobs:
            print(f"{job.job_id} | {job.title} | {job.company or '—'} | {job.location} | {job.url}")
    return 0 if completed else 1


def main():
    parser = argparse.ArgumentParser(description="Tạo hồ sơ, thu thập và lọc tin tuyển dụng.")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run", help="Tìm, đánh giá và lưu tin, không gửi Telegram")
    run.add_argument("--limit", type=int, default=30, help="Số tin chấm mới tối đa (mặc định 30)")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true", help="Chạy hoàn toàn ngoại tuyến với dữ liệu giả")
    mode.add_argument("--confirm-services", action="store_true",
                      help="Cho phép truy cập nguồn đã duyệt, Supabase và gửi hồ sơ/JD tới Gemini")
    collect = commands.add_parser("collect", help="Thu thập từ nguồn đã được phép")
    collect.add_argument("--source", choices=("itviec", "topdev", "all"), default="all")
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
            from src.pipeline import run_pipeline

            try:
                result = run_pipeline(config, today=args.as_of, mock=args.mock, limit=args.limit,
                                      confirm_services=args.confirm_services)
            except (RuntimeError, ValueError, OSError) as exc:
                raise SystemExit(f"Pipeline dừng: {exc}") from None
            for job, match in result.ready:
                print(f"{match.score:g}/10 | {job.job_id} | {job.title} | {job.company or '—'} | {job.url}")
            if result.stats['Attempted'] > 0 and result.stats['Failed'] == result.stats['Attempted']:
                print('Gemini: toàn bộ lượt chấm mới thất bại. Tin vẫn chờ chấm lại.', file=sys.stderr)
                return 1
            return 0 if result.available else 1
        args.as_of = args.as_of or date.today()
        if args.command == "collect":
            return _collect(args.source, config, args.as_of)
        if args.itviec_html:
            path = _local(args.itviec_html)
            if path.suffix.lower() != ".html" or not path.is_file():
                parser.error("Cần file danh sách .html trong workspace")
            if args.details_dir:
                args.details_dir = _local(args.details_dir)
                if not args.details_dir.is_dir():
                    parser.error("Không tìm thấy thư mục chứa JD")
            jobs = parse_itviec_search(path.read_text(encoding="utf-8"))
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
    if args.details_dir:
        decisions = [_with_details(d, args.details_dir, config, args.as_of) for d in decisions]
    print(f"AI Job Hunter — {args.as_of} | Tối đa {config['max_age_days']} ngày")
    for number, decision in enumerate(decisions, start=1):
        job = decision.job
        detail = f": {decision.detail}" if decision.detail else ""
        print(f"{number:02}. {job.job_id} | {job.title} | {job.company or '—'} | "
              f"{job.location or '—'} | {decision.reason}{detail}")
        if args.itviec_html and job.description:
            print(job.description)

    counts = Counter(d.reason for d in decisions)
    print(f"\nTotal jobs: {len(jobs)}")
    for reason in Reason:
        if (args.itviec_file or args.itviec_html) and reason == Reason.DUPLICATE:
            continue  # Các ID trùng đã bị loại khi nhập file.
        print(f"{reason}: {counts[reason]}")


if __name__ == "__main__":
    raise SystemExit(main())
