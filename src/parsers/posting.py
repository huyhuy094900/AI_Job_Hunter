"""Normalize supplied listings and schema.org JobPosting data without I/O."""

import json
import re
import warnings
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from html import unescape
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from src.models import LOCATIONS, Job, parse_job


DOMAINS = {
    "ITviec": "itviec.com",
    "TopDev": "topdev.vn",
    "Glints": "glints.com",
    "CareerLink": "careerlink.vn",
    "JobsGO": "jobsgo.vn",
}
VIETNAM_TZ = timezone(timedelta(hours=7))
_APPLY_ACTIONS = ("ApplyAction", "https://schema.org/ApplyAction", "http://schema.org/ApplyAction")


class PostingMismatch(ValueError):
    """A detail page could not be tied to the requested listing."""

    def __init__(self, message: str, *, diagnostic: str | None = None):
        super().__init__(message)
        self.diagnostic = diagnostic


class PostingExpired(ValueError):
    """A detail page shows the posting is closed or past its application deadline."""


def validate_url(value: str, source: str) -> None:
    domain = DOMAINS[source]
    url = urlsplit(value)
    path = unquote(url.path)
    if (url.scheme != "https" or url.netloc.lower().removesuffix(":443") not in (domain, "www." + domain)
            or not path.strip("/") or path.startswith("//") or not value.isprintable() or not path.isprintable()
            or "\\" in unquote(value) or any(char.isspace() for char in value)
            or set(path.split("/")) & {".", ".."} or re.search(r"%(?![a-fA-F0-9]{2})", value)):
        raise ValueError(f"url phải là liên kết HTTPS tới một trang trên {domain}")


def source_job(fields: dict, source: str) -> Job:
    job = parse_job({"source": source, **fields})
    if job.source != source:
        raise ValueError(f"không phải nguồn {source}")
    if any(text and not text.isprintable() for text in (job.source_job_id, job.title, job.company, job.location)):
        raise ValueError("ký tự điều khiển trong thông tin hiển thị")
    if job.url:
        validate_url(job.url, source)
    return job


def _has_access_gate(page: BeautifulSoup) -> bool:
    for el in page.select('[data-sitekey], input[type="password"]'):
        if not any(parent.name == "dialog" or "modal" in (parent.get("class") or []) for parent in el.parents):
            return True
    return False


def document(html: str) -> BeautifulSoup:
    page = BeautifulSoup(html, "html.parser")
    heading = " ".join(tag.get_text(" ", strip=True) for tag in page.find_all(["title", "h1"]))
    if (page.select_one('#challenge-form, #cf-challenge-running, #cf-error-details')
            or _has_access_gate(page)
            or re.search(r"just a moment|access denied|verify you are human|captcha|truy cập bị từ chối|"
                         r"\b(?:401|403|404|429|5\d\d)\b|not found|server error|bad gateway|service unavailable",
                         heading, re.I)):
        raise PermissionError("Trang lỗi hoặc kiểm tra truy cập, không phải trang tuyển dụng")
    for tag in page.find_all(["style", "noscript", "template", "iframe"]):
        tag.decompose()
    return page


def _text(value) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(unescape(value).split()) or None


def extract_description(value: str | None) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    fragment = BeautifulSoup(value, "html.parser")
    for tag in fragment.find_all(["script", "style", "template", "noscript", "iframe"]):
        tag.decompose()
    for tag in fragment.find_all(["li", "p", "div", "br", "h2", "h3"]):
        if tag.name in ("p", "div") and tag.parent.name == "li":
            tag.insert_after("\n")
            continue
        tag.insert_before("\n- " if tag.name == "li" else "\n")
        tag.insert_after("\n")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", " ", fragment.get_text())
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line and line != "-") or None


def _json_postings(page):
    broken = False
    for script in page.find_all("script"):
        if script.get("type", "").split(";")[0].strip().lower() != "application/ld+json":
            continue
        try:
            data = json.loads(script.string or "")
        except (ValueError, RecursionError):
            broken = True
            continue
        pending = [data]
        while pending:
            item = pending.pop()
            if isinstance(item, list):
                pending.extend(reversed(item))
            elif isinstance(item, dict):
                for key in ("@graph", "itemListElement", "item"):
                    if key in item:
                        pending.append(item[key])
                types = item.get("@type")
                for kind in types if isinstance(types, list) else [types]:
                    if kind in ("JobPosting", "https://schema.org/JobPosting", "http://schema.org/JobPosting"):
                        yield item
                        break
    if broken:
        warnings.warn("Bỏ qua script JSON-LD không hợp lệ", stacklevel=2)


