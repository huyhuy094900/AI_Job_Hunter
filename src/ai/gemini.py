"""One Gemini Developer API request; callers validate the returned JSON."""

import os
import re
from pathlib import Path

import httpx
from dotenv import dotenv_values
from google import genai
from google.genai import errors, types

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "gemini-3.1-flash-lite"


class TemporaryError(RuntimeError):
    """Transient failure; the caller decides whether it is safe to retry."""


def generate_json(instruction: str, contents: str | types.Part, schema: dict) -> str:
    settings = dotenv_values(ROOT / ".env", interpolate=False) | os.environ
    key = (settings.get("GEMINI_API_KEY") or "").strip()
    if not key:
        raise ValueError("Chưa cấu hình GEMINI_API_KEY trong môi trường hoặc .env.")
    model = (settings.get("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise ValueError("GEMINI_MODEL không hợp lệ.")

    try:
        # Dùng HTTPX trực tiếp để không phụ thuộc vào proxy hay cấu hình máy chủ từ môi trường.
        with httpx.Client(timeout=60, trust_env=False) as http:
            options = types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com", httpx_client=http,
                timeout=60_000, retry_options=types.HttpRetryOptions(attempts=1),
            )
            with genai.Client(api_key=key, vertexai=False, http_options=options) as client:
                response = client.models.generate_content(
                    model=model, contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=instruction, response_mime_type="application/json",
                        response_json_schema=schema, max_output_tokens=8192,
                    ),
                )
    except (httpx.TimeoutException, TimeoutError):
        raise TemporaryError("Hết thời gian chờ Gemini.") from None
    except errors.APIError as exc:
        if exc.code in (401, 403):
            message = "Gemini từ chối truy cập. Kiểm tra API key và quyền của dự án."
        elif exc.code == 429:
            message = "Gemini đã đạt giới hạn yêu cầu hoặc hạn mức sử dụng."
        elif exc.code in (408, 504):
            message = "Hết thời gian chờ Gemini."
        else:
            message = "Gemini không xử lý được yêu cầu. Kiểm tra model, API key và dịch vụ."
        if exc.code in (408, 429, 500, 502, 503, 504):
            raise TemporaryError(message) from None
        raise RuntimeError(message) from None
    except httpx.HTTPError:
        raise RuntimeError("Không thể kết nối an toàn tới Gemini.") from None
    except Exception:
        # Thông báo gốc của SDK có thể chứa dữ liệu yêu cầu hoặc phản hồi.
        raise RuntimeError("Lỗi SDK Gemini. Kiểm tra phiên bản thư viện và cấu hình.") from None

    if not response.candidates or response.candidates[0].finish_reason != types.FinishReason.STOP:
        raise RuntimeError("Gemini không trả kết quả hoàn chỉnh hoặc đã chặn yêu cầu.")
    text = response.text
    if not text:
        raise RuntimeError("Gemini trả về kết quả trống.")
    return text
