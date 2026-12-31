"""FastAPI web server, background scheduler, and simple dashboard UI."""

import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.database import Database
from app.pipeline import run_pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class RunRequest(BaseModel):
    """Optional request body for POST /api/run."""

    force: bool = False
    trigger_source: str = "manual"


def create_app(settings: Settings | None = None, db: Database | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""
    app_settings = settings or get_settings()
    app_db = db or Database(
        database_url=app_settings.database_url,
        sqlite_path=app_settings.sqlite_path,
    )
    scheduler = BackgroundScheduler()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Start automatic scheduled runs if enabled.
        if app_settings.enable_scheduler and app_settings.schedule_interval_minutes > 0:
            scheduler.add_job(
                func=lambda: run_pipeline(
                    settings=app_settings,
                    db=app_db,
                    trigger_source="schedule",
                ),
                trigger="interval",
                minutes=app_settings.schedule_interval_minutes,
                id="company_intel_schedule",
                replace_existing=True,
                max_instances=1,
            )
            scheduler.start()
            logger.info(
                "Scheduler started: running every %s minutes.",
                app_settings.schedule_interval_minutes,
            )
        yield
        if scheduler.running:
            scheduler.shutdown(wait=False)

    app = FastAPI(
        title="Company Intelligence Agent",
        description=(
            "Reads companies from Google Sheets, enriches them with public signals "
            "(Playwright, Hacker News, GitHub), saves results to a database, judges fit "
            "with Gemini, and syncs verdicts back."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        """Serve the lightweight web dashboard."""
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return {"message": "Company Intelligence Agent API is running."}
        return FileResponse(str(index_file))

    @app.get("/health")
    def health():
        """Simple health check used by cloud hosting."""
        return {"status": "ok", "database": app_settings.database_backend}

    @app.get("/api/config")
    def public_config():
        """Return non-secret status flags so the dashboard can show setup state."""
        return {
            "database_backend": app_settings.database_backend,
            "sheets_configured": app_settings.sheets_configured,
            "llm_configured": app_settings.llm_configured,
            "gemini_model": app_settings.gemini_model,
            "scheduler_enabled": app_settings.enable_scheduler,
            "schedule_interval_minutes": app_settings.schedule_interval_minutes,
            "requires_api_key": bool(app_settings.pipeline_api_key),
        }

    @app.get("/api/companies")
    def list_companies(fit: str | None = Query(default=None)):
        """Query stored company verdicts, optionally filtered by fit_call."""
        companies = app_db.list_companies(fit_filter=fit)
        return {"count": len(companies), "companies": companies}

    @app.get("/api/companies/{company_id}")
    def get_company(company_id: int):
        """Return full details for one company, including its raw fetched signals."""
        company = app_db.get_company_detail(company_id)
        if company is None:
            raise HTTPException(status_code=404, detail="Company not found.")
        return company

    @app.get("/api/runs")
    def list_runs(limit: int = Query(default=20, ge=1, le=100)):
        """Return recent pipeline run history."""
        runs = app_db.list_runs(limit=limit)
        return {"count": len(runs), "runs": runs}

    @app.post("/api/run")
    def trigger_run(
        body: RunRequest | None = None,
        x_api_key: str | None = Header(default=None),
    ):
        """Trigger the pipeline on demand (used by the dashboard and GitHub Actions)."""
        expected_key = app_settings.pipeline_api_key
        if expected_key:
            provided = x_api_key or ""
            if not secrets.compare_digest(provided, expected_key):
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing X-API-Key header.",
                )

        req = body or RunRequest()
        safe_source = req.trigger_source.strip()[:40] or "manual"
        result = run_pipeline(
            settings=app_settings,
            db=app_db,
            trigger_source=safe_source,
            force=req.force,
        )
        return result

    return app


app = create_app()

