"""Parse Glints Vietnam search and detail HTML without I/O."""

import json
import re
from datetime import date
from urllib.parse import urlsplit

from src.models import Job
from src.parsers.posting import (
    PostingExpired,
    PostingMismatch,
    _json_postings,
    _safe_path,
    _safe_token,
    _text,
    _to_job,
    check_deadline,
    document,
    listing_jobs,
    parse_iso_date,
    validate_url,
)


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_JOB_PATH = re.compile(r"^/vn/opportunities/jobs/[^/]+/([0-9a-fA-F-]{36})$")


def _next_data(page) -> dict | None:
    script = page.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None
    try:
        data = json.loads(script.string)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _glints_location(item: dict) -> list[str] | None:
    loc = item.get("location")
    if not isinstance(loc, dict):
        return None
    places = []
    if name := _text(loc.get("name")):
        places.append(name)
    for parent in loc.get("parents") or []:
        if not isinstance(parent, dict):
            continue
        pname = _text(parent.get("name"))
        if pname and pname.casefold() not in ("vietnam", "việt nam"):
            places.append(pname)
    return places or None


def _glints_salary(item: dict) -> dict | None:
    if not item.get("shouldShowSalary"):
        return None
    salaries = item.get("salaries")
    if not isinstance(salaries, list) or not salaries or not isinstance(salaries[0], dict):
        return None
    sal = salaries[0]
    low, high = sal.get("minAmount"), sal.get("maxAmount")
    if low is None and high is None:
        return None
    return {
        "currency": sal.get("CurrencyCode") or sal.get("currencyCode"),
        "value": {"minValue": low, "maxValue": high, "unitText": sal.get("salaryMode")},
    }


def _glints_experience(item: dict) -> str | None:
    low = item.get("minYearsOfExperience")
    high = item.get("maxYearsOfExperience")
    if type(low) is int and low >= 1:
        if type(high) is int and high > low:
            return f"{low}–{high} năm kinh nghiệm"
        return f"{low} năm kinh nghiệm"
    return None


def parse_glints_search(html: str, *, deduplicate: bool = True) -> list[Job]:
    page = document(html)
    data = _next_data(page)
    initial = ((data or {}).get("props") or {}).get("pageProps", {}).get("initialJobs")
    jobs = initial.get("jobsInPage") if isinstance(initial, dict) else None
    if not isinstance(jobs, list):
        raise ValueError("Không nhận diện được cấu trúc danh sách công việc Glints")
    if not jobs:
        return []
    href_by_id = {}
    for link in page.find_all("a", href=True):
        path = urlsplit(link["href"].strip()).path.removesuffix("/")
        if match := _JOB_PATH.fullmatch(path):
            url = f"https://glints.com{path}"
            try:
                validate_url(url, "Glints")
            except ValueError:
                continue
            href_by_id.setdefault(match[1].lower(), url)
    records = []
    for item in jobs:
        if not isinstance(item, dict):
            continue
        job_id = _text(item.get("id"))
        if not job_id or not _UUID.fullmatch(job_id):
            continue
        company = item.get("company")
        job_type = _text(item.get("type"))
        records.append({
            "identifier": job_id,
            "url": href_by_id.get(job_id.lower()),
            "title": item.get("title"),
            "hiringOrganization": company.get("name") if isinstance(company, dict) else None,
            "jobLocation": _glints_location(item),
            "datePosted": item.get("createdAt"),
            "baseSalary": _glints_salary(item),
            "employmentType": job_type,
            "employmentLevel": "Intern" if job_type and job_type.upper() == "INTERNSHIP" else None,
            "experienceRequirements": _glints_experience(item),
        })
    return listing_jobs(records, "Glints", deduplicate=deduplicate)


def parse_glints_detail(html: str, job: Job | None = None, *, today: date | None = None) -> Job:
    page = document(html)
    data = _next_data(page)
    detail = (((data or {}).get("props") or {}).get("pageProps", {}).get("initialData") or {}).get("data")
    detail = detail if isinstance(detail, dict) else {}
    records = list(_json_postings(page))
    if not records:
        raise ValueError("Không tìm thấy JobPosting trong HTML chi tiết")
    detail_id = _text(detail.get("id"))
    if job:
        if job.source != "Glints" or not detail_id or detail_id.lower() != job.source_job_id.lower():
            canon = page.select('link[rel~="canonical"][href]')
            canon_path = _safe_path(canon[0].get("href"), "Glints") if len(canon) == 1 else "—"
            diag = (
                f"listing_id={_safe_token(job.source_job_id)} | "
                f"listing_path={_safe_path(job.url, 'Glints')} | "
                f"jsonld_id={_safe_token(detail_id)} | jsonld_path=— | "
                f"canonical_path={canon_path} | postings={len(records)} | "
                f"reason=Glints __NEXT_DATA__ id không khớp listing"
            )
            raise PostingMismatch("URL hoặc ID chi tiết không khớp với tin đã chọn", diagnostic=diag)
    if detail.get("closedAt"):
        raise PostingExpired("tin tuyển dụng đã đóng")
    status = _text(detail.get("status"))
    if status and status.upper() not in ("OPEN", "ACTIVE"):
        raise PostingExpired(f"tin tuyển dụng ở trạng thái {status}")
    if today is not None:
        for key in ("expiryDate", "endDate"):
            deadline = parse_iso_date(detail.get(key))
            if deadline is not None and deadline < today:
                raise PostingExpired(f"hết hạn ứng tuyển ({deadline.isoformat()})")
    if len(records) != 1:
        raise ValueError("Không xác định được duy nhất một JobPosting phù hợp")
    record = dict(records[0])
    check_deadline(record, today)
    if detail_id:
        record["identifier"] = detail_id
    if job and job.url:
        record["url"] = job.url
    job_type = _text(detail.get("type"))
    if job_type and job_type.upper() == "INTERNSHIP" and not record.get("employmentLevel"):
        record["employmentLevel"] = "Intern"
    return _to_job(record, "Glints", job)
