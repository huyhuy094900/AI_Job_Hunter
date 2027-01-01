"""Đọc dữ liệu tìm kiếm TopDev từ HTML được cung cấp, không chạy JavaScript."""

import re
from datetime import datetime
from json import JSONDecoder

from src.models import Job
from src.parsers.posting import document, listing_jobs, parse_detail


def _arrays(text: str, prefix: str):
    decoder = JSONDecoder()
    for match in re.finditer(prefix + r"\s*(?=\[)", text):
        try:
            items, _ = decoder.raw_decode(text, match.end())
        except (ValueError, RecursionError):
            continue
        yield items


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _locations(addresses: dict) -> list[str]:
    regions = addresses.get("address_region_array")
    if isinstance(regions, list):
        names = [name for name in regions if isinstance(name, str) and name.strip()]
        if names:
            return names
    entries = addresses.get("collection_addresses")
    if not isinstance(entries, list):
        return []
    provinces = (_mapping(_mapping(entry).get("province")).get("value") for entry in entries)
    return [name for name in provinces if isinstance(name, str) and name.strip()]


def _posted(value) -> str | None:
    # ponytail: Chỉ nhận DD-MM-YYYY; thêm định dạng khi có mẫu TopDev xác nhận.
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), "%d-%m-%Y").date().isoformat()
    except ValueError:
        return None


def _record(row: dict) -> dict:
    company = _mapping(row.get("company")).get("display_name")
    salary = _mapping(row.get("salary"))
    amount = salary.get("value") if not salary.get("is_negotiable") else None
    levels = (row.get("employment_level") or row.get("employmentLevel") or row.get("job_levels")
              or row.get("levels") or row.get("job_level") or row.get("level"))
    names = []
    for level in levels if isinstance(levels, list) else [levels]:
        if isinstance(level, dict):
            level = level.get("value") or level.get("name")
        if isinstance(level, str) and level.strip():
            names.append(level.strip())
    return {
        "identifier": row.get("id"),
        "title": row.get("title"),
        "url": row.get("detail_url"),
        "hiringOrganization": company if isinstance(company, str) else None,
        "jobLocation": _locations(_mapping(row.get("addresses"))),
        "datePosted": _posted(_mapping(row.get("published")).get("date")),
        "baseSalary": amount if type(amount) in (str, int, float) else None,
        "employmentLevel": ", ".join(names) or None,
    }


def parse_topdev_search(html: str, *, deduplicate: bool = True) -> list[Job]:
    """Chỉ trả danh sách rỗng khi có mảng jobs rỗng rõ ràng."""
    chunks = []
    for script in document(html).find_all("script"):
        for chunk in _arrays(script.string or "", r"\bself\.__next_f\.push\s*\("):
            if (len(chunk) == 2 and type(chunk[0]) is int and chunk[0] == 1
                    and isinstance(chunk[1], str)):
                chunks.append(chunk[1])

    empty = False
    for rows in _arrays("".join(chunks), r'"jobs"\s*:'):
        if not rows:
            empty = True
            continue
        # Các danh sách bên lề cũng có khóa jobs nhưng không có job_category_id.
        if all(isinstance(row, dict) and "job_category_id" in row for row in rows):
            return listing_jobs([_record(row) for row in rows], "TopDev", deduplicate=deduplicate)
    if empty:
        return []
    raise ValueError("Không nhận diện được danh sách kết quả tìm kiếm TopDev")


def parse_topdev_detail(html: str, job: Job | None = None) -> Job:
    return parse_detail(html, "TopDev", job)
