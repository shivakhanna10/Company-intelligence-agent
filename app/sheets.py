"""Google Sheets integration using a Service Account (gspread).

Reads company rows from the configured Google Sheet and writes verdicts back
to the same rows without overwriting user input columns.
"""

import json
import logging
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

from app.config import Settings
from app.database import utc_now_iso

logger = logging.getLogger(__name__)

# Minimal scopes needed to read and update the shared Google Sheet.
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

# Input columns the user fills in.
INPUT_HEADERS = ["company_name", "website", "notes"]

# Output columns the agent writes back.
OUTPUT_HEADERS = [
    "fit_call",
    "confidence",
    "evidence",
    "reasoning",
    "follow_up_question",
    "signals_status",
    "last_checked",
    "status",
]

ALL_HEADERS = INPUT_HEADERS + OUTPUT_HEADERS


def _normalize_header(name: str) -> str:
    """Turn 'Company Name' into 'company_name' so header matching is forgiving."""
    return name.strip().lower().replace(" ", "_").replace("-", "_")


def _column_letter(index_zero_based: int) -> str:
    """Convert 0-based column index to A1 column letter (0 -> A, 25 -> Z, 26 -> AA)."""
    letters = ""
    num = index_zero_based + 1
    while num > 0:
        num, rem = divmod(num - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def format_evidence_for_sheet(evidence: list[dict[str, Any]]) -> str:
    """Format structured evidence claims into clean readable lines for a Sheet cell."""
    if not evidence:
        return "No verified evidence."
    lines = []
    for item in evidence[:5]:
        source = item.get("source", "signal")
        claim = item.get("claim", "").strip()
        url = item.get("source_url", "").strip()
        if url:
            lines.append(f"[{source}] {claim} ({url})")
        else:
            lines.append(f"[{source}] {claim}")
    return "\n".join(lines)[:2000]


class GoogleSheetsClient:
    """Small, clear wrapper around gspread for reading and updating one worksheet."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._worksheet = None
        self._headers: dict[str, int] = {}

    def _open_worksheet(self):
        """Authenticate with the Google Service Account and open the worksheet."""
        if self._worksheet is not None:
            return self._worksheet

        if self.settings.google_credentials_json:
            info = json.loads(self.settings.google_credentials_json)
            creds = Credentials.from_service_account_info(info, scopes=SCOPES)
        elif self.settings.google_credentials_file:
            creds = Credentials.from_service_account_file(
                self.settings.google_credentials_file,
                scopes=SCOPES,
            )
        else:
            raise ValueError("Missing Google service-account credentials.")

        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(self.settings.google_sheet_id)
        try:
            self._worksheet = spreadsheet.worksheet(self.settings.google_sheet_worksheet)
        except gspread.WorksheetNotFound:
            # Fall back to the first tab if the configured tab name doesn't exist.
            self._worksheet = spreadsheet.sheet1
        return self._worksheet

    def _ensure_headers(self, worksheet) -> dict[str, int]:
        """Make sure row 1 has the required input and output column headers.

        Returns a dict mapping normalized header name -> 0-based column index.
        """
        existing = worksheet.row_values(1)

        if not existing:
            worksheet.update("A1", [ALL_HEADERS], value_input_option="RAW")
            return {name: idx for idx, name in enumerate(ALL_HEADERS)}

        header_map = {
            _normalize_header(col): idx for idx, col in enumerate(existing) if col.strip()
        }

        # Append any missing output columns to the right without touching existing data.
        missing = [col for col in ALL_HEADERS if col not in header_map]
        if missing:
            start_col = _column_letter(len(existing))
            end_col = _column_letter(len(existing) + len(missing) - 1)
            worksheet.update(
                f"{start_col}1:{end_col}1",
                [missing],
                value_input_option="RAW",
            )
            for offset, col in enumerate(missing):
                header_map[col] = len(existing) + offset

        return header_map

    def fetch_companies(self) -> list[dict[str, Any]]:
        """Read all company rows fresh from the Sheet (picks up new rows without restart)."""
        ws = self._open_worksheet()
        self._headers = self._ensure_headers(ws)
        all_rows = ws.get_all_values()

        companies: list[dict[str, Any]] = []
        # Skip row 1 (index 0) because it contains column headers.
        for row_idx, row in enumerate(all_rows[1:], start=2):
            name = self._cell(row, "company_name")
            if not name:
                continue

            companies.append(
                {
                    "sheet_row": row_idx,
                    "name": name,
                    "website": self._cell(row, "website"),
                    "notes": self._cell(row, "notes"),
                    "status": self._cell(row, "status"),
                    "fit_call": self._cell(row, "fit_call"),
                }
            )
        return companies

    def _cell(self, row: list[str], header_name: str) -> str:
        idx = self._headers.get(header_name)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    def write_verdict(
        self,
        sheet_row: int,
        verdict: dict[str, Any],
        signals_status: str,
        status: str = "done",
    ) -> None:
        """Write one company's verdict back to its row using RAW values.

        Using value_input_option='RAW' avoids spreadsheet formula injection.
        """
        ws = self._open_worksheet()
        if not self._headers:
            self._headers = self._ensure_headers(ws)

        values_by_header = {
            "fit_call": str(verdict.get("fit_call", ""))[:100],
            "confidence": (
                f"{verdict.get('confidence', 0)}% ({verdict.get('confidence_label', '')})"
            ),
            "evidence": format_evidence_for_sheet(verdict.get("evidence", [])),
            "reasoning": str(verdict.get("reasoning", ""))[:2000],
            "follow_up_question": str(verdict.get("follow_up_question", ""))[:500],
            "signals_status": signals_status[:300],
            "last_checked": utc_now_iso(),
            "status": status,
        }

        updates = []
        for header, val in values_by_header.items():
            col_idx = self._headers.get(header)
            if col_idx is not None:
                cell_ref = f"{_column_letter(col_idx)}{sheet_row}"
                updates.append({"range": cell_ref, "values": [[val]]})

        if updates:
            ws.batch_update(updates, value_input_option="RAW")

    def write_error(self, sheet_row: int, message: str) -> None:
        """Mark a single row as failed so reviewers can see why without stopping the run."""
        ws = self._open_worksheet()
        if not self._headers:
            self._headers = self._ensure_headers(ws)

        updates = []
        for header, val in [
            ("last_checked", utc_now_iso()),
            ("status", f"error: {message[:180]}"),
        ]:
            col_idx = self._headers.get(header)
            if col_idx is not None:
                cell_ref = f"{_column_letter(col_idx)}{sheet_row}"
                updates.append({"range": cell_ref, "values": [[val]]})

        if updates:
            ws.batch_update(updates, value_input_option="RAW")

