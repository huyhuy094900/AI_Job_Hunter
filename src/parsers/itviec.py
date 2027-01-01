"""ITviec search cards and offline input; never fetch a page here."""

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from src.models import Job
from src.parsers.posting import document, listing_jobs, parse_detail, source_job, structured_listings, validate_url


_SLUG = "data-search--job-selection-job-slug-value"
VIETNAM = timezone(timedelta(hours=7))
_AGE = re.compile(r"\b(?:Posted\s+|Đăng\s+)?(\d{1,5})\s+(minutes?|hours?|days?|weeks?|phút|giờ|ngày|tuần)\s+(?:ago|trước)\b", re.I)


def _estimate(card, collected_at: datetime) -> str | None:
    label = card.find(string=re.compile(r'\b(?:ago|trước)\b', re.I))
    if not label or not (match := _AGE.fullmatch(' '.join(label.split()))):
        return None
    unit = match[2].casefold().removesuffix('s')
    minutes = {'minute': 1, 'phút': 1, 'hour': 60, 'giờ': 60, 'day': 1440, 'ngày': 1440,
               'week': 10080, 'tuần': 10080}
    return (collected_at - timedelta(minutes=int(match[1]) * minutes[unit])).date().isoformat()


def parse_itviec_job(record: object) -> Job:
    if not isinstance(record, dict):
        raise ValueError("cần một đối tượng JSON")
    return source_job({k: v for k, v in record.items() if k != "keyword"}, "ITviec")


def _card(card, collected_at: datetime | None) -> dict:
    slug = card[_SLUG].strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
        return {}
    title = card.select_one('[data-search--job-selection-target~="jobTitle"]')
    link = title.find('a', href=True) if title else None
    url = f'/it-jobs/{slug}'
    if link:
        href = link['href']
        if href.startswith('/') and not href.startswith('//'):
            href = 'https://itviec.com' + href
        try:
            validate_url(href, 'ITviec')
        except ValueError:
            return {}
        url = urlsplit(href).path.removesuffix('/')
        if url not in (f'/it-jobs/{slug}', f'/viec-lam-it/{slug}'):
            return {}
    company = next((a.get_text(' ', strip=True) for a in card.select(
        'a[href^="/companies/"], a[href^="/nha-tuyen-dung/"]') if a.get_text(strip=True)), None)
    chip = card.select_one('[itemprop="jobLocation"], .job-location, [data-job-location]')
    if not chip:
        pin = card.select_one('[href$="#map-pin"], [xlink\\:href$="#map-pin"]')
        if pin:
            chip = pin if pin.has_attr("title") else pin.find_next(title=True)
    city = None
    if chip and any(parent is card for parent in chip.parents):
        city = (chip.get("data-job-location") or chip.get("content") or chip.get("title")
                or chip.get_text(" ", strip=True))
    posted = card.select_one('[itemprop="datePosted"][datetime], [itemprop="datePosted"][content]')
    return {
        "identifier": slug, "url": url,
        "title": (title.find("a") or title).get_text(" ", strip=True) if title else None,
        "hiringOrganization": company,
        "jobLocation": city,
        "datePosted": (posted.get("datetime") or posted.get("content")) if posted else None,
        "_estimate": _estimate(card, collected_at) if collected_at and not posted else None,
    }


def parse_itviec_search(html: str, *, deduplicate: bool = True, collected_at: datetime | None = None) -> list[Job]:
    if collected_at is not None:
        if collected_at.utcoffset() is None:
            raise ValueError('Thời điểm thu thập phải có múi giờ')
        collected_at = collected_at.astimezone(VIETNAM)
    page = document(html)
    records = [_card(card, collected_at) for card in page.select(f"[{_SLUG}]")] or structured_listings(page)
    if not records and not page.select_one('[data-job-results="empty"]'):
        raise ValueError("Không nhận diện được cấu trúc danh sách công việc")
    return listing_jobs(records, "ITviec", deduplicate=deduplicate)


def parse_itviec_detail(html: str, job: Job | None = None) -> Job:
    return parse_detail(html, "ITviec", job)
