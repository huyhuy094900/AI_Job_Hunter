"""Nhập JSON do người dùng cung cấp, không truy cập website ITviec."""

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from src.models import Job, parse_job


def parse_itviec_job(record: object) -> Job:
    if not isinstance(record, dict):
        raise ValueError("cần một đối tượng JSON")
    fields = {"source": "ITviec", **record}
    fields.pop("keyword", None)  # Từ khóa tìm kiếm không tham gia định danh tin.
    job = parse_job(fields)
    if job.source != "ITviec":
        raise ValueError("không phải nguồn ITviec")
    if any(text and not text.isprintable() for text in (job.source_job_id, job.title, job.company, job.location)):
        raise ValueError("ký tự điều khiển trong thông tin hiển thị")
    if job.url:
        url = urlsplit(job.url)
        if (url.scheme != "https" or not re.fullmatch(r"(?:www\.)?itviec\.com(?::443)?", url.netloc.lower())
                or not url.path.strip("/") or not job.url.isprintable() or "\\" in job.url
                or re.search(r"%(?![a-fA-F0-9]{2})", job.url)):
            raise ValueError("url phải là liên kết HTTPS tới một trang trên itviec.com")
    return job


def load_itviec_jobs(path: Path) -> tuple[list[Job], list[str]]:
    try:
        records = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON lỗi tại dòng {exc.lineno}, cột {exc.colno}") from exc
    if not isinstance(records, list):
        raise ValueError("cần danh sách tin ITviec dạng JSON")

    jobs = {}
    issues = []
    for index, record in enumerate(records, 1):
        try:
            job = parse_itviec_job(record)
        except ValueError as exc:
            issues.append(f"Tin #{index}: {exc}")
            continue
        if job.job_id in jobs:
            issues.append(f"Tin #{index}: trùng job_id")
            continue
        jobs[job.job_id] = job
    return list(jobs.values()), issues
