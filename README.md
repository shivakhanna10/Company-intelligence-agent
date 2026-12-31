# Company Intelligence Agent

An automated end-to-end company-intelligence pipeline built for the **LH2 AI Labs — Founder's Office (Automation Intern)** task.

Companies go into a **Google Sheet**, the agent enriches them with **three independent public signals** (including real Playwright browser automation), saves everything to a **real database** without duplicates, asks **Gemini** for a **grounded, structured verdict**, syncs the verdict back into the Sheet, and keeps itself running on a schedule.

---

## Architecture

```mermaid
flowchart LR
    Sheet["Google Sheet<br/>(Source)"] -->|Read new rows| Pipeline["Python Pipeline<br/>(app/pipeline.py)"]
    Pipeline --> PW["Playwright Chromium<br/>(Public Website)"]
    Pipeline --> HN["Hacker News API<br/>(Community Signal)"]
    Pipeline --> GH["GitHub REST API<br/>(Dev Footprint)"]
    PW & HN & GH --> DB["PostgreSQL / SQLite<br/>(Idempotent Upserts)"]
    DB --> Judge["Gemini LLM Judge<br/>(+ Grounding Guardrails)"]
    Judge --> DB
    Judge -->|Authenticated write| Sheet
    Scheduler["APScheduler<br/>(In-App Cron)"] --> Pipeline
    GHA["GitHub Actions<br/>(Every 6h)"] -->|POST /api/run| API["FastAPI + Dashboard<br/>(Render Python Service)"]
    API --> Pipeline
    API --> DB
```

---

## Definition of "Fit"

We evaluate companies for relevance to an **AI / B2B software automation team** with a verifiable public product:

| Verdict | Meaning |
| --- | --- |
| **Strong Fit** | Clear B2B software, AI, or developer-tool product with a live public website (pricing, docs, or clear product framing) **and** at least one independent third-party validation signal (Hacker News discussion or relevant GitHub activity). |
| **Possible Fit** | Relevant technology/product space or promising signals, but missing either clear commercial positioning or independent third-party corroboration. |
| **Weak Fit** | Outside target profile (e.g., non-tech/local business, unrelated consumer site, parked/empty domain, or inactive product). |
| **Insufficient Evidence** | Too few reachable signals to judge fairly (e.g., blocked/unreachable site with no public community/dev signals). |

### Grounding & Confidence Guardrails

In addition to prompting Gemini to cite only real signals, [`app/judge.py`](app/judge.py) enforces deterministic rules in Python:

- Every evidence claim must match a signal whose status is `ok` (otherwise it is dropped).
- **0 working signals**: forces `Insufficient Evidence` and caps confidence at `20%` (skips the LLM call).
- **1 working signal**: caps confidence at `55%` and downgrades `Strong Fit` → `Possible Fit`.
- **2 working signals**: caps confidence at `80%`.
- **3 working signals**: allows up to `95%`.
- Missing valid citations lowers confidence to at most `40%`.

---

## Folder Structure

```text
.
├── .github/workflows/
│   ├── ci.yml                # Lint (Ruff) + tests (pytest) on every push/PR
│   └── run-pipeline.yml      # Scheduled workflow calling POST /api/run every 6h
├── app/
│   ├── config.py             # Environment variables in one place
│   ├── database.py           # Plain SQL layer (PostgreSQL prod, SQLite local fallback)
│   ├── sheets.py             # Google Sheets read + authenticated write-back
│   ├── enrichers/
│   │   ├── website.py        # Real Playwright headless Chromium scraper (public pages only)
│   │   ├── hacker_news.py    # Hacker News Algolia API (no key needed)
│   │   └── github_signal.py  # GitHub public repository search API
│   ├── judge.py              # Gemini structured JSON judge + grounding guardrails
│   ├── pipeline.py           # End-to-end orchestrator with lock & error isolation
│   └── main.py               # FastAPI server, scheduler, REST API, and dashboard
├── static/
│   ├── index.html            # Lightweight single-page dashboard (no build step)
│   └── styles.css            # Clean minimal styling
├── tests/                    # Unit & mocked integration tests
├── render.yaml               # Free-tier Render deployment blueprint (Python runtime)
├── pyproject.toml            # Ruff and pytest configuration
├── requirements.txt          # Runtime dependencies
└── requirements-dev.txt      # Test & lint dependencies
```

---

## Tech Stack (All Free-Tier) — Why Each Choice?

| Layer | Choice | Why I Picked It |
| --- | --- | --- |
| **Language** | Python 3.11 | Readable, simple to explain, and best ecosystem for Playwright + AI + automation. |
| **Web API & UI** | FastAPI + plain HTML/CSS/JS | Automatic API docs (`/docs`), clean REST endpoints, and zero frontend build step. |
| **Browser Automation** | Playwright (headless Chromium) | Executes real JavaScript so modern SPAs render properly. Reuses one browser per batch to stay light on free-tier RAM. Never bypasses logins or CAPTCHAs. |
| **Other Signals** | Hacker News Algolia API + GitHub REST API | Truly independent third-party signals with free public access (no paid data vendors). |
| **Database** | PostgreSQL (`psycopg2`) with SQLite fallback | Plain, readable SQL (`INSERT ... ON CONFLICT DO UPDATE`). Zero ORM magic. Local dev/tests work immediately with SQLite; production uses free-tier Neon, Supabase, or Render Postgres. |
| **LLM Judge** | Google Gemini (`gemini-2.5-flash`) | Free tier via Google AI Studio and native JSON output mode. |
| **Google Sheets** | `gspread` + Service Account | Proper headless authentication that works on cloud hosting and GitHub Actions. Uses `value_input_option="RAW"` to prevent formula injection. |
| **Scheduling** | APScheduler + GitHub Actions cron | In-app schedule runs continuously when awake; GitHub Actions wakes free-tier hosting and triggers the pipeline automatically every 6 hours. |
| **Hosting** | Render Native Python (free tier) | Simple direct deployment using `render.yaml` (`pip install` + `playwright install chromium`). |

