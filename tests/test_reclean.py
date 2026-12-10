"""Re-clean: in-place, study-by-study, crash-safe de-identification.

Synthetic DICOM only. Each test gets its own data folder (DEID_DATA) so the
local review / crosswalk / quarantine files never touch a real one.
"""

from __future__ import annotations

import csv
import os

import pytest
from pydicom import dcmread
from pydicom.uid import generate_uid

from deid.engine import reclean
from deid.engine.processing import Processor
from deid.engine.pseudonyms import PseudonymIndex
from deid.project import Project
from conftest import make_ct, save


@pytest.fixture(autouse=True)
def _data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "localdata"))


def _build(root, studies):
    """studies: list of (subdir, patient_id, n_files, name_by_sop)."""
    root.mkdir(parents=True, exist_ok=True)
    out = []
    for sub, pid, n, by_sop in studies:
        d = root / sub
        d.mkdir(parents=True, exist_ok=True)
        suid, ser = generate_uid(), generate_uid()
        files = []
        for i in range(n):
            ds = make_ct(PatientID=pid, PatientName=f"SMITH^{pid}",
                         StudyInstanceUID=suid, SeriesInstanceUID=ser,
                         AccessionNumber=f"ACC{pid}")
            name = f"{ds.SOPInstanceUID}.dcm" if by_sop else f"IMG{i:04d}"
            save(ds, d / name)
            files.append(d / name)
        out.append((suid, files))
    return out


def _proj(**kw):
    base = dict(name="Reclean", basic_profile=True)
    base.update(kw)
    return Project(**base)


def _run(folder, proj=None, **kw):
    proj = proj or _proj()
    return reclean.run_reclean(folder, proj.to_receiver_config(),
                               project_name=proj.name,
                               drop_rules=proj.drop_rules, **kw)


def _dicoms(folder):
    return sorted(p for p in folder.rglob("*")
                  if p.is_file() and not p.name.startswith("De-ID_reclean")
                  and reclean.WORK_DIR not in p.parts)


def _rows(folder, event=None):
    rows = reclean.RecleanLog(folder).rows()
    return [r for r in rows if event is None or r["event"] == event]


def test_cleans_in_place_and_logs_each_study(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("SMITH_A/study1", "A", 3, False),
                          ("SMITH_B/study1/series", "B", 2, False)])
    res = _run(data)

    assert res.studies_done == 2 and res.studies_held == 0
    assert res.files_cleaned == 5
    files = _dicoms(data)
    assert len(files) == 5
    assert not list(data.rglob("*" + reclean.TMP_SUFFIX))
    assert not (data / reclean.WORK_DIR / reclean.MANIFEST).exists()
    new_uids = set()
    for f in files:
        ds = dcmread(str(f))
        assert ds.PatientIdentityRemoved == "YES"
        assert "SMITH" not in str(ds.get("PatientName", ""))
        new_uids.add(ds.StudyInstanceUID)
    # UIDs remapped, consistent within each study.
    assert len(new_uids) == 2
    assert not new_uids & {suid for suid, _ in built}

    done = _rows(data, "study_complete")
    assert {r["study_uid"] for r in done} == new_uids
    assert _rows(data, "run_finished")


def test_log_holds_no_original_identifiers(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("SMITH_A", "A", 2, True)])
    sops = [f.name.replace(".dcm", "") for _, fs in built for f in fs]
    _run(data)
    text = reclean.log_path(data).read_text(encoding="utf-8")
    for needle in ["SMITH", "ACCA", built[0][0], *sops]:
        assert needle not in text


def test_files_named_by_sop_are_renamed(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, True), ("b", "B", 2, False)])
    res = _run(data)
    assert res.files_renamed == 2
    for f in (data / "a").iterdir():
        ds = dcmread(str(f))
        assert f.name == f"{ds.SOPInstanceUID}.dcm"
    assert sorted(p.name for p in (data / "b").iterdir()) == ["IMG0000",
                                                             "IMG0001"]
    old = {f.name for f in built[0][1]}
    assert not old & {p.name for p in (data / "a").iterdir()}


def test_rerun_skips_completed_studies(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 2, False), ("b", "B", 2, False)])
    _run(data)
    before = {f: f.read_bytes() for f in _dicoms(data)}
    res = _run(data)
    assert res.studies_skipped == 2 and res.studies_done == 0
    assert {f: f.read_bytes() for f in _dicoms(data)} == before


