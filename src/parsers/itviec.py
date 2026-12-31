"""ITviec search cards and offline input; never fetch a page here."""

import re

from src.models import Job
from src.parsers.posting import document, listing_jobs, parse_detail, source_job, structured_listings


_SLUG = "data-search--job-selection-job-slug-value"


def parse_itviec_job(record: object) -> Job:
    if not isinstance(record, dict):
        raise ValueError("cần một đối tượng JSON")
    return source_job({k: v for k, v in record.items() if k != "keyword"}, "ITviec")


def _card(card) -> dict:
    slug = card[_SLUG].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
        return {}
    title = card.select_one('[data-search--job-selection-target~="jobTitle"]')
    company = card.select_one('a[href^="/companies/"]')
    chip = card.select_one('[itemprop="jobLocation"], .job-location, [data-job-location]')
    if not chip:
        pin = card.select_one('[href$="#map-pin"], [xlink\\:href$="#map-pin"]')
        if pin:
            chip = pin if pin.has_attr("title") else pin.find_next(title=True)
    city = None
    if chip and any(parent is card for parent in chip.parents):
        city = (chip.get("data-job-location") or chip.get("content") or chip.get("title")
                or chip.get_text(" ", strip=True))
    # Không coi thời hạn ứng tuyển hoặc “2 days ago” là ngày đăng xác định.
    posted = card.select_one('[itemprop="datePosted"][datetime], [itemprop="datePosted"][content]')
    return {
        "identifier": slug, "url": f"/it-jobs/{slug}",
        "title": (title.find("a") or title).get_text(" ", strip=True) if title else None,
        "hiringOrganization": company.get_text(" ", strip=True) if company else None,
        "jobLocation": city,
        "datePosted": (posted.get("datetime") or posted.get("content")) if posted else None,
    }


def parse_itviec_search(html: str) -> list[Job]:
    page = document(html)
    records = [_card(card) for card in page.select(f"[{_SLUG}]")] or structured_listings(page)
    if not records and not page.select_one('[data-job-results="empty"]'):
        raise ValueError("Không nhận diện được cấu trúc danh sách công việc")
    return listing_jobs(records, "ITviec")


def parse_itviec_detail(html: str, job: Job | None = None) -> Job:
    return parse_detail(html, "ITviec", job)