def _microdata(page):
    # ponytail: Chỉ đọc các thuộc tính microdata trực tiếp; bổ sung ánh xạ khi có HTML thật được phép.
    for card in page.select('[itemscope][itemtype~="https://schema.org/JobPosting"], '
                            '[itemscope][itemtype~="http://schema.org/JobPosting"]'):
        record = {}
        for tag in card.select("[itemprop]"):
            name = tag["itemprop"]
            if name == "description":
                record[name] = tag.decode_contents()
            else:
                record[name] = (tag.get("content") or tag.get("datetime") or tag.get("href")
                                or tag.get_text(" ", strip=True))
        yield record


def _location(value) -> str | None:
    locations = []
    for place in value if isinstance(value, list) else [value]:
        if isinstance(place, dict):
            place = place.get("address") or place.get("name") or place
        parts = [place.get("addressLocality"), place.get("addressRegion")] if isinstance(place, dict) else [place]
        for part in parts:
            if city := _text(part):
                locations.append(LOCATIONS.get(city.casefold(), city))
    return ", ".join(dict.fromkeys(locations)) or None


def _salary(value) -> str | None:
    if not isinstance(value, dict):
        return str(value) if type(value) in (int, float) else _text(value)
    amount = value.get("value", value.get("price", value))
    unit = value.get("unitText")
    if isinstance(amount, dict):
        unit = amount.get("unitText", unit)
        low, high = amount.get("minValue"), amount.get("maxValue")
        amount = amount.get("value")
        if amount is None and low is not None and high is not None:
            amount = f"{low}–{high}"
    if type(amount) not in (str, int, float) or not str(amount).strip():
        return None
    currency = _text(value.get("currency") or value.get("priceCurrency"))
    return " ".join(filter(None, (_text(str(amount)), currency, _text(unit))))


def _identifier(record: dict) -> str | None:
    identifier = record.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    if type(identifier) is int and identifier >= 0:
        return str(identifier)
    if identifier is not None and not isinstance(identifier, str):
        raise ValueError("Mã tin không hợp lệ")
    return (identifier or "").strip() or None


def _posting_url(record: dict, source: str) -> str | None:
    url = record.get("url")
    if url is not None and (not isinstance(url, str) or not url.isprintable()):
        raise ValueError("url không hợp lệ")
    if url and url.startswith("/") and not url.startswith("//"):
        return f"https://{DOMAINS[source]}{url}"
    return url or None


def _valid_url(url: str, source: str) -> bool:
    try:
        validate_url(url, source)
    except ValueError:
        return False
    return True


def _same_title(left: object, right: object) -> bool:
    first, second = _text(left), _text(right)
    if not first or not second:
        return False
    left_tokens = " ".join(re.findall(r"[^\W_]+", first.casefold()))
    right_tokens = " ".join(re.findall(r"[^\W_]+", second.casefold()))
    return bool(left_tokens) and left_tokens == right_tokens


def _itviec_action_slug(record: dict) -> str | None:
    actions = record.get("potentialAction")
    if not actions:
        return None
    slugs = set()
    found = False
    for action in actions if isinstance(actions, list) else [actions]:
        if not isinstance(action, dict):
            continue
        types = action.get("@type")
        if not any(kind in _APPLY_ACTIONS for kind in (types if isinstance(types, list) else [types])):
            continue
        targets = action.get("target")
        if targets is None:
            continue
        for target in targets if isinstance(targets, list) else [targets]:
            if isinstance(target, dict):
                target = target.get("urlTemplate") or target.get("url")
            if target is None:
                continue
            found = True
            if not isinstance(target, str) or not target.isprintable():
                return ""
            link = target.strip()
            if link.startswith("/") and not link.startswith("//"):
                link = f"https://{DOMAINS['ITviec']}{link}"
            if not _valid_url(link, "ITviec"):
                return ""
            path = urlsplit(link).path.removesuffix("/")
            match = re.fullmatch(
                r"/(?:job/([A-Za-z0-9_-]+)/job_applications/new|(?:it-jobs|viec-lam-it)/([A-Za-z0-9_-]+))",
                path,
            )
            if not match:
                return ""
            slugs.add(match[1] or match[2])
    if not found:
        return None
    return next(iter(slugs)) if len(slugs) == 1 else ""