def test_stop_mid_study_leaves_it_untouched_then_resume(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, False), ("b", "B", 3, False)])
    orig_b = {f: f.read_bytes() for f in built[1][1]}
    ctl = reclean.RunControl()
    seen = {"study": 0}

    def on_event(kind, info):
        if kind == "study_start":
            seen["study"] = info["index"]
        if kind == "file" and seen["study"] == 2 and info["index"] == 2:
            ctl.stop()

    res = _run(data, control=ctl, on_event=on_event)
    assert res.stopped and res.studies_done == 1
    # Study b: originals byte-identical, no temp files left behind.
    assert {f: f.read_bytes() for f in built[1][1]} == orig_b
    assert not list(data.rglob("*" + reclean.TMP_SUFFIX))
    assert _rows(data, "run_stopped")
    after_a = {f: f.read_bytes() for f in (data / "a").iterdir()}

    res2 = _run(data)
    assert res2.studies_skipped == 1 and res2.studies_done == 1
    # Study a was not de-identified a second time.
    assert {f: f.read_bytes() for f in (data / "a").iterdir()} == after_a
    assert len(_rows(data, "study_complete")) == 2


def test_stray_temp_files_from_a_crash_are_swept(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, False)])
    f0 = built[0][1][0]
    (f0.parent / (f0.name + reclean.TMP_SUFFIX)).write_bytes(f0.read_bytes())
    res = _run(data)
    assert res.tmp_swept == 1 and res.studies_done == 1
    assert not list(data.rglob("*" + reclean.TMP_SUFFIX))
    assert len(_dicoms(data)) == 2


def test_crash_during_commit_is_finished_on_resume(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _build(data, [("a", "A", 4, True)])
    real = reclean._apply_commit

    def half_commit(folder, manifest):
        ops = manifest["ops"]
        real(folder, {**manifest, "ops": ops[:2]})
        raise KeyboardInterrupt("simulated crash mid-commit")

    monkeypatch.setattr(reclean, "_apply_commit", half_commit)
    with pytest.raises(KeyboardInterrupt):
        _run(data)
    assert (data / reclean.WORK_DIR / reclean.MANIFEST).exists()
    monkeypatch.setattr(reclean, "_apply_commit", real)

    res = _run(data)
    assert res.recovered_commit
    assert res.studies_skipped == 1 and res.studies_done == 0
    files = _dicoms(data)
    assert len(files) == 4
    uids = {dcmread(str(f)).StudyInstanceUID for f in files}
    assert len(uids) == 1          # every file in the same, new study
    assert all(dcmread(str(f)).PatientIdentityRemoved == "YES" for f in files)
    assert len(_rows(data, "study_complete")) == 1
    assert not list(data.rglob("*" + reclean.TMP_SUFFIX))


def _fail_for(monkeypatch, bad_pids):
    real = Processor.process

    def process(self, ds):
        if str(ds.PatientID) in bad_pids:
            raise ValueError("synthetic failure")
        return real(self, ds)

    monkeypatch.setattr(Processor, "process", process)


def test_failed_file_holds_the_whole_study_and_moves_on(tmp_path, monkeypatch):
    data = tmp_path / "data"
    built = _build(data, [("a", "BAD", 3, False), ("b", "B", 2, False)])
    orig_a = {f: f.read_bytes() for f in built[0][1]}
    _fail_for(monkeypatch, {"BAD"})
    res = _run(data)
    assert res.studies_held == 1 and res.studies_done == 1
    assert {f: f.read_bytes() for f in built[0][1]} == orig_a
    held = _rows(data, "study_held")
    assert len(held) == 1 and held[0]["key"].startswith("h:")
    assert held[0]["study_uid"] == ""
    assert built[0][0] not in reclean.log_path(data).read_text()
    # Review details (paths + errors) are local, not in the data folder.
    with open(res.review_path, encoding="utf-8") as fh:
        rev = list(csv.DictReader(fh))
    assert len(rev) == 3 and "synthetic failure" in rev[0]["error"]
    assert not str(res.review_path).startswith(str(data))

    # Resume skips the held study by default...
    res2 = _run(data)
    assert res2.studies_skipped_held == 1 and res2.studies_done == 0
    # ...and retries it on request, once it is fixed.
    monkeypatch.undo()
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "localdata"))
    res3 = _run(data, options=reclean.RecleanOptions(retry_held=True))
    assert res3.studies_done == 1
    assert reclean.read_log(data).held_keys == set()


