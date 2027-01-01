import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

from src.models import Job


class Reason(StrEnum):
    DUPLICATE = "Duplicate"
    LOCATION = "Wrong location"
    ROLE = "Wrong role"
    EXPERIENCE = "Wrong experience"
    REVIEW = "Need more information"
    OLD = "Too old"
    PASSED = "Passed filters"


@dataclass(frozen=True)
class Decision:
    job: Job
    reason: Reason
    detail: str = ""


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.casefold().replace("đ", "d"))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _words(text: str) -> str:
    return re.sub(r"[\W_]+", " ", _fold(text)).strip()


def _match(text: str, phrases: list[str]) -> str | None:
    words = f" {_words(text)} "
    return next((term for term in phrases if f" {_words(term)} " in words), None)


def _has_location(location: str, locations: list[str]) -> bool:
    for part in re.split(r"[,;/|]", location):
        words = _words(part)
        if re.search(r"\b(?:khong|ngoai tru|except|excluding|not)\b", words):
            continue
        if _match(words, locations):
            return True
    return False


def load_config(path: Path = Path(__file__).resolve().parents[1] / "config.yaml") -> dict:
    # ponytail: Chỉ đọc cú pháp JSON của YAML 1.2; dùng PyYAML safe_load khi cần YAML dạng khối.
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: cần cú pháp JSON, dòng {exc.lineno}, cột {exc.colno}") from exc
    if not isinstance(config, dict):
        raise ValueError("Cấu hình phải là một đối tượng")
    age = config.get("max_age_days")
    if type(age) is not int or age < 0:
        raise ValueError("max_age_days phải là số nguyên không âm")
    score = config.get("score_threshold")
    if type(score) not in (int, float) or not 0 <= score <= 10:
        raise ValueError("score_threshold phải là số từ 0 đến 10")
    for key in ("search_keywords", "locations", "roles", "excluded_roles", "allowed_levels", "excluded_levels"):
        terms = config.get(key)
        if not isinstance(terms, list) or not terms or not all(isinstance(t, str) and _words(t) for t in terms):
            raise ValueError(f"{key} phải là danh sách các cụm từ không rỗng")
    sched = config.get("scheduler")
    if sched is not None:
        if not isinstance(sched, dict):
            raise ValueError("scheduler phải là một đối tượng")
        interval = sched.get("interval_hours", 72)
        if type(interval) not in (int, float) or interval <= 0:
            raise ValueError("scheduler.interval_hours phải là số dương")
        limit = sched.get("score_limit", 15)
        if type(limit) is not int or limit < 1:
            raise ValueError("scheduler.score_limit phải là số nguyên dương")
        timeout = sched.get("run_timeout_seconds", 900)
        if type(timeout) not in (int, float) or timeout <= 0:
            raise ValueError("scheduler.run_timeout_seconds phải là số dương")
        backoff = sched.get("retry_backoff_minutes", [60, 240])
        if not isinstance(backoff, list) or not all(type(m) in (int, float) and m > 0 for m in backoff):
            raise ValueError("scheduler.retry_backoff_minutes phải là danh sách số dương")
        poll = sched.get("poll_check_seconds", 60)
        if type(poll) not in (int, float) or poll <= 0:
            raise ValueError("scheduler.poll_check_seconds phải là số dương")
    return config


# Đọc cả khoảng để không hiểu nhầm “0–2 năm” thành yêu cầu tối thiểu 2 năm.
_DURATION = re.compile(
    r"\b(\d+(?:[.,]\d+)?)\s*(?:(?:[-–—]|den|to)\s*\d+)?\s*\+?\s*"
    r"(?:nam|thang|years?|yrs?|months?)\b"
)


