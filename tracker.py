"""Reads and edits the Excel workbook. Knows nothing about Claude or Google."""

import hashlib
import io
import threading
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

SHEET = "Tracker"
PRIORITIES = ("High", "Medium", "Low")

# field name used in code -> (Excel header, column width)
COLUMNS = {
    "date": ("Date", 14),
    "work_allotted": ("Work Allotted", 34),
    "work_done": ("Work Done", 34),
    "blockers": ("Blockers", 26),
    "priority": ("Priority of Work", 16),
    "notes": ("Notes", 30),
    "description": ("Description", 40),
    "personal_development": ("Personal Development", 32),
}


class TrackerError(Exception):
    """A problem the user (or Claude) can act on."""


class ConflictError(TrackerError):
    """The file changed on Drive between our download and our upload."""


def new_workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    for i, (header, width) in enumerate(COLUMNS.values(), start=1):
        cell = ws.cell(1, i, header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}1"

    letter = get_column_letter(list(COLUMNS).index("priority") + 1)
    cells = f"{letter}2:{letter}5000"
    choices = DataValidation(type="list", formula1=f'"{",".join(PRIORITIES)}"', allow_blank=True)
    choices.add(cells)
    ws.add_data_validation(choices)
    for name, colour in zip(PRIORITIES, ("F8CBAD", "FFE699", "C6E0B4")):
        fill = PatternFill("solid", bgColor=colour)
        ws.conditional_formatting.add(
            cells, CellIsRule(operator="equal", formula=[f'"{name}"'], fill=fill)
        )
    return _save(wb)


def _save(wb) -> bytes:
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _parse_date(text: str) -> datetime:
    try:
        return datetime.combine(date.fromisoformat(text), datetime.min.time())
    except ValueError:
        raise TrackerError(f"'{text}' is not a valid date. Use YYYY-MM-DD.") from None


def _to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    return str(value)


class Tracker:
    """Every operation downloads the current file, so manual edits are respected."""

    def __init__(self, storage):
        self.storage = storage
        self._lock = threading.Lock()

    def list_entries(self, start: str = "", end: str = "", search: str = "") -> list[dict]:
        for bound in (start, end):
            if bound:
                _parse_date(bound)
        with self._lock:
            data, _ = self.storage.download()
        entries = self._read(*self._open(data)[1:])
        search = search.casefold()
        return [
            e for e in entries
            if (not start or e["date"] >= start)
            and (not end or e["date"] <= end)
            and (not search or any(search in str(v).casefold() for v in e.values()))
        ]

    def add_entries(self, entries: list[dict]) -> list[dict]:
        if not entries:
            raise TrackerError("No entries were given.")

        def change(ws, cols):
            last = max((e["row"] for e in self._read(ws, cols)), default=1)
            for row, entry in enumerate(entries, start=last + 1):
                self._write(ws, cols, row, entry)
            return range(last + 1, last + 1 + len(entries))

        return self._edit(change)

    def update_entry(self, row: int, key: str, changes: dict) -> dict:
        if not changes:
            raise TrackerError("No changes were given.")

        def change(ws, cols):
            self._check(ws, cols, row, key)
            self._write(ws, cols, row, changes)
            return [row]

        return self._edit(change)[0]

    def delete_entry(self, row: int, key: str) -> None:
        def change(ws, cols):
            self._check(ws, cols, row, key)
            ws.delete_rows(row)
            return []

        self._edit(change)

    # --- internals ---

    def _edit(self, change) -> list[dict]:
        with self._lock:
            for attempt in range(3):
                data, revision = self.storage.download()
                wb, ws, cols = self._open(data)
                rows = change(ws, cols)
                ws.auto_filter.ref = ws.dimensions
                try:
                    self.storage.upload(_save(wb), revision)
                except ConflictError:
                    if attempt == 2:
                        raise
                    continue
                by_row = {e["row"]: e for e in self._read(ws, cols)}
                return [by_row[r] for r in rows]

    def _open(self, data: bytes):
        wb = load_workbook(io.BytesIO(data))
        ws = wb[SHEET] if SHEET in wb.sheetnames else wb.worksheets[0]
        found = {str(c.value).strip().casefold(): c.column for c in ws[1] if c.value}
        missing = [h for h, _ in COLUMNS.values() if h.casefold() not in found]
        if missing:
            raise TrackerError(
                f"Row 1 of sheet '{ws.title}' is missing these headers: {', '.join(missing)}"
            )
        return wb, ws, {f: found[h.casefold()] for f, (h, _) in COLUMNS.items()}

    def _read(self, ws, cols) -> list[dict]:
        entries = []
        for row in range(2, ws.max_row + 1):
            entry = {f: _to_text(ws.cell(row, c).value) for f, c in cols.items()}
            if any(entry.values()):
                # The key changes when the row does, so a stale row number can't hit the wrong row.
                raw = "\x1f".join(entry.values()).encode()
                entries.append({"row": row, "key": hashlib.sha256(raw).hexdigest()[:10], **entry})
        return entries

    def _check(self, ws, cols, row, key):
        current = next((e for e in self._read(ws, cols) if e["row"] == row), None)
        if current is None or current["key"] != key:
            raise TrackerError(f"Row {row} has changed since it was read. List the entries again.")

    def _write(self, ws, cols, row, values: dict):
        for field, value in values.items():
            cell = ws.cell(row, cols[field])
            if field == "date":
                cell.value = _parse_date(value)
                cell.number_format = "dd-mmm-yyyy"
            else:
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value) or None
                if cell.value is not None:
                    cell.data_type = "s"  # text such as "=done" must never become a formula
            cell.alignment = Alignment(vertical="top", wrap_text=True)
