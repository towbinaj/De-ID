"""Unattended command line (deid/cli.py): synthetic data only."""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from pydicom import dcmread

from conftest import make_ct, save, storage_scp
from deid import cli, config
from deid.project import Project, ProjectStore


@pytest.fixture(autouse=True)
def _data(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))


def _profile(name="CLI test", **kw):
    p = Project(name=name, basic_profile=True, **kw)
    ProjectStore().save(p)
    return p


def _inputs(tmp_path, n=3, pid="P1"):
    d = tmp_path / "in"
    d.mkdir(exist_ok=True)
    for i in range(n):
        save(make_ct(PatientID=f"{pid}", PatientName="TEST^CLI"),
             d / f"{pid}_{i}.dcm")
    return d


def _cli(*argv):
    buf = io.StringIO()
    code = cli.main(list(argv), stdout=buf)
    return code, buf.getvalue()


def test_help_and_lists(tmp_path):
    code, text = _cli("--help")
    assert code == 0 and "Exit codes" in text
    _profile("Alpha")
    config.save_destinations([config.Node("PACS A", "TESTPACS",
                                          "192.0.2.10", 104)])
    assert "Alpha" in _cli("profiles")[1]
    assert "PACS A" in _cli("destinations")[1]


def test_bad_arguments_and_unknowns(tmp_path):
    assert _cli("run")[0] == cli.NOT_STARTED                  # no --input
    code, text = _cli("run", "--profile", "Nope", "--input", str(tmp_path))
    assert code == cli.NOT_STARTED and "Profile not found" in text
    _profile()
    code, text = _cli("run", "--profile", "CLI test", "--input",
                      str(tmp_path / "missing"))
    assert code == cli.NOT_STARTED and "Input not found" in text
    code, text = _cli("run", "--profile", "CLI test", "--input",
                      str(tmp_path), "--send", "Nowhere")
    assert code == cli.NOT_STARTED and "Destination not found" in text
    (tmp_path / "empty").mkdir()
    code, text = _cli("run", "--profile", "CLI test", "--input",
                      str(tmp_path / "empty"))
    assert code == cli.NOT_STARTED and "No DICOM" in text


def test_run_writes_output_crosswalk_and_report(tmp_path):
    _profile()
    src = _inputs(tmp_path)
    report = tmp_path / "r" / "last.json"
    code, text = _cli("run", "--profile", "CLI test", "--input", str(src),
                      "--output", str(tmp_path / "out"),
                      "--report", str(report))
    assert code == cli.OK, text
    out = list((tmp_path / "out").rglob("*.dcm"))
    assert len(out) == 3
    assert all(dcmread(str(f)).PatientName != "TEST^CLI" for f in out)
    rep = json.loads(report.read_text())
    assert rep["ok"] == 3 and rep["failed"] == 0 and rep["exit_code"] == 0
    assert rep["phi_check"]["leaks"] == 0
    from pathlib import Path
    assert Path(rep["crosswalk"]).parent == tmp_path / "data" / "crosswalks"
    # No input file names or patient values on the console / in the report.
    assert "P1_" not in text and "TEST^CLI" not in text
    assert "P1_" not in report.read_text()


def test_zip_input(tmp_path):
    _profile()
    buf = io.BytesIO()
    make_ct(PatientID="Z1").save_as(buf, enforce_file_format=True)
    with zipfile.ZipFile(tmp_path / "s.zip", "w") as zf:
        zf.writestr("a/1", buf.getvalue())
        zf.writestr("a/2", buf.getvalue())
    code, _ = _cli("run", "--profile", "CLI test", "--input",
                   str(tmp_path / "s.zip"), "--output", str(tmp_path / "out"))
    assert code == cli.OK
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 2


def test_warnings_need_accept(tmp_path):
    # Basic Profile off and no rules: the window would ask; the CLI stops.
    ProjectStore().save(Project(name="Off", basic_profile=False))
    src = _inputs(tmp_path)
    code, text = _cli("run", "--profile", "Off", "--input", str(src),
                      "--output", str(tmp_path / "out"))
    assert code == cli.NOT_STARTED and "--accept-warnings" in text
    assert not (tmp_path / "out").exists()
    code, _ = _cli("run", "--profile", "Off", "--input", str(src),
                   "--output", str(tmp_path / "out"), "--accept-warnings")
    assert code in (cli.OK, cli.LEAKS)
    assert len(list((tmp_path / "out").rglob("*.dcm"))) == 3


def test_skip_done(tmp_path):
    _profile()
    src = _inputs(tmp_path, n=2)
    args = ("run", "--profile", "CLI test", "--input", str(src), "--output",
            str(tmp_path / "out"), "--skip-done")
    assert _cli(*args)[0] == cli.OK
    code, text = _cli(*args)
    assert code == cli.OK and "Nothing new" in text
    save(make_ct(PatientID="P2"), src / "new.dcm")
    code, text = _cli(*args)
    assert code == cli.OK and "Skipping 2" in text and "1 file(s)" in text
    ledger = (tmp_path / "data" / "cli").glob("*-done.txt")
    content = "".join(p.read_text() for p in ledger)
    assert "P1_" not in content and str(src) not in content   # hashes only


def test_send(tmp_path):
    _profile()
    src = _inputs(tmp_path)
    with storage_scp() as (node, received):
        config.save_destinations([node])
        code, text = _cli("run", "--profile", "CLI test", "--input",
                          str(src), "--output", str(tmp_path / "out"),
                          "--send", node.name)
    assert code == cli.OK, text
    assert len(received) == 3 and "Sent 3" in text


def test_leaks_block_the_send(tmp_path, monkeypatch):
    from deid.engine import phicheck
    _profile()
    src = _inputs(tmp_path)
    monkeypatch.setattr(phicheck.RunCheck, "leaks", property(lambda s: 2))
    with storage_scp() as (node, received):
        config.save_destinations([node])
        base = ("run", "--profile", "CLI test", "--input", str(src),
                "--output", str(tmp_path / "out"), "--send", node.name)
        code, text = _cli(*base)
        assert code == cli.LEAKS and received == [] and "Not sent" in text
        code, _ = _cli(*base, "--send-despite-leaks")
    assert code == cli.LEAKS and len(received) == 3


def test_no_console_is_fine(monkeypatch):
    # A windowed exe has no stdout at all.
    monkeypatch.setattr("sys.stdout", None)
    assert cli.main(["--help"]) == cli.OK
