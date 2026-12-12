"""Project model: persistence, engine mapping, and the ProjectStore."""

from __future__ import annotations

from pydicom.uid import generate_uid

from deid.project import Project, ProjectStore
from deid.engine.anon_profiles import AnonRule
from deid.engine.processing import Processor
from conftest import make_ct


def test_pixel_region_fields_round_trip_and_map():
    p = Project(name="t", pixel_regions_enabled=True,
                pixel_regions_script="C:/lib/pix.script")
    back = Project.from_dict(p.to_dict())
    assert back.pixel_regions_enabled is True
    assert back.pixel_regions_script == "C:/lib/pix.script"
    cfg = p.to_receiver_config()
    assert cfg.pixel_regions_enabled is True
    assert cfg.pixel_regions_script == "C:/lib/pix.script"


def test_legacy_project_json_defaults_regions_off():
    p = Project.from_dict({"name": "legacy"})   # JSON without the new keys
    assert p.pixel_regions_enabled is False
    assert p.pixel_regions_script == ""
    assert p.to_receiver_config().pixel_regions_enabled is False


def test_sanitize_field_round_trips_and_maps():
    p = Project(name="t", sanitize_enabled=True)
    back = Project.from_dict(p.to_dict())
    assert back.sanitize_enabled is True
    assert p.to_receiver_config().sanitize_enabled is True
    assert "structural sanitize" in p.summary()


def test_legacy_project_json_defaults_sanitize_off():
    p = Project.from_dict({"name": "legacy"})   # JSON without the new key
    assert p.sanitize_enabled is False
    assert p.to_receiver_config().sanitize_enabled is False


def test_project_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    p = Project(name="Trial A", basic_profile=True, calculated_dates=True,
                rules=[AnonRule("00100020", "KEEP"),
                       AnonRule("00081030", "REPLACE", "ANON")],
                remove_image_top=10, remove_image_top_modality=["US"],
                output_dir=str(tmp_path / "out"))
    store = ProjectStore()
    store.save(p)
    loaded = store.load("Trial A")
    assert loaded is not None
    assert loaded.calculated_dates is True
    assert loaded.remove_image_top == 10
    assert loaded.remove_image_top_modality == ["US"]
    assert loaded.custom_rules() == [("00100020", "KEEP", ""),
                                     ("00081030", "REPLACE", "ANON")]


def test_store_list_and_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    store = ProjectStore()
    store.save(Project(name="One"))
    store.save(Project(name="Two"))
    assert set(store.names()) == {"One", "Two"}
    store.delete("One")
    assert store.names() == ["Two"]


def test_ensure_default_creates_one(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    store = ProjectStore()
    default = store.ensure_default()
    assert default.basic_profile is True
    assert store.names() == [default.name]


def test_to_receiver_config_drives_engine():
    # A project with Basic on + a KEEP + a REPLACE should de-identify correctly.
    p = Project(name="x", basic_profile=True,
                rules=[AnonRule("00100020", "KEEP"),
                       AnonRule("00081030", "REPLACE", "ANON STUDY")])
    ds = make_ct(StudyInstanceUID=generate_uid(), PatientName="DOE^JANE",
                 PatientID="MRN1")
    ds.StudyDescription = "SECRET"
    out = Processor(p.to_receiver_config()).process(ds)
    assert str(out.PatientName) == ""              # Basic emptied it
    assert str(out.PatientID) == "MRN1"            # KEEP exempted it
    assert str(out.StudyDescription) == "ANON STUDY"


def test_to_dict_from_dict_preserves_new_fields():
    # Backs the Projects view's export/import (JSON round-trip).
    p = Project(name="P", date_mode="jitter", date_jitter_days=7,
                drop_rules=[{"tag": "Modality", "op": "equals", "value": "SC",
                             "action": "drop", "scope": "instance"}],
                ocr_enabled=True, pseudonymize=True,
                pseudonym_tags=["PatientID"])
    back = Project.from_dict(p.to_dict())
    assert back.date_mode == "jitter" and back.date_jitter_days == 7
    assert back.drop_rules and back.drop_rules[0]["value"] == "SC"
    assert back.ocr_enabled is True
    assert back.pseudonym_tags == ["PatientID"]


def test_summary_mentions_actions():
    p = Project(name="x", basic_profile=True, calculated_dates=True,
                remove_image_top=5)
    s = p.summary()
    assert "Basic Profile" in s and "fixed DOB 01/01/1900" in s and "pixel" in s


def test_existing_project_files_take_the_new_date_options(tmp_path, monkeypatch):
    """A project saved before the date presets existed loads with safe
    defaults and can switch to any new date option."""
    import json
    from deid.project import ProjectStore
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    store = ProjectStore()
    old = {"name": "Old trial", "basic_profile": True,
           "calculated_dates": True, "date_baseline": "19000101",
           "rules": [], "drop_rules": []}          # no new keys at all
    store.path_for("Old trial").write_text(json.dumps(old), encoding="utf-8")
    p = store.load("Old trial")
    assert p.effective_date_mode() == "baseline"
    assert p.date_first_study == "20000101" and p.age_cap is True
    assert not p.date_jitter_weeks and not p.date_zero_times
    # Apply a new choice and save; it sticks.
    p.date_mode, p.date_first_study, p.date_zero_times = (
        "first_study", "20100101", True)
    store.save(p)
    q = store.load("Old trial")
    assert (q.date_mode, q.date_first_study, q.date_zero_times) == (
        "first_study", "20100101", True)
    cfg = q.to_receiver_config()
    assert cfg.date_mode == "first_study" and cfg.date_first_study == "20100101"


def test_no_change_profile_is_qr_only(tmp_path, monkeypatch):
    import pytest
    from deid.project import (NO_CHANGE_NAME, NoChangeProfileError, Project,
                              ProjectStore)
    monkeypatch.setenv("DEID_DATA", str(tmp_path / "data"))
    store = ProjectStore()
    nc = store.ensure_no_change()
    assert nc.no_change and nc.name == NO_CHANGE_NAME
    assert store.ensure_no_change().name == nc.name        # idempotent
    assert len([p for p in store.list() if p.no_change]) == 1
    # Hidden from every profile list except Q/R De-ID's.
    assert NO_CHANGE_NAME not in store.names()
    assert NO_CHANGE_NAME in store.names(include_no_change=True)
    # Never picked as the default, and it can never de-identify.
    default = store.ensure_default()
    assert not default.no_change
    with pytest.raises(NoChangeProfileError):
        nc.to_receiver_config()
    assert "No change" in nc.summary()
    # Survives a save / load round trip.
    assert store.load(NO_CHANGE_NAME).no_change
    assert not Project.from_dict({"name": "old"}).no_change
