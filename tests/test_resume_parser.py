"""Synthetic PDFs and an offline Gemini response; no local secrets or external requests."""

import base64
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import httpx
import pypdfium2 as pdfium
import pytest

import main
from src.ai import gemini
from src.ai.resume_parser import Profile, parse_resume


PROFILE = {
    "education": ["Sinh viên khoa học máy tính"], "programming_languages": ["Python"],
    "technical_skills": ["Git"], "frameworks_and_libraries": ["PyTorch"],
    "ai_ml_knowledge": ["NLP"], "work_experience": [], "internship_experience": [],
    "certifications": [], "language_skills": [], "achievements": ["Đạt mAP@0.5 = 92%"],
    "projects": [{"name": "Demo", "description": None, "technologies": ["PyTorch"],
                  "responsibilities": ["Huấn luyện mô hình"], "achievements": []}],
}


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini, "ROOT", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-private-key")
    monkeypatch.delenv("GOOGLE_GENAI_HTTP_CLIENT", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: pytest.fail("DNS disabled"))
    monkeypatch.setattr("socket.socket.connect", lambda *a, **k: pytest.fail("Network disabled"))
    send = Mock(side_effect=AssertionError("Unexpected request"))
    monkeypatch.setattr(httpx.Client, "send", send)
    return send


@pytest.fixture
def resume(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    path = folder / "mock-candidate.pdf"
    with pdfium.PdfDocument.new() as pdf:
        pdf.new_page(300, 400).close()
        pdf.save(path)
    return path


def answer(text, finish="STOP"):
    return httpx.Response(200, json={"candidates": [{"finishReason": finish, "content": {
        "role": "model", "parts": [{"text": text}],
    }}]})


@pytest.mark.parametrize("data", [None, b"not a PDF", b"%PDF-1.7\nnot a document\n%%EOF"])
def test_invalid_pdf_never_sent(tmp_path, offline, data):
    path = tmp_path / "resume.pdf"
    if data is not None:
        path.write_bytes(data)
    with pytest.raises(ValueError, match="PDF|tìm thấy"):
        parse_resume(path)
    offline.assert_not_called()


def test_missing_key(resume, offline, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        parse_resume(resume)
    offline.assert_not_called()


@pytest.mark.parametrize("result", [
    httpx.ReadTimeout("fake-private-key"), httpx.Response(429, json={"error": {"message": "private-cv"}}),
    answer("{private-cv"), answer('{}'), answer(json.dumps({name: [] for name in Profile.model_fields})),
    answer(json.dumps(PROFILE | {"projects": [{"name": "missing fields"}]})),
    answer(json.dumps(PROFILE | {"certifications": ["Không có thông tin"]})),
    answer(json.dumps({name: [] for name in Profile.model_fields} | {"language_skills": ["English"]})),
    answer(json.dumps(PROFILE | {"education": [" "]})), answer(json.dumps(PROFILE | {"name": "private-cv"})),
    answer(json.dumps(PROFILE | {"technical_skills": ["private-cv@example.invalid"]})),
    answer(json.dumps(PROFILE), "MAX_TOKENS"),
])
def test_failure_keeps_old_profile(resume, offline, result, monkeypatch, capsys, caplog):
    target = resume.with_name("profile.json")
    old = json.dumps(PROFILE).encode()
    target.write_bytes(old)
    offline.side_effect = [result]
    monkeypatch.setattr(sys, "argv", ["main.py", "profile", "--resume", str(resume)])
    with pytest.raises(SystemExit) as failure:
        main.main()
    assert offline.call_count == 1 and target.read_bytes() == old
    message = str(failure.value) + caplog.text + "".join(capsys.readouterr())
    assert all(secret not in message for secret in ("fake-private-key", "private-cv", "mock-candidate"))
    if isinstance(result, httpx.ReadTimeout):
        assert "Hết thời gian" in message
    elif result.status_code == 429:
        assert "hạn mức" in message


def test_profile_command(resume, offline, monkeypatch, capsys):
    monkeypatch.delenv("GEMINI_API_KEY")
    (gemini.ROOT / ".env").write_text("GEMINI_API_KEY=fake-private-key\nGEMINI_MODEL=gemini-test\n")
    monkeypatch.setattr(sys, "argv", ["main.py", "profile", "--resume", str(resume)])
    offline.side_effect = [answer(json.dumps(PROFILE))]
    assert main.main() == 0
    request = offline.call_args.args[0]
    assert request.url.host == "generativelanguage.googleapis.com" and "gemini-test" in request.url.path
    body = json.loads(request.content)
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json" and "projects" in config["responseJsonSchema"]["required"]
    pdf = body["contents"][0]["parts"][0]["inlineData"]
    assert pdf["mime_type"] == "application/pdf" and base64.urlsafe_b64decode(pdf["data"]) == resume.read_bytes()
    target = resume.with_name("profile.json")
    assert json.loads(target.read_text(encoding="utf-8")) == PROFILE and not target.stat().st_mode & 0o077
    output = "".join(capsys.readouterr())
    assert "data/profile.json" in output and "PyTorch" not in output and "fake-private-key" not in output


def test_recheck_directory_after_request(resume, offline, tmp_path):
    directory = resume.parent
    other = tmp_path / "elsewhere"
    other.mkdir()

    def swap_directory(*args, **kwargs):
        directory.rename(tmp_path / "original")
        directory.symlink_to(other, target_is_directory=True)
        return answer(json.dumps(PROFILE))

    offline.side_effect = swap_directory
    with pytest.raises(ValueError, match="không an toàn"):
        parse_resume(resume)
    assert not list(other.iterdir())


def test_atomic_write_failure(resume, offline, monkeypatch):
    target = resume.with_name("profile.json")
    old = json.dumps(PROFILE).encode()
    target.write_bytes(old)
    offline.side_effect = [answer(json.dumps(PROFILE | {"projects": []}))]
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("disk error")))
    with pytest.raises(OSError):
        parse_resume(resume)
    assert target.read_bytes() == old
    assert set(target.parent.iterdir()) == {target, resume}
