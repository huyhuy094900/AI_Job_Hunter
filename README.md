# AI Job Hunter

## Project Overview

**AI Job Hunter** is a personal, single-user Python assistant for discovering, filtering, evaluating, and tracking **AI / Machine Learning Intern and Fresher** roles in **Hanoi**.

The system collects postings from approved Vietnamese tech job boards, applies strict rule-based filters, scores eligible listings against a structured candidate profile using **Google Gemini**, stores jobs and decisions in **Supabase PostgreSQL**, and delivers interactive job management and on-demand application drafting through a private **Telegram Bot**. The user always makes the final decision and submits every application manually.

## Features

- **Multi-source collection & parsing**: Supports **ITviec, Glints, CareerLink, and JobsGO** (with historical **TopDev** records preserved in the database). Collectors enforce `robots.txt`, rate limits, and per-source request budgets (`max_requests: 30`); parsers process supplied HTML/JSON-LD/Next.js data without executing JavaScript.
- **Deterministic mandatory filtering**: Enforces Hanoi location, AI/ML role match, Intern/Fresher seniority (catching explicit experience requirements inside JDs), valid posting age (≤ 30 days), and complete job descriptions before scoring.
- **Gemini Resume Parser & Job Matcher**: Extracts a privacy-scrubbed structured profile (`data/profile.json`) from a local PDF resume using Pydantic-validated structured output, then scores eligible JDs from `0–10` with a hard `6.5` threshold and `eligible=true` gate.
- **Interactive Telegram Job Tracker**: Owner-only private chat bot with pagination, multi-page JD viewer, validated source apply links, **Save / Unsave**, **Skip**, two-step **Mark as Applied** (immutable `applied_at` displayed in `Asia/Ho_Chi_Minh`), `/saved`, `/applied`, and SQL-aggregated `/stats`.
- **On-Demand AI Application Assistant**: Generates tailored **Cover Letters**, **Application Emails** (separate Subject & Body), and **CV Tailoring Suggestions** in Vietnamese or English *only* when explicitly requested from `/jobs` or `/saved`, backed by a bounded in-memory LRU cache and opt-in copyable drafts.
- **72-Hour Persistent Scheduler & Notifications**: Opt-in UTC scheduler integrated with Telegram polling, cross-process PostgreSQL locking (preventing collisions between scheduler, `/search`, and CLI `run`), missed-schedule single catch-up, bounded failure backoff, and automatic digest notifications for newly matched and previously unnotified jobs.

## Architecture

```text
72h Scheduler / /search / CLI run
   │
   ▼
Collectors (ITviec, Glints, CareerLink, JobsGO) ──▶ Pure HTML/JSON-LD Parsers
   │
   ▼
Deduplication & Mandatory Rule Filters (Hanoi · AI/ML · Intern/Fresher · ≤30d · Full JD)
   │
   ▼
Gemini Structured Matching (data/profile.json vs JD, score ≥ 6.5 & eligible=true)
   │
   ▼
Supabase PostgreSQL (job_hunter.jobs & job_hunter.scheduler_state with RLS)
   │
   ▼
Private Telegram Bot (Auto Digest · /jobs · /saved · /applied · /stats · /search · /status)
   │
   ▼
User Decisions (Save / Skip / Open URL / Confirm Applied / On-Demand AI Drafts)
```

| Module | Responsibility |
| --- | --- |
| [main.py](main.py) | CLI entry point (`profile`, `collect`, `run`, `bot`, `probe`, offline fixture inspection). |
| [src/collectors/](src/collectors/) & [src/parsers/](src/parsers/) | Per-source HTTP collectors (rate limits, `robots.txt`) and pure offline HTML/JSON-LD parsers. |
| [src/models.py](src/models.py) & [src/filters.py](src/filters.py) | `Job` normalization, config validation, mandatory role/location/level/age/JD filters. |
| [src/ai/gemini.py](src/ai/gemini.py) | Shared Gemini Developer API client (`generate_json`, timeout/error normalization). |
| [src/ai/resume_parser.py](src/ai/resume_parser.py) | PDF validation and structured extraction to `data/profile.json` (strips contact info). |
| [src/ai/job_matcher.py](src/ai/job_matcher.py) | Batched Gemini matching with local hash cache and strict Pydantic validation. |
| [src/ai/application_assistant.py](src/ai/application_assistant.py) | On-demand Cover Letter, Email, and CV Suggestions with LRU cache & prompt-injection guards. |
| [src/database.py](src/database.py) | Supabase PostgreSQL queries, tracker mutations, aggregate stats, and scheduler locks/state. |
| [src/pipeline.py](src/pipeline.py) | Single search run orchestration (live or fully offline `--mock` mode). |
| [src/scheduler.py](src/scheduler.py) | Exact 72-hour UTC scheduler, cross-process locking, outcome classification, and notification recovery. |
| [src/bot/](src/bot/) | Telegram command/callback handlers, inline keyboards, HTML message formatters, and multi-view isolation. |

## Tech Stack

