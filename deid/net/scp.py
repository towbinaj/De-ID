"""Inbox Storage SCP: receive C-STORE objects and write them, UNMODIFIED, to a
local inbox folder for the queue worker to de-identify.

Receiving and de-identifying are deliberately decoupled: raw (PHI-bearing)
objects land only in the local, git-ignored inbox, and the queue worker picks
them up, de-identifies against the active project, and exports the result. This
also lets a plain watch-folder feed the same pipeline.
"""

from __future__ import annotations

import re
import socket
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pynetdicom import (ALL_TRANSFER_SYNTAXES, AE, evt,
                        AllStoragePresentationContexts)
from pynetdicom.sop_class import Verification

from ..logging_setup import get_logger

log = get_logger("net.scp")


@dataclass
class ReceiverStats:
    listening: bool = False
    port: int = 0
    aetitle: str = ""
    received: int = 0
    failed: int = 0
    started_at: float = 0.0
    recent: deque = field(default_factory=lambda: deque(maxlen=20))


class InboxSCP:
    """A non-blocking Storage SCP that writes raw objects into ``inbox_dir``."""

    def __init__(self, aetitle: str, port: int, inbox_dir, *,
                 on_receive: Callable[[Path], None] | None = None,
                 ssl_context=None, bind_host: str = "127.0.0.1",
                 allowed_aets=None):
        self.aetitle = aetitle
        self.port = int(port)
        self.inbox_dir = Path(inbox_dir)
        self.on_receive = on_receive
        self.ssl_context = ssl_context
        # Bind loopback by default so the inbox is not reachable from other
        # machines unless the operator opts in (set "0.0.0.0" for all
        # interfaces). ``allowed_aets`` restricts which calling AE titles may
        # associate; empty/None accepts any peer.
        self.bind_host = str(bind_host or "127.0.0.1").strip()
        self.allowed_aets = [a.strip() for a in (allowed_aets or []) if a.strip()]
        self.stats = ReceiverStats(port=self.port, aetitle=aetitle)
        self._server = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        ae = AE(ae_title=self.aetitle)
        if self.allowed_aets:
            # Only these calling AE titles may open an association.
            ae.require_calling_aet = list(self.allowed_aets)
        ae.add_supported_context(Verification)
        for cx in AllStoragePresentationContexts:
            ae.add_supported_context(cx.abstract_syntax)
        _check_port_free(self.bind_host, self.port)
        handlers = [(evt.EVT_C_STORE, self._handle_store),
                    (evt.EVT_C_ECHO, lambda e: 0x0000)]
        if self.bind_host not in ("127.0.0.1", "::1", "localhost") \
                and not self.allowed_aets:
            log.warning("Inbox SCP binding %s with no calling-AE allowlist - "
                        "any peer that can reach port %d may send objects.",
                        self.bind_host, self.port)
        self._server = ae.start_server(
            (self.bind_host, self.port), block=False, evt_handlers=handlers,
            ssl_context=self.ssl_context)
        self.stats.listening = True
        self.stats.started_at = time.time()
        log.info("Inbox SCP listening on %s:%d as %s (allowlist: %s)",
                 self.bind_host, self.port, self.aetitle,
                 ", ".join(self.allowed_aets) if self.allowed_aets else "any")

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
        self.stats.listening = False
        log.info("Inbox SCP stopped.")

    @property
    def listening(self) -> bool:
        return self.stats.listening

    def _handle_store(self, event):
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            sop = str(getattr(ds, "SOPInstanceUID", "") or "")
            if not _UID_RE.fullmatch(sop):
                sop = uuid.uuid4().hex       # never a path from the wire
            # Flat inbox; a unique suffix guards against SOP UID collisions.
            dest = self.inbox_dir / f"{sop}_{uuid.uuid4().hex[:8]}.dcm"
            ds.save_as(str(dest), enforce_file_format=True)
            with self._lock:
                self.stats.received += 1
                # Modality only in the event feed - never patient identifiers.
                self.stats.recent.appendleft(
                    (time.strftime("%H:%M:%S"),
                     str(getattr(ds, "Modality", "?"))))
            if self.on_receive:
                try:
                    self.on_receive(dest)
                except Exception:  # noqa: BLE001
                    log.exception("on_receive callback failed")
            return 0x0000
        except Exception as exc:  # noqa: BLE001
            log.exception("Failed to store incoming object: %s", exc)
            with self._lock:
                self.stats.failed += 1
            return 0xA700


