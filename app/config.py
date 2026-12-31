"""Application configuration loaded from environment variables."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Load variables from a local .env file if it exists (ignored by git).
load_dotenv()


def _to_bool(value: str, default: bool = False) -> bool:
    """Convert common env-var strings like 'true' or '1' to a boolean."""
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    """All settings used across the application in one simple place."""

    # Database
    database_url: str = os.getenv("DATABASE_URL", "").strip()
    sqlite_path: str = os.getenv("SQLITE_PATH", "data/company_intel.db").strip()

    # Google Sheets
    google_sheet_id: str = os.getenv("GOOGLE_SHEET_ID", "").strip()
    google_sheet_worksheet: str = os.getenv("GOOGLE_SHEET_WORKSHEET", "Sheet1").strip()
    google_credentials_file: str = os.getenv("GOOGLE_CREDENTIALS_FILE", "").strip()
    google_credentials_json: str = os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip()

    # LLM Judge (Google Gemini free tier)
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

    # Optional GitHub token (increases public API rate limit)
    github_token: str = os.getenv("GITHUB_TOKEN", "").strip()

    # Scheduler & API security
    enable_scheduler: bool = _to_bool(os.getenv("ENABLE_SCHEDULER", "true"), default=True)
    schedule_interval_minutes: int = int(os.getenv("SCHEDULE_INTERVAL_MINUTES", "60"))
    pipeline_api_key: str = os.getenv("PIPELINE_API_KEY", "").strip()

    # Scraping & safety limits
    request_timeout_seconds: int = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "12"))
    browser_timeout_ms: int = int(os.getenv("BROWSER_TIMEOUT_MS", "20000"))
    max_companies_per_run: int = int(os.getenv("MAX_COMPANIES_PER_RUN", "25"))

    @property
    def sheets_configured(self) -> bool:
        """True when both a Sheet ID and service-account credentials are set."""
        has_creds = bool(self.google_credentials_file or self.google_credentials_json)
        return bool(self.google_sheet_id and has_creds)

    @property
    def llm_configured(self) -> bool:
        """True when a Gemini API key is set."""
        return bool(self.gemini_api_key)

    @property
    def database_backend(self) -> str:
        """Human-readable name of the active database backend."""
        if self.database_url.startswith(("postgres://", "postgresql://")):
            return "postgresql"
        return "sqlite"


def get_settings() -> Settings:
    """Return a fresh Settings instance from the current environment."""
    load_dotenv(override=False)
    return Settings(
        database_url=os.getenv("DATABASE_URL", "").strip(),
        sqlite_path=os.getenv("SQLITE_PATH", "data/company_intel.db").strip(),
        google_sheet_id=os.getenv("GOOGLE_SHEET_ID", "").strip(),
        google_sheet_worksheet=os.getenv("GOOGLE_SHEET_WORKSHEET", "Sheet1").strip(),
        google_credentials_file=os.getenv("GOOGLE_CREDENTIALS_FILE", "").strip(),
        google_credentials_json=os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        enable_scheduler=_to_bool(os.getenv("ENABLE_SCHEDULER", "true"), default=True),
        schedule_interval_minutes=int(os.getenv("SCHEDULE_INTERVAL_MINUTES", "60")),
        pipeline_api_key=os.getenv("PIPELINE_API_KEY", "").strip(),
        request_timeout_seconds=int(os.getenv("REQUEST_TIMEOUT_SECONDS", "12")),
        browser_timeout_ms=int(os.getenv("BROWSER_TIMEOUT_MS", "20000")),
        max_companies_per_run=int(os.getenv("MAX_COMPANIES_PER_RUN", "25")),
    )