def test_failure_streak_pauses_and_asks(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _build(data, [(f"s{i}", "BAD", 1, False) for i in range(3)]
           + [("ok", "OK", 1, False)])
    _fail_for(monkeypatch, {"BAD"})
    ctl = reclean.RunControl()
    streaks = []

    def on_event(kind, info):
        if kind == "streak":
            assert ctl.paused
            streaks.append(info["count"])
            ctl.resume()           # the user chose "keep going"

    res = _run(data, control=ctl, on_event=on_event,
               options=reclean.RecleanOptions(fail_streak_limit=2))
    assert streaks == [2]
    assert res.studies_held == 3 and res.studies_done == 1


def test_failure_streak_stop(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _build(data, [(f"s{i}", "BAD", 1, False) for i in range(3)])
    _fail_for(monkeypatch, {"BAD"})
    ctl = reclean.RunControl()
    res = _run(data, control=ctl,
               on_event=lambda k, i: ctl.stop() if k == "streak" else None,
               options=reclean.RecleanOptions(fail_streak_limit=2))
    assert res.stopped and res.studies_held == 2


def test_drop_and_quarantine_follow_the_profile(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    suid = generate_uid()
    save(make_ct(StudyInstanceUID=suid), data / "ct")
    save(make_ct(StudyInstanceUID=suid, Modality="SC"), data / "sc")
    save(make_ct(StudyInstanceUID=suid, Modality="DOC"), data / "doc")
    proj = _proj(drop_rules=[
        {"tag": "Modality", "op": "equals", "value": "SC", "action": "drop"},
        {"tag": "Modality", "op": "equals", "value": "DOC",
         "action": "quarantine"}])
    res = _run(data, proj)
    assert (res.files_cleaned, res.files_dropped,
            res.files_quarantined) == (1, 1, 1)
    assert [p.name for p in _dicoms(data)] == ["ct"]
    q = list((tmp_path / "localdata" / "quarantine").rglob("doc"))
    assert len(q) == 1 and dcmread(str(q[0])).Modality == "DOC"


def test_keep_originals_copies_before_overwriting(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, True)])
    orig = {f.relative_to(data): f.read_bytes() for f in built[0][1]}
    backup = tmp_path / "originals"
    _run(data, options=reclean.RecleanOptions(keep_originals=backup))
    for rel, blob in orig.items():
        assert (backup / rel).read_bytes() == blob
    with pytest.raises(ValueError):
        _run(data, options=reclean.RecleanOptions(
            keep_originals=data / "inside"))


def test_pixel_steps_are_never_applied(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    ds = make_ct()
    ds.PixelData = bytes(range(32))
    save(ds, data / "img")
    proj = _proj(remove_image_top=2, ocr_enabled=True,
                 pixel_regions_enabled=True)
    cfg = reclean.tag_only_config(proj.to_receiver_config())
    assert not cfg.ocr_enabled and not cfg.pixel_regions_enabled
    assert cfg.remove_image_top == 0
    _run(data, proj)
    assert dcmread(str(data / "img")).PixelData == bytes(range(32))


def test_crosswalk_goes_to_local_folder(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 2, False), ("b", "B", 1, False)])
    proj = _proj(pseudonymize=True, pseudonym_tags=["PatientID"],
                 pseudonym_mode="custom", pseudonym_prefix="TRIAL")
    idx = PseudonymIndex(tmp_path / "p.sqlite3")
    res = reclean.run_reclean(data, proj.to_receiver_config(),
                              project_name=proj.name,
                              pseudonymizer=proj.build_pseudonymizer(idx))
    assert not res.crosswalk_path.startswith(str(data))
    with open(res.crosswalk_path, encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert len(rows) == 3   # header + one row per study
    assert {r[0] for r in rows[1:]} == {"A", "B"}
    assert {r[1] for r in rows[1:]} == {"TRIAL_0001", "TRIAL_0002"}


def test_index_ignores_log_and_workdir(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 2, False)])
    (data / reclean.WORK_DIR).mkdir()
    (data / reclean.LOG_NAME).write_text("x")
    (data / "notes.txt").write_text("x")
    (data / "junk.bin").write_bytes(os.urandom(300))
    studies, tmps = reclean.index_folder(data)
    assert len(studies) == 1 and len(studies[0].files) == 2 and not tmps


