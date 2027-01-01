"""Collect ITviec pages or load the existing offline JSON format."""

import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path

from src.collectors.common import check_detail as check_detail, collect
from src.models import Job
from src.parsers.itviec import VIETNAM, parse_itviec_job, parse_itviec_search


def search_itviec(config: dict, *, today: date | None = None,
                  history: Callable[[str], dict | None] | None = None, report=None) -> list[Job]:
    def parse_page(html: str) -> list[Job]:
        return parse_itviec_search(html, deduplicate=False, collected_at=datetime.now(VIETNAM))

    return collect(config, "ITviec", parse_page, today=today or datetime.now(VIETNAM).date(),
                   history=history, report=report)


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
