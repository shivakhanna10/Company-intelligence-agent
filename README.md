# Company Intelligence Agent

An automated pipeline built for the **LH2 AI Labs — Founder's Office (Automation Intern)** task.

Companies go into a **Google Sheet**, the agent pulls **3 independent public signals** (including real Playwright browser automation), saves everything to **Neon PostgreSQL**, asks **Gemini** for a grounded verdict, writes it back into the Sheet, and runs automatically on a schedule.

**Live App:** https://company-intelligence-agent-c4g8.onrender.com/

---

## Architecture

```mermaid
flowchart LR
    Sheet["Google Sheet"] -->|New rows| Pipeline["Python Pipeline"]
    Pipeline --> PW["Playwright<br/>(Public Website)"]
    Pipeline --> HN["Hacker News API"]
    Pipeline --> GH["GitHub API"]
    PW & HN & GH --> DB["Neon PostgreSQL"]
    DB --> LLM["Gemini LLM Judge<br/>(+ Guardrails)"]
    LLM --> DB
    LLM -->|Sync back| Sheet
    GHA["GitHub Actions<br/>(Every 6h)"] -->|POST /api/run| API["FastAPI + Dashboard"]
    API --> Pipeline
```

---

## Definition of "Fit"

Target profile: **B2B software, AI, or developer-tool companies** with a live public product and verifiable traction.

| Fit Call | Meaning |
| --- | --- |
| **Strong Fit** | Clear B2B/AI/dev-tool product with a live website **and** independent third-party validation (Hacker News or GitHub). |
| **Possible Fit** | Relevant space or product, but missing clear positioning or third-party validation. |
| **Weak Fit** | Outside target profile (non-tech, unrelated, empty, or inactive site). |
| **Insufficient Evidence** | Too few reachable signals to judge fairly. |

**Confidence Guardrails (`app/judge.py`):**
- Claims must trace back to signals with `status = ok`.
- `0` working signals → `Insufficient Evidence`, confidence capped at **20%**.
- `1` working signal → confidence capped at **55%**, `Strong Fit` downgraded to `Possible Fit`.
- `2` working signals → confidence capped at **80%**.
- `3` working signals → up to **95%**.

---

## What I Built & Why

| Part | Tool | Why |
| --- | --- | --- |
| Backend & UI | FastAPI + plain HTML/CSS/JS | Simple, readable, built-in `/docs`, no frontend build step. |
| Source & Sync | Google Sheets (`gspread` + Service Account) | Picks up new rows without restart; writes back safely using `RAW` values. |
| Browser Signal | Playwright (headless Chromium) | Real browser automation for JS sites. Skips logins/CAPTCHAs cleanly. |
| Extra Signals | Hacker News API + GitHub API | Free, independent third-party validation signals. |
| Database | Neon PostgreSQL (SQLite local fallback) | Plain SQL upserts (`ON CONFLICT DO UPDATE`) prevent duplicate rows. |
| LLM Judge | Google Gemini (`gemini-3.5-flash-lite`) | Fast free-tier model with JSON output + retry on 429/503. |
| Hosting | Render (Python runtime, free tier) | Simple live URL with `render.yaml`. |
| Automation | APScheduler + GitHub Actions | `ci.yml` lints & tests on every push; `run-pipeline.yml` runs every 6h automatically. |

---

## Failure Handling

- Bad website, timeout, or CAPTCHA → marks `website` as `error`/`blocked` and continues with HN/GitHub.
- GitHub rate limit → records `error` and continues; confidence guardrail lowers score automatically.
- Reruns → normalized `company_key` upserts prevent duplicate rows, and `done` rows are skipped unless marked `recheck` or `force=true`.
- Overlapping runs → protected by a threading lock.

---

## Local Setup

```bash
python -m venv .venv
.venv\Scripts\Activate.ps1       # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium
```

Copy `.env.example` to `.env` and set:
- `GOOGLE_SHEET_ID` (share Sheet as **Editor** with the service account `client_email`)
- `GOOGLE_CREDENTIALS_FILE` (local JSON path) or `GOOGLE_CREDENTIALS_JSON` (cloud)
- `GEMINI_API_KEY`
- `DATABASE_URL` (leave empty locally to use SQLite)
- `PIPELINE_API_KEY` (optional locally, recommended in production)
- `GITHUB_TOKEN` (optional, avoids GitHub 403 rate limits)

Run locally:
```bash
uvicorn app.main:app --reload    # Dashboard: http://127.0.0.1:8000
python -m app.pipeline           # Run pipeline once from CLI
ruff check app tests && pytest   # Lint and run tests
```

---

## Deployment & GitHub Actions

1. Create a free PostgreSQL database on **Neon** (`DATABASE_URL`).
2. Deploy on **Render** using `render.yaml` (`PLAYWRIGHT_BROWSERS_PATH=/opt/render/project/src/.ms-playwright`).
3. Add the env vars from `.env.example` on Render (`GOOGLE_CREDENTIALS_JSON` as a single line).
4. Add two GitHub Actions secrets: `APP_URL` (live Render URL) and `PIPELINE_API_KEY`.

**Note:** `render.yaml` uses Render's native Python runtime (not Docker), so Playwright installs during the build step.

---

## API Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Web dashboard |
| `GET` | `/health` | Health & DB status |
| `GET` | `/api/config` | Non-secret config flags |
| `GET` | `/api/companies` | List verdicts (optional `?fit=Strong+Fit`) |
| `GET` | `/api/companies/{id}` | Company details + raw signals |
| `GET` | `/api/runs` | Pipeline run history |
| `POST` | `/api/run` | Trigger pipeline (`X-API-Key` header if set) |

---

## What I'd Change Next

- Add a background job queue so `/api/run` returns immediately for large sheets.
- Store verdict history over time instead of only the latest verdict.
- Add more signals (news feeds, public job boards) and a Slack/email digest for new `Strong Fit` companies.
- Use a Dockerfile on hosts that need guaranteed Chromium OS libraries.
