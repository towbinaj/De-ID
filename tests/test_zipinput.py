"""DICOM inside ZIP files: discovered and read in place, never extracted."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

from pydicom import dcmread

from conftest import make_ct
from deid.engine import fileops, fileproc, scan
from deid.engine.processing import ReceiverConfig


def _bytes(ds) -> bytes:
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _zip(path: Path, entries: dict, encrypted=()) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    if encrypted:                       # flip the "encrypted" flag bit
        raw = bytearray(path.read_bytes())
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.filename in encrypted:
                    for off in (info.header_offset + 6,):
                        raw[off] |= 0x1
        # Central directory copies of the flag.
        i = raw.find(b"PK\x01\x02")
        while i != -1:
            nlen = int.from_bytes(raw[i + 28:i + 30], "little")
            name = bytes(raw[i + 46:i + 46 + nlen]).decode()
            if name in encrypted:
                raw[i + 8] |= 0x1
            i = raw.find(b"PK\x01\x02", i + 4)
        path.write_bytes(bytes(raw))
    return path


def test_zip_members_found_and_read(tmp_path):
    z = _zip(tmp_path / "study.zip", {
        "IMG/0001": _bytes(make_ct(PatientID="P1")),
        "IMG/0002.dcm": _bytes(make_ct(PatientID="P1")),
        "notes.txt": b"hello",
        "IMG/readme": b"not dicom at all",
    })
    found = fileops.find_dicom_files(z, zips=True)
    assert sorted(p.relative_to(z).as_posix() for p in found) == [
        "IMG/0001", "IMG/0002.dcm"]
    ds = fileops.read_dataset(found[0])
    assert ds.PatientID == "P1"
    assert fileops.exists(found[0]) and not fileops.exists(z / "IMG/nope")
    assert fileops.zip_split(found[0]) == (z, found[0].relative_to(z)
                                           .as_posix())
    assert fileops.zip_split(tmp_path / "a" / "b.dcm") is None


def test_zips_are_opt_in(tmp_path):
    (tmp_path / "d").mkdir()
    _zip(tmp_path / "d" / "s.zip", {"a": _bytes(make_ct())})
    assert fileops.find_dicom_files(tmp_path / "d") == []
    assert len(fileops.find_dicom_files(tmp_path / "d", zips=True)) == 1
    assert fileops.find_dicom_files(tmp_path / "d" / "s.zip") == []


def test_folder_with_zips_and_plain_files(tmp_path):
    make_ct().save_as(str(tmp_path / "plain.dcm"), enforce_file_format=True)
    _zip(tmp_path / "a.zip", {"x/1": _bytes(make_ct())})
    sub = tmp_path / "sub"
    sub.mkdir()
    _zip(sub / "b.ZIP", {"2": _bytes(make_ct()), "3": _bytes(make_ct())})
    found = fileops.find_dicom_files(tmp_path, zips=True)
    assert len(found) == 4
    assert sum(fileops.zip_split(f) is not None for f in found) == 3


def test_unsafe_and_encrypted_entries_are_skipped(tmp_path):
    good = _bytes(make_ct())
    z = _zip(tmp_path / "s.zip", {
        "ok/1": good, "../evil": good, "/abs": good, "a//b": good,
        "inner.zip": b"PK", "locked": good}, encrypted=("locked",))
    notes = []
    found = fileops.find_dicom_files(z, zips=True, notes=notes)
    assert [p.relative_to(z).as_posix() for p in found] == ["ok/1"]
    assert len(notes) == 1
    assert "1 encrypted" in notes[0] and "1 nested ZIP" in notes[0]
    assert "3 unusual name" in notes[0]


def test_oversized_entries_are_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(fileops, "ZIP_MAX_MEMBER", 100)
    z = _zip(tmp_path / "s.zip", {"big": _bytes(make_ct())})
    notes = []
    assert fileops.find_dicom_files(z, zips=True, notes=notes) == []
    assert "too large" in notes[0]


def test_not_a_zip_and_corrupt_zip(tmp_path):
    fake = tmp_path / "fake.zip"
    fake.write_bytes(b"not a zip")
    assert fileops.find_dicom_files(fake, zips=True) == []
    assert fileops.find_dicom_files(tmp_path, zips=True) == []


def test_deidentify_from_zip_writes_nothing_beside_it(tmp_path):
    (tmp_path / "in").mkdir()
    z = _zip(tmp_path / "in" / "s.zip", {
                 f"IMG/{i}": _bytes(make_ct(PatientID="P1",
                                            PatientName="TEST^ZIP"))
                 for i in range(3)})
    files = fileops.find_dicom_files(z, zips=True)
    preview = scan.scan_files(files)
    assert preview.files == 3 and preview.unreadable == 0
    items = []
    res = fileproc.deidentify_files(files, tmp_path / "out",
                                    ReceiverConfig(basic_profile=True),
                                    lambda *a: items.append(a))
    assert res["ok"] == 3 and res["failed"] == 0
    for f in res["written"]:
        assert dcmread(f).PatientName != "TEST^ZIP"
    # The ZIP's folder holds only the ZIP: nothing was extracted.
    assert [p.name for p in (tmp_path / "in").iterdir()] == ["s.zip"]
    assert not fileops._zip_open                 # handles released


def test_quarantine_copies_member_bytes(tmp_path):
    data = _bytes(make_ct())
    z = _zip(tmp_path / "s.zip", {"q/1": data})
    member = fileops.find_dicom_files(z, zips=True)[0]
    rules = [{"tag": "Modality", "op": "equals", "value": "CT",
              "action": "quarantine"}]
    res = fileproc.deidentify_files([member], tmp_path / "out",
                                    ReceiverConfig(), lambda *a: None,
                                    drop_rules=rules,
                                    quarantine_root=tmp_path / "qr")
    assert res["quarantined"] == 1
    assert (tmp_path / "qr" / "1").read_bytes() == data


def test_failed_file_name_never_reaches_the_log(tmp_path, caplog):
    bad = tmp_path / "SMITH_JOHN_MRN123.dcm"
    bad.write_bytes(b"\0" * 128 + b"DICM" + b"garbage")
    with caplog.at_level("WARNING"):
        res = fileproc.deidentify_files([bad], tmp_path / "out",
                                        ReceiverConfig(basic_profile=True),
                                        lambda *a: None)
    assert res["failed"] == 1
    assert "SMITH" not in caplog.text and "could not be de-identified" in \
        caplog.text
