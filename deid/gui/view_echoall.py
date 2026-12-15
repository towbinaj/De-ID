"""Echo All: C-ECHO every saved destination and show which are reachable.

Ported from the DICOM Toolkit's Echo All (health) panel. Each destination is
pinged in parallel (its own thread) with the app's AE title, or the
destination's calling AE when it has one, and TLS when the destination uses
it. Results stay on screen only (they hold AE titles / hosts, never PHI, but
the log gets counts only, like everywhere else).
"""

from __future__ import annotations

import threading
import time

import customtkinter as ctk

from ..logging_setup import get_logger
from .base import View
from .table import SortableTable
from .theme import MUTED
from .widgets import PAD, run_threaded

log = get_logger("echoall")

_COLS = [  # id, heading, width, sort kind
    ("name", "Destination", 180, "str"),
    ("ae", "AE Title", 130, "str"),
    ("host", "Host : Port", 170, "str"),
    ("tls", "TLS", 60, "str"),
    ("status", "Status", 110, "str"),
    ("lat", "Latency", 90, "num"),
]


class EchoAllView(View):
    key = "echoall"
    title = "Echo All"
    description = ("Ping every saved destination with C-ECHO and show which "
                   "are reachable.")

    def build(self) -> None:
        self._filter = "All"
        self._results: dict[str, dict] = {}
        self._testing = False
        b = self.body
        b.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(b, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        self.test_btn = ctk.CTkButton(bar, text="Test All", width=100,
                                      command=self.test_all)
        self.test_btn.pack(side="left")
        ctk.CTkLabel(bar, text="Show").pack(side="left", padx=(PAD, 4))
        self.filter_btn = ctk.CTkSegmentedButton(
            bar, values=["All", "OK", "Fail"], command=self._on_filter)
        self.filter_btn.set("All")
        self.filter_btn.pack(side="left")
        self.summary = ctk.CTkLabel(bar, text="", text_color=MUTED)
        self.summary.pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Edit destinations…", width=140,
                      fg_color="gray40", hover_color="gray30",
                      command=lambda: self.app.select("settings")).pack(
            side="right")

        self.table = SortableTable(b, _COLS, filter_box=False,
                                   selection_bar=False, selectmode="none")
        self.table.set_filter_predicate(self._passes_filter)
        self.table.stretch_column("name")
        self.table.grid(row=1, column=0, sticky="nsew", padx=PAD,
                        pady=(0, PAD))
        self.table.tag_style("ea_ok", foreground="#2e8b57")
        self.table.tag_style("ea_fail", foreground="#d9695f")
        self._sync_results()

    # -- view hooks ------------------------------------------------------
    def on_destinations_changed(self) -> None:
        self._sync_results()

    def on_show(self) -> None:
        self.table.restyle()
        self._sync_results()

    # -- results ---------------------------------------------------------
    @staticmethod
    def _key(node) -> str:
        return node.address

    def _sync_results(self) -> None:
        """Rebuild the results from the destinations, keeping prior statuses."""
        old = self._results
        self._results = {}
        for node in self.app.destinations:
            k = self._key(node)
            r = old.get(k) or {"status": "—", "ms": None, "ok": None}
            r["node"] = node
            self._results[k] = r
        self._render()
        if not self._testing:
            self.summary.configure(
                text=(f"{len(self._results)} destination(s)"
                      if self._results else
                      "No destinations yet — add them in Settings."))

    def _on_filter(self, value: str) -> None:
        self._filter = value
        self.table.refresh()

    def _passes_filter(self, rid: str, _vals: dict) -> bool:
        r = self._results.get(rid)
        if r is None or self._filter == "All":
            return True
        return r["ok"] is (self._filter == "OK")

    def _render(self) -> None:
        rows = []
        for key, r in self._results.items():
            node = r["node"]
            tag = ("ea_ok" if r["ok"] is True
                   else "ea_fail" if r["ok"] is False else None)
            rows.append((key, {
                "name": node.name,
                "ae": "DICOMweb" if node.is_web else node.aetitle,
                "host": (node.address if node.is_web
                         else f"{node.host}:{node.port}"),
                "tls": "yes" if node.tls else "",
                "status": r["status"],
                "lat": f"{r['ms']} ms" if r["ms"] is not None else "—"},
                tag))
        self.table.set_rows(rows)

    def _set_status(self, key: str, status: str, ms, ok) -> None:
        r = self._results.get(key)
        if r is not None:
            r.update(status=status, ms=ms, ok=ok)
            self._render()

    # -- test ------------------------------------------------------------
    def test_all(self) -> None:
        from ..net import scu
        from ..net.tls import client_tls_args
        nodes = list(self.app.destinations)
        if not nodes or self._testing:
            return
        self._testing = True
        self.test_btn.configure(state="disabled")
        self.summary.configure(text=f"Testing 0/{len(nodes)} …")
        my_ae = self.app.settings.my_aetitle
        count = {"n": 0, "ok": 0}
        lock = threading.Lock()

        def finish(ok: bool) -> None:
            with lock:
                count["n"] += 1
                count["ok"] += int(ok)
                n = count["n"]
            self.summary.configure(
                text=f"Tested {n}/{len(nodes)}  ({count['ok']} OK, "
                     f"{n - count['ok']} fail)")
            if n == len(nodes):
                self._testing = False
                self.test_btn.configure(state="normal")
                log.info("Echo All: %d of %d destination(s) answered",
                         count["ok"], len(nodes))

        for node in nodes:
            key = self._key(node)
            self._set_status(key, "testing…", None, None)

            def work(n=node):
                t0 = time.time()
                res = scu.c_echo(my_ae, n, timeout=min(n.timeout, 15),
                                 tls_args=client_tls_args(n))
                return res, int((time.time() - t0) * 1000)

            def done(result, key=key):
                res, ms = result
                if res.success:
                    self._set_status(key, "OK", ms, True)
                else:
                    self._set_status(key, "FAIL", None, False)
                finish(res.success)

            def err(_exc, _tb, key=key):
                self._set_status(key, "ERROR", None, False)
                finish(False)

            run_threaded(self, work, done, err)
