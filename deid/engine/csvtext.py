"""Cells for the CSV reports people open in Excel.

Two things go wrong when Excel opens a CSV:

* **It turns text into numbers.** ``(0008,0018)`` reads as the accounting
  negative ``-80,018``; an ID ``000123`` loses its zeros; a 16+ digit ID
  loses precision; ``10,20,30,40`` becomes one number. Such cells are
  written as ``="…"``, which Excel shows as the exact text (other tools see
  the ``="…"`` wrapper, which is plain).
* **It runs formulas.** A header value from an outside file can start with
  ``=``, ``+``, ``-`` or ``@``; it gets a leading apostrophe so it shows
  literally (``compare.csv_safe``). A plain signed number is left alone.

Use :func:`excel_row` only for reports the app never reads back.
"""

from __future__ import annotations

import re

_TAG = re.compile(r"^\([0-9A-Fa-f]{4},[0-9A-Fa-f]{4}\)$")
_DIGITS = re.compile(r"^\d+$")
_DIGIT_LIST = re.compile(r"^\d+(?:,\d+)+$")      # a box "10,20,30,40"
_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def excel_cell(value) -> str:
    s = "" if value is None else str(value)
    if not s:
        return s
    if _TAG.match(s) or _DIGIT_LIST.match(s) or (_DIGITS.match(s) and (
            (len(s) > 1 and s[0] == "0") or len(s) > 15)):
        return '="' + s + '"'
    if s[0] in _FORMULA and not _NUMBER.match(s):
        return "'" + s
    return s


def excel_row(cells) -> list:
    return [excel_cell(c) for c in cells]
