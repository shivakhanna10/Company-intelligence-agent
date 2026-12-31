"""Simple, readable database layer using plain SQL.

Supports:
- PostgreSQL (free tier on Neon, Supabase, or Render) when DATABASE_URL is set.
- Local SQLite file as a zero-setup fallback for development and tests.

Every write uses INSERT ... ON CONFLICT DO UPDATE (upsert) so rerunning the
pipeline never creates duplicate rows.
"""

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def utc_now_iso() -> str:
    """Return current UTC timestamp in readable ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_website(raw_url: str) -> str:
    """Clean a website URL and add https:// if the scheme is missing."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    # Require a dot in the hostname so garbage text like "n/a" is ignored.
    if not parsed.hostname or "." not in parsed.hostname:
        return ""
    return url


def make_company_key(name: str, website: str = "") -> str:
    """Create a stable unique key for a company so reruns do not duplicate rows.

    Uses the normalized domain when available (e.g., "linear.app"), otherwise
    falls back to a simplified version of the company name (e.g., "acme-ai").
    """
    clean_url = normalize_website(website)
    if clean_url:
        host = (urlparse(clean_url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host:
            return host

    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "unknown-company"


class Database:
    """Small wrapper around PostgreSQL (psycopg2) or SQLite (stdlib)."""

    def __init__(self, database_url: str = "", sqlite_path: str = "data/company_intel.db"):
        self.database_url = (database_url or "").strip()
        self.sqlite_path = sqlite_path
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))

        if self.is_postgres and self.database_url.startswith("postgres://"):
            # psycopg2 works most reliably with the full postgresql:// scheme.
            self.database_url = self.database_url.replace("postgres://", "postgresql://", 1)

        if not self.is_postgres and self.sqlite_path != ":memory:":
            Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)

        self.init_schema()

    def _connect(self):
        """Open a database connection for the configured backend."""
        if self.is_postgres:
            import psycopg2
            import psycopg2.extras

            return psycopg2.connect(
                self.database_url,
                cursor_factory=psycopg2.extras.RealDictCursor,
            )

        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _prepare_sql(self, sql: str) -> str:
        """Convert %s placeholders to ? when running on SQLite."""
        return sql if self.is_postgres else sql.replace("%s", "?")

    def _execute(self, sql: str, params: tuple = ()) -> None:
        query = self._prepare_sql(sql)
        conn = self._connect()
        try:
            with conn:
                cur = conn.cursor()
                cur.execute(query, params)
        finally:
            conn.close()

    def _fetch_one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        query = self._prepare_sql(sql)
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(query, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def _fetch_all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        query = self._prepare_sql(sql)
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(query, params)
            return [dict(row) for row in cur.fetchall()]
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Create the four tables if they do not already exist."""
        id_col = "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        tables = [
            f"""
            CREATE TABLE IF NOT EXISTS companies (
                id {id_col},
                company_key TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                website TEXT NOT NULL DEFAULT '',
                sheet_row INTEGER,
                source_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS signals (
                id {id_col},
                company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                signal_type TEXT NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                fetched_at TEXT NOT NULL,
                UNIQUE(company_id, signal_type)
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS verdicts (
                id {id_col},
                company_id INTEGER NOT NULL UNIQUE REFERENCES companies(id) ON DELETE CASCADE,
                fit_call TEXT NOT NULL,
                confidence INTEGER NOT NULL,
                confidence_label TEXT NOT NULL,
                reasoning TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                follow_up_question TEXT NOT NULL,
                signals_used INTEGER NOT NULL,
                llm_model TEXT NOT NULL,
                judged_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS pipeline_runs (
                id {id_col},
                trigger_source TEXT NOT NULL,
                status TEXT NOT NULL,
                companies_seen INTEGER NOT NULL DEFAULT 0,
                companies_processed INTEGER NOT NULL DEFAULT 0,
                companies_skipped INTEGER NOT NULL DEFAULT 0,
                companies_failed INTEGER NOT NULL DEFAULT 0,
                error_summary TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT NOT NULL DEFAULT ''
            )
            """,
        ]
        conn = self._connect()
        try:
            with conn:
                cur = conn.cursor()
                for statement in tables:
                    cur.execute(statement)
        finally:
            conn.close()

    def upsert_company(
        self,
        name: str,
        website: str = "",
        sheet_row: int | None = None,
        source_notes: str = "",
    ) -> dict[str, Any]:
        """Insert a company or update it if its company_key already exists."""
        now = utc_now_iso()
        clean_name = name.strip()
        clean_url = normalize_website(website)
        company_key = make_company_key(clean_name, clean_url)

        self._execute(
            """
            INSERT INTO companies (
                company_key, name, website, sheet_row, source_notes, created_at, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT(company_key) DO UPDATE SET
                name = excluded.name,
                website = CASE
                    WHEN excluded.website != '' THEN excluded.website
                    ELSE companies.website
                END,
                sheet_row = COALESCE(excluded.sheet_row, companies.sheet_row),
                source_notes = excluded.source_notes,
                updated_at = excluded.updated_at
            """,
            (company_key, clean_name, clean_url, sheet_row, source_notes.strip(), now, now),
        )
        row = self._fetch_one(
            "SELECT * FROM companies WHERE company_key = %s",
            (company_key,),
        )
        assert row is not None
        return row

    def upsert_signal(self, company_id: int, signal: dict[str, Any]) -> None:
        """Save or update one signal for a company (no duplicates per signal_type)."""
        now = utc_now_iso()
        self._execute(
            """
            INSERT INTO signals (
                company_id, signal_type, source_url, status, summary, raw_text, fetched_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT(company_id, signal_type) DO UPDATE SET
                source_url = excluded.source_url,
                status = excluded.status,
                summary = excluded.summary,
                raw_text = excluded.raw_text,
                fetched_at = excluded.fetched_at
            """,
            (
                company_id,
                str(signal.get("signal_type", "unknown")),
                str(signal.get("source_url", ""))[:1000],
                str(signal.get("status", "error")),
                str(signal.get("summary", ""))[:2000],
                str(signal.get("raw_text", ""))[:8000],
                now,
            ),
        )

    def upsert_verdict(self, company_id: int, verdict: dict[str, Any]) -> None:
        """Save or update the latest structured verdict for a company."""
        now = utc_now_iso()
        evidence_json = json.dumps(verdict.get("evidence", []), ensure_ascii=False)
        self._execute(
            """
            INSERT INTO verdicts (
                company_id, fit_call, confidence, confidence_label, reasoning,
                evidence_json, follow_up_question, signals_used, llm_model, judged_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT(company_id) DO UPDATE SET
                fit_call = excluded.fit_call,
                confidence = excluded.confidence,
                confidence_label = excluded.confidence_label,
                reasoning = excluded.reasoning,
                evidence_json = excluded.evidence_json,
                follow_up_question = excluded.follow_up_question,
                signals_used = excluded.signals_used,
                llm_model = excluded.llm_model,
                judged_at = excluded.judged_at
            """,
            (
                company_id,
                str(verdict["fit_call"]),
                int(verdict["confidence"]),
                str(verdict["confidence_label"]),
                str(verdict["reasoning"]),
                evidence_json,
                str(verdict["follow_up_question"]),
                int(verdict["signals_used"]),
                str(verdict.get("llm_model", "unknown")),
                now,
            ),
        )

    def list_companies(self, fit_filter: str | None = None) -> list[dict[str, Any]]:
        """Return all companies joined with their latest verdict (optional fit filter)."""
        base_sql = """
            SELECT
                c.id,
                c.company_key,
                c.name,
                c.website,
                c.sheet_row,
                c.source_notes,
                c.updated_at,
                v.fit_call,
                v.confidence,
                v.confidence_label,
                v.reasoning,
                v.evidence_json,
                v.follow_up_question,
                v.signals_used,
                v.llm_model,
                v.judged_at
            FROM companies c
            LEFT JOIN verdicts v ON v.company_id = c.id
        """
        params: tuple = ()
        if fit_filter and fit_filter.strip():
            base_sql += " WHERE v.fit_call = %s"
            params = (fit_filter.strip(),)

        base_sql += " ORDER BY COALESCE(v.judged_at, c.updated_at) DESC, c.id DESC"
        rows = self._fetch_all(base_sql, params)
        for row in rows:
            row["evidence"] = _safe_json_loads(row.pop("evidence_json", None))
        return rows

    def get_company_detail(self, company_id: int) -> dict[str, Any] | None:
        """Return one company with its latest verdict and all stored signals."""
        row = self._fetch_one(
            """
            SELECT
                c.id,
                c.company_key,
                c.name,
                c.website,
                c.sheet_row,
                c.source_notes,
                c.created_at,
                c.updated_at,
                v.fit_call,
                v.confidence,
                v.confidence_label,
                v.reasoning,
                v.evidence_json,
                v.follow_up_question,
                v.signals_used,
                v.llm_model,
                v.judged_at
            FROM companies c
            LEFT JOIN verdicts v ON v.company_id = c.id
            WHERE c.id = %s
            """,
            (company_id,),
        )
        if row is None:
            return None

        row["evidence"] = _safe_json_loads(row.pop("evidence_json", None))
        row["signals"] = self._fetch_all(
            """
            SELECT signal_type, source_url, status, summary, raw_text, fetched_at
            FROM signals
            WHERE company_id = %s
            ORDER BY signal_type ASC
            """,
            (company_id,),
        )
        return row

    def create_run(self, trigger_source: str) -> int:
        """Record the start of a pipeline run and return its database ID."""
        now = utc_now_iso()
        sql = self._prepare_sql(
            """
            INSERT INTO pipeline_runs (trigger_source, status, started_at)
            VALUES (%s, %s, %s)
            """
            + (" RETURNING id" if self.is_postgres else "")
        )
        conn = self._connect()
        try:
            with conn:
                cur = conn.cursor()
                cur.execute(sql, (trigger_source, "running", now))
                if self.is_postgres:
                    row = cur.fetchone()
                    return int(row["id"])
                return int(cur.lastrowid)
        finally:
            conn.close()

    def finish_run(
        self,
        run_id: int,
        status: str,
        companies_seen: int,
        companies_processed: int,
        companies_skipped: int,
        companies_failed: int,
        error_summary: str = "",
    ) -> None:
        """Update a pipeline run record once execution finishes."""
        now = utc_now_iso()
        self._execute(
            """
            UPDATE pipeline_runs
            SET status = %s,
                companies_seen = %s,
                companies_processed = %s,
                companies_skipped = %s,
                companies_failed = %s,
                error_summary = %s,
                finished_at = %s
            WHERE id = %s
            """,
            (
                status,
                companies_seen,
                companies_processed,
                companies_skipped,
                companies_failed,
                error_summary[:2000],
                now,
                run_id,
            ),
        )

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent pipeline runs."""
        return self._fetch_all(
            """
            SELECT * FROM pipeline_runs
            ORDER BY id DESC
            LIMIT %s
            """,
            (limit,),
        )


def _safe_json_loads(raw: str | None) -> list[dict[str, Any]]:
    """Parse stored JSON list safely; return an empty list if missing or invalid."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []

