import json
from collections import Counter
from datetime import date, timedelta

import pytest

from main import MOCK_JOBS
from src.filters import Reason, filter_jobs, load_config
from src.models import Job, load_jobs


TODAY = date(2026, 5, 12)
CONFIG = load_config()


def decide(**changes):
    fields = dict(source="ITviec", source_job_id="1", title="AI Intern",
                  location="Hà Nội", posted_at=TODAY)
    job = Job(**(fields | changes))
    return filter_jobs([job], CONFIG, today=TODAY)[0].reason


def test_mock_report_and_duplicates():
    jobs = load_jobs(MOCK_JOBS)
    results = filter_jobs(jobs, CONFIG, today=TODAY)
    assert Counter(d.reason for d in results) == {
        Reason.DUPLICATE: 1, Reason.LOCATION: 3, Reason.ROLE: 2,
        Reason.EXPERIENCE: 3, Reason.REVIEW: 2, Reason.PASSED: 7,
    }
    assert results[14].reason == Reason.DUPLICATE
    assert results[16].reason == Reason.PASSED  # Cùng vị trí, khác nguồn.
    assert "3 năm" in results[6].detail
    assert "thiếu ngày đăng" in results[15].detail
    passed = [d.job.job_id for d in results if d.reason == Reason.PASSED]
    assert len(set(passed)) == len(passed)
    assert filter_jobs(jobs, CONFIG, today=TODAY) == results
    assert filter_jobs([], CONFIG, today=TODAY) == []


@pytest.mark.parametrize("location", ["Hà Nội", "HA NOI", "Hanoi", "TP.HCM / Hà Nội", "Remote (Ha Noi)"])
def test_hanoi(location):
    assert decide(location=location) == Reason.PASSED


@pytest.mark.parametrize("location", [
    "TP.HCM", "Đà Nẵng", "Huế", "Singapore", "Vietnam", "Remote", "Remote, Vietnam",
    "Hanoian", "Đà Nẵng (không tuyển tại Hà Nội)",
])
def test_not_hanoi(location):
    assert decide(location=location) == Reason.LOCATION


@pytest.mark.parametrize("title", [
    "AI Intern", "Thực tập sinh ML", "TTS NLP", "Generative AI Fresher", "GenAI Internship",
    "Computer Vision Intern", "LLM Engineer - New Graduate", "Fresher - Kỹ sư học máy",
    "Xử lý ngôn ngữ tự nhiên (Thực tập)", "Thuc tap sinh Tri tue nhan tao",
])
def test_bilingual_roles_and_levels(title):
    assert decide(title=title) == Reason.PASSED


@pytest.mark.parametrize("title", [
    "Data Analyst", "Data Engineer (AI)", "Backend Developer for AI", "Front-End Developer",
    "Email Intern", "HTML Developer", "AI Product Designer", "AI Content Writer", "QA Intern - AI team",
])
def test_unrelated_titles_even_when_jd_mentions_ai(title):
    assert decide(title=title, employment_level="Intern", description="AI, NLP, ML") == Reason.ROLE


@pytest.mark.parametrize("level", [
    "Junior", "Middle", "Senior", "Staff", "Principal", "Lead", "Manager", "Director", "Trưởng nhóm",
])
def test_blocked_level_beats_positive_evidence(level):
    assert decide(title=f"{level} AI Engineer", employment_level="Fresher") == Reason.EXPERIENCE
    assert decide(employment_level=level) == Reason.EXPERIENCE


@pytest.mark.parametrize("description", [
    "Cần ít nhất 3 năm kinh nghiệm.", "2–4 years of experience required.",
    "Yêu cầu 3 tháng kinh nghiệm với NLP.", "Minimum 2+ years of hands-on experience.",
    "Kinh nghiệm: từ 2 năm.", "Tuyển Senior AI Engineer.", "Cấp độ: Junior.",
    "Looking for a principal engineer.", "Không nhận thực tập sinh.",
    "We require 2+ years in ML.", "Yêu cầu từ 2 năm làm việc với NLP.",
    "We are looking for an experienced Senior AI Engineer.", "3+ years of relevant experience",
    "Kinh nghiệm: 3 năm", "At least 2 years’ experience with Python.",
    "Yêu cầu tối thiểu 1 năm kinh nghiệm", "Ưu tiên ứng viên có 1 năm kinh nghiệm; bắt buộc 6 tháng kinh nghiệm.",
])
def test_required_experience_overrides_intern_title(description):
    assert decide(description=description) == Reason.EXPERIENCE


@pytest.mark.parametrize("description", [
    "Thực tập 3 tháng. Được hướng dẫn bởi Senior AI Engineer.", "Làm việc cùng trưởng nhóm.",
    "0-1 years of experience.", "2 years of experience preferred, not required.",
    "Có 1 năm kinh nghiệm là lợi thế.", "Không yêu cầu kinh nghiệm.",
    "Ưu tiên ứng viên có 1 năm kinh nghiệm",
    "Công ty có 10 năm kinh nghiệm trong lĩnh vực AI.", "Không tuyển Senior.",
    "Có thể thực tập tối thiểu 3 tháng.", "Thời gian thực tập: ít nhất 6 tháng.",
    "At least 3 months of internship availability.", "Internship duration: minimum 3 months.",
])
def test_not_a_required_level(description):
    assert decide(description=description) == Reason.PASSED


@pytest.mark.parametrize("description", ["Tuyển thực tập sinh.", "Chấp nhận ứng viên mới tốt nghiệp.", "Open to fresh graduates."])
def test_jd_provides_missing_level(description):
    assert decide(title="AI Engineer", description=description) == Reason.PASSED


def test_unknown_fields_and_age_boundary():
    assert decide(location=None) == Reason.REVIEW
    assert decide(title="AI Engineer", description="Phát triển mô hình gợi ý.") == Reason.REVIEW
    assert decide(posted_at=None) == Reason.REVIEW
    assert decide(posted_at=TODAY + timedelta(days=1)) == Reason.REVIEW
    assert decide(posted_at=TODAY - timedelta(days=30)) == Reason.PASSED
    assert decide(posted_at=TODAY - timedelta(days=31)) == Reason.OLD


def test_config_changes_without_python_edits(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(CONFIG | {"max_age_days": 0, "score_threshold": 10}), encoding="utf-8")
    jobs = load_jobs(MOCK_JOBS)
    results = filter_jobs(jobs, load_config(path), today=TODAY)
    assert results[0].reason == Reason.OLD
    assert results[4].reason == Reason.PASSED  # Ngưỡng điểm chưa tham gia lọc.


@pytest.mark.parametrize(("field", "invalid"), [
    ("max_age_days", -1), ("max_age_days", True), ("score_threshold", 11),
    ("score_threshold", "6.5"), ("roles", "AI"), ("allowed_levels", [""]),
])
def test_invalid_config(tmp_path, field, invalid):
    path = tmp_path / "config.yaml"
    path.write_text(json.dumps(CONFIG | {field: invalid}), encoding="utf-8")
    with pytest.raises(ValueError, match=field):
        load_config(path)
