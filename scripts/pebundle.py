"""Find the DLLs one Windows executable actually loads from its folder.

Used by ``fetch_tesseract.py`` to bundle Tesseract without its training tools
(about half the DLLs of an install). Pure standard library, so it runs on the
build machine and in tests without a toolchain:

* :func:`imports` lists the DLL names a PE file links against (normal and
  delay-load import tables);
* :func:`dll_closure` follows those links from one executable through the
  DLLs present in its folder (Windows system DLLs are simply not there).

Files are copied byte for byte, never modified: ``tesseract.exe`` and
``libtesseract`` are Authenticode-signed, and stripping their debug data would
break the signature. The release build runs the bundled engine on a test
image to prove nothing it needs was left out.
"""

from __future__ import annotations

import struct
from pathlib import Path

_IMPORT_DIR, _DELAY_DIR = 1, 13


class PEError(ValueError):
    pass


def _layout(data: bytes):
    """(coff offset, optional-header offset, optional size, sections)."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise PEError("not a PE file (no MZ header)")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise PEError("not a PE file (no PE signature)")
    coff = pe + 4
    nsec = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    secs = []
    for i in range(nsec):
        off = opt + opt_size + 40 * i
        name = data[off:off + 8].rstrip(b"\0")
        vsize, va, rsize, rptr = struct.unpack_from("<IIII", data, off + 8)
        secs.append({"hdr": off, "name": name, "vsize": vsize, "va": va,
                     "rsize": rsize, "rptr": rptr})
    return coff, opt, opt_size, secs


def _dirs_offset(data: bytes, opt: int) -> tuple[int, int]:
    """(offset of the data directories, how many there are)."""
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x20B:                    # PE32+
        return opt + 112, struct.unpack_from("<I", data, opt + 108)[0]
    if magic == 0x10B:                    # PE32
        return opt + 96, struct.unpack_from("<I", data, opt + 92)[0]
    raise PEError("unknown optional-header magic")


def _rva_to_off(secs, rva: int) -> int:
    for s in secs:
        if s["va"] <= rva < s["va"] + max(s["vsize"], s["rsize"]):
            return rva - s["va"] + s["rptr"]
    raise PEError(f"RVA {rva:#x} is outside every section")


def _cstr(data: bytes, off: int) -> str:
    end = data.index(b"\0", off)
    return data[off:end].decode("ascii", "replace")


def imports(path) -> list[str]:
    """DLL names ``path`` imports (lower-case, in table order, no repeats)."""
    data = Path(path).read_bytes()
    _, opt, _, secs = _layout(data)
    dirs, ndirs = _dirs_offset(data, opt)
    out: list[str] = []

    def add(name):
        name = name.lower()
        if name and name not in out:
            out.append(name)

    if ndirs > _IMPORT_DIR:
        rva, size = struct.unpack_from("<II", data, dirs + 8 * _IMPORT_DIR)
        if rva and size:
            off = _rva_to_off(secs, rva)
            while True:
                desc = struct.unpack_from("<IIIII", data, off)
                if not any(desc):
                    break
                add(_cstr(data, _rva_to_off(secs, desc[3])))
                off += 20
    if ndirs > _DELAY_DIR:
        rva, size = struct.unpack_from("<II", data, dirs + 8 * _DELAY_DIR)
        if rva and size:
            off = _rva_to_off(secs, rva)
            while True:
                attrs, name_rva = struct.unpack_from("<II", data, off)
                if not name_rva:
                    break
                add(_cstr(data, _rva_to_off(secs, name_rva)))
                off += 32
    return out


def dll_closure(folder, exe: str) -> list[str]:
    """File names (as on disk) of the DLLs in ``folder`` that ``exe`` loads,
    directly or through other DLLs in ``folder``. Sorted."""
    folder = Path(folder)
    have = {p.name.lower(): p.name for p in folder.iterdir() if p.is_file()}
    need: set[str] = set()
    todo = [exe.lower()]
    while todo:
        for dep in imports(folder / have[todo.pop()]):
            if dep in have and dep not in need:
                need.add(dep)
                todo.append(dep)
    return sorted(have[n] for n in need)
