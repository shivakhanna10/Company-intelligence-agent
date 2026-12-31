"""Main end-to-end company-intelligence pipeline.

Flow for each run:
1. Source     -> Read companies fresh from Google Sheets (no restart needed).
2. Enrich     -> Pull 3 independent public signals per company (Playwright, HN, GitHub).
3. Persist    -> Upsert company + signals into the database (no duplicate rows).
4. Judge      -> Call Gemini LLM with grounding guardrails for a structured verdict.
5. Sync back  -> Write the verdict back to the same Google Sheet row.

One bad site, CAPTCHA, or API limit only affects that single signal or row —
the rest of the pipeline keeps running.
"""

import logging
import threading
from typing import Any

from app.config import Settings, get_settings
from app.database import Database
from app.enrichers.github_signal import fetch_github_signal
from app.enrichers.hacker_news import fetch_hacker_news_signal
from app.enrichers.website import fetch_website_signal
from app.judge import judge_company
from app.sheets import GoogleSheetsClient

logger = logging.getLogger(__name__)

# Prevents overlapping runs when a schedule tick and manual trigger happen together.
_PIPELINE_LOCK = threading.Lock()


def should_process_row(row: dict[str, Any], force: bool = False) -> bool:
    """Decide whether a Sheet row needs enrichment right now.

    Skips rows already marked 'done' with a verdict so reruns do not waste
    free-tier LLM quota. Set status to 'recheck' in the Sheet (or pass force=True)
    to re-run an existing company.
    """
    if force:
        return True
    status = str(row.get("status", "")).strip().lower()
    fit_call = str(row.get("fit_call", "")).strip()
    if status == "recheck" or status == "" or status.startswith("error"):
        return True
    if not fit_call:
        return True
    return status != "done"


def summarize_signals_status(signals: list[dict[str, Any]]) -> str:
    """Build a short readable string like 'website:ok, hacker_news:ok, github:error'."""
    return ", ".join(f"{s['signal_type']}:{s['status']}" for s in signals)


def enrich_company(
    company: dict[str, Any],
    settings: Settings,
    browser=None,
) -> list[dict[str, Any]]:
    """Run all three independent public signal checks for one company."""
    return [
        fetch_website_signal(
            website=company.get("website", ""),
            browser=browser,
            timeout_ms=settings.browser_timeout_ms,
        ),
        fetch_hacker_news_signal(
            company_name=company.get("name", ""),
            website=company.get("website", ""),
            timeout_seconds=settings.request_timeout_seconds,
        ),
        fetch_github_signal(
            company_name=company.get("name", ""),
            github_token=settings.github_token,
            timeout_seconds=settings.request_timeout_seconds,
        ),
    ]