- **Language & Runtime**: Python 3.12 (`asyncio`, `zoneinfo`)
- **AI**: Google GenAI SDK (`google-genai`), Gemini Structured Output, Pydantic v2
- **Parsing & PDF**: Beautiful Soup 4, PyPDFium2
- **Database**: Supabase PostgreSQL, `psycopg` v3 (TLS `verify-full`, Row Level Security)
- **Bot Interface**: `python-telegram-bot` v22.8 (local polling)
- **Testing**: `pytest`

## Installation

From the repository root on macOS or Linux:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Verify the offline demo (18 synthetic listings, no credentials required):

```sh
python main.py --as-of 2026-05-12
python main.py run --mock
```

## Environment Variables

Create a local `.env` without overwriting an existing file:

```sh
(umask 077; test -e .env || cp .env.example .env)
```

| Variable | Purpose |
| --- | --- |
| `GEMINI_API_KEY` | Google AI Studio API key restricted to the Gemini API. |
| `GEMINI_MODEL` | Gemini model ID (default: `gemini-3.1-flash-lite`). |
| `SUPABASE_DB_HOST` | Supabase Session Pooler or direct PostgreSQL hostname (port 5432). |
| `SUPABASE_DB_USER` | Least-privilege bot role (`job_hunter_bot.<project-ref>` for pooler, `job_hunter_bot` direct). |
| `SUPABASE_DB_PASSWORD` | Dedicated password for `job_hunter_bot` (never use the admin password). |
| `TELEGRAM_BOT_TOKEN` | Bot token from `@BotFather`. |
| `TELEGRAM_USER_ID` | Owner's numeric Telegram user ID. |
| `TELEGRAM_CHAT_ID` | Owner's private chat ID with the bot. |
| `TELEGRAM_ENABLED` | Must be `true` to start Telegram polling (defaults to `false`). Does **not** enable the scheduler on its own. |

Environment variables override `.env`. Never commit `.env`, `private/`, or `data/`.

## Supabase Setup & Migrations

1. **Fresh project**: Review and execute [sql/schema.sql](sql/schema.sql) once in the Supabase SQL Editor. It creates the restricted `job_hunter_bot` role, `job_hunter.jobs`, `job_hunter.scheduler_state`, RLS policies, and least-privilege grants (no `DELETE` or `TRUNCATE`).
2. **Existing database upgrades** (run once in order, never reset or drop existing data):
   - [sql/migrations/001_add_sources.sql](sql/migrations/001_add_sources.sql): expands `jobs_source_check` to allow `Glints`, `CareerLink`, and `JobsGO` while preserving `ITviec` and historical `TopDev` rows.
   - [sql/migrations/002_scheduler_state.sql](sql/migrations/002_scheduler_state.sql): adds the singleton `job_hunter.scheduler_state` table (RLS + `SELECT`/`INSERT`/`UPDATE` grants for `job_hunter_bot`) for persistent 72-hour schedules, cross-process locks, and notification recovery.
3. **Set bot password** via `psql` as admin using `\password job_hunter_bot` (never hardcode passwords in SQL Editor).
4. **TLS verification**: Keep `sslmode=verify-full`. The Session Pooler uses system CA roots by default; direct connections require `private/supabase-ca.crt`.

