"""Collect JobsGO search results and verified JobPosting details."""

from collections.abc import Callable
from datetime import date, datetime

from src.collectors.common import collect
from src.models import Job
from src.parsers.itviec import VIETNAM
from src.parsers.jobsgo import parse_jobsgo_detail, parse_jobsgo_search


def search_jobsgo(config: dict, *, today: date | None = None,
                  history: Callable[[str], dict | None] | None = None, report=None) -> list[Job]:
    def parse_page(html: str) -> list[Job]:
        return parse_jobsgo_search(html, deduplicate=False, collected_at=datetime.now(VIETNAM))

    return collect(
        config, "JobsGO", parse_page,
        today=today or datetime.now(VIETNAM).date(),
        history=history,
        report=report,
        parse_detail_fn=lambda html, job, day: parse_jobsgo_detail(html, job, today=day),
    )
