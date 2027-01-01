"""Collect Glints Vietnam search results and verified JobPosting details."""

from collections.abc import Callable
from datetime import date, datetime

from src.collectors.common import collect
from src.models import Job
from src.parsers.glints import parse_glints_detail, parse_glints_search
from src.parsers.itviec import VIETNAM


def search_glints(config: dict, *, today: date | None = None,
                  history: Callable[[str], dict | None] | None = None, report=None) -> list[Job]:
    return collect(
        config, "Glints",
        lambda html: parse_glints_search(html, deduplicate=False),
        today=today or datetime.now(VIETNAM).date(),
        history=history,
        report=report,
        parse_detail_fn=lambda html, job, day: parse_glints_detail(html, job, today=day),
    )
