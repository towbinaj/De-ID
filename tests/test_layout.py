"""Window fitting: which text size and nav rail a window gets."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("customtkinter")

from deid import config, paths
from deid.gui import layout


@pytest.mark.parametrize("size,scale,rail", [
    ((880, 600), 0.9, True),            # the smallest window
    ((1060, 740), 1.0, True),
    ((1280, 690), 1.0, False),          # 1080p laptop at 150%
    ((1366, 700), 1.15, False),
    ((1920, 1030), 1.15, False),
    ((2560, 1390), 1.3, False),
    ((3840, 2100), 1.3, False),
])
def test_auto_size_per_window(size, scale, rail):
    assert layout.auto_scale(*size) == scale
    assert layout.use_rail(size[0], scale) is rail


def test_every_auto_choice_leaves_room_for_the_content():
    for w in range(880, 3000, 7):
        s = layout.auto_scale(w, 900)
        content = w / s - (48 if layout.use_rail(w, s)
                           else layout.SIDEBAR_UNITS)
        assert content >= 925, (w, s)


def test_no_flicker_around_a_limit():
    w = layout.FULL_UNITS * 1.15
    assert layout.auto_scale(w + 1, 900, current=1.0) == 1.0
    assert layout.auto_scale(w + 1, 900, current=1.15) == 1.15
    assert layout.auto_scale(w * 1.04, 900, current=1.0) == 1.15


def test_windows_never_exceed_the_screen():
    assert layout.clamp_size((1360, 860), (1280, 720)) == (1260, 630)
    assert layout.clamp_size((1360, 860), (2560, 1440)) == (1360, 860)


def test_a_text_size_chosen_before_auto_is_kept(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    monkeypatch.setattr(paths, "config_path", lambda: p)
    p.write_text(json.dumps({"ui_scale": 1.5}))
    assert config.Settings.load().ui_scale_auto is False
    p.write_text(json.dumps({"ui_scale": 1.15}))       # the old default
    assert config.Settings.load().ui_scale_auto is True
