# AI Job Hunter

## Project Overview

A Python CLI for finding **AI and machine learning internships and fresher roles in Hanoi**. It explains why a listing passes or fails the filters and can extract a structured profile from a PDF resume. The two workflows run independently. The user decides where to apply and submits applications manually.

## Current Features

- Normalize listings from ITviec and TopDev, deduplicate by source and posting ID, and flag missing or conflicting information.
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

**Collection status** — `python main.py collect --source all` also accepts `itviec` or `topdev`. Both sources are disabled by default. The CLI explains why and exits with code `1` when no source can run, rather than reporting zero matches.

## Testing

```sh
python -m pytest -q
```

Tests use synthetic listings, generated PDFs, mocked Gemini responses and an in-memory database. No live credentials are needed. [mock_profile.json](tests/fixtures/mock_profile.json) shows a fictional entry-level profile in the resume parser's output format.

## Current Limitations

- **HTTP collection is pending for both ITviec and TopDev.** Keep `access_approved` false until automated access and URLs are verified for each source. Live page structures and retrieval of real listings have not been confirmed.
- Schema validation cannot verify that every extracted fact is true. Offline tests do not verify a live Gemini account or Supabase permissions.

## Project Status

Phase 07: [match_jobs](src/ai/job_matcher.py) is a Python function, not yet wired to the CLI. It sends a validated profile and filtered job descriptions to Gemini (not the PDF), in batches of four with a default limit of 30 uncached jobs. It returns scored and qualified matches plus pending IDs and reasons. Results and skill assessments are private: keep the `data/matches/` cache out of Git. Run `python -m pytest -q -s tests/test_job_matcher.py::test_offline_example` to see three simulated scores and decisions. A missing mandatory qualification overrides even a 9/10. Changing the threshold reuses scores; changing the rubric, profile or job requirements triggers a new evaluation.

Pipeline integration, scheduling and Telegram notifications are pending. The project does not submit applications.