## Gemini Setup

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey) restricted to the Gemini API and add it to `.env`.
2. **Resume extraction sends the entire PDF to Google** once when you run `python main.py profile --resume data/resume.pdf`. Subsequent matching and AI Assistant requests only send the privacy-scrubbed `data/profile.json` (contact info stripped) and the selected JD — PDFs are never re-parsed per job.
3. Review Google AI Studio [terms](https://aistudio.google.com/docs/terms) and [pricing](https://aistudio.google.com/docs/pricing) before sending personal data.

## Telegram Commands

| Command | Description |
| --- | --- |
| `/start`, `/help` | Show available commands and usage notes. |
| `/jobs` | Browse qualified jobs from the latest search (`data/latest_search.json` verified against Supabase). Never runs collectors or Gemini. |
| `/saved` | Browse saved jobs directly from Supabase (includes historical jobs > 30 days old). Supports JD view, unsave, skip, apply, and AI Assistant. |
| `/applied` | Browse application history sorted newest to oldest with `Asia/Ho_Chi_Minh` timestamps (immutable; preserves history > 30 days). |
| `/stats` | Show database counts (total, matched ≥ 6.5, notified, saved, applied, skipped) via SQL aggregation without loading JDs. |
| `/search` | Trigger an on-demand live search in the background (requires `--confirm-services`; blocked if another run is active). |
| `/status` | Show bot status, scheduler state, enabled sources, last run/success/next run times (`GMT+7`), per-source status, and pending AI/notification queue counts. |

Inline buttons on job cards support **View JD**, **Save / Unsave**, **Skip**, **Open Application URL**, **AI Application Assistant** (Cover Letter, Email, CV Suggestions in VI/EN + opt-in copyable draft), and two-step **Mark as Applied**.

## Usage

```sh
# 1. Extract structured profile from local PDF (sends PDF to Gemini)
python main.py profile --resume data/resume.pdf

# 2. Collect only (no Gemini, no Telegram)
python main.py collect --source all

# 3. Offline mock pipeline (zero network, zero real DB/Gemini/profile)
python main.py run --mock

# 4. Live search pipeline only (saves to Supabase & data/latest_search.json; no Telegram)
python main.py run --confirm-services --limit 15

# 5. Telegram bot only (interactive tracker & AI assistant; scheduler and /search OFF)
python main.py bot

# 6. Telegram bot with manual /search enabled (scheduler still OFF)
python main.py bot --confirm-services

# 7. Full integrated mode: Telegram bot + 72-hour scheduler + auto notifications
python main.py bot --schedule --confirm-services
```

Optional `--limit N` on `main.py bot` overrides `scheduler.score_limit` from [config.yaml](config.yaml) (default `15`). Per-source HTTP budgets (`max_requests: 30`) remain enforced independently in `config.yaml`.

## Scheduler

- **Exact 72-hour UTC interval**: Configured via `scheduler.interval_hours` in [config.yaml](config.yaml) and persisted in `job_hunter.scheduler_state.next_run_at` (UTC; rendered as `Asia/Ho_Chi_Minh` in Telegram).
- **Restart & missed-run safety**: Restarting the bot never resets `next_run_at`. If the laptop was asleep or powered off past `next_run_at`, the scheduler runs **one** catch-up cycle on startup and advances `next_run_at` to `now + 72h` (never bursts multiple runs).
- **Concurrency protection**: Combines an in-process `asyncio.Lock` (blocking overlapping scheduler and `/search` runs) with a PostgreSQL lock in `job_hunter.scheduler_state` (preventing collisions with CLI `main.py run --confirm-services`, with 45-minute stale-lock expiry).
- **Failure handling & recovery**:
  - Zero matching jobs when sources succeed counts as `success` and sends no spam notification.
  - Partial source errors or budget limits are recorded as `partial`, preserving valid jobs and showing per-source status.
  - Full failures (all sources disabled/errored or all new Gemini scores failed) do **not** overwrite `data/latest_search.json`, preserve `last_success_at`, and use bounded retry backoff (`60m`, `240m`, then full `72h`).
  - Failed Telegram deliveries leave `notified_at` as `NULL` and retry sending from Supabase without re-running collectors or Gemini.
  - If Telegram succeeds but `mark_notified` fails due to a transient DB outage, affected IDs are persisted locally to `data/pending_notified.json` and flushed on recovery to avoid duplicate sends.

## Testing

```sh
python -m pytest -q
```

- **Verified offline (automated pytest suite)**: Parsers, mandatory filters, resume validation, batched matching, pipeline mock runs, Supabase SQL logic (via in-memory SQLite), Interactive Job Tracker, On-Demand AI Application Assistant, and 72-hour Scheduler/Notification recovery — all tested offline with mocked HTTP, mocked Gemini, mocked Telegram, and mock UTC clocks.
- **Requires live user verification**: End-to-end live runs against real ITviec/Glints/CareerLink/JobsGO HTML, live Gemini Developer API quota/latency, live Supabase PostgreSQL permissions/RLS after applying `002_scheduler_state.sql`, and live Telegram polling in your private chat.

## Limitations

- Automated applications, CV uploads, Gmail/SMTP sending, interview/offer tracking, CSV export, and multi-user support are intentionally out of scope.
- `data/profile.json`, `data/matches/`, `data/latest_search.json`, and `data/pending_notified.json` live on local disk; cloud deployments with ephemeral filesystems need a persistent volume or database/secret storage for `profile.json` and caches.
- Because Telegram and PostgreSQL do not share a two-phase commit, if both Supabase fails immediately after a Telegram send *and* the host crashes before flushing `data/pending_notified.json`, at-least-once delivery (one duplicate digest) is the worst-case fallback.
- `TopDev` remains disabled (`access_approved: false`) while preserving historical database records.

## Privacy & Security

- **Owner-only access**: Every Telegram command and inline callback verifies exact `TELEGRAM_USER_ID`, `TELEGRAM_CHAT_ID`, and `chat.type == 'private'`.
- **Callback hardening**: `job_id` is never placed in `callback_data` (all payloads ≤ 64 bytes); callbacks are whitelisted per `message_id` with rotating cryptographic tokens and concurrency locks.
- **Content protection**: Primary bot messages use `protect_content=True`; copyable AI drafts (`protect_content=False`) are sent only when explicitly requested by the owner.
- **Prompt-injection & HTML safety**: All JD and profile inputs are isolated as untrusted JSON data; AI output is schema-validated with URL blocking; all Telegram HTML output is escaped.
- **No secret or CV leakage**: `.env`, `data/`, `private/`, and `*.pdf` are excluded in [.gitignore](.gitignore). Exceptions and logs redact tokens, database credentials, and resume contents.
