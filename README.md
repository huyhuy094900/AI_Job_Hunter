# AI Job Hunter

## Project Overview

A Python CLI for finding **AI and machine learning internships and fresher roles in Hanoi**. It explains why a listing passes or fails the filters and can extract a structured profile from a PDF resume. The two workflows run independently. The user decides where to apply and submits applications manually.

## Current Features

- Normalize listings from ITviec, Glints, CareerLink and JobsGO (while preserving historical TopDev rows), deduplicate by source and posting ID, and flag missing or conflicting information.
- Check location, role, seniority and posting age. Explicit experience requirements can disqualify a listing even if the title says “Intern”.
- Extract a resume with Gemini Structured Output. Validate the response with Pydantic before atomically replacing the local profile.
- Store job records and user decisions through a PostgreSQL module. Updating a listing preserves saved, skipped and applied states.

## Architecture

| Component | Responsibility |
| --- | --- |
| [CLI](main.py) | Selects a command or runs the offline demo. |
| [Collectors](src/collectors/) and [parsers](src/parsers/) | Collectors handle access checks and HTTP limits. Parsers read supplied HTML, embedded Next.js data and JSON-LD without network access or JavaScript execution. |
| [Models](src/models.py) and [filters](src/filters.py) | Normalize each `Job`, filter listings, then check the detailed description and experience requirements. |
| [Gemini client](src/ai/gemini.py) and [resume parser](src/ai/resume_parser.py) | Send a PDF on request, validate the result and save `data/profile.json` locally. |
| [Database](src/database.py) | Provides job storage and status operations independently of the CLI. |

## Tech Stack

Python 3.12 · Beautiful Soup · Google GenAI SDK · Pydantic · PDFium · Supabase PostgreSQL · Psycopg · pytest

## Installation

