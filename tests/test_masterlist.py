"""Master list read/write (CSV + XLSX). Synthetic values only."""

from __future__ import annotations

import csv

import pytest

from deid.engine import masterlist as ml


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


def _csv(path, rows, delim=","):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh, delimiter=delim).writerows(rows)


def _read_csv(path, delim=","):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.reader(fh, delimiter=delim))


def _xlsx(path, rows, sheet="List"):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    wb.create_sheet("Notes").append(["keep me"])
    wb.save(path)


def test_load_csv_and_guess_columns(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession #", "Patient MRN", "Site"], ["A1", "M1", "X"],
             ["", "", ""], ["A2", "M2", "Y"]])
    m = ml.load(p)
    assert m.headers == ["Accession #", "Patient MRN", "Site"]
    assert [r.number for r in m.rows] == [1, 3]       # blank row skipped
    assert ml.guess_column(m.headers, "AccessionNumber", "Accession") \
        == "Accession #"
    assert ml.guess_column(m.headers, "MRN", "PatientID") == "Patient MRN"


def test_semicolon_csv_is_sniffed(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession", "MRN"], ["A1", "M1"]], delim=";")
    m = ml.load(p)
    assert m.rows[0].get("MRN") == "M1"


def test_csv_write_adds_columns_and_never_overwrites(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession", "MRN", "Comment"], ["A1", "M1", "keep"],
             ["A2", "M2", ""]])
    ml.write_updates(p, [ml.RowUpdate(1, "A1", "M1", ml.DONE, "N1", "S1",
                                      "ACC1", "ok")],
                     accession_col="Accession", mrn_col="MRN")
    rows = _read_csv(p)
    assert rows[0][:3] == ["Accession", "MRN", "Comment"]
    assert rows[0][3:] == ml.RESULT_COLUMNS
    assert rows[1][:3] == ["A1", "M1", "keep"]
    assert rows[1][3:7] == [ml.DONE, "N1", "S1", "ACC1"]
    assert rows[2][:3] == ["A2", "M2", ""]
    # A second write may update status but never replaces the study key.
    ml.write_updates(p, [ml.RowUpdate(1, "A1", "M1", ml.FAILED, "X", "Y",
                                      "Z", "again")],
                     accession_col="Accession", mrn_col="MRN")
    rows = _read_csv(p)
    assert rows[1][3:7] == [ml.FAILED, "N1", "S1", "ACC1"]
    assert rows[1][8] == "again"
    assert rows[0].count(ml.COL_STATUS) == 1           # columns reused


def test_rows_are_refound_after_the_file_changes(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession", "MRN"], ["A1", "M1"], ["A2", "M2"]])
    upd = ml.RowUpdate(2, "A2", "M2", ml.DONE, new_mrn="S2")
    # The user inserted a row at the top between read and write.
    _csv(p, [["Accession", "MRN"], ["A0", "M0"], ["A1", "M1"], ["A2", "M2"]])
    missing = ml.write_updates(p, [upd], accession_col="Accession",
                               mrn_col="MRN")
    rows = _read_csv(p)
    assert not missing
    assert rows[3][0] == "A2" and rows[3][4] == "S2"
    assert not any(rows[1][2:])                        # A0 untouched


def test_unfindable_row_is_reported(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession"], ["A1"]])
    missing = ml.write_updates(p, [ml.RowUpdate(5, "ZZ", status=ml.DONE)],
                               accession_col="Accession")
    assert len(missing) == 1


def test_xlsx_round_trip_keeps_other_sheets(tmp_path):
    p = tmp_path / "m.xlsx"
    _xlsx(p, [["Accession", "MRN", "Subject"], [12345, "M1", None],
              ["A2", "M2", "SUBJ9"]])
    m = ml.load(p)
    assert m.sheet == "List" and m.sheets == ["List", "Notes"]
    assert m.rows[0].get("Accession") == "12345"       # no '12345.0'
    ml.write_updates(p, [ml.RowUpdate(1, "12345", "M1", ml.DONE, "N", "S",
                                      "A")],
                     accession_col="Accession", mrn_col="MRN", sheet="List")
    from openpyxl import load_workbook
    wb = load_workbook(p)
    ws = wb["List"]
    assert [c.value for c in ws[1]][:4] == ["Accession", "MRN", "Subject",
                                            ml.COL_STATUS]
    assert ws.cell(2, 1).value == 12345                # original cell intact
    assert ws.cell(2, 4).value == ml.DONE and ws.cell(2, 6).value == "S"
    assert wb["Notes"].cell(1, 1).value == "keep me"


def test_locked_file_raises(tmp_path, monkeypatch):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession"], ["A1"]])

    def deny(*_a, **_k):
        raise PermissionError("in use")
    monkeypatch.setattr(ml.os, "replace", deny)
    with pytest.raises(ml.MasterFileLocked):
        ml.write_updates(p, [ml.RowUpdate(1, "A1", status=ml.DONE)],
                         accession_col="Accession")
    assert not list(tmp_path.glob(".deid-*"))          # temp cleaned up


def test_backup_goes_to_the_local_data_folder(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["Accession"], ["A1"]])
    b = ml.backup(p)
    assert (tmp_path / "data") in b.parents and b.read_bytes() == p.read_bytes()


def test_header_guess_and_letters():
    assert ml.col_letter(0) == "A" and ml.col_letter(25) == "Z"
    assert ml.col_letter(26) == "AA"
    assert ml.looks_like_data(["ACC123456", "M1"])
    assert ml.looks_like_data(["ZZACC7701", "", "keep"])
    assert not ml.looks_like_data(["Accession", "MRN", "Study 2"])
    assert not ml.looks_like_data(["Scan date 2024", "Site"])


def test_csv_without_header_reads_every_row(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["A100001", "M1"], ["A100002", "M2", "note"]])
    m = ml.load(p, has_header=False)
    assert not m.has_header
    assert m.headers == ["Column A", "Column B", "Column C"]
    assert [r.number for r in m.rows] == [1, 2]
    assert m.rows[0].get("Column A") == "A100001"
    guessed = ml.load(p, has_header=None)              # guessed from row 1
    assert not guessed.has_header and len(guessed.rows) == 2
    assert ml.load(p).headers == ["A100001", "M1"]       # forced: row 1 = names