# --------------------------------------------------------------------------
# Local index, run ID, project lock, cleanup
# --------------------------------------------------------------------------
def _count_header_reads(monkeypatch):
    calls = []
    real = reclean._read_header

    def spy(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(reclean, "_read_header", spy)
    return calls


def _stop_after_studies(n):
    ctl = reclean.RunControl()

    def on_event(kind, info):
        if kind == "study_done" and info["index"] >= n:
            ctl.stop()
    return ctl, on_event


def test_index_is_local_and_linked_by_run_id(tmp_path):
    data = tmp_path / "data"
    _build(data, [("SMITH_A", "A", 2, False), ("SMITH_B", "B", 2, False)])
    ctl, ev = _stop_after_studies(1)
    res = _run(data, control=ctl, on_event=ev)
    assert reclean.valid_run_id(res.run_id)
    assert _rows(data, "run_start")[0]["run_id"] == res.run_id
    idx = tmp_path / "localdata" / "reclean" / res.run_id / reclean.INDEX_NAME
    assert idx.exists()
    # Nothing index-like (paths with folder names) is written to the folder.
    assert "SMITH_" not in reclean.log_path(data).read_text()
    assert not list(data.rglob("*.gz"))


def test_resume_uses_index_without_rereading_headers(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _build(data, [("a", "A", 3, True), ("b", "B", 3, True),
                  ("c", "C", 3, False)])
    ctl, ev = _stop_after_studies(1)
    first = _run(data, control=ctl, on_event=ev)
    calls = _count_header_reads(monkeypatch)
    res = _run(data)
    assert res.used_index and res.run_id == first.run_id
    assert calls == []        # incl. study a's renamed files (done list)
    assert res.studies_skipped == 1 and res.studies_done == 2
    assert _rows(data, "run_resume")


def test_new_files_are_indexed_on_resume(tmp_path, monkeypatch):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, False), ("b", "B", 2, False)])
    ctl, ev = _stop_after_studies(1)
    _run(data, control=ctl, on_event=ev)
    # One more file of the unfinished study b, plus a brand-new study d.
    save(make_ct(PatientID="B", StudyInstanceUID=built[1][0]),
         data / "b" / "extra")
    _build(data, [("d", "D", 2, False)])
    calls = _count_header_reads(monkeypatch)
    res = _run(data)
    assert res.used_index and res.new_files == 3 and len(calls) == 3
    assert res.studies_done == 2
    uids = {dcmread(str(f)).StudyInstanceUID for f in (data / "b").iterdir()}
    assert len(uids) == 1     # the extra file joined its own study


def test_missing_index_falls_back_to_rescan(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 2, False), ("b", "B", 2, False)])
    ctl, ev = _stop_after_studies(1)
    first = _run(data, control=ctl, on_event=ev)
    import shutil
    shutil.rmtree(tmp_path / "localdata" / "reclean" / first.run_id)
    res = _run(data)
    assert not res.used_index and "no saved index" in res.index_note
    assert res.run_id != first.run_id
    assert res.studies_skipped == 1 and res.studies_done == 1
    assert len(_rows(data, "study_complete")) == 2


def test_changed_folder_falls_back_to_rescan(tmp_path):
    data = tmp_path / "data"
    built = _build(data, [("a", "A", 2, False), ("b", "B", 2, False)])
    ctl, ev = _stop_after_studies(1)
    first = _run(data, control=ctl, on_event=ev)
    built[1][1][0].unlink()     # a pending file vanished
    res = _run(data)
    assert not res.used_index and "missing" in res.index_note
    assert res.studies_done == 1
    # The stale index of the abandoned run ID was removed.
    assert reclean.load_index(first.run_id) is None


def test_index_deleted_when_every_study_completes(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 2, False)])
    res = _run(data)
    assert res.index_deleted and reclean.load_index(res.run_id) is None