def _matches_listing(record: dict, base: Job) -> bool:
    identifier = _identifier(record)
    url = _posting_url(record, base.source)
    if url and not _valid_url(url, base.source):
        return False
    slug = base.source_job_id
    is_itviec_slug = base.source == 'ITviec' and not slug.isdigit() and bool(re.fullmatch(r'[A-Za-z0-9_-]+', slug))
    same_url = bool(url and url == base.url)
    proven_url = False
    if is_itviec_slug and url and base.url and _valid_url(base.url, 'ITviec'):
        paths = (f'/it-jobs/{slug}', f'/viec-lam-it/{slug}')
        # Only the full posting path proves a numeric ID and a slug refer to the same job.
        if all(urlsplit(link).path.removesuffix('/') in paths for link in (base.url, url)):
            same_url = True
            proven_url = True
    if url and base.url and not same_url:
        return False
    action_slug = _itviec_action_slug(record) if is_itviec_slug else None
    if action_slug is not None and action_slug != slug:
        return False
    same_action = action_slug == slug
    numeric_alias = bool((proven_url or same_action) and identifier and re.fullmatch(r'[0-9]+', identifier))
    return identifier == slug or numeric_alias or (not identifier and (same_url or same_action))


def parse_iso_date(value: object) -> date | None:
    text = _text(value)
    if not text:
        return None
    try:
        if "T" in text or " " in text:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is not None:
                dt = dt.astimezone(VIETNAM_TZ)
            return dt.date()
        return date.fromisoformat(text)
    except ValueError:
        return None


def check_deadline(record: dict, today: date | None) -> None:
    if today is None:
        return
    deadline = parse_iso_date(record.get("validThrough"))
    if deadline is not None and deadline < today:
        raise PostingExpired(f"hết hạn ứng tuyển ({deadline.isoformat()})")


def _to_job(record: dict, source: str, base: Job | None = None) -> Job:
    identifier = _identifier(record)
    title = _text(record.get("title"))
    if not base and (not identifier or not title):
        raise ValueError("Thiếu thông tin: cần identifier và title")
    url = _posting_url(record, source)
    if base:
        identifier = base.source_job_id
        url = base.url or url
    posted = _text(record.get("datePosted"))
    if posted and "T" in posted:
        parsed_posted = parse_iso_date(posted)
        if parsed_posted is None:
            raise ValueError("datePosted không hợp lệ")
        posted = parsed_posted.isoformat()
    company = record.get("hiringOrganization")
    if isinstance(company, dict):
        company = company.get("name")
    experience = record.get("experienceRequirements")
    if isinstance(experience, dict):
        months = experience.get("monthsOfExperience")
        experience = f"{months} tháng kinh nghiệm" if str(months).isdigit() else None
    experience = _text(experience)
    employment = record.get("employmentType")
    if isinstance(employment, list):
        employment = ", ".join(filter(None, map(_text, employment)))
    fields = asdict(base) if base else {}
    # Không tái sử dụng đoạn giới thiệu từ trang tìm kiếm khi trang chi tiết thiếu JD.
    desc = extract_description(record.get("description"))
    resp = extract_description(record.get("responsibilities"))
    if resp and (not desc or resp not in desc):
        desc = "\n".join(filter(None, (desc, resp)))
    fields["description"] = desc
    values = {
        "source_job_id": identifier, "title": title, "url": url,
        "company": _text(company), "location": _location(record.get("jobLocation")),
        "posted_at": posted, "salary": _salary(record.get("baseSalary")),
        "employment_type": _text(employment), "experience_requirements": experience,
        "employment_level": _text(record.get("employmentLevel")),
    }
    if not values["employment_level"] and experience and experience.casefold() in (
        "intern", "fresher", "junior", "middle", "senior"
    ):
        values["employment_level"] = experience
    if base and base.posted_at:
        fields["posted_at"] = base.posted_at.isoformat()
    if base and base.estimated_posted_at:
        fields['estimated_posted_at'] = base.estimated_posted_at.isoformat()
    elif not base and source in ('ITviec', 'JobsGO'):
        fields['estimated_posted_at'] = record.get('_estimate')
    fields.update({key: value for key, value in values.items() if value is not None})
    return source_job(fields, source)


