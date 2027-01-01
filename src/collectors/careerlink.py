"""Collect CareerLink search results and verified JobPosting details."""

from collections.abc import Callable
from datetime import date, datetime

from src.collectors.common import collect
from src.models import Job
from src.parsers.careerlink import parse_careerlink_detail, parse_careerlink_search
from src.parsers.itviec import VIETNAM


def search_careerlink(config: dict, *, today: date | None = None,
                      history: Callable[[str], dict | None] | None = None, report=None) -> list[Job]:
    return collect(
        config, "CareerLink",
        lambda html: parse_careerlink_search(html, deduplicate=False),
        today=today or datetime.now(VIETNAM).date(),
        history=history,
        report=report,
        parse_detail_fn=lambda html, job, day: parse_careerlink_detail(html, job, today=day),
    )
