"""End-to-end mocked pipeline tests verifying failure survival and idempotency."""

from app.config import Settings
from app.database import Database
from app.pipeline import run_pipeline, should_process_row


class FakeSheetsClient:
    """In-memory stand-in for GoogleSheetsClient."""

    def __init__(self, rows):
        self.rows = rows
        self.written_verdicts = []
        self.written_errors = []

    def fetch_companies(self):
        return list(self.rows)

    def write_verdict(self, sheet_row, verdict, signals_status, status="done"):
        self.written_verdicts.append(
            {
                "sheet_row": sheet_row,
                "verdict": verdict,
                "signals_status": signals_status,
                "status": status,
            }
        )

    def write_error(self, sheet_row, message):
        self.written_errors.append({"sheet_row": sheet_row, "message": message})


def test_should_process_row():
    assert should_process_row({"status": "", "fit_call": ""}) is True
    assert should_process_row({"status": "done", "fit_call": "Strong Fit"}) is False
    assert should_process_row({"status": "done", "fit_call": "Strong Fit"}, force=True) is True
    assert should_process_row({"status": "recheck", "fit_call": "Weak Fit"}) is True
    assert should_process_row({"status": "error: timeout", "fit_call": ""}) is True


def test_pipeline_survives_single_company_failure_and_skips_done(tmp_path, monkeypatch):
    settings = Settings(
        database_url="",
        sqlite_path=str(tmp_path / "pipeline.db"),
        gemini_api_key="fake-key",
        enable_scheduler=False,
    )
    db = Database(sqlite_path=settings.sqlite_path)

    rows = [
        {
            "sheet_row": 2,
            "name": "AlreadyDone",
            "website": "https://done.example",
            "notes": "",
            "status": "done",
            "fit_call": "Strong Fit",
        },
        {
            "sheet_row": 3,
            "name": "BoomCorp",
            "website": "https://boom.example",
            "notes": "",
            "status": "",
            "fit_call": "",
        },
        {
            "sheet_row": 4,
            "name": "GoodAI",
            "website": "https://good.example",
            "notes": "B2B",
            "status": "",
            "fit_call": "",
        },
    ]
    sheets = FakeSheetsClient(rows)

    # Avoid launching real Chromium in unit tests.
    monkeypatch.setattr("app.pipeline._open_shared_browser", lambda: (None, None))

    def fake_enrich(company, settings, browser=None):
        return [
            {
                "signal_type": "website",
                "source_url": company["website"],
                "status": "ok",
                "summary": "OK",
                "raw_text": "AI SaaS",
            },
            {
                "signal_type": "hacker_news",
                "source_url": "https://news.ycombinator.com",
                "status": "ok",
                "summary": "1 hit",
                "raw_text": "Launch",
            },
            {
                "signal_type": "github",
                "source_url": "",
                "status": "error",
                "summary": "rate limited",
                "raw_text": "",
            },
        ]

    def fake_judge(company, signals, api_key, model_name):
        if company["name"] == "BoomCorp":
            raise RuntimeError("Simulated LLM quota error")
        return {
            "fit_call": "Strong Fit",
            "confidence": 78,
            "confidence_label": "high",
            "reasoning": "AI SaaS with HN launch.",
            "evidence": [{"claim": "AI SaaS", "source": "website", "source_url": "https://good.example"}],
            "follow_up_question": "What is your ARR?",
            "signals_used": 2,
            "llm_model": model_name,
        }

    monkeypatch.setattr("app.pipeline.enrich_company", fake_enrich)
    monkeypatch.setattr("app.pipeline.judge_company", fake_judge)

    result = run_pipeline(
        settings=settings,
        db=db,
        sheets_client=sheets,
        trigger_source="pytest",
    )

    assert result["status"] == "completed_with_errors"
    assert result["companies_seen"] == 3
    assert result["companies_skipped"] == 1
    assert result["companies_processed"] == 1
    assert result["companies_failed"] == 1
    assert len(sheets.written_errors) == 1
    assert sheets.written_errors[0]["sheet_row"] == 3
    assert len(sheets.written_verdicts) == 1
    assert sheets.written_verdicts[0]["sheet_row"] == 4
    assert (
        sheets.written_verdicts[0]["signals_status"]
        == "website:ok, hacker_news:ok, github:error"
    )

    # Verify rerunning GoodAI updates the same row rather than duplicating it.
    run_pipeline(
        settings=settings,
        db=db,
        sheets_client=FakeSheetsClient([rows[2]]),
        trigger_source="pytest-rerun",
        force=True,
    )
    stored = db.list_companies(fit_filter="Strong Fit")
    assert len(stored) == 1
    assert stored[0]["name"] == "GoodAI"

