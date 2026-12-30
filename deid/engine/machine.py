"""How much of this computer a scan may use: processor cores and free memory.

:func:`workers` is asked once, when a scan starts. It leaves a core for the
app and never plans on the last of the memory, so a scan slows down rather
than pushing the computer into swapping.
"""
from __future__ import annotations

import os
import sys

MB = 1024 * 1024
_RESERVE = 1024 * MB         # always left free, or a tenth of the memory
_UNKNOWN_CAP = 4             # when the free memory can't be read


def cores() -> int:
    """Cores this process may use (its affinity, where Python can tell)."""
    count = getattr(os, "process_cpu_count", os.cpu_count)
    return count() or os.cpu_count() or 1


def memory() -> tuple[int, int] | None:
    """``(free, total)`` bytes of memory, None if it can't be read. Free is
    what programs can still get, file cache included."""
    try:
        if sys.platform == "win32":
            return _windows_memory()
        with open("/proc/meminfo", encoding="ascii") as fh:
            info = {k: int(v.split()[0]) * 1024 for k, _, v in
                    (line.partition(":") for line in fh)}
        return info["MemAvailable"], info["MemTotal"]
    except Exception:  # noqa: BLE001 - unknown is fine: see _UNKNOWN_CAP
        return None


def _windows_memory() -> tuple[int, int] | None:
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in (
                "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile",
                "ullAvailPageFile", "ullTotalVirtual", "ullAvailVirtual",
                "ullAvailExtendedVirtual")]
    st = Status()
    st.dwLength = ctypes.sizeof(st)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        return None
    # AvailPageFile is what Windows will still promise to programs: with a
    # small page file it can run out before the physical memory does.
    return min(st.ullAvailPhys, st.ullAvailPageFile), st.ullTotalPhys


def workers(each: int, most: int) -> int:
    """How many workers needing ``each`` bytes to run at once: one per core
    but one, as many as the free memory holds, at most ``most``, at least 1."""
    n = min(most, cores() - 1)
    mem = memory()
    if mem is None:
        n = min(n, _UNKNOWN_CAP)
    else:
        free, total = mem
        n = min(n, int((free - max(_RESERVE, total // 10)) // max(1, each)))
    return max(1, n)