def unique_jobs(jobs: list[Job]) -> list[Job]:
    unique = {}
    for job in jobs:
        if job.job_id not in unique or (job.url and not unique[job.job_id].url):
            unique[job.job_id] = job
    return list(unique.values())


def listing_jobs(records: list[dict], source: str, *, deduplicate: bool = True) -> list[Job]:
    if not records:
        return []
    jobs = []
    for index, record in enumerate(records, 1):
        try:
            job = _to_job(record, source)
        except ValueError as exc:
            if len(records) == 1:
                raise
            warnings.warn(f"Bỏ qua tin #{index}: {exc}", stacklevel=2)
            continue
        jobs.append(job)
    if not jobs:
        raise ValueError("Không đủ thông tin để tạo Job từ các tin trong trang")
    return unique_jobs(jobs) if deduplicate else jobs


def structured_listings(page: BeautifulSoup) -> list[dict]:
    return list(_microdata(page)) or list(_json_postings(page))


def _safe_token(value: str | None, limit: int = 120) -> str:
    if not value:
        return "—"
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    return (cleaned[:limit] + "…") if len(cleaned) > limit else (cleaned or "—")


def _safe_path(url: object, source: str) -> str:
    if not url:
        return "—"
    if not isinstance(url, str):
        return "(invalid)"
    raw = url.strip()
    if not raw:
        return "—"
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "(invalid)"
    path = _safe_token(parts.path or "/", 160)
    tags = []
    if not parts.scheme and raw.startswith("/") and not raw.startswith("//"):
        tags.append("relative")
    else:
        if parts.scheme and parts.scheme != "https":
            tags.append(f"scheme={_safe_token(parts.scheme, 16)}")
        domain = DOMAINS.get(source, "")
        host = (parts.hostname or "").lower()
        if host and domain and host not in (domain, "www." + domain):
            tags.append("other-host")
        elif host == "www." + domain:
            tags.append("www")
    if parts.query:
        tags.append("?query")
    return f"{path} ({', '.join(tags)})" if tags else path


def _mismatch_reason(record: dict, base: Job, canonical_note: str = "") -> str:
    try:
        identifier = _identifier(record)
    except ValueError:
        return "JSON-LD identifier không hợp lệ"
    try:
        url = _posting_url(record, base.source)
    except ValueError:
        return "JSON-LD url không hợp lệ"
    if url and not _valid_url(url, base.source):
        return "JSON-LD url ngoài domain hoặc không hợp lệ"
    slug = base.source_job_id
    is_itviec_slug = base.source == "ITviec" and not slug.isdigit() and bool(re.fullmatch(r"[A-Za-z0-9_-]+", slug))
    action_slug = _itviec_action_slug(record) if is_itviec_slug else None
    if action_slug == "":
        return "potentialAction target không hợp lệ hoặc ngoài domain"
    if action_slug is not None and action_slug != slug:
        return "potentialAction slug không khớp listing"
    if url and base.url:
        if url != base.url:
            paths = (f"/it-jobs/{slug}", f"/viec-lam-it/{slug}")
            if not (is_itviec_slug and _valid_url(base.url, "ITviec")
                    and all(urlsplit(link).path.removesuffix("/") in paths for link in (base.url, url))):
                return "JSON-LD url path không khớp listing"
        return "URL khớp nhưng identifier khác slug và không phải numeric alias"
    if action_slug == slug:
        return "potentialAction khớp nhưng identifier khác slug và không phải numeric alias"
    if not url:
        if canonical_note:
            return canonical_note
        if not identifier:
            return "JSON-LD thiếu cả url và identifier"
        return "JSON-LD thiếu url và identifier khác slug"
    return "listing thiếu url và identifier khác slug"


