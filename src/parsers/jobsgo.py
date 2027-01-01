"""Parse JobsGO search and detail HTML without I/O."""

import re
from datetime import date, datetime
from urllib.parse import urlsplit

from src.models import Job
from src.parsers.itviec import VIETNAM, _estimate
from src.parsers.posting import _text, document, listing_jobs, parse_detail, validate_url


_DETAIL_PATH = re.compile(r"^/viec-lam/[^/]+-\d+\.html$")
_EMPTY = re.compile(r"\b0\s+việc làm\b|không tìm thấy", re.I)


def _salary_and_location(card) -> tuple[str | None, str | None]:
    for sep in card.find_all("span"):
        if sep.get_text(strip=True) != "|":
            continue
        parent = sep.parent
        if not parent:
            continue
        spans = [s for s in parent.find_all("span", recursive=False)]
        if sep not in spans:
            continue
        idx = spans.index(sep)
        before = [_text(s.get_text(" ", strip=True)) for s in spans[:idx]]
        after = [_text(s.get_text(" ", strip=True)) for s in spans[idx + 1:]]
        salary = " ".join(x for x in before if x) or None
        raw_loc = " ".join(x for x in after if x).strip(" ,|") or None
        return salary, raw_loc
    return None, None


def _card(card, collected_at: datetime | None) -> dict:
    job_id = (card.get("data-id") or "").strip()
    if not job_id.isdigit():
        return {}
    chosen = None
    for link in card.find_all("a", href=True):
        path = urlsplit(link["href"].strip()).path
        if not _DETAIL_PATH.fullmatch(path):
            continue
        chosen = link
        if link.get_text(strip=True):
            break
    if not chosen:
        return {}
    path = urlsplit(chosen["href"].strip()).path
    url = f"https://jobsgo.vn{path}"
    try:
        validate_url(url, "JobsGO")
    except ValueError:
        return {}
    title = _text(chosen.get("title")) or _text(chosen.get_text(" ", strip=True))
    company_link = card.find("a", href=re.compile(r"/tuyen-dung/"))
    company = _text(company_link.get("title") or company_link.get_text(" ", strip=True)) if company_link else None
    salary, location = _salary_and_location(card)
    return {
        "identifier": job_id,
        "url": url,
        "title": title,
        "hiringOrganization": company,
        "jobLocation": location,
        "baseSalary": salary,
        "_estimate": _estimate(card, collected_at) if collected_at else None,
    }


def parse_jobsgo_search(html: str, *, deduplicate: bool = True,
                        collected_at: datetime | None = None) -> list[Job]:
    if collected_at is not None:
        if collected_at.utcoffset() is None:
            raise ValueError("Thời điểm thu thập phải có múi giờ")
        collected_at = collected_at.astimezone(VIETNAM)
    page = document(html)
    cards = page.select("div.job-card[data-id]")
    if not cards:
        heading = " ".join(tag.get_text(" ", strip=True) for tag in page.find_all(["title", "h1", "h2"]))
        if _EMPTY.search(heading):
            return []
        raise ValueError("Không nhận diện được cấu trúc danh sách công việc JobsGO")
    return listing_jobs([_card(card, collected_at) for card in cards], "JobsGO", deduplicate=deduplicate)


def parse_jobsgo_detail(html: str, job: Job | None = None, *, today: date | None = None) -> Job:
    return parse_detail(html, "JobsGO", job, today=today)
