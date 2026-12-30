"""Workers per scan: from the cores and the free memory."""
import pytest

from deid.engine import headerscan, machine
from deid import pixelscan

GB = 1024 * machine.MB


@pytest.mark.parametrize("cores,free,total,want", [
    (4, 12 * GB, 16 * GB, 3),            # one core left for the app
    (32, 48 * GB, 64 * GB, 16),          # the ceiling
    (12, 24 * GB, 32 * GB, 11),
    (16, int(2.6 * GB), 16 * GB, 5),     # short of memory: fewer
    (16, 1 * GB, 16 * GB, 1),            # nearly none: still runs
    (1, 8 * GB, 16 * GB, 1),
])
def test_workers(monkeypatch, cores, free, total, want):
    monkeypatch.setattr(machine, "cores", lambda: cores)
    monkeypatch.setattr(machine, "memory", lambda: (free, total))
    assert machine.workers(200 * machine.MB, 16) == want


def test_unknown_memory_is_careful(monkeypatch):
    monkeypatch.setattr(machine, "cores", lambda: 32)
    monkeypatch.setattr(machine, "memory", lambda: None)
    assert machine.workers(200 * machine.MB, 16) == 4


def test_this_machine_can_be_read():
    free, total = machine.memory()
    assert 0 < free <= total and total > 256 * machine.MB
    assert machine.cores() >= 1
    assert 1 <= headerscan.default_workers() <= headerscan.MOST_WORKERS


def test_text_scan_allows_for_big_images(monkeypatch, tmp_path):
    monkeypatch.setattr(machine, "cores", lambda: 16)
    monkeypatch.setattr(machine, "memory", lambda: (12 * GB, 32 * GB))
    small, big = tmp_path / "s.dcm", tmp_path / "b.dcm"
    small.write_bytes(b"x")
    with open(big, "wb") as fh:
        fh.truncate(500 * machine.MB)               # sparse
    assert pixelscan._scan_workers([small]) == 12
    assert pixelscan._scan_workers([small, big, tmp_path / "gone"]) == 4