def _mismatch_diagnostic(job: Job, source: str, records: list[dict], canonical: list, reason: str) -> str:
    ids, paths = [], []
    for rec in records[:5]:
        try:
            ids.append(_safe_token(_identifier(rec)))
        except ValueError:
            ids.append("(invalid)")
        paths.append(_safe_path(rec.get("url"), source))
    if not canonical:
        canon_path = "—"
    elif len(canonical) == 1:
        canon_path = _safe_path(canonical[0].get("href"), source)
    else:
        canon_path = f"multiple({len(canonical)}): " + ", ".join(
            _safe_path(link.get("href"), source) for link in canonical[:3]
        )
    return (
        f"listing_id={_safe_token(job.source_job_id)} | "
        f"listing_path={_safe_path(job.url, source)} | "
        f"jsonld_id={', '.join(ids) or '—'} | "
        f"jsonld_path={', '.join(paths) or '—'} | "
        f"canonical_path={canon_path} | "
        f"postings={len(records)} | "
        f"reason={reason}"
    )


def _canonical_matches(page_url: str, base: Job) -> bool:
    url = _posting_url({"url": page_url}, base.source)
    if not url or not base.url or not _valid_url(url, base.source) or not _valid_url(base.url, base.source):
        return False
    return urlsplit(url).path.removesuffix("/") == urlsplit(base.url).path.removesuffix("/")


def parse_detail(html: str, source: str, job: Job | None = None, *, today: date | None = None) -> Job:
    """Prefer a matching JSON-LD posting; never merge an unrelated posting."""
    page = document(html)
    records = list(_json_postings(page)) or list(_microdata(page))
    if not records:
        raise ValueError("Không tìm thấy JobPosting trong HTML chi tiết")
    if job:
        canonical = page.select('link[rel~="canonical"][href]')
        raw_records = list(records)
        canonical_note = ""
        # A page-level canonical URL cannot identify one of several JobPosting records.
        if source == 'ITviec' and job.url and len(canonical) == 1:
            page_url = canonical[0]['href'].strip()
            if not _matches_listing({'url': page_url}, job):
                raise PostingMismatch(
                    'URL canonical không khớp với tin đã chọn',
                    diagnostic=_mismatch_diagnostic(job, source, raw_records, canonical,
                                                    'canonical URL không khớp listing'),
                )
            if len(records) == 1:
                record = records[0]
                if not record.get('url') and _itviec_action_slug(record) is None:
                    if _same_title(record.get('title'), job.title):
                        records = [record | {'url': page_url}]
                    else:
                        canonical_note = 'JSON-LD thiếu url và title không khớp để dùng canonical'
            elif any(not r.get('url') for r in records):
                canonical_note = f'nhiều JobPosting ({len(records)}) và thiếu url trong JSON-LD'
        elif source in ('CareerLink', 'JobsGO') and job.url and len(canonical) == 1:
            page_url = canonical[0]['href'].strip()
            if not _canonical_matches(page_url, job):
                raise PostingMismatch(
                    'URL canonical không khớp với tin đã chọn',
                    diagnostic=_mismatch_diagnostic(job, source, raw_records, canonical,
                                                    'canonical URL không khớp listing'),
                )
        elif (source == 'ITviec' and len(records) == 1 and job.url
              and not records[0].get('url') and _itviec_action_slug(records[0]) is None):
            canonical_note = ('JSON-LD thiếu url và không có canonical'
                              if not canonical else f'JSON-LD thiếu url và có {len(canonical)} canonical')
        elif source == 'ITviec' and len(records) > 1 and any(not r.get('url') for r in records):
            canonical_note = f'nhiều JobPosting ({len(records)}) và thiếu url trong JSON-LD'
        records = [item for item in records if job.source == source and _matches_listing(item, job)]
        if not records:
            if job.source != source:
                reason = 'source không khớp'
            else:
                reasons = list(dict.fromkeys(_mismatch_reason(r, job, canonical_note) for r in raw_records[:5]))
                reason = '; '.join(reasons)
            raise PostingMismatch(
                "URL hoặc ID chi tiết không khớp với tin đã chọn",
                diagnostic=_mismatch_diagnostic(job, source, raw_records, canonical, reason),
            )
    if len(records) != 1:
        raise ValueError("Không xác định được duy nhất một JobPosting phù hợp")
    check_deadline(records[0], today)
    return _to_job(records[0], source, job)
