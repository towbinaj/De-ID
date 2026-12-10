"""Range parsing for the redaction editor's "Copy boxes to images" field."""
import pytest

pytest.importorskip("tkinter")
from deid.gui.boxeditor import parse_ranges  # noqa: E402


def test_all_and_blank_mean_every_image():
    assert parse_ranges("", 3) == [0, 1, 2]
    assert parse_ranges(" ALL ", 3) == [0, 1, 2]


def test_lists_and_ranges_are_one_based():
    assert parse_ranges("1-2, 4", 5) == [0, 1, 3]
    assert parse_ranges("4-2; 5", 5) == [1, 2, 3, 4]


@pytest.mark.parametrize("text", ["9", "0", "x", "2-a"])
def test_bad_input_raises(text):
    with pytest.raises(ValueError):
        parse_ranges(text, 5)
