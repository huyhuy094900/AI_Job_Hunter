"""Normalize supplied listings and schema.org JobPosting data without I/O."""

import json
import re
import warnings
from dataclasses import asdict
from datetime import datetime
from html import unescape
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

from src.models import LOCATIONS, Job, parse_job


DOMAINS = {"ITviec": "itviec.com", "TopDev": "topdev.vn"}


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


def document(html: str) -> BeautifulSoup:
    page = BeautifulSoup(html, "html.parser")
    heading = " ".join(tag.get_text(" ", strip=True) for tag in page.find_all(["title", "h1"]))
    if (page.select_one('#challenge-form, #cf-challenge-running, #cf-error-details, [data-sitekey], input[type="password"]')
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


def _to_job(record: dict, source: str, base: Job | None = None) -> Job:
    identifier = _identifier(record)
    title = _text(record.get("title"))
    if not base and (not identifier or not title):
        raise ValueError("Thiếu thông tin: cần identifier và title")
    url = _posting_url(record, source)
    if base:
        if base.source != source or (identifier and identifier != base.source_job_id):
            raise ValueError("Mã tin chi tiết không khớp với tin đã chọn")
        if not identifier and not (url and base.url):
            raise ValueError("Thiếu ID và URL không khớp với tin đã chọn")
        if url and base.url and url != base.url:
            raise ValueError("URL chi tiết không khớp với tin đã chọn")
    posted = _text(record.get("datePosted"))
    if posted and "T" in posted:
        try:
            posted = datetime.fromisoformat(posted).date().isoformat()
        except ValueError as exc:
            raise ValueError("datePosted không hợp lệ") from exc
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
    fields["description"] = extract_description(record.get("description"))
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
    fields.update({key: value for key, value in values.items() if value is not None})
    return source_job(fields, source)


def listing_jobs(records: list[dict], source: str) -> list[Job]:
    if not records:
        return []
    jobs = {}
    for index, record in enumerate(records, 1):
        try:
            job = _to_job(record, source)
        except ValueError as exc:
            if len(records) == 1:
                raise
            warnings.warn(f"Bỏ qua tin #{index}: {exc}", stacklevel=2)
            continue
        if job.job_id not in jobs or (job.url and not jobs[job.job_id].url):
            jobs[job.job_id] = job
    if not jobs:
        raise ValueError("Không đủ thông tin để tạo Job từ các tin trong trang")
    return list(jobs.values())


def structured_listings(page: BeautifulSoup) -> list[dict]:
    return list(_microdata(page)) or list(_json_postings(page))


def parse_detail(html: str, source: str, job: Job | None = None) -> Job:
    """Prefer a matching JSON-LD posting; never merge an unrelated posting."""
    page = document(html)
    records = list(_json_postings(page)) or list(_microdata(page))
    if not records:
        raise ValueError("Không tìm thấy JobPosting trong HTML chi tiết")
    if job and len(records) > 1:
        records = [item for item in records if _identifier(item) == job.source_job_id
                   or (not _identifier(item) and job.url and _posting_url(item, source) == job.url)]
    if len(records) != 1:
        raise ValueError("Không xác định được duy nhất một JobPosting phù hợp")
    return _to_job(records[0], source, job)