def test_index_kept_while_studies_are_held(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _build(data, [("a", "BAD", 2, False), ("b", "B", 1, False)])
    _fail_for(monkeypatch, {"BAD"})
    res = _run(data)
    assert not res.index_deleted and reclean.load_index(res.run_id)
    monkeypatch.undo()
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "localdata"))
    res2 = _run(data, options=reclean.RecleanOptions(retry_held=True))
    assert res2.used_index and res2.studies_done == 1
    assert res2.index_deleted and reclean.load_index(res.run_id) is None
    # The held-study review report outlives the index (30-day cleanup).
    assert os.path.exists(res.review_path)


def test_other_project_is_refused_until_start_fresh(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 1, False), ("b", "B", 1, False)])
    ctl, ev = _stop_after_studies(1)
    _run(data, control=ctl, on_event=ev)
    before = {f: f.read_bytes() for f in _dicoms(data)}
    with pytest.raises(reclean.ProjectMismatch):
        _run(data, _proj(name="Other"))
    assert {f: f.read_bytes() for f in _dicoms(data)} == before
    reclean.archive_log(data)
    res = _run(data, _proj(name="Other"))
    assert res.studies_done == 2      # fresh log: everything is re-applied


def test_crafted_run_id_cannot_steer_paths(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 1, False)])
    reclean.RecleanLog(data).append("run_start", run_id="../../escape",
                                    detail="Reclean", files=1, studies=1)
    assert reclean.read_log(data).run_id == ""
    res = _run(data)
    assert res.studies_done == 1 and reclean.valid_run_id(res.run_id)
    with pytest.raises(ValueError):
        reclean.run_dir("../x")


def test_cleanup_removes_runs_untouched_for_30_days(tmp_path):
    import time
    root = tmp_path / "localdata" / "reclean"
    old, fresh, active = (root / "RC-000000000001", root / "RC-000000000002",
                          root / "RC-000000000003")
    for d in (old, fresh, active):
        d.mkdir(parents=True)
        (d / "held_x.csv").write_text("study,relative_path\n")
    long_ago = time.time() - 31 * 86400
    for d in (old, active):
        os.utime(d / "held_x.csv", (long_ago, long_ago))
        os.utime(d, (long_ago, long_ago))
    removed, freed = reclean.cleanup_stale(keep={active.name})
    assert removed == 1 and freed > 0
    assert not old.exists() and fresh.exists() and active.exists()
    assert reclean.local_usage()[0] == 2
    assert reclean.clear_local()[0] == 2 and reclean.local_usage() == (0, 0)


def test_resumes_append_to_one_crosswalk(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 1, False), ("b", "B", 1, False)])
    ctl, ev = _stop_after_studies(1)
    first = _run(data, control=ctl, on_event=ev)
    second = _run(data)
    assert first.crosswalk_path == second.crosswalk_path
    with open(second.crosswalk_path, encoding="utf-8") as fh:
        assert len(list(csv.reader(fh))) == 3   # header + 2 studies


def test_reclean_day_zero_uses_each_patients_earliest_study(tmp_path):
    data = tmp_path / "data"
    (data / "a").mkdir(parents=True)
    (data / "b").mkdir(parents=True)
    # Folder order puts the LATER study first.
    save(make_ct(PatientID="P1", StudyInstanceUID=generate_uid(),
                 StudyDate="20200301"), data / "a" / "x")
    save(make_ct(PatientID="P1", StudyInstanceUID=generate_uid(),
                 StudyDate="20200101"), data / "b" / "y")
    res = _run(data, _proj(date_mode="first_study"))
    assert res.studies_done == 2
    assert str(dcmread(str(data / "b" / "y")).StudyDate) == "20000101"
    assert str(dcmread(str(data / "a" / "x")).StudyDate) == "20000301"


def test_log_records_a_settings_fingerprint(tmp_path):
    data = tmp_path / "data"
    _build(data, [("a", "A", 1, False), ("b", "B", 1, False)])
    ctl, ev = _stop_after_studies(1)
    proj = _proj(date_mode="baseline")
    _run(data, proj, control=ctl, on_event=ev)
    st = reclean.read_log(data)
    assert st.profile == reclean.profile_fingerprint(proj.to_receiver_config())
    changed = _proj(date_mode="jitter")
    assert st.profile != reclean.profile_fingerprint(
        changed.to_receiver_config())
    # Pixel settings don't matter to Re-clean (tags only).
    pix = _proj(date_mode="baseline", ocr_enabled=True)
    assert st.profile == reclean.profile_fingerprint(pix.to_receiver_config())