---

## Google Sheet Setup

Create a Google Sheet and share it (**Editor** access) with your service account's `client_email` (from the JSON key file).

Row 1 headers (created/extended automatically if missing):

- **Input columns (you add):** `company_name`, `website`, `notes`
- **Output columns (agent writes):** `fit_call`, `confidence`, `evidence`, `reasoning`, `follow_up_question`, `signals_status`, `last_checked`, `status`

New rows added to the Sheet are picked up automatically on the next run without restarting the server. To re-run an existing row, change its `status` cell to `recheck` (or check "Re-check completed rows" in the dashboard).

---

## Local Setup

### 1. Install dependencies

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements-dev.txt
playwright install chromium
```

### 2. Configure environment variables

Copy `.env.example` to `.env` and fill in your free-tier keys:

- `GOOGLE_SHEET_ID` — ID from your Sheet URL
- `GOOGLE_CREDENTIALS_FILE` (local) or `GOOGLE_CREDENTIALS_JSON` (cloud)
- `GEMINI_API_KEY` — from Google AI Studio (free tier)
- `DATABASE_URL` — optional locally (leave blank to use `data/company_intel.db`)

> Never commit `.env` or your service-account JSON file. Both are ignored in `.gitignore`.

### 3. Run the web server & dashboard

```bash
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000` (dashboard) or `http://127.0.0.1:8000/docs` (Swagger API docs).

You can also run the pipeline once from the command line:

```bash
python -m app.pipeline
```

### 4. Run tests & linter

```bash
ruff check app tests
pytest
```

---

## Deployment & GitHub Actions Setup

1. Create a free PostgreSQL database on **Neon** or **Supabase** and copy its `DATABASE_URL`.
2. Push this repo to GitHub (confirm no secrets are committed).
3. On **Render**, create a new Blueprint / Web Service from this repo (uses `render.yaml` with Render's native Python 3.11 runtime and `PLAYWRIGHT_BROWSERS_PATH=/opt/render/project/src/.ms-playwright`), and set the secret env vars:
   - `DATABASE_URL`
   - `GOOGLE_SHEET_ID`
   - `GOOGLE_CREDENTIALS_JSON` (paste the single-line service account JSON)
   - `GEMINI_API_KEY`
   - `PIPELINE_API_KEY` (any random strong secret string)
4. In GitHub **Settings → Secrets and variables → Actions**, add:
   - `APP_URL` — your live deployed URL (e.g., `https://company-intelligence-agent.onrender.com`)
   - `PIPELINE_API_KEY` — the same secret set on Render

> **Heads-up on native Python hosting:** Render's native Python runtime does not grant `sudo` access for `apt-get`, so if Chromium reports missing OS shared libraries (like `libnss3` or `libgbm`) at runtime, switch to a runtime that ships Chromium's Linux dependencies. Also note the original task brief asks for containerized deployment.

Now:
- **`.github/workflows/ci.yml`** runs Ruff and pytest on every push.
- **`.github/workflows/run-pipeline.yml`** calls `POST /api/run` automatically every 6 hours with zero manual clicks.

---

## API Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Web dashboard |
| `GET` | `/health` | Health check (`status` and active DB backend) |
| `GET` | `/api/config` | Non-secret setup status flags |
| `GET` | `/api/companies` | List all companies and verdicts (optional `?fit=Strong+Fit`) |
| `GET` | `/api/companies/{id}` | Detailed verdict plus all raw fetched signals |
| `GET` | `/api/runs` | Recent pipeline execution history |
| `POST` | `/api/run` | Trigger a pipeline run on demand (requires `X-API-Key` if `PIPELINE_API_KEY` is set) |

---

## What Happens When Things Fail?

- **Bad URL / timeout / unreachable site:** website signal records `status="error"` and Hacker News + GitHub still run.
- **CAPTCHA / login wall / HTTP 403:** Playwright detects common challenge/login markers and skips cleanly (`status="blocked"`) without trying to bypass anything.
- **GitHub rate limit:** records `status="error"` and moves on.
- **One bad company row:** error is logged and written to that row's `status` cell; remaining rows keep processing.
- **Reruns:** database uses normalized `company_key` + `ON CONFLICT DO UPDATE` on `companies`, `signals`, and `verdicts`, so rows are never duplicated. Rows already marked `done` are skipped unless `recheck` or `force=true`.
- **Concurrent triggers:** a threading lock prevents a scheduled tick and manual trigger from overlapping.

---

## What I'd Change Next

1. **Background job queue** (e.g., Celery / Redis or Postgres job table) so `POST /api/run` returns immediately with a `run_id` for very large sheets (100+ companies).
2. **Additional signals** such as domain age / WHOIS metadata, public RSS/news feeds, and open-role counts from public careers pages (e.g., Greenhouse/Lever JSON boards).
3. **Verdict history table** so we can track how a company's fit call and signals change over time rather than keeping only the latest verdict.
4. **Structured retry with backoff** for temporary Gemini 429 rate-limit responses.
5. **Email or Slack digest** summarizing newly discovered `Strong Fit` companies after each scheduled run.

