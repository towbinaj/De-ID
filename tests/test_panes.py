"""Resizable panes: the arithmetic behind the dividers (no display)."""
import pytest

from deid.config import Settings
from deid.gui.panes import clean_saved, split_drag, to_weights


def test_drag_moves_space_between_neighbours():
    assert split_drag(300, 200, 50, 100, 100) == (350, 150)
    assert split_drag(300, 200, -50, 100, 100) == (250, 250)


@pytest.mark.parametrize("delta,want", [(500, (400, 100)), (-500, (120, 380))])
def test_drag_stops_at_the_minimum(delta, want):
    assert split_drag(300, 200, delta, 120, 100) == want


def test_drag_does_nothing_without_room():
    assert split_drag(90, 80, 40, 100, 100) == (90, 80)


def test_weights_reproduce_the_heights():
    heights, mins = {"a": 420, "b": 180, "c": 100}, {"a": 100, "b": 80, "c": 99}
    w = to_weights(heights, mins)
    free = sum(heights.values()) - sum(mins.values())
    for k, h in heights.items():
        got = mins[k] + free * w[k] / sum(w.values())
        assert got == pytest.approx(h, abs=1)


def test_weights_when_everything_is_at_its_minimum():
    assert to_weights({"a": 100, "b": 80}, {"a": 100, "b": 100}) == {
        "a": 1, "b": 1}


@pytest.mark.parametrize("saved", [None, [], "x", {"sizes": 3, "open": []},
                                   {"sizes": {"a": "big", "b": -1, "c": True},
                                    "open": {"a": "no"}}])
def test_malformed_settings_are_ignored(saved):
    assert clean_saved(saved) == ({}, {})


def test_panes_survive_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("DEID_DATA", str(tmp_path))
    s = Settings()
    s.panes["qrdeid"] = {"sizes": {"log": 400}, "open": {"setup": False}}
    s.save()
    assert clean_saved(Settings.load().panes["qrdeid"]) == (
        {"log": 400}, {"setup": False})
