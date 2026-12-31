"""Unit tests for database idempotency and query helpers."""

from app.database import Database, make_company_key, normalize_website


def test_normalize_website():
    assert normalize_website("linear.app") == "https://linear.app"
    assert normalize_website("  https://www.stripe.com/docs  ") == "https://www.stripe.com/docs"
    assert normalize_website("not-a-url") == ""
    assert normalize_website("") == ""


def test_make_company_key():
    assert make_company_key("Linear", "https://www.linear.app/about") == "linear.app"
    assert make_company_key("Acme AI Labs", "") == "acme-ai-labs"
    assert make_company_key("Acme AI Labs", "n/a") == "acme-ai-labs"


def test_upserts_do_not_duplicate_rows(tmp_path):
    db = Database(sqlite_path=str(tmp_path / "test.db"))

    first = db.upsert_company("Linear", "https://linear.app", sheet_row=2, source_notes="v1")
    second = db.upsert_company(
        "Linear Inc.", "https://www.linear.app/pricing", sheet_row=2, source_notes="v2"
    )
    assert first["id"] == second["id"]

    db.upsert_signal(
        first["id"],
        {
            "signal_type": "website",
            "source_url": "https://linear.app",
            "status": "ok",
            "summary": "First summary",
            "raw_text": "Hello",
        },
    )
    db.upsert_signal(
        first["id"],
        {
            "signal_type": "website",
            "source_url": "https://linear.app",
            "status": "ok",
            "summary": "Updated summary",
            "raw_text": "Hello world",
        },
    )

    verdict = {
        "fit_call": "Strong Fit",
        "confidence": 85,
        "confidence_label": "high",
        "reasoning": "Clear B2B dev tool with strong signals.",
        "evidence": [{"claim": "Has pricing", "source": "website", "source_url": "https://linear.app"}],
        "follow_up_question": "What is your enterprise adoption?",
        "signals_used": 3,
        "llm_model": "gemini-2.5-flash",
    }
    db.upsert_verdict(first["id"], verdict)
    verdict["confidence"] = 88
    db.upsert_verdict(first["id"], verdict)

    companies = db.list_companies()
    assert len(companies) == 1
    assert companies[0]["confidence"] == 88

    detail = db.get_company_detail(first["id"])
    assert detail is not None
    assert len(detail["signals"]) == 1
    assert detail["signals"][0]["summary"] == "Updated summary"


def test_filter_companies_and_runs(tmp_path):
    db = Database(sqlite_path=str(tmp_path / "test.db"))
    c1 = db.upsert_company("Alpha AI", "https://alpha.ai")
    c2 = db.upsert_company("Joe's Bakery", "https://joesbakery.example")

    db.upsert_verdict(
        c1["id"],
        {
            "fit_call": "Strong Fit",
            "confidence": 84,
            "confidence_label": "high",
            "reasoning": "AI SaaS.",
            "evidence": [],
            "follow_up_question": "Pricing?",
            "signals_used": 3,
            "llm_model": "test",
        },
    )
    db.upsert_verdict(
        c2["id"],
        {
            "fit_call": "Weak Fit",
            "confidence": 70,
            "confidence_label": "medium",
            "reasoning": "Local bakery.",
            "evidence": [],
            "follow_up_question": "Any software?",
            "signals_used": 2,
            "llm_model": "test",
        },
    )

    assert len(db.list_companies(fit_filter="Strong Fit")) == 1
    assert db.list_companies(fit_filter="Weak Fit")[0]["name"] == "Joe's Bakery"

    run_id = db.create_run("pytest")
    db.finish_run(run_id, "completed", 2, 2, 0, 0)
    runs = db.list_runs()
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"