def test_csv_without_header_gets_one_header_row_once(tmp_path):
    p = tmp_path / "m.csv"
    _csv(p, [["A100001", "M1"], ["A100002", "M2"]])
    kw = dict(accession_col="Column A", mrn_col="Column B", has_header=False)
    ml.write_updates(p, [ml.RowUpdate(2, "A100002", "M2", ml.DONE, "N", "S",
                                      "A")], **kw)
    ml.write_updates(p, [ml.RowUpdate(1, "A100001", "M1", ml.FAILED)], **kw)
    rows = _read_csv(p)
    assert rows[0] == ["Column A", "Column B"] + ml.RESULT_COLUMNS
    assert rows[1][:3] == ["A100001", "M1", ml.FAILED]
    assert rows[2][:4] == ["A100002", "M2", ml.DONE, "N"]
    assert len(rows) == 3                               # header added once
    # Read back: the header De-ID wrote counts, whatever the caller says.
    m = ml.load(p, has_header=False)
    assert m.has_header and m.rows[1].get(ml.COL_STATUS) == ml.DONE
    assert m.rows[1].get("Column A") == "A100002"


def test_xlsx_without_header_gets_one_header_row(tmp_path):
    p = tmp_path / "m.xlsx"
    _xlsx(p, [[100001, "M1"], [100002, "M2"]])
    m = ml.load(p, has_header=None)
    assert not m.has_header and len(m.rows) == 2
    ml.write_updates(p, [ml.RowUpdate(1, "100001", "M1", ml.DONE, "N", "S",
                                      "A")],
                     accession_col="Column A", mrn_col="Column B",
                     sheet="List", has_header=False)
    from openpyxl import load_workbook
    wb = load_workbook(p)
    ws = wb["List"]
    assert [c.value for c in ws[1]][:3] == ["Column A", "Column B",
                                            ml.COL_STATUS]
    assert ws.cell(2, 1).value == 100001 and ws.cell(2, 3).value == ml.DONE
    assert ws.cell(3, 1).value == 100002 and ws.cell(3, 3).value is None
    assert wb["Notes"].cell(1, 1).value == "keep me"


def test_xlsx_zero_padded_number_format_reads_as_shown(tmp_path):
    from openpyxl import Workbook
    p = tmp_path / "m.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Accession", "MRN"])
    ws.append([777, 123456])
    ws.append(["0888", 12345])
    ws["A2"].number_format = "0000000"
    ws["B2"].number_format = "00000000"
    wb.save(p)
    m = ml.load(p)
    assert m.rows[0].get("Accession") == "0000777"
    assert m.rows[0].get("MRN") == "00123456"
    assert m.rows[1].get("Accession") == "0888"        # text kept as typed
    assert m.rows[1].get("MRN") == "12345"             # General: as stored
    # Results are written back to the right row (matched as displayed).
    assert ml.write_updates(p, [ml.RowUpdate(1, "0000777", "00123456",
                                             ml.DONE)],
                            accession_col="Accession", mrn_col="MRN") == []
