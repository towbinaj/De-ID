"""Compare the DICOM tags of two objects - two images, two series, or two
studies. For series/study comparison a representative instance of each side is
used (plus a small composition summary); for images the two files are compared
directly. Top-level attributes only (sequences shown as a summary line).

Vendored from the DICOM Toolkit (``tools/compare.py`` plus the Tag Lister's
``list_tags``) for the Tag Lister and Tag Compare views; it evolves here.
Values returned from here are tag values - possibly PHI - so callers show them
on screen only and never mirror them to the log.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

from pydicom import dcmread
from pydicom.tag import Tag

from . import tagclass
from . import validity
from .fileops import find_dicom_files

_PIXEL = Tag(0x7FE0, 0x0010)


def csv_safe(value) -> str:
    """Neutralise spreadsheet formula injection for a CSV cell.

    A tag value from an outside DICOM file can start with ``=``, ``+``, ``-``,
    ``@`` (or a leading tab / CR), which Excel and other spreadsheets evaluate
    as a formula on open. Prefix any such value with an apostrophe so it is
    shown literally. Empty / plain values are returned unchanged.
    """
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


_CSV_GUARD_CHARS = ("=", "+", "-", "@", "\t", "\r")


def csv_unsafe(cell: str) -> str:
    """Inverse of :func:`csv_safe`: strip the one guard apostrophe it prepends,
    so a value round-trips unchanged when a CSV export is read back in. Only an
    apostrophe that precedes a real formula-trigger character is removed, so a
    value that genuinely begins with ``'`` is left intact."""
    if len(cell) >= 2 and cell[0] == "'" and cell[1] in _CSV_GUARD_CHARS:
        return cell[1:]
    return cell