def _check_port_free(host: str, port: int) -> None:
    """Raise OSError if ``port`` is already taken. pynetdicom sets
    SO_REUSEADDR, which on Windows lets a second listener bind a port that
    is in use (and steal half its connections), so probe without it there."""
    if not port or sys.platform != "win32":
        return                     # elsewhere the real bind fails by itself
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((host, port))


_UID_RE = re.compile(r"[0-9][0-9.]{0,63}")


class MoveReceiver:
    """A temporary Storage SCP that receives C-MOVE retrieves (Q/R De-ID).

    With C-MOVE the archive opens its own association back to this computer
    and C-STOREs the study to our AE title. One receiver serves a whole Q/R run
    (studies retrieve in parallel): each retrieve registers the study it asked
    for with :meth:`expect`, and an object is accepted ONLY if its
    StudyInstanceUID is one currently expected - anything else is refused, so
    the listener can't be used to drop unrelated data in. It only listens
    while a Q/R run that uses C-MOVE is going. Logs hold counts, never values.
    """

    def __init__(self, aetitle: str, port: int, *, bind_host: str = "0.0.0.0",
                 allowed_aets=(), ssl_context=None):
        self.aetitle = aetitle
        self.port = int(port)
        self.bind_host = str(bind_host or "0.0.0.0").strip()
        self.allowed_aets = [a.strip() for a in allowed_aets if a.strip()]
        self.ssl_context = ssl_context
        self.refused = 0
        self._server = None
        self._lock = threading.Lock()
        self._expected: dict[str, dict] = {}

    @property
    def listening(self) -> bool:
        return self._server is not None

    @property
    def bound_port(self) -> int:
        """The actual port (useful when constructed with port 0)."""
        return self._server.server_address[1] if self._server else self.port

    def start(self) -> None:
        """Start listening. Raises OSError if the port is in use."""
        _check_port_free(self.bind_host, self.port)
        ae = AE(ae_title=self.aetitle)
        if self.allowed_aets:
            ae.require_calling_aet = list(self.allowed_aets)
        ae.add_supported_context(Verification)
        for cx in AllStoragePresentationContexts:
            ae.add_supported_context(cx.abstract_syntax, ALL_TRANSFER_SYNTAXES)
        self._server = ae.start_server(
            (self.bind_host, self.port), block=False,
            evt_handlers=[(evt.EVT_C_STORE, self._handle_store),
                          (evt.EVT_C_ECHO, lambda e: 0x0000)],
            ssl_context=self.ssl_context)
        log.info("C-MOVE receiver listening on %s:%d as %s", self.bind_host,
                 self.bound_port, self.aetitle)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
            if self.refused:
                log.warning("C-MOVE receiver refused %d object(s) from studies "
                            "that were not requested.", self.refused)
            log.info("C-MOVE receiver stopped.")

    def expect(self, study_uid: str, out_dir, on_object=None) -> dict:
        """Accept objects of ``study_uid`` into ``out_dir`` until
        :meth:`done`. Returns the live record (``saved``, ``files``)."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        rec = {"dir": out, "saved": 0, "failed": 0, "files": [],
               "on_object": on_object}
        with self._lock:
            if str(study_uid) in self._expected:
                raise ValueError("this study is already being retrieved")
            self._expected[str(study_uid)] = rec
        return rec

    def done(self, study_uid: str) -> None:
        with self._lock:
            self._expected.pop(str(study_uid), None)

    def _handle_store(self, event):
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            study = str(getattr(ds, "StudyInstanceUID", "") or "")
            with self._lock:
                rec = self._expected.get(study)
            if rec is None:
                with self._lock:
                    self.refused += 1
                return 0xA700                # not a study we asked for
            sop = str(getattr(ds, "SOPInstanceUID", "") or "")
            if not _UID_RE.fullmatch(sop):
                sop = uuid.uuid4().hex       # never a path from the wire
            dest = rec["dir"] / f"{sop}.dcm"
            tmp = rec["dir"] / f".{sop}.part"
            ds.save_as(str(tmp), enforce_file_format=True)
            tmp.replace(dest)
        except Exception:  # noqa: BLE001 - tell the archive it failed
            log.exception("C-MOVE receiver: could not save an object")
            if "rec" in locals() and rec is not None:
                with self._lock:
                    rec["failed"] += 1
            return 0xA701
        with self._lock:
            rec["saved"] += 1
            rec["files"].append(str(dest))
            n = rec["saved"]
        if rec["on_object"]:
            try:
                rec["on_object"](n)
            except Exception:  # noqa: BLE001
                pass
        return 0x0000