def _open_shared_browser():
    """Start one headless Chromium browser for the entire batch run (saves RAM)."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        return pw, browser
    except Exception:
        # Always stop Playwright if launch fails so no event loop leaks onto this thread.
        try:
            pw.stop()
        except Exception:
            pass
        raise


def run_pipeline(
    settings: Settings | None = None,
    db: Database | None = None,
    sheets_client: GoogleSheetsClient | None = None,
    trigger_source: str = "manual",
    force: bool = False,
) -> dict[str, Any]:
    """Execute one full pipeline run and return a clean summary dictionary."""
    if not _PIPELINE_LOCK.acquire(blocking=False):
        return {
            "status": "already_running",
            "message": "A pipeline run is already in progress. Try again shortly.",
        }

    settings = settings or get_settings()
    db = db or Database(database_url=settings.database_url, sqlite_path=settings.sqlite_path)
    run_id = db.create_run(trigger_source=trigger_source)

    seen = 0
    processed = 0
    skipped = 0
    failed = 0
    errors: list[str] = []

    pw = None
    browser = None

    try:
        if sheets_client is None:
            if not settings.sheets_configured:
                raise ValueError(
                    "Google Sheets is not configured. Set GOOGLE_SHEET_ID and "
                    "GOOGLE_CREDENTIALS_JSON (or GOOGLE_CREDENTIALS_FILE)."
                )
            sheets_client = GoogleSheetsClient(settings)

        if not settings.llm_configured:
            raise ValueError("GEMINI_API_KEY is not configured.")

        rows = sheets_client.fetch_companies()
        seen = len(rows)
        pending_rows = [r for r in rows if should_process_row(r, force=force)]
        skipped = seen - len(pending_rows)

        # Keep free-tier runs bounded and predictable.
        batch = pending_rows[: settings.max_companies_per_run]
        if len(pending_rows) > len(batch):
            skipped += len(pending_rows) - len(batch)
            logger.info(
                "Capped batch to %s companies (max_companies_per_run).",
                settings.max_companies_per_run,
            )

        # Launch Playwright Chromium only if there is at least one row to process.
        if batch:
            try:
                pw, browser = _open_shared_browser()
            except Exception as exc:
                # If browser startup fails, still run HN/GitHub signals so the run survives.
                logger.warning("Could not launch shared Playwright browser: %s", exc)
                errors.append(f"browser_launch: {str(exc).splitlines()[0][:120]}")

        for row in batch:
            company_name = row["name"]
            sheet_row = row["sheet_row"]
            try:
                company_record = db.upsert_company(
                    name=company_name,
                    website=row.get("website", ""),
                    sheet_row=sheet_row,
                    source_notes=row.get("notes", ""),
                )

                signals = enrich_company(row, settings=settings, browser=browser)
                for sig in signals:
                    db.upsert_signal(company_record["id"], sig)

                verdict = judge_company(
                    company=row,
                    signals=signals,
                    api_key=settings.gemini_api_key,
                    model_name=settings.gemini_model,
                )
                db.upsert_verdict(company_record["id"], verdict)

                signals_status = summarize_signals_status(signals)
                sheets_client.write_verdict(
                    sheet_row=sheet_row,
                    verdict=verdict,
                    signals_status=signals_status,
                    status="done",
                )
                processed += 1
                logger.info(
                    "Processed '%s' -> %s (%s%%)",
                    company_name,
                    verdict["fit_call"],
                    verdict["confidence"],
                )
            except Exception as exc:
                failed += 1
                short_err = str(exc).splitlines()[0][:200]
                errors.append(f"{company_name}: {short_err}")
                logger.exception("Failed processing '%s'", company_name)
                try:
                    sheets_client.write_error(sheet_row=sheet_row, message=short_err)
                except Exception:
                    logger.warning("Could not write error status back to row %s", sheet_row)

        if failed == 0:
            final_status = "completed"
        elif processed > 0:
            final_status = "completed_with_errors"
        else:
            final_status = "failed"

        error_summary = "; ".join(errors)
        db.finish_run(
            run_id=run_id,
            status=final_status,
            companies_seen=seen,
            companies_processed=processed,
            companies_skipped=skipped,
            companies_failed=failed,
            error_summary=error_summary,
        )
        return {
            "run_id": run_id,
            "trigger_source": trigger_source,
            "status": final_status,
            "companies_seen": seen,
            "companies_processed": processed,
            "companies_skipped": skipped,
            "companies_failed": failed,
            "errors": errors,
        }
    except Exception as exc:
        short_err = str(exc).splitlines()[0][:300]
        logger.exception("Pipeline run %s failed before completing", run_id)
        db.finish_run(
            run_id=run_id,
            status="failed",
            companies_seen=seen,
            companies_processed=processed,
            companies_skipped=skipped,
            companies_failed=failed,
            error_summary=short_err,
        )
        return {
            "run_id": run_id,
            "trigger_source": trigger_source,
            "status": "failed",
            "companies_seen": seen,
            "companies_processed": processed,
            "companies_skipped": skipped,
            "companies_failed": failed,
            "errors": [short_err],
        }
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass
        _PIPELINE_LOCK.release()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    result = run_pipeline(trigger_source="cli")
    print(result)