def write_csv(rows, dest, *, label_a: str = "A", label_b: str = "B") -> None:
    """Write diff ``rows`` to ``dest`` as CSV, neutralising every cell against
    spreadsheet formula injection.

    This is the single CSV export path: the GUI and any toolkit caller share it,
    so an unescaped comparison file cannot be produced. ``csv_safe`` is applied
    to every column (not just the tag values) so no field - including a crafted
    keyword - can carry a leading formula trigger.
    """
    header = ("status", "class", "tag", "keyword", label_a, label_b)
    with open(dest, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([csv_safe(h) for h in header])
        for r in rows:
            w.writerow([csv_safe(r.status), csv_safe(r.cls), csv_safe(r.tag),
                        csv_safe(r.keyword), csv_safe(r.a), csv_safe(r.b)])


def expand_sources(paths) -> list[Path]:
    """Flatten selected/dropped paths into DICOM files: folders are searched
    recursively (by DICM preamble), a file is passed through as-is (it is
    validated when read). Order-preserving and de-duplicated."""
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        p = Path(raw)
        found = find_dicom_files(p) if p.is_dir() else ([p] if p.is_file()
                                                         else [])
        for f in found:
            k = str(f)
            if k not in seen:
                seen.add(k)
                out.append(f)
    return out


# --- Tag listing (Tag Lister) ----------------------------------------------
@dataclass
class TagRow:
    tag: str
    keyword: str
    vr: str
    value: str


def list_tags(path, max_value_len: int | None = 120) -> list[TagRow]:
    """List the header elements of a DICOM file, recursing into sequences
    (item rows are indented ``  itemN (gggg,eeee)``). Values are clipped to
    ``max_value_len`` for on-screen display; pass ``None`` (or 0) to keep them
    whole - used when exporting a faithful snapshot for Tag Compare."""
    ds = dcmread(str(path), force=True, stop_before_pixels=True)
    rows: list[TagRow] = []

    def walk(dataset, prefix: str = "") -> None:
        for elem in dataset:
            tag_str = f"{prefix}({elem.tag.group:04X},{elem.tag.element:04X})"
            if elem.VR == "SQ":
                items = list(elem.value or [])
                rows.append(TagRow(tag_str, elem.keyword or "", "SQ",
                                   f"<sequence, {len(items)} item(s)>"))
                for i, item in enumerate(items):
                    walk(item, prefix=f"{prefix}  item{i} ")
            else:
                try:
                    val = str(elem.value)
                except Exception:  # noqa: BLE001 - odd bytes still list
                    val = "<unreadable>"
                if max_value_len and len(val) > max_value_len:
                    val = val[:max_value_len] + "..."
                rows.append(TagRow(tag_str, elem.keyword or "",
                                   elem.VR or "", val))

    walk(ds)
    return rows


# --- Tag Lister snapshot (export one header, load it back as a compare side) --
_SNAPSHOT_HEADER = ("tag", "vr", "keyword", "value")
_TOP_TAG_RE = re.compile(r"^\(([0-9A-Fa-f]{4}),([0-9A-Fa-f]{4})\)$")


def write_tags_csv(rows, dest) -> None:
    """Write a Tag Lister listing (:class:`TagRow` items: tag, keyword, vr,
    value) to ``dest`` as CSV, neutralising every cell against spreadsheet
    formula injection via :func:`csv_safe` - the same single escaped path the
    comparison export uses. The file round-trips back into Tag Compare through
    :func:`read_tags_snapshot`.
    """
    with open(dest, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([csv_safe(h) for h in _SNAPSHOT_HEADER])
        for r in rows:
            w.writerow([csv_safe(r.tag), csv_safe(r.vr),
                        csv_safe(r.keyword), csv_safe(r.value)])


def read_tags_snapshot(path) -> tuple[dict, "SideSummary"]:
    """Load a Tag Lister CSV export as ``(tag_map, SideSummary)`` so a saved
    header can stand in for one side of a comparison.

    ``tag_map`` is ``{(group, element): (keyword, value, vr)}`` - the same shape
    :func:`dataset_tags` yields - so it feeds straight into :func:`diff_maps`.
    Only top-level ``(gggg,eeee)`` rows are kept (indented sequence-item rows are
    ignored), matching the top-level-only diff. The guard apostrophe that
    :func:`csv_safe` may have added is stripped back off each cell. Raises
    ``ValueError`` if the file is not a tag listing.
    """
    path = Path(path)
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            raise ValueError("Empty file - not a Tag Lister export.")
        cols = {h.strip().lower(): i for i, h in enumerate(header)}
        if not all(c in cols for c in _SNAPSHOT_HEADER):
            raise ValueError("Not a Tag Lister export (expected tag, vr, "
                             "keyword, value columns).")
        ti, vi, ki, li = (cols["tag"], cols["vr"], cols["keyword"],
                          cols["value"])
        out: dict = {}
        for row in reader:
            if len(row) <= max(ti, vi, ki, li):
                continue
            m = _TOP_TAG_RE.match(csv_unsafe(row[ti]).strip())
            if not m:
                continue
            key = (int(m.group(1), 16), int(m.group(2), 16))
            out[key] = (csv_unsafe(row[ki]), csv_unsafe(row[li]),
                        csv_unsafe(row[vi]))
    if not out:
        raise ValueError("No top-level tags found in the export.")
    summ = SideSummary(label=path.stem, files=1, instances=1,
                       note="Tag Lister snapshot")
    return out, summ


@dataclass
class DiffRow:
    tag: str          # "(gggg,eeee)"
    keyword: str
    cls: str          # tagclass
    a: str
    b: str
    status: str       # same | different | only_a | only_b
    validity: str = "na"   # valid | error | warn | na (worst of A/B)
    vr: str = ""           # for PHI flagging (A's, else B's)


@dataclass
class SideSummary:
    label: str = ""
    files: int = 0
    studies: int = 0
    series: int = 0
    instances: int = 0
    note: str = ""


@dataclass
class Group:
    """A distinct series or study found in a loaded set."""
    key: str                 # the Series/Study InstanceUID
    label: str               # human label for the dropdown
    representative: object    # a representative Dataset
    instances: int = 0
    series: int = 0          # (studies only) distinct series in the study


def read_one(path):
    return _read(Path(path))


def _series_label(ds, count: int) -> str:
    num = str(getattr(ds, "SeriesNumber", "") or "?")
    mod = str(getattr(ds, "Modality", "") or "?")
    desc = str(getattr(ds, "SeriesDescription", "") or "")
    base = f"Series {num} · {mod}"
    if desc:
        base += f" · {desc}"
    return f"{base}  ({count} img)"


def _study_label(ds, series: int, count: int) -> str:
    date = str(getattr(ds, "StudyDate", "") or "")
    desc = str(getattr(ds, "StudyDescription", "") or "")
    acc = str(getattr(ds, "AccessionNumber", "") or "")
    parts = [p for p in (date, desc, (f"Acc {acc}" if acc else "")) if p]
    head = " · ".join(parts) or "Study"
    return f"{head}  ({series} series, {count} img)"


def enumerate_groups(paths, level: str) -> list[Group]:
    """Distinct series (level='series') or studies (level='studies') in the
    loaded files/folders, each with a representative instance and counts."""
    files = expand_sources([Path(p) for p in paths])
    uid_kw = "SeriesInstanceUID" if level == "series" else "StudyInstanceUID"
    acc: dict = {}
    for f in files:
        try:
            ds = _read(f)
        except Exception:  # noqa: BLE001
            continue
        key = str(getattr(ds, uid_kw, "") or "")
        g = acc.get(key)
        if g is None:
            acc[key] = g = {"rep": ds, "count": 0, "series": set()}
        g["count"] += 1
        g["series"].add(str(getattr(ds, "SeriesInstanceUID", "") or ""))
    out: list[Group] = []
    for key, g in acc.items():
        if level == "series":
            label = _series_label(g["rep"], g["count"])
        else:
            label = _study_label(g["rep"], len(g["series"]), g["count"])
        out.append(Group(key=key, label=label, representative=g["rep"],
                         instances=g["count"], series=len(g["series"])))
    out.sort(key=lambda gr: gr.label.lower())
    return out


def _clip(v: str, n: int) -> str:
    v = str(v).replace("\r", " ").replace("\n", " ")
    return v if len(v) <= n else v[:n] + "..."


def _elem_value(elem) -> str:
    if elem.VR == "SQ":
        try:
            return f"<sequence, {len(elem.value)} item(s)>"
        except Exception:  # noqa: BLE001
            return "<sequence>"
    return str(elem.value)


def dataset_tags(ds) -> dict:
    out = {}
    for elem in ds:
        if elem.tag == _PIXEL:
            continue
        out[(elem.tag.group, elem.tag.element)] = (
            elem.keyword or "", _elem_value(elem), elem.VR or "")
    return out


def diff_datasets(a, b, *, max_len: int = 200,
                  conf_a: dict | None = None,
                  conf_b: dict | None = None) -> list[DiffRow]:
    """Tag-by-tag diff of two datasets, sorted by tag. ``conf_a``/``conf_b`` are
    optional per-tag IOD conformance code maps (int tag -> code) that sharpen the
    per-row validity bucket."""
    return diff_maps(dataset_tags(a), dataset_tags(b), max_len=max_len,
                     conf_a=conf_a, conf_b=conf_b)


def diff_maps(ta: dict, tb: dict, *, max_len: int = 200,
              conf_a: dict | None = None,
              conf_b: dict | None = None) -> list[DiffRow]:
    """Tag-by-tag diff of two normalised tag maps, sorted by tag. Each map is
    ``{(group, element): (keyword, value, vr)}`` - as :func:`dataset_tags`
    produces from a live dataset and :func:`read_tags_snapshot` produces from a
    Tag Lister CSV export - so either source compares against the other.
    ``conf_a``/``conf_b`` are optional per-tag IOD conformance code maps
    (int tag -> code) that sharpen the per-row validity bucket; a snapshot side
    simply passes an empty map (no live dataset to run conformance against)."""
    conf_a, conf_b = conf_a or {}, conf_b or {}
    rows: list[DiffRow] = []
    for key in sorted(set(ta) | set(tb)):
        g, e = key
        tag_int = (g << 16) | e
        ka, kb = ta.get(key), tb.get(key)
        keyword = (ka or kb)[0]
        av = ka[1] if ka else ""
        bv = kb[1] if kb else ""
        if ka and kb:
            status = "same" if av == bv else "different"
        elif ka:
            status = "only_a"
        else:
            status = "only_b"
        sa = (validity.status(ka[2], av, conf_a.get(tag_int)) if ka else "na")
        sb = (validity.status(kb[2], bv, conf_b.get(tag_int)) if kb else "na")
        rows.append(DiffRow(f"({g:04X},{e:04X})", keyword,
                            tagclass.classify(g, e),
                            _clip(av, max_len), _clip(bv, max_len), status,
                            validity.worst(sa, sb), (ka or kb)[2] or ""))
    return rows


def _read(path: Path):
    return dcmread(str(path), force=True, stop_before_pixels=True)


def load_side(paths, *, mode: str, label: str) -> tuple[object, SideSummary]:
    """Resolve one side to (representative_dataset, summary).

    ``mode`` is 'images' (expects one file), 'series' or 'studies' (a folder /
    set; a representative instance is chosen and composition is summarised).
    Raises ValueError if nothing readable is found.
    """
    files = [Path(p) for p in paths]
    if mode == "images":
        dicom = [f for f in files if f.is_file()]
    else:
        dicom = expand_sources(files)
    studies, series = set(), set()
    representative = None
    instances = 0
    for f in dicom:
        try:
            ds = _read(f)
        except Exception:  # noqa: BLE001
            continue
        instances += 1
        studies.add(str(getattr(ds, "StudyInstanceUID", "")))
        series.add(str(getattr(ds, "SeriesInstanceUID", "")))
        if representative is None:
            representative = ds
    if representative is None:
        raise ValueError("No readable DICOM object found.")
    summ = SideSummary(label=label, files=len(dicom),
                       studies=len([s for s in studies if s]),
                       series=len([s for s in series if s]),
                       instances=instances)
    if mode == "series" and summ.series > 1:
        summ.note = f"folder has {summ.series} series - comparing a representative"
    if mode == "studies" and summ.studies > 1:
        summ.note = f"folder has {summ.studies} studies - comparing a representative"
    return representative, summ
