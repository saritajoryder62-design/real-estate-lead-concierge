"""Google Sheets storage: the listings, and a log of every run with its approval status.

Set GOOGLE_SHEET_ID, and one of GOOGLE_SERVICE_ACCOUNT_FILE (path to the key file) or
GOOGLE_SERVICE_ACCOUNT_JSON (the key itself, for a host). Without them the app uses
listings.json and logs nothing.

Set up the tabs once, and copy listings.json into an empty Properties tab:
    python sheets_store.py
"""
import json
import os
import uuid
from datetime import datetime, timezone

import gspread

from run_pipeline import BASE_DIR, load_json

PROPERTY_COLUMNS = ["id", "url", "address", "neighborhood", "price", "bedrooms", "bathrooms",
                    "sqft", "status", "highlights"]
RUN_COLUMNS = ["run_id", "created_at", "lead_id", "client_name", "client_email", "inquiry", "data_class",
               "email_type", "priority", "max_budget", "min_bedrooms", "matched_property_ids",
               "guardrail_status", "guardrail_notes", "draft_subject", "draft_body", "final_body",
               "approval_status", "reviewed_at", "models_used", "total_tokens", "cost_nzd", "run_seconds"]
TABS = {"Properties": PROPERTY_COLUMNS, "Agent_Runs": RUN_COLUMNS}

PENDING, APPROVED, EDITED, REJECTED, NO_DRAFT = "Pending", "Approved", "Edited", "Rejected", "No Draft"
# AI companies charge in US dollars. Set USD_TO_NZD in .env to use a newer rate.
DEFAULT_USD_TO_NZD = 1.87  # December 2026
MAX_CELL = 49_000  # Google allows 50,000 characters in a cell
# Sheets access only. The account sees only the files shared with it.
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class StoreError(RuntimeError):
    """A problem with the sheet, written for the person using the app."""


def describe_error(error: Exception) -> str:
    """Our own messages are safe to show. For any other error, show only its type."""
    return str(error) if isinstance(error, StoreError) else type(error).__name__


def is_configured() -> bool:
    return bool(os.environ.get("GOOGLE_SHEET_ID"))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_nzd(usd: float | None) -> float | None:
    """Four decimals, because one email costs less than a cent."""
    if usd is None:
        return None
    try:
        rate = float(os.environ.get("USD_TO_NZD") or DEFAULT_USD_TO_NZD)
    except ValueError:
        raise StoreError("USD_TO_NZD must be a number, such as 1.87.") from None
    return round(usd * rate, 4)


def parse_number(value, row: int, column: str):
    """Reads 540000, "540,000" or "$540,000"."""
    try:
        number = float(str(value).replace("$", "").replace(",", "").strip())
        return int(number) if number == int(number) else number
    except (ValueError, OverflowError):
        raise StoreError(f"Properties row {row}: '{value}' is not a number in column {column}.") from None


def to_property(record: dict, row: int) -> dict:
    """One sheet row in the same shape as listings.json."""
    home = {c: str(record[c]).strip() for c in PROPERTY_COLUMNS}
    for column in ("price", "bedrooms", "bathrooms", "sqft"):
        home[column] = parse_number(home[column], row, column)
    home["status"] = home["status"].lower()
    home["highlights"] = [h.strip() for h in home["highlights"].split(";") if h.strip()]
    return home


def build_run(lead: dict, out: dict, body: str, data_class: str, models_used: dict,
              total_tokens: int, cost_usd: float | None, run_seconds: float) -> dict:
    """One Agent_Runs row from a finished run. body is the full email the person will review.
    A cost of None (price not known) is left blank in the sheet."""
    triage, qa, draft = out.get("triage"), out.get("qa"), out.get("draft")
    problems = out.get("fact_problems", [])
    if draft is None:
        guardrail, notes = "Not Run", [out["reason"]]
    else:
        passed = qa.qa_status == "Approved" and not problems
        guardrail = "Passed" if passed else "Needs Human Review"
        notes = [qa.qa_notes] + [f"Fact check: {p}" for p in problems]
    return {
        "run_id": f"run-{uuid.uuid4().hex[:12]}",
        "created_at": now(),
        "lead_id": lead["lead_id"],
        "client_name": lead["name"],
        "client_email": lead["email"],
        "inquiry": lead["message"],
        "data_class": data_class,
        "email_type": out["sorted"].category,
        "priority": triage.priority if triage else "",
        "max_budget": triage.max_budget if triage else None,
        "min_bedrooms": triage.min_bedrooms if triage else None,
        "matched_property_ids": ",".join(m.id for m in out["matcher"].matches) if "matcher" in out else "",
        "guardrail_status": guardrail,
        "guardrail_notes": "\n".join(notes),
        "draft_subject": draft.email_subject if draft else "",
        "draft_body": body if draft else "",
        "final_body": "",
        "approval_status": PENDING if draft else NO_DRAFT,
        "reviewed_at": "",
        "models_used": json.dumps(models_used),
        "total_tokens": total_tokens,
        "cost_nzd": to_nzd(cost_usd),
        "run_seconds": run_seconds,
    }


