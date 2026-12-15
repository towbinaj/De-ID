"""Protect a destination's password / token at rest.

On Windows the value is encrypted with DPAPI for the current Windows user
(``CryptProtectData``, called through ctypes): only that user on that
computer can read it back, so ``destinations.json`` never holds it in clear
text. Elsewhere (source runs on Linux / macOS, for development) it is only
base64-encoded, which is marked as such. Values are never logged or exported.
"""

from __future__ import annotations

import base64
import sys

_DPAPI = "dpapi:"
_PLAIN = "b64:"          # not encrypted: non-Windows development only
_ENTROPY = b"De-ID destination secret"
_UI_FORBIDDEN = 0x1      # CRYPTPROTECT_UI_FORBIDDEN


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(b: bytes):
        buf = ctypes.create_string_buffer(b, len(b))
        return _Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    src, _k1 = blob(data)
    ent, _k2 = blob(_ENTROPY)
    out = _Blob()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, ctypes.byref(ent), None, None,
            _UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def protect(text: str) -> str:
    """Raises on Windows if DPAPI fails: never silently stored weaker."""
    if not text:
        return ""
    data = text.encode("utf-8")
    if sys.platform == "win32":
        return _DPAPI + base64.b64encode(_dpapi(data, True)).decode("ascii")
    return _PLAIN + base64.b64encode(data).decode("ascii")


def reveal(stored: str) -> str:
    """The original text, or "" if it can't be read (another user / PC)."""
    if not stored:
        return ""
    try:
        if stored.startswith(_DPAPI) and sys.platform == "win32":
            return _dpapi(base64.b64decode(stored[len(_DPAPI):]),
                          False).decode("utf-8")
        if stored.startswith(_PLAIN):
            return base64.b64decode(stored[len(_PLAIN):]).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""
    return ""


def is_encrypted(stored: str) -> bool:
    return stored.startswith(_DPAPI)
