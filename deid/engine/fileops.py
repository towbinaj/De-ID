"""Local file discovery for DICOM objects, including inside ZIP files.

A DICOM file inside a ZIP is addressed by a path *through* the archive,
``.../studies.zip/IMG/0001``, and read straight from the archive: nothing is
extracted to disk. Code that may see such paths reads with
:func:`read_dataset` / :func:`read_bytes` and checks with :func:`exists`
instead of ``dcmread(path)`` / ``open`` / ``Path.exists``. Only callers that
ask for it (``find_dicom_files(..., zips=True)``) ever get these paths.
"""

from __future__ import annotations

import io
import re
import threading
import zipfile
from pathlib import Path, PurePosixPath

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize(value: str, default: str = "") -> str:
    """Make a DICOM-derived string safe to use as a path component."""
    s = _ILLEGAL.sub("_", str(value or default)).strip().strip(".")
    return s or default


def looks_like_dicom(p: Path) -> bool:
    """Cheap check: a Part-10 preamble ('DICM' at byte 128)."""
    if zip_split(p) is not None:
        try:
            return read_bytes(p, 132)[128:132] == b"DICM"
        except (OSError, KeyError, zipfile.BadZipFile, RuntimeError,
                ValueError):
            return False
    try:
        with open(p, "rb") as fh:
            fh.seek(128)
            return fh.read(4) == b"DICM"
    except OSError:
        return False


_SIDECARS = (".json", ".log", ".csv", ".txt")


def find_dicom_files(root: Path, *, zips: bool = False,
                     notes: list | None = None) -> list[Path]:
    """Recursively collect files under ``root`` that have a DICOM preamble.

    Skips our own sidecar files (``.json`` / ``.log`` / ``.csv``). Part-10 files
    without a preamble are rare in practice; this keeps discovery fast and avoids
    trying to parse every unrelated file in a folder. With ``zips``, DICOM
    files inside ``.zip`` files (``root`` itself, or any under it) are
    included as paths through the archive (see the module docstring);
    otherwise ZIPs are skipped. ``notes`` collects what was left out of a ZIP
    and why (no patient data: names of the ZIP files and counts).
    """
    out: list[Path] = []
    root = Path(root)
    if root.is_file():
        if is_zip(root):
            return zip_members(root, notes) if zips else []
        return [root] if looks_like_dicom(root) else []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        suffix = p.suffix.lower()
        if suffix == ".zip":
            if zips and is_zip(p):
                out.extend(zip_members(p, notes))
        elif suffix not in _SIDECARS and looks_like_dicom(p):
            out.append(p)
    close_zips()
    return out


# -- ZIP files ---------------------------------------------------------------
# A member bigger than this is skipped (it is read into memory to parse).
ZIP_MAX_MEMBER = 2 * 1024 ** 3
_zip_lock = threading.RLock()     # guards the cache and every member read
_zip_open: dict[str, zipfile.ZipFile] = {}


def is_zip(p: Path) -> bool:
    p = Path(p)
    try:
        return (p.suffix.lower() == ".zip" and p.is_file()
                and zipfile.is_zipfile(p))
    except OSError:
        return False


def zip_split(p) -> tuple[Path, str] | None:
    """``(zip file, member name)`` for a path through a ZIP, else None."""
    if ".zip" not in str(p).lower():
        return None                      # the common case: no stat calls
    p = Path(p)
    for parent in p.parents:
        if parent.suffix.lower() == ".zip" and parent.is_file():
            return parent, p.relative_to(parent).as_posix()
    return None


def _safe_member(name: str) -> bool:
    """A member name that maps to one path and back (no ``..``, absolute or
    drive paths, empty parts or backslashes)."""
    if not name or "\\" in name or name.startswith("/") or ":" in name:
        return False
    parts = name.split("/")
    return all(part not in ("", ".", "..") for part in parts) and \
        PurePosixPath(name).as_posix() == name


def zip_members(zpath: Path, notes: list | None = None) -> list[Path]:
    """The DICOM files inside ``zpath`` as paths through it. Encrypted,
    oversized, nested-ZIP and oddly named entries are skipped (counted in
    ``notes``)."""
    zpath = Path(zpath)
    out: list[Path] = []
    skipped = {"encrypted": 0, "too large": 0, "nested ZIP": 0,
               "unusual name": 0}
    try:
        zf = _zip(zpath)
        infos = zf.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        if notes is not None:
            notes.append(f"{zpath.name}: could not be read "
                         f"({type(exc).__name__}).")
        return out
    for info in infos:
        name = info.filename
        if info.is_dir():
            continue
        if not _safe_member(name):
            skipped["unusual name"] += 1
            continue
        low = name.lower()
        if low.endswith(".zip"):
            skipped["nested ZIP"] += 1
            continue
        if low.endswith(_SIDECARS):
            continue
        if info.flag_bits & 0x1:
            skipped["encrypted"] += 1
            continue
        if info.file_size > ZIP_MAX_MEMBER:
            skipped["too large"] += 1
            continue
        p = zpath / name
        if looks_like_dicom(p):
            out.append(p)
    if notes is not None:
        left = ", ".join(f"{n} {why}" for why, n in skipped.items() if n)
        if left:
            notes.append(f"{zpath.name}: skipped {left} entr"
                         f"{'y' if sum(skipped.values()) == 1 else 'ies'}.")
    return out


def _zip(zpath: Path) -> zipfile.ZipFile:
    key = str(zpath)
    with _zip_lock:
        zf = _zip_open.get(key)
        if zf is None:
            zf = zipfile.ZipFile(zpath)
            _zip_open[key] = zf
        return zf


def close_zips() -> None:
    """Close cached ZIP handles (so Windows lets the files be moved)."""
    with _zip_lock:
        for zf in _zip_open.values():
            try:
                zf.close()
            except OSError:
                pass
        _zip_open.clear()


def read_bytes(p, limit: int | None = None) -> bytes:
    """The bytes of a file, or of a member inside a ZIP (first ``limit``)."""
    split = zip_split(p)
    if split is None:
        with open(p, "rb") as fh:
            return fh.read() if limit is None else fh.read(limit)
    zpath, name = split
    with _zip_lock:
        zf = _zip(zpath)
        info = zf.getinfo(name)
        if info.file_size > ZIP_MAX_MEMBER:
            raise ValueError("ZIP entry too large")
        with zf.open(info) as fh:
            return fh.read() if limit is None else fh.read(limit)


def read_dataset(p, **kw):
    """``dcmread`` that also reads DICOM inside a ZIP (no extraction)."""
    from pydicom import dcmread
    if zip_split(p) is None:
        return dcmread(str(p), **kw)
    return dcmread(io.BytesIO(read_bytes(p)), **kw)


def exists(p) -> bool:
    split = zip_split(p)
    if split is None:
        return Path(p).is_file()
    try:
        with _zip_lock:
            _zip(split[0]).getinfo(split[1])
        return True
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


def copy_original(src, dest: Path) -> None:
    """Copy a file (or a ZIP member's bytes) to ``dest``."""
    if zip_split(src) is None:
        import shutil
        shutil.copy2(src, dest)
    else:
        Path(dest).write_bytes(read_bytes(src))
