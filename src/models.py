import json
from dataclasses import dataclass, fields
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Job:
    source: str
    source_job_id: str
    title: str
    company: str | None = None
    location: str | None = None
    url: str | None = None
    description: str | None = None
    posted_at: date | None = None
    salary: str | None = None
    employment_level: str | None = None
    experience_requirements: str | None = None
    employment_type: str | None = None
    estimated_posted_at: date | None = None

    @property
    def job_id(self) -> str:
        return f"{self.source.casefold()}:{self.source_job_id}"


SOURCES = {name.casefold(): name for name in ("ITviec", "TopDev", "Glints", "CareerLink", "JobsGO")}
LOCATIONS = {
    "hanoi": "Hà Nội",
    "ha noi": "Hà Nội",
    "hà nội": "Hà Nội",
    "ho chi minh city": "TP.HCM",
    "da nang": "Đà Nẵng",
}


def parse_job(record: object) -> Job:
    if not isinstance(record, dict):
        raise ValueError("cần một đối tượng JSON")
    unknown = record.keys() - {field.name for field in fields(Job)}
    if unknown:
        raise ValueError(f"trường không hỗ trợ: {', '.join(sorted(unknown))}")

    data = {}
    for key, value in record.items():
        if key == "source_job_id" and type(value) is int and value >= 0:
            value = str(value)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError(f"{key} sai kiểu dữ liệu, cần chuỗi văn bản")
        data[key] = value.strip() or None

    for key in ("source", "source_job_id", "title"):
        if not data.get(key):
            raise ValueError(f"thiếu hoặc để trống {key}")

    source = data["source"].casefold()
    if source not in SOURCES:
        raise ValueError(f"source phải thuộc {', '.join(SOURCES.values())}")
    data["source"] = SOURCES[source]
    if location := data.get("location"):
        data["location"] = LOCATIONS.get(location.casefold(), location)
    for key in ("posted_at", "estimated_posted_at"):
        if not (value := data.get(key)):
            continue
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{key} không phải ngày hợp lệ (YYYY-MM-DD)") from exc
        if parsed.isoformat() != value:
            raise ValueError(f"{key} phải có định dạng YYYY-MM-DD")
        data[key] = parsed
    if data.get("posted_at"):
        data.pop("estimated_posted_at", None)
    if url := data.get("url"):
        try:
            parts = urlsplit(url)
            port = parts.port  # urlsplit chỉ kiểm tra cổng khi truy cập thuộc tính này.
        except ValueError as exc:
            raise ValueError("url không hợp lệ") from exc
        if (parts.scheme not in ("http", "https") or not parts.hostname or port == 0
                or parts.username is not None or any(char.isspace() for char in url)):
            raise ValueError("url phải là liên kết HTTP(S) hợp lệ")
    return Job(**data)


def load_jobs(path: str | Path) -> list[Job]:
    try:
        records = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON không hợp lệ ở dòng {exc.lineno}, cột {exc.colno}") from exc
    if not isinstance(records, list):
        raise ValueError("JSON phải chứa một danh sách công việc")

    jobs = []
    for number, record in enumerate(records, start=1):
        try:
            jobs.append(parse_job(record))
        except ValueError as exc:
            raise ValueError(f"Tin #{number}: {exc}") from exc
    return jobs
