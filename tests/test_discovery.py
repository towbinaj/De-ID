"""Folder discovery: threaded preamble checks, progress, stop, and the
header scan's quick mode opening only the sampled files."""
from __future__ import annotations

from pathlib import Path

from conftest import make_ct, save
from deid.engine import fileops
from deid.engine.headerscan import HeaderScan


def _save(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    save(make_ct(), path)


def _tree(root: Path) -> None:
    """Three pure DICOM folders, one mixed folder, sidecars and a ZIP."""
    for s, n in (("A", 7), ("B", 1), ("C/D", 30)):
        for i in range(n):
            _save(root / s / f"{i:03d}.dcm")
    mixed = root / "M"
    for i in range(5):
        _save(mixed / f"{i:03d}.dcm")
    (mixed / "000.txt").write_text("notes")          # a sidecar
    (mixed / "001.bin").write_bytes(b"x" * 200)      # not DICOM, sorts first
    (mixed / "005.bin").write_bytes(b"x" * 200)
    (root / "C" / "report.csv").write_text("a,b")
    (root / "C" / "x.zip").write_bytes(b"PK")


def _old_find(root: Path) -> list[Path]:
    """The previous discovery: rglob + a preamble check per file."""
    out = []
    for p in root.rglob("*"):
        if (p.is_file() and p.suffix.lower() not in (".json", ".log", ".csv",
                                                     ".txt", ".zip")
                and fileops.looks_like_dicom(p)):
            out.append(p)
    return out


def test_find_matches_old_discovery(tmp_path):
    _tree(tmp_path)
    assert sorted(fileops.find_dicom_files(tmp_path)) == \
        sorted(_old_find(tmp_path))
    assert len(fileops.find_dicom_files(tmp_path)) == 43


def test_quick_picks_match_select_files(tmp_path):
    _tree(tmp_path)
    expected = HeaderScan.select_files(_old_find(tmp_path), True)
    got = HeaderScan.find_files(tmp_path, True)
    assert sorted(got) == sorted(expected)
    assert sorted(HeaderScan.find_files(tmp_path, False)) == \
        sorted(_old_find(tmp_path))


def test_quick_opens_only_the_samples(tmp_path, monkeypatch):
    for i in range(40):
        _save(tmp_path / "S" / f"{i:03d}.dcm")
    opened = []
    real = fileops.looks_like_dicom
    monkeypatch.setattr(fileops, "looks_like_dicom",
                        lambda p: opened.append(p) or real(p))
    assert len(HeaderScan.find_files(tmp_path, True)) == 3
    assert len(opened) == 3


def test_progress_and_stop(tmp_path):
    for i in range(20):
        _save(tmp_path / f"{i:03d}.dcm")
    seen = []
    found = fileops.find_dicom_files(
        tmp_path, on_progress=lambda d, t: seen.append((d, t)))
    assert len(found) == 20
    assert seen[0] == (0, 20) and seen[-1] == (20, 20)
    assert fileops.find_dicom_files(tmp_path, should_stop=lambda: True) == []
    assert HeaderScan.find_files(tmp_path, True,
                                 should_stop=lambda: True) == []


def test_check_dicom_keeps_order(tmp_path, monkeypatch):
    paths = []
    for i in range(150):
        p = tmp_path / f"{i:03d}"
        if i % 3:
            _save(p)
        else:
            p.write_bytes(b"\0" * 200)
        paths.append(p)
    want = [bool(i % 3) for i in range(150)]
    assert fileops.check_dicom(paths) == want                # fast disk: serial
    monkeypatch.setattr(fileops, "_SLOW_OPEN", -1.0)        # slow: threaded
    monkeypatch.setattr(fileops, "_CHUNK", 16)
    calls = []
    assert fileops.check_dicom(paths, on_checked=calls.append) == want
    assert sum(calls) == 150 and len(calls) > 2