def _required_experience(description: str) -> str | None:
    for clause in re.split(r"[;\n]|[.!?]\s+", unicodedata.normalize("NFC", description)):
        folded = _fold(clause)
        for duration in _DURATION.finditer(folded):
            if float(duration[1].replace(",", ".")) == 0:
                continue
            before = _words(folded[:duration.start()])
            after = _words(folded[duration.end():])
            if re.search(r"\b(?:uu tien(?: ung vien)?(?: da)?(?: co)?(?: tu| it nhat| toi thieu)?|"
                         r"prefer(?:red)?(?: candidates?)?(?: with)?)$", before):
                continue
            if re.search(r"\b(?:khong yeu cau|khong can|toi da|up to|at most|cong ty co|company has)$", before):
                continue
            if re.search(r"\b(?:la (?:mot )?loi the|khong bat buoc|preferred|optional|a plus)\b", after):
                continue
            if (re.search(r"\b(?:kinh nghiem(?: tu)?|experience)$", before)
                    or re.match(r"(?:kinh nghiem|lam viec|(?:of )?(?:work |professional |hands on |relevant )?experience)\b", after)):
                return clause[duration.start():duration.end()]
            if re.search(r"\b(?:thuc tap|internship|duration|availability|cam ket)\b", f"{before} {after}"):
                continue
            if re.search(r"\b(?:toi thieu|it nhat|at least|minimum(?: of)?|require[ds]?|yeu cau(?: tu)?)$", before):
                return clause[duration.start():duration.end()]
    return None


def _jd_level(description: str, terms: list[str]) -> str | None:
    # Chỉ xét cụm mô tả cấp tuyển, không suy ra cấp độ từ “làm việc cùng Senior”.
    for line in re.split(r"[.;!?\n]", description):
        words = _words(line)
        for term in terms:
            prefix, found, _ = f" {words} ".partition(f" {_words(term)} ")
            if not found or re.search(r"\b(?:khong|not|no)\b", prefix):
                continue
            if not prefix or re.search(
                r"\b(?:tuyen|tuyen dung|vi tri|cap do|yeu cau|chap nhan|sinh vien|ung vien|"
                r"hiring|level|looking for|open to|accept)(?: an?| the)?(?: experienced)?$", prefix
            ):
                return term
    return None


def _evaluate(job: Job, config: dict, today: date) -> Decision:
    if job.location and not _has_location(job.location, config["locations"]):
        return Decision(job, Reason.LOCATION, job.location)
    if _match(job.title, config["excluded_roles"]) or not _match(job.title, config["roles"]):
        return Decision(job, Reason.ROLE, job.title)

    level = job.employment_level or ""
    jd = "\n".join(filter(None, (job.description, job.experience_requirements)))
    excluded = config["excluded_levels"]
    conflict = (_match(level, excluded) or _match(job.title, excluded)
                or _jd_level(jd, excluded) or _required_experience(jd))
    if conflict:
        return Decision(job, Reason.EXPERIENCE, conflict)

    allowed = config["allowed_levels"]
    for term in allowed:
        if re.search(rf"\b(?:khong nhan|khong tuyen|khong chap nhan|no|not for) {_words(term)}\b", _words(jd)):
            return Decision(job, Reason.EXPERIENCE, f"JD không nhận {term}")
    missing = []
    if not job.location:
        missing.append("thiếu địa điểm")
    if not (_match(level, allowed) or _jd_level(jd, allowed) or _match(job.title, allowed)):
        missing.append("chưa rõ cấp độ")
    if job.posted_at is None:
        missing.append("chưa có ngày đăng chính xác" if job.estimated_posted_at else "thiếu ngày đăng")
    elif job.posted_at > today:
        missing.append("ngày đăng sau ngày đối chiếu")
    if missing:
        return Decision(job, Reason.REVIEW, ", ".join(missing))

    age = (today - job.posted_at).days
    if age > config["max_age_days"]:
        return Decision(job, Reason.OLD, f"{age} ngày")
    return Decision(job, Reason.PASSED)


def has_description(job: Job) -> bool:
    jd = (job.description or "").strip()
    # ponytail: Sàng lọc đoạn ngắn/cắt cụt; hiệu chỉnh khi có mẫu thật được phép.
    return len(jd.split()) >= 10 and jd.casefold() != job.title.casefold() and not jd.endswith(("...", "…"))


def check_description(checked: Decision) -> Decision:
    if checked.reason != Reason.PASSED:
        return checked
    job = checked.job
    if not has_description(job):
        return Decision(job, Reason.REVIEW, "thiếu mô tả công việc đáng tin cậy")
    if not job.url:
        return Decision(job, Reason.REVIEW, "thiếu URL công việc")
    return checked


def filter_jobs(jobs: list[Job], config: dict, *, today: date) -> list[Decision]:
    seen = set()
    decisions = []
    for job in jobs:
        if job.job_id in seen:
            decisions.append(Decision(job, Reason.DUPLICATE))
        else:
            seen.add(job.job_id)
            decisions.append(_evaluate(job, config, today))
    return decisions
