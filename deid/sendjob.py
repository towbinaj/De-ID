"""Send a finished run's de-identified files to a destination (C-STORE).

Used by De-ID a Copy's optional "Then send to" step. ``run()`` blocks (call
it on a worker thread); :meth:`progress` is safe to poll from the UI.
Nothing here is logged: the view logs counts only.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from .model import Node


class SendJob:
    def __init__(self, my_aetitle: str, node: Node, files, *, scu_module=None):
        from .net import scu as _scu
        self.my_ae = my_aetitle
        self.node = node
        self.files = [Path(f) for f in files]
        self.scu = scu_module or _scu
        self.failed_files: list[Path] = []
        self.result = None
        self._lock = threading.Lock()
        self._done = 0
        self._failed = 0
        self._attempted: set = set()

    def progress(self) -> tuple[int, int, int]:
        """(done, total, failed) so far."""
        with self._lock:
            return self._done, len(self.files), self._failed

    def _on_file(self, i, total, path, ok, detail) -> None:
        with self._lock:
            self._done = i
            self._attempted.add(str(path))
            if not ok:
                self._failed += 1
                self.failed_files.append(Path(path))

    def run(self, should_cancel: Callable[[], bool] | None = None):
        from .net.tls import client_tls_args
        self.result = self.scu.c_store(
            self.my_ae, self.node, self.files,
            timeout=self.node.timeout or 30,
            tls_args=client_tls_args(self.node), on_file=self._on_file,
            should_cancel=should_cancel)
        return self.result

    def to_retry(self) -> list[Path]:
        """Files that failed, plus any never tried (cancelled / rejected)."""
        with self._lock:
            tried = set(self._attempted)
            failed = list(self.failed_files)
        return failed + [f for f in self.files if str(f) not in tried]
