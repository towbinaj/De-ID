"""Master list (CSV / XLSX) for the Q/R De-ID workflow.

A master list is the user's own spreadsheet: one row per study to fetch, with
an accession number and (optionally) an MRN, a predefined Subject ID / Study ID,
and any other columns. This module reads it, and writes results back by ADDING
De-ID columns to the existing rows:

* existing columns and cells are never modified;
* De-ID's own columns (``DeID ...``) are appended at the end the first time,
  then reused; a new-identifier cell that already holds a value is never
  overwritten (only Status / Date / Note are updated, e.g. failed -> done);
* rows are matched back by row number AND accession (and MRN when mapped), so a
  file edited between runs (rows inserted / sorted) is still updated correctly.

A sheet without a header row is read with ``has_header=False``: its columns
are named ``Column A``, ``Column B``, ... and every row is data. De-ID's
columns still need names, so the first write inserts ONE header row at the
top (those same ``Column X`` names + the De-ID columns); no cell is changed.
From then on the file has a header row, which :func:`load` recognises by its
De-ID columns whatever ``has_header`` says.

The file links real identifiers to new ones, so it is PHI: callers never copy it
into an output or send folder, and its values are never logged. A timestamped
backup is kept in the LOCAL data folder before the first write of each run.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .. import paths
from ..logging_setup import get_logger

log = get_logger("engine.masterlist")

DATA_SUBDIR = "qrdeid"   # local data folder for Q/R De-ID

COL_STATUS = "DeID Status"
COL_NAME = "DeID New Name"
COL_MRN = "DeID New MRN"
COL_ACC = "DeID New Accession"
COL_DATE = "DeID Date"
COL_NOTE = "DeID Note"
RESULT_COLUMNS = [COL_STATUS, COL_NAME, COL_MRN, COL_ACC, COL_DATE, COL_NOTE]
# Never overwritten once they hold a value (the study key).
_WRITE_ONCE = {COL_NAME, COL_MRN, COL_ACC}

# Status values written to the file.
DONE = "done"
DONE_REVIEW = "done - review"
FAILED = "failed"
NOT_FOUND = "not found"
AMBIGUOUS = "ambiguous"
DONE_STATUSES = {DONE, DONE_REVIEW}

XLSX_SUFFIXES = (".xlsx", ".xlsm")


class MasterFileLocked(Exception):
    """The master file could not be written (e.g. it is open in Excel)."""


@dataclass
class Row:
    number: int                 # 1-based data-row number (header excluded)
    values: dict                # header -> cell text

    def get(self, header: str) -> str:
        return (self.values.get(header) or "").strip() if header else ""


@dataclass
class MasterList:
    path: Path
    sheet: str = ""             # XLSX sheet name ('' for CSV)
    has_header: bool = True     # first row held column names
    headers: list = field(default_factory=list)
    rows: list = field(default_factory=list)       # list[Row]
    sheets: list = field(default_factory=list)     # XLSX sheet names


@dataclass
class RowUpdate:
    number: int                 # Row.number it was read from
    accession: str              # to re-find the row if the file changed
    mrn: str = ""
    status: str = ""
    new_name: str = ""
    new_mrn: str = ""
    new_accession: str = ""
    note: str = ""
    date: str = ""


# --------------------------------------------------------------------------
# cell text
# --------------------------------------------------------------------------
_ZERO_FMT = re.compile(r"^0{2,}$")


def cell_text(v, number_format: str = "") -> str:
    """A spreadsheet cell as text. Whole numbers lose Excel's '.0' (an
    accession 12345 stored as a number must read '12345'). A number shown
    with a zero-padded format (``00000000``) reads as Excel displays it,
    so ``12345`` formatted that way reads ``00012345``."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, int):
        fmt = (number_format or "").strip().strip('"')
        if v >= 0 and _ZERO_FMT.match(fmt):
            return str(v).zfill(len(fmt))
        return str(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S") if (v.hour or v.minute
                                                    or v.second) \
            else v.strftime("%Y-%m-%d")
    return str(v).strip()


def is_xlsx(path) -> bool:
    return Path(path).suffix.lower() in XLSX_SUFFIXES