class SheetsStore:
    def __init__(self, spreadsheet):
        self.sheet = spreadsheet
        self._tabs = {}

    @classmethod
    def from_env(cls) -> "SheetsStore":
        key_text = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        key_file = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE")
        if not key_text and not key_file:
            raise StoreError("Set GOOGLE_SERVICE_ACCOUNT_FILE or GOOGLE_SERVICE_ACCOUNT_JSON.")
        try:
            key = json.loads(key_text) if key_text else load_json(BASE_DIR / key_file)
            client = gspread.service_account_from_dict(key, scopes=SCOPES)
        except (OSError, ValueError) as error:  # Type only: the error text could hold the key
            raise StoreError(f"Could not read the service account key ({type(error).__name__}).") from None
        client.set_timeout(20)
        try:
            return cls(client.open_by_key(os.environ["GOOGLE_SHEET_ID"]))
        except (gspread.SpreadsheetNotFound, PermissionError):
            raise StoreError("Sheet not found. Check GOOGLE_SHEET_ID, and share the sheet with the "
                             "service account email as an Editor.") from None

    @property
    def url(self) -> str:
        return self.sheet.url

    def tab(self, name: str):
        """Opens a tab. Stops if its columns were moved, so a value never lands in the wrong one."""
        if name not in self._tabs:
            try:
                tab = self.sheet.worksheet(name)
            except gspread.WorksheetNotFound:
                raise StoreError(f"The {name} tab is missing. Run: python sheets_store.py") from None
            if tab.row_values(1) != TABS[name]:
                raise StoreError(f"The {name} tab has the wrong columns. If columns are only missing from the "
                                 "end, run: python sheets_store.py. It needs, in this order: "
                                 + ", ".join(TABS[name]))
            self._tabs[name] = tab
        return self._tabs[name]

    def read_properties(self) -> list[dict]:
        records = self.tab("Properties").get_all_records(numericise_ignore=["all"])
        return [to_property(r, row) for row, r in enumerate(records, start=2) if str(r["id"]).strip()]

    def read_runs(self) -> list[dict]:
        """Every run, newest first. All values are text."""
        return self.tab("Agent_Runs").get_all_records(numericise_ignore=["all"])[::-1]

    def append_run(self, run: dict) -> str:
        row = []
        for column in RUN_COLUMNS:
            value = "" if run[column] is None else run[column]
            row.append(value[:MAX_CELL] if isinstance(value, str) else value)
        # RAW: text from a client's email that starts with "=" is never run as a formula
        self.tab("Agent_Runs").append_row(row, value_input_option="RAW", table_range="A1")
        return run["run_id"]

    def update_approval(self, run_id: str, status: str, final_body: str = "") -> None:
        if status not in (APPROVED, EDITED, REJECTED):
            raise ValueError(f"Unknown approval status: {status}")
        if len(final_body) > MAX_CELL:
            raise StoreError("The email is too long to save.")
        tab = self.tab("Agent_Runs")
        cell = tab.find(run_id, in_column=1)
        if cell is None:
            raise StoreError("This run is no longer in the sheet.")
        first = RUN_COLUMNS.index("final_body") + 1  # Then approval_status and reviewed_at
        current = tab.cell(cell.row, first + 1).value
        if current != PENDING:
            raise StoreError(f"Someone already handled this run. Its status is {current}.")
        start, end = (gspread.utils.rowcol_to_a1(cell.row, c) for c in (first, first + 2))
        tab.update([[final_body, status, now()]], f"{start}:{end}", value_input_option="RAW")

    def set_up(self, listings: list[dict]) -> None:
        """Creates missing tabs, adds columns missing from the end of a tab, and fills Properties
        if it has no homes. Never overwrites rows."""
        existing = {tab.title for tab in self.sheet.worksheets()}
        for name, columns in TABS.items():
            if name not in existing:
                new = self.sheet.add_worksheet(name, rows=200, cols=len(columns))
                new.append_row(columns, value_input_option="RAW")
                new.freeze(rows=1)
            else:
                self._add_missing_columns(self.sheet.worksheet(name), columns)
        properties = self.tab("Properties")
        self.tab("Agent_Runs")
        if len(properties.get_all_values()) < 2:
            properties.append_rows(
                [[("; ".join(h[c]) if c == "highlights" else h[c]) for c in PROPERTY_COLUMNS] for h in listings],
                value_input_option="RAW", table_range="A1")


    def _add_missing_columns(self, tab, columns: list[str]) -> None:
        """Upgrades a tab made by an older version. Any other difference is left for tab() to report."""
        headers = tab.row_values(1)
        if not headers or headers == columns or headers != columns[:len(headers)]:
            return
        if tab.col_count < len(columns):
            tab.add_cols(len(columns) - tab.col_count)
        start, end = (gspread.utils.rowcol_to_a1(1, c) for c in (len(headers) + 1, len(columns)))
        tab.update([columns[len(headers):]], f"{start}:{end}", value_input_option="RAW")


def main():
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
    if not is_configured():
        raise SystemExit("Set GOOGLE_SHEET_ID in .env first.")
    try:
        store = SheetsStore.from_env()
        store.set_up(load_json(BASE_DIR / "listings.json"))
        print(f"Ready: {len(store.read_properties())} homes in {store.url}")
    except StoreError as error:
        raise SystemExit(str(error))


if __name__ == "__main__":
    main()