From the repository root on macOS or Linux:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py --as-of 2026-05-12
```

The demo uses 18 synthetic listings and needs no credentials. The fixed date keeps the sample jobs within the age window. Without `--as-of`, the CLI uses today's date.

## Configuration

[config.yaml](config.yaml) uses JSON syntax, a subset of YAML 1.2. It defines search keywords, allowed and excluded roles and levels, and a 30-day age limit. The matcher applies `score_threshold` (6.5 by default) only after mandatory conditions pass. It never overrides the initial filters.

For optional services, create a local environment file **without overwriting an existing one**:

```sh
(umask 077; test -e .env || cp .env.example .env)
```

Environment variables override `.env`. Keep secrets out of Git, shell commands and logs. Store real resumes and profiles in `data/`, not in `tests/fixtures/`.

### Gemini (resume extraction and matching)

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), restrict it to the Gemini API and set `GEMINI_API_KEY` in `.env`. `GEMINI_MODEL` defaults to `gemini-3.1-flash-lite`. Choose a model that supports both PDF input and structured output.

**The entire PDF is sent to Google**, including details omitted from the output. Use a synthetic or redacted resume on the free tier, where content may be reviewed or used for product improvement. Paid requests can incur token charges and may be logged for abuse monitoring. Review [terms](https://aistudio.google.com/docs/terms) and [pricing](https://aistudio.google.com/docs/pricing) before sending a document.

### Supabase (optional, not required for the CLI or tests)

1. Create a [Supabase project](https://supabase.com/dashboard). Review [sql/schema.sql](sql/schema.sql) and run it once in the SQL Editor on a fresh project. It creates the restricted `job_hunter_bot` role, `job_hunter.jobs` and row-level security policies. Stop if those objects already exist.
2. In **Connect**, use the session pooler or direct PostgreSQL connection on port 5432. Download the project CA certificate to `private/supabase-ca.crt` for direct connections. The session pooler can also use system roots. Keep `sslmode=verify-full`.
3. Use `psql` as an administrator to set a separate bot password with `\password job_hunter_bot`. For example, with the session pooler and libpq 16+, replace the placeholders and enter the admin password at the prompt:

   ```sh
   psql -W 'host=POOLER_HOST port=5432 dbname=postgres user=postgres.PROJECT_REF sslmode=verify-full sslrootcert=system'
   ```

4. Set `SUPABASE_DB_HOST` (hostname only), `SUPABASE_DB_USER` (`job_hunter_bot.PROJECT_REF` for the pooler or `job_hunter_bot` for direct access) and `SUPABASE_DB_PASSWORD` in `.env`. Never use the admin account in the app. To test live read access explicitly, run `python -c 'from src.database import check_connection; print(check_connection())'`.

## Usage

**Offline** — inspect sample listings and filter decisions:

```sh
python main.py --itviec-html tests/fixtures/itviec_search.html --details-dir tests/fixtures/itviec_details --as-of 2026-05-12
python main.py --itviec-file tests/fixtures/itviec.json --as-of 2026-05-12
```

**Resume extraction** — place an unlocked PDF (up to 10 MiB and 20 pages) in `data/`. Run only if you agree to send it to Google:

```sh
python main.py profile --resume data/resume.pdf
```

Review `data/profile.json` locally against the resume. Verify skills and achievements, and keep personal projects separate from work and internships. Missing lists should be empty. Errors leave the previous profile intact. The command does not write to Supabase.

**Collection status** — `python main.py collect --source all` also accepts `itviec`, `glints`, `careerlink`, `jobsgo` (and `--keyword` for any keyword in `config.yaml`). A failure in one source does not stop the remaining sources. The CLI explains why and exits with code `1` when no source can run, rather than reporting zero matches.

**Search pipeline** — run from the repository root:

```sh
python main.py run --mock          # synthetic listings/profile, mock Gemini and in-memory DB
python main.py run --mock --limit 5
python main.py run --limit 5       # reports disabled sources while HTTP is pending
```

Mock runs use 2026-05-12 and discard their database on exit. They never read the real profile, secrets or match cache. `--limit` bounds new evaluations, not collection or cached results. `Pending` counts deferred and failed evaluations; `Failed` is the failed subset. `Missing Data` is separate. Counts start at the parser output, after any within-page deduplication.

Before a live run, review the profile and schema. On an existing pre-08 database, apply **only** the phase 08 `ALTER TABLE` and grants at the end of [schema.sql](sql/schema.sql) in a transaction, not the initial setup. Live access requires both per-source approval and explicit `--confirm-services` consent to contact approved sites, read and write Supabase, and send profile and job data to Gemini. Never enable a source until access and URLs are verified.

## Telegram cá nhân (giai đoạn 09–11)

1. Mở [@BotFather](https://t.me/BotFather) trong Telegram, gửi `/newbot`, đặt tên và username kết thúc bằng `bot`. Chép token **chỉ vào `.env` cục bộ** theo [.env.example](.env.example). Nếu đã có `.env`, chỉ thêm các biến còn thiếu. Không gửi token qua chat, dán vào URL hay ghi vào Git. Nếu lộ, dùng `/revoke` ở BotFather.
2. Để `TELEGRAM_ENABLED=false`. Mở **chat riêng** với bot mới, gửi một chuỗi ngẫu nhiên tự chọn. Khi bot chưa chạy polling và bạn đồng ý kết nối Telegram, chạy đoạn sau trong môi trường ảo tại thư mục dự án. Nhập lại đúng chuỗi, không nhập token. Chỉ lấy hai ID của tin nhắn đó; không chia sẻ chúng. Nếu không thấy kết quả, kiểm tra bot không có webhook hay phiên polling khác và gửi lại tin mới.

```sh
python - <<'PY'
import asyncio, logging, os
from getpass import getpass
from dotenv import load_dotenv
from telegram import Bot
load_dotenv('.env', interpolate=False)
logging.disable(logging.CRITICAL)
async def identify():
    marker = getpass('Chuỗi vừa gửi cho bot: ')
    async with Bot(os.environ['TELEGRAM_BOT_TOKEN']) as bot:
        for update in await bot.get_updates(timeout=5, allowed_updates=['message']):
            m = update.message
            if m and m.chat.type == 'private' and marker and m.text == marker:
                print('TELEGRAM_USER_ID=', m.from_user.id, sep='')
                print('TELEGRAM_CHAT_ID=', m.chat.id, sep='')
                return
        print('Chưa tìm thấy tin nhắn.')
try:
    asyncio.run(identify())
except Exception:
    print('Kiểm tra token, kết nối và trạng thái polling/webhook.')
