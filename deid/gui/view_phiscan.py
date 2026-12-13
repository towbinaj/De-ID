"""PHI Scan: check studies for PHI, in two tabs.

* **Headers** - a folder of de-identified studies, any tool's
  (:class:`HeaderScanView`, embedded);
* **Burned-in text** - the pixel scan with optional redaction
  (:class:`PixelScanView`, embedded; built on first use).

As with Profiles, the embedded views stay registered in ``app.views`` under
"headerscan" / "pixelscan", and ``app.select`` of those keys opens the tab.
"""

from __future__ import annotations

import customtkinter as ctk

from .base import View
from .widgets import set_tab

TAB_HEADERS = "Headers"
TAB_PIXELS = "Burned-in text"
TABS = {"headerscan": TAB_HEADERS, "pixelscan": TAB_PIXELS}


class PhiScanView(View):
    key = "phiscan"
    title = "PHI Scan"
    description = ("Check studies for PHI left in the headers or burned into "
                   "the pixels.")

    def build(self) -> None:
        self.body.grid_rowconfigure(0, weight=1)
        self.body.grid_columnconfigure(0, weight=1)
        self.tabs = ctk.CTkTabview(self.body, command=self._on_tab)
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=4, pady=(0, 4))
        self.tabs._segmented_button.configure(   # readable tab labels
            font=ctk.CTkFont(size=14, weight="bold"), height=32)
        self.sub: dict = {}
        for name in (TAB_HEADERS, TAB_PIXELS):
            tab = self.tabs.add(name)
            tab.grid_rowconfigure(0, weight=1)
            tab.grid_columnconfigure(0, weight=1)
        self._embed("headerscan")

    def _embed(self, key: str):
        view = self.sub.get(key)
        if view is not None:
            return view
        from .view_headerscan import HeaderScanView
        from .view_pixelscan import PixelScanView
        cls = {"headerscan": HeaderScanView, "pixelscan": PixelScanView}[key]
        view = cls(self.tabs.tab(TABS[key]), self.app, embedded=True)
        view.grid(row=0, column=0, sticky="nsew")
        self.sub[key] = view
        self.app.views[key] = view
        return view

    def show_tab(self, key: str):
        view = self._embed(key)
        set_tab(self.tabs, TABS[key])
        view.on_show()
        return view

    def _on_tab(self) -> None:
        key = next(k for k, t in TABS.items() if t == self.tabs.get())
        self._embed(key).on_show()

    def on_show(self) -> None:
        key = next(k for k, t in TABS.items() if t == self.tabs.get())
        if key in self.sub:
            self.sub[key].on_show()
