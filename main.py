import argparse
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from src.collectors.itviec import load_itviec_jobs
from src.filters import Reason, filter_jobs, load_config
from src.models import load_jobs


MOCK_JOBS = Path(__file__).parent / "tests" / "fixtures" / "mock_jobs.json"


def main():
    parser = argparse.ArgumentParser(description="Lọc tin tuyển dụng ngoại tuyến.")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(),
                        metavar="YYYY-MM-DD", help="Ngày đối chiếu, mặc định là hôm nay")
    parser.add_argument("--itviec-file", type=Path, metavar="FILE.json",
                        help="Nhập JSON ITviec thay cho bộ tin mẫu")
    args = parser.parse_args()
    try:
        config = load_config()
        if args.itviec_file:
            path = args.itviec_file.resolve()
            if not path.is_relative_to(Path(__file__).resolve().parent) or path.suffix.lower() != ".json":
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
    print(f"AI Job Hunter — {args.as_of} | Tối đa {config['max_age_days']} ngày")
    for number, decision in enumerate(decisions, start=1):
        job = decision.job
        detail = f": {decision.detail}" if decision.detail else ""
        print(f"{number:02}. {job.job_id} | {job.title} | {job.company or '—'} | "
              f"{job.location or '—'} | {decision.reason}{detail}")

    counts = Counter(d.reason for d in decisions)
    print(f"\nTotal jobs: {len(jobs)}")
    for reason in Reason:
        if args.itviec_file and reason == Reason.DUPLICATE:
            continue  # Đã báo các ID trùng ở bước nhập file.
        print(f"{reason}: {counts[reason]}")


if __name__ == "__main__":
    main()