PY
```

3. Ghi hai ID vào `.env`, cấu hình Supabase như trên. Chỉ khi cho phép **đọc Supabase và gửi dữ liệu việc làm tới Telegram**, đặt `TELEGRAM_ENABLED=true` rồi chạy `python main.py bot`. Dừng bằng Ctrl+C. [Polling](https://docs.python-telegram-bot.org/en/v22.8/telegram.ext.application.html#telegram.ext.Application.run_polling) là bot chủ động hỏi Telegram để nhận cập nhật, phù hợp chạy local. [Webhook](https://core.telegram.org/bots/api#setwebhook) là Telegram đẩy cập nhật tới máy chủ HTTPS công khai; không dùng đồng thời với polling.
4. `/start` và `/help` hiển thị hướng dẫn. `/jobs` đọc lượt `run` thật thành công gần nhất trên máy này (`data/latest_search.json` chỉ chứa thống kê và ID) rồi đối chiếu Supabase. Nếu chưa có file, bot đọc tin đã chấm còn hạn trong database, không suy đoán tổng thu thập. `run --mock` không thay dữ liệu thật. `/saved` và `/applied` truy vấn trực tiếp Supabase (giữ dữ liệu lịch sử quá 30 ngày và không phụ thuộc `latest_search.json`). `/stats` chạy truy vấn đếm tổng hợp trong database. Các lệnh tương tác không gửi thông báo tự động và không đổi `notified_at`.
5. Nút URL mở trang tuyển dụng, không đánh dấu ứng tuyển. Các nút **Lưu lại / Bỏ lưu**, **Bỏ qua** và **Tôi đã ứng tuyển** (có bước xác nhận, lưu `applied_at` và hiển thị theo `Asia/Ho_Chi_Minh`) cập nhật trực tiếp `user_status` trong Supabase; trạng thái `applied` không bị ghi đè hay đặt lại thời gian. Nút **✍️ AI hỗ trợ ứng tuyển** (trên `/jobs` và `/saved`) chỉ gọi Gemini khi bạn chọn xong chức năng (Cover Letter, Email, Gợi ý CV) và ngôn ngữ (Tiếng Việt / English), đọc từ `data/profile.json` (không phân tích lại PDF) và lưu cache trong bộ nhớ theo phiên bản hồ sơ + JD. Toàn bộ tin nhắn chính giữ `protect_content=True`; khi cần sao chép, bấm **📋 Gửi bản dễ sao chép** để nhận bản nháp `<pre>` từ cache. Test ngoại tuyến: `python -m pytest -q tests/test_bot.py tests/test_application_assistant.py` (không cần token).

## Testing

```sh
python -m pytest -q
```

Tests use synthetic listings, generated PDFs, mocked Gemini responses and an in-memory database. No live credentials are needed. [mock_profile.json](tests/fixtures/mock_profile.json) shows a fictional entry-level profile in the resume parser's output format.

## Current Limitations

- Apply [sql/migrations/001_add_sources.sql](sql/migrations/001_add_sources.sql) once on existing Supabase databases before saving Glints, CareerLink or JobsGO jobs.
- Schema validation cannot verify that every extracted fact is true. Offline tests do not verify a live Gemini account or Supabase permissions.

## Project Status

Phase 08: [run_pipeline](src/pipeline.py) checks history before downloading details, stores complete candidates before applying the budget, and retries unscored jobs within the age window. [match_jobs](src/ai/job_matcher.py) evaluates up to 30 uncached jobs by default in batches of four. Keep the private `data/matches/` cache out of Git. `result.ready` contains newly saved `(Job, Match)` pairs in descending score order, only when eligible and at or above the configured threshold.

Phase 09: [Telegram bot](src/bot/) provides owner-only access via local polling. The pipeline does not send notifications, schedule runs or submit applications.

Phase 10: Interactive Telegram job tracker adds Save/Unsave, Skip, two-step Apply confirmation (`Asia/Ho_Chi_Minh` timestamp, immutable `applied` state), `/saved`, `/applied`, and SQL aggregate `/stats` on the existing Supabase schema (no new migration required).

Phase 11: On-demand [AI Application Assistant](src/ai/application_assistant.py) generates Cover Letters, Email drafts (Subject + Body), and CV tailoring suggestions in Vietnamese or English via Gemini structured output with bounded in-memory caching, strict prompt-injection/URL guards, and opt-in copyable drafts. Never runs inside the search pipeline and never sends emails or modifies CV files.