# --------------------------------------------------------------------------
# reading
# --------------------------------------------------------------------------
def _sniff_csv(path: Path) -> tuple[str, str, str]:
    """(text, encoding, delimiter)."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:8192]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delim = ","
    return text, enc, delim


def _unique_headers(raw: list) -> list[str]:
    out, seen = [], {}
    for i, h in enumerate(raw):
        h = cell_text(h) or f"Column {i + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h} ({seen[h]})"
        else:
            seen[h] = 1
        out.append(h)
    return out


def col_letter(i: int) -> str:
    """0-based column index -> spreadsheet letters (0 -> A, 26 -> AA)."""
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def letter_headers(width: int) -> list[str]:
    """Names for the columns of a sheet without a header row."""
    return [f"Column {col_letter(i)}" for i in range(width)]


def has_result_header(cells) -> bool:
    """True if a row is a header De-ID already wrote (holds its columns)."""
    return any(cell_text(c) in RESULT_COLUMNS for c in cells or [])


def looks_like_data(cells) -> bool:
    """Guess: does this first row hold data rather than column names? An
    accession or MRN is a single token with several digits (``12345678``,
    ``ACC0042``); a column name rarely is."""
    for c in cells or []:
        t = cell_text(c)
        if sum(ch.isdigit() for ch in t) >= 4 and not any(
                ch.isspace() for ch in t):
            return True
    return False


def _width(rows: list) -> int:
    """Columns up to the last one holding a value in any row."""
    w = 0
    for cells in rows:
        for i in range(len(cells) - 1, -1, -1):
            if cell_text(cells[i]):
                w = max(w, i + 1)
                break
    return w


def load(path, sheet: str = "", has_header: bool | None = True) -> MasterList:
    """Read a master list. Rows that are entirely empty are skipped (their
    numbers are kept, so row numbers still match the file).

    ``has_header``: True (first row is column names), False (no header row:
    columns are named ``Column A``...), or None to guess from the first row
    (:func:`looks_like_data`). A header De-ID wrote always counts as one.
    """
    path = Path(path)
    ml = MasterList(path=path)
    if is_xlsx(path):
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            ml.sheets = list(wb.sheetnames)
            ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
            ml.sheet = ws.title
            grid = [[cell_text(c.value, getattr(c, "number_format", ""))
                     for c in cells] for cells in ws.iter_rows()]
        finally:
            wb.close()
    else:
        text, _enc, delim = _sniff_csv(path)
        grid = [[c.strip() for c in cells]
                for cells in csv.reader(io.StringIO(text), delimiter=delim)]
    first = grid[0] if grid else []
    if has_header is None:
        has_header = not looks_like_data(first)
    ml.has_header = bool(has_header) or has_result_header(first)
    if ml.has_header:
        ml.headers = _unique_headers(first)
        body = grid[1:]
    else:
        body = grid
        ml.headers = letter_headers(_width(body))
    for n, cells in enumerate(body, 1):
        if not any(cells):
            continue
        ml.rows.append(Row(n, dict(zip(ml.headers, cells))))
    return ml


def guess_column(headers: list, *candidates: str) -> str:
    """First header that matches one of ``candidates`` (case/space/punctuation
    insensitive, exact match before substring), else ''."""
    def norm(s):
        return "".join(ch for ch in s.lower() if ch.isalnum())
    hn = [(h, norm(h)) for h in headers if not h.startswith("DeID ")]
    for c in candidates:
        for h, n in hn:
            if n == norm(c):
                return h
    for c in candidates:
        for h, n in hn:
            if norm(c) in n:
                return h
    return ""


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------
def backup(path) -> Path:
    """Copy the master file into the local data folder (PHI stays local)."""
    path = Path(path)
    d = paths.data_dir() / DATA_SUBDIR / "backups"
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = d / f"{path.stem}_{stamp}{path.suffix}"
    shutil.copy2(path, dest)
    # Keep the newest 20 backups per file name.
    olds = sorted(d.glob(f"{path.stem}_*{path.suffix}"))
    for old in olds[:-20]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def _replace(tmp: str, path: Path) -> None:
    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise MasterFileLocked(
            f"{path.name} could not be written - close it in Excel (or any "
            "program holding it open) and resume.") from exc


def _locate(grid_rows: list, number: int, acc_idx: int, mrn_idx: int,
            upd: RowUpdate) -> int | None:
    """Index into ``grid_rows`` (data rows, 0-based) of the row for ``upd``."""
    def matches(cells):
        def at(i):
            return (cells[i] if i is not None and i < len(cells) else "")
        if at(acc_idx).strip() != upd.accession.strip():
            return False
        return mrn_idx is None or not upd.mrn or \
            at(mrn_idx).strip() == upd.mrn.strip()
    i = number - 1
    if 0 <= i < len(grid_rows) and matches(grid_rows[i]):
        return i
    hits = [j for j, cells in enumerate(grid_rows) if matches(cells)]
    return hits[0] if len(hits) == 1 else None


def _apply(cells: list, col_index: dict, upd: RowUpdate) -> list:
    """New cell list for one row: only De-ID columns change, and the study
    key cells only when empty."""
    want = {COL_STATUS: upd.status, COL_NAME: upd.new_name,
            COL_MRN: upd.new_mrn, COL_ACC: upd.new_accession,
            COL_DATE: upd.date, COL_NOTE: upd.note}
    width = max(col_index.values()) + 1
    cells = list(cells) + [""] * (width - len(cells))
    for col, value in want.items():
        i = col_index[col]
        if col in _WRITE_ONCE and (cells[i] or "").strip():
            continue
        if col in _WRITE_ONCE and not value:
            continue
        cells[i] = value
    return cells


def write_updates(path, updates: list, *, accession_col: str,
                  mrn_col: str = "", sheet: str = "",
                  has_header: bool = True) -> list:
    """Write ``updates`` into the master file. Returns the updates whose row
    could not be found (left for the caller to report). Raises
    :class:`MasterFileLocked` when the file cannot be replaced.

    ``has_header=False``: the file has no header row yet, so one is inserted
    at the top (``Column A``... + the De-ID columns) unless an earlier write
    already added it."""
    path = Path(path)
    if not updates:
        return []
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    for u in updates:
        u.date = u.date or stamp
    if is_xlsx(path):
        return _write_xlsx(path, updates, accession_col, mrn_col, sheet,
                           has_header)
    return _write_csv(path, updates, accession_col, mrn_col, has_header)


def _col_map(headers: list) -> tuple[list, dict]:
    headers = list(headers)
    for col in RESULT_COLUMNS:
        if col not in headers:
            headers.append(col)
    return headers, {c: headers.index(c) for c in RESULT_COLUMNS}


def _write_csv(path, updates, accession_col, mrn_col,
               has_header=True) -> list:
    text, enc, delim = _sniff_csv(path)
    lines = list(csv.reader(io.StringIO(text), delimiter=delim))
    if not lines:
        return list(updates)
    if not has_header and not has_result_header(lines[0]):
        lines.insert(0, letter_headers(_width(lines)))
    raw_header = lines[0]
    uniq = _unique_headers(raw_header)
    headers, col_index = _col_map(raw_header)
    # Map display (unique) names back to positions.
    acc_idx = uniq.index(accession_col) if accession_col in uniq else None
    mrn_idx = uniq.index(mrn_col) if mrn_col in uniq else None
    body = lines[1:]
    missing = []
    for u in updates:
        i = _locate(body, u.number, acc_idx, mrn_idx, u)
        if i is None:
            missing.append(u)
            continue
        body[i] = _apply(body[i], col_index, u)
    newline = "\r\n" if "\r\n" in text[:4096] else "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".deid-", suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8-sig" if enc == "utf-8-sig"
                   else enc, newline="") as fh:
        w = csv.writer(fh, delimiter=delim, lineterminator=newline)
        w.writerow(headers)
        w.writerows(body)
    _replace(tmp, path)
    return missing


def _write_xlsx(path, updates, accession_col, mrn_col, sheet,
                has_header=True) -> list:
    from openpyxl import load_workbook
    keep_vba = path.suffix.lower() == ".xlsm"
    wb = load_workbook(path, keep_vba=keep_vba)   # formulas kept as written
    try:
        ws = wb[sheet] if sheet in wb.sheetnames else wb.worksheets[0]
        first = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        if not has_header and not has_result_header(first):
            grid = [[cell_text(v) for v in row]
                    for row in ws.iter_rows(values_only=True)]
            names = letter_headers(_width(grid))
            ws.insert_rows(1)
            for c, h in enumerate(names, 1):
                ws.cell(1, c).value = h
        max_col = ws.max_column
        raw_header = [ws.cell(1, c).value for c in range(1, max_col + 1)]
        # Trailing empty header cells are not real columns.
        while raw_header and raw_header[-1] in (None, ""):
            raw_header.pop()
        uniq = _unique_headers(raw_header)
        headers, col_index = _col_map([cell_text(h) for h in raw_header])
        for c, h in enumerate(headers, 1):
            if c > len(raw_header):
                ws.cell(1, c).value = h
        acc_idx = uniq.index(accession_col) if accession_col in uniq else None
        mrn_idx = uniq.index(mrn_col) if mrn_col in uniq else None
        body = []
        for r in range(2, ws.max_row + 1):
            body.append([cell_text(ws.cell(r, c).value,
                                   ws.cell(r, c).number_format)
                         for c in range(1, len(headers) + 1)])
        missing = []
        for u in updates:
            i = _locate(body, u.number, acc_idx, mrn_idx, u)
            if i is None:
                missing.append(u)
                continue
            new = _apply(body[i], col_index, u)
            for col in RESULT_COLUMNS:
                c = col_index[col]
                if new[c] != body[i][c]:
                    ws.cell(i + 2, c + 1).value = new[c]
            body[i] = new
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".deid-",
                                   suffix=path.suffix)
        os.close(fd)
        wb.save(tmp)
    finally:
        wb.close()
    _replace(tmp, path)
    return missing
