"""scripts/pebundle.py: which DLLs a Windows executable loads (synthetic PE
files built here; no real binaries)."""

from __future__ import annotations

import importlib.util
import struct
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "pebundle", Path(__file__).resolve().parent.parent / "scripts" / "pebundle.py")
pb = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pb)


def make_pe(path: Path, imports=(), delay=()) -> Path:
    """A minimal PE32+ image with one section holding the import tables."""
    va, raw = 0x1000, 0x200
    sec = bytearray(0x400)
    # Normal import descriptors at section start, names from 0x200 on.
    names_at = 0x200
    off = 0
    for name in imports:
        struct.pack_into("<IIIII", sec, off, 0, 0, 0, va + names_at, 0)
        sec[names_at:names_at + len(name) + 1] = name.encode() + b"\0"
        names_at += len(name) + 1
        off += 20
    imp_size = off + 20                           # + the null terminator
    # Delay-load descriptors (32 bytes each) at 0x100.
    doff = 0x100
    for name in delay:
        struct.pack_into("<II", sec, doff, 1, va + names_at)
        sec[names_at:names_at + len(name) + 1] = name.encode() + b"\0"
        names_at += len(name) + 1
        doff += 32
    delay_size = doff - 0x100 + 32

    opt_size = 112 + 16 * 8
    hdr = bytearray(raw)
    hdr[0:2] = b"MZ"
    struct.pack_into("<I", hdr, 0x3C, 0x40)
    hdr[0x40:0x44] = b"PE\0\0"
    coff = 0x44
    struct.pack_into("<HHIIIHH", hdr, coff, 0x8664, 1, 0, 0, 0, opt_size, 0x22)
    opt = coff + 20
    struct.pack_into("<H", hdr, opt, 0x20B)
    struct.pack_into("<I", hdr, opt + 108, 16)
    dirs = opt + 112
    if imports:
        struct.pack_into("<II", hdr, dirs + 8 * 1, va, imp_size)
    if delay:
        struct.pack_into("<II", hdr, dirs + 8 * 13, va + 0x100, delay_size)
    st = opt + opt_size
    hdr[st:st + 8] = b".idata\0\0"
    struct.pack_into("<IIII", hdr, st + 8, len(sec), va, len(sec), raw)
    path.write_bytes(bytes(hdr) + bytes(sec))
    return path


def test_imports_normal_and_delay_load(tmp_path):
    exe = make_pe(tmp_path / "a.exe", ["KERNEL32.dll", "libFoo.dll"],
                  delay=["libLate.dll"])
    assert pb.imports(exe) == ["kernel32.dll", "libfoo.dll", "liblate.dll"]


def test_imports_none(tmp_path):
    assert pb.imports(make_pe(tmp_path / "a.exe")) == []


def test_not_a_pe(tmp_path):
    p = tmp_path / "x.dll"
    p.write_bytes(b"not a program" * 10)
    with pytest.raises(pb.PEError):
        pb.imports(p)


def test_dll_closure_follows_chains_and_skips_unused(tmp_path):
    make_pe(tmp_path / "tesseract.exe", ["KERNEL32.dll", "libA.dll"])
    make_pe(tmp_path / "libA.dll", ["libB.dll", "msvcrt.dll"])
    make_pe(tmp_path / "libB.dll", ["libA.dll"], delay=["libC.dll"])  # cycle
    make_pe(tmp_path / "libC.dll")
    make_pe(tmp_path / "libTrainingOnly.dll", ["libA.dll"])
    assert pb.dll_closure(tmp_path, "tesseract.exe") == [
        "libA.dll", "libB.dll", "libC.dll"]
