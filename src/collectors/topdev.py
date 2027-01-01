"""Collect TopDev search results and matching JobPosting details."""

from collections.abc import Callable
from datetime import date

from src.collectors.common import collect
from src.models import Job
from src.parsers.topdev import parse_topdev_search


def search_topdev(config: dict, *, today: date | None = None,
                  history: Callable[[str], dict | None] | None = None, report=None) -> list[Job]:
    return collect(config, "TopDev", lambda html: parse_topdev_search(html, deduplicate=False),
                   today=today, history=history, report=report)
