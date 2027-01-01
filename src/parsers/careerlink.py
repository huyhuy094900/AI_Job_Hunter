"""Parse CareerLink search and detail HTML without I/O."""

import re
from datetime import date
from urllib.parse import urlsplit

from src.models import Job
from src.parsers.posting import _text, document, listing_jobs, parse_detail, validate_url


_EMPTY = re.compile(r"\b0\s+việc làm\b|không tìm thấy việc", re.I)


def _card(card) -> dict:
    job_id = (card.get("data-job-id") or "").strip()
    if not job_id.isdigit():
        return {}
    path_re = re.compile(rf"^/tim-viec-lam/[^/]+/{re.escape(job_id)}$")
    chosen = None
    for link in card.find_all("a", href=True):
        path = urlsplit(link["href"].strip()).path.removesuffix("/")
        if not path_re.fullmatch(path):
            continue
        chosen = link
        if link.get_text(strip=True):
            break
    if not chosen:
        return {}
    path = urlsplit(chosen["href"].strip()).path.removesuffix("/")
    url = f"https://www.careerlink.vn{path}"
    try:
        validate_url(url, "CareerLink")
    except ValueError:
        return {}
    raw_title = _text(chosen.get("title"))
    if not raw_title or raw_title.casefold() == "mở trong tab mới":
        raw_title = _text(chosen.get_text(" ", strip=True))
    company_link = card.find("a", href=re.compile(r"^/viec-lam-cua/"))
    company = _text(company_link.get("title") or company_link.get_text(" ", strip=True)) if company_link else None
    locs = [_text(a.get("title") or a.get_text(" ", strip=True))
            for a in card.find_all("a", href=re.compile(r"^/tim-viec-lam-tai/"))]
    locs = [loc for loc in locs if loc]
    return {
        "identifier": job_id,
        "url": url,
        "title": raw_title,
        "hiringOrganization": company,
        "jobLocation": locs or None,
    }


def parse_careerlink_search(html: str, *, deduplicate: bool = True) -> list[Job]:
    page = document(html)
    cards = page.select("li[data-job-id]")
    if not cards:
        heading = " ".join(tag.get_text(" ", strip=True) for tag in page.find_all(["title", "h1", "h2"]))
        if _EMPTY.search(heading):
            return []
        raise ValueError("Không nhận diện được cấu trúc danh sách công việc CareerLink")
    return listing_jobs([_card(card) for card in cards], "CareerLink", deduplicate=deduplicate)


def parse_careerlink_detail(html: str, job: Job | None = None, *, today: date | None = None) -> Job:
    return parse_detail(html, "CareerLink", job, today=today)
