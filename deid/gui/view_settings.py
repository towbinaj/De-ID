"""Settings view, laid out like the DICOM Toolkit's.

Panels, top to bottom: identity & appearance (My AE Title, appearance, text
size, bug-report email, version / updates), the C-STORE receiver, export
destinations (edited in place, Toolkit-style rows), and De-ID in Place local
data. Everything saves automatically; the line at the bottom confirms it.
Reachability of the destinations is tested in the Echo All tool.

Destinations and receiver settings are local (git-ignored) - they hold real AE
titles / hosts and never belong in the repository.
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import config, paths
from ..model import Node, validate_aetitle
from .base import View
from .layout import fit_dialog
from .theme import AUTO_SCALE, SCALE_OPTIONS, scale_name, MUTED
from .widgets import PAD, Tooltip

_RED = "#d9695f"
_HINT = dict(text_color=MUTED)


def _panel(parent) -> ctk.CTkFrame:
    """A Toolkit-style panel: one shade off the view body, in either theme
    (a frame inside a scrollable frame would otherwise blend into it)."""
    return ctk.CTkFrame(
        parent, fg_color=ctk.ThemeManager.theme["CTkFrame"]["top_fg_color"])


class TlsDialog(ctk.CTkToplevel):
    """Per-destination TLS peer checks (only used when TLS is ticked)."""

    def __init__(self, master, row: "_DestRow"):
        super().__init__(master)
        self.row = row
        self.title("TLS options")
        fit_dialog(self, 440, 260)
        self.transient(master.winfo_toplevel())
        self.grab_set()
        name = row.name.get().strip() or row.aet.get().strip() or "destination"
        ctk.CTkLabel(self, text=f"TLS for {name}",
                     font=ctk.CTkFont(weight="bold")).pack(
            anchor="w", padx=PAD, pady=(PAD, 4))
        self.verify = ctk.CTkCheckBox(
            self, text="Verify peer certificate (recommended)")
        if row.tls_verify:
            self.verify.select()
        self.verify.pack(anchor="w", padx=PAD, pady=2)
        self.hostname = ctk.CTkCheckBox(
            self, text="Also verify hostname matches certificate")
        if row.tls_verify_hostname:
            self.hostname.select()
        self.hostname.pack(anchor="w", padx=PAD, pady=2)
        ctk.CTkLabel(self, text="CA / pinned certificate file (optional)",
                     anchor="w").pack(anchor="w", padx=PAD, pady=(8, 0))
        carow = ctk.CTkFrame(self, fg_color="transparent")
        carow.pack(fill="x", padx=PAD)
        self.ca = ctk.CTkEntry(carow)
        self.ca.insert(0, row.tls_ca_file)
        self.ca.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(carow, text="…", width=36, command=self._pick_ca).pack(
            side="left", padx=(6, 0))
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=PAD, pady=PAD)
        ctk.CTkButton(bar, text="OK", width=90, command=self._ok).pack(
            side="left")
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color="gray40",
                      command=self.destroy).pack(side="left", padx=PAD)

    def _pick_ca(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="CA or pinned certificate (PEM)",
            filetypes=[("Certificates", "*.pem *.crt *.cer"),
                       ("All files", "*")])
        if path:
            self.ca.delete(0, "end")
            self.ca.insert(0, path)

    def _ok(self) -> None:
        self.row.tls_verify = bool(self.verify.get())
        self.row.tls_verify_hostname = bool(self.hostname.get())
        self.row.tls_ca_file = self.ca.get().strip()
        self.destroy()
        self.row.changed()


_RETRIEVE = {"C-GET": "get", "C-MOVE": "move"}


_KINDS = {"DICOM": "dimse", "DICOMweb": "dicomweb"}


class WebDialog(ctk.CTkToplevel):
    """A DICOMweb destination's sign-in and certificate checks."""

    _AUTH = {"No sign-in": "none", "User name + password": "basic",
             "Token (Bearer)": "bearer"}

    def __init__(self, master, row: "_DestRow"):
        super().__init__(master)
        self.row = row
        self.title("DICOMweb options")
        fit_dialog(self, 470, 430)
        self.transient(master.winfo_toplevel())
        self.grab_set()
        name = row.name.get().strip() or "destination"
        ctk.CTkLabel(self, text=f"DICOMweb for {name}",
                     font=ctk.CTkFont(weight="bold")).pack(
            anchor="w", padx=PAD, pady=(PAD, 4))
        self.auth = ctk.CTkOptionMenu(self, values=list(self._AUTH),
                                      command=lambda _v: self._sync())
        self.auth.set(next(k for k, v in self._AUTH.items()
                           if v == row.auth))
        self.auth.pack(anchor="w", padx=PAD, pady=2)
        self.user = ctk.CTkEntry(self, placeholder_text="User name",
                                 width=300)
        if row.username:
            self.user.insert(0, row.username)
        self.user.pack(anchor="w", padx=PAD, pady=2)
        self.secret = ctk.CTkEntry(
            self, show="•", width=300,
            placeholder_text=("(saved - leave blank to keep)" if row.secret
                              else "Password / token"))
        self.secret.pack(anchor="w", padx=PAD, pady=2)
        ctk.CTkLabel(self, text="Saved encrypted for your Windows account "
                     "on this computer; never shown or exported.",
                     text_color=MUTED, font=ctk.CTkFont(size=11),
                     wraplength=400, justify="left").pack(
            anchor="w", padx=PAD)
        ctk.CTkLabel(self, text="HTTPS certificate",
                     font=ctk.CTkFont(weight="bold")).pack(
            anchor="w", padx=PAD, pady=(10, 2))
        self.verify = ctk.CTkCheckBox(self, text="Verify the server's "
                                      "certificate (recommended)")
        if row.tls_verify:
            self.verify.select()
        self.verify.pack(anchor="w", padx=PAD, pady=2)
        self.hostname = ctk.CTkCheckBox(self, text="Also check it matches "
                                        "the server name")
        if row.tls_verify_hostname:
            self.hostname.select()
        self.hostname.pack(anchor="w", padx=PAD, pady=2)
        carow = ctk.CTkFrame(self, fg_color="transparent")
        carow.pack(fill="x", padx=PAD, pady=(4, 0))
        self.ca = ctk.CTkEntry(carow, placeholder_text="CA / pinned "
                               "certificate file (optional)")
        if row.tls_ca_file:
            self.ca.insert(0, row.tls_ca_file)
        self.ca.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(carow, text="…", width=36,
                      command=self._pick_ca).pack(side="left", padx=(6, 0))
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=PAD, pady=PAD)
        ctk.CTkButton(bar, text="OK", width=90, command=self._ok).pack(
            side="left")
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color="gray40",
                      command=self.destroy).pack(side="left", padx=PAD)
        self._sync()

    def _sync(self) -> None:
        mode = self._AUTH[self.auth.get()]
        self.user.configure(state="normal" if mode == "basic"
                            else "disabled")
        self.secret.configure(state="disabled" if mode == "none"
                              else "normal")

    _pick_ca = TlsDialog._pick_ca

    def _ok(self) -> None:
        from ..secretstore import protect
        r = self.row
        r.auth = self._AUTH[self.auth.get()]
        r.username = self.user.get().strip() if r.auth == "basic" else ""
        typed = self.secret.get()
        if r.auth == "none":
            r.secret = ""
        elif typed:
            try:
                r.secret = protect(typed)
            except OSError:
                messagebox.showerror(
                    "DICOMweb", "Windows could not encrypt the password / "
                    "token, so it was not saved.", parent=self)
                return
        r.tls_verify = bool(self.verify.get())
        r.tls_verify_hostname = bool(self.hostname.get())
        r.tls_ca_file = self.ca.get().strip()
        self.destroy()
        r.changed()


class _DestRow(ctk.CTkFrame):
    """One destination, edited in place (Toolkit-style). A DICOM one has an
    AE title / host / port; a DICOMweb one a URL (sign-in under ⚙)."""

    def __init__(self, master, node: Node, on_delete, on_change):
        super().__init__(master, fg_color="transparent")
        self._on_change = on_change
        self.tls_verify = node.tls_verify
        self.tls_verify_hostname = node.tls_verify_hostname
        self.tls_ca_file = node.tls_ca_file
        self.note = node.note
        self.auth, self.username = node.auth, node.username
        self.secret = node.secret
        self.grid_columnconfigure((1, 2, 3), weight=1)

        self.kind = ctk.CTkOptionMenu(self, values=list(_KINDS), width=100,
                                      command=lambda _v: self._kind_changed())
        self.kind.set("DICOMweb" if node.is_web else "DICOM")
        self.kind.grid(row=0, column=0, padx=2, pady=2)

        def entry(col, value, placeholder, width=None, **grid):
            e = ctk.CTkEntry(self, placeholder_text=placeholder,
                             **({"width": width} if width else {}))
            if value:
                e.insert(0, value)
            e.grid(row=0, column=col, padx=2, pady=2, **grid)
            e.bind("<FocusOut>", lambda _e: self.changed())
            return e

        self.name = entry(1, node.name, "Name", sticky="ew")
        self.aet = entry(2, node.aetitle, "AE Title", sticky="ew")
        self.host = entry(3, node.host, "Host", sticky="ew")
        self.port = entry(4, str(node.port or ""), "Port", 64)
        self.url = entry(2, node.url, "https://server/dicom-web",
                         sticky="ew", columnspan=3)
        self.timeout = entry(5, str(node.timeout or ""), "Tmo", 52)
        self.calling = entry(6, node.calling_aetitle, "Calling AE (opt)", 120)
        # How Q/R De-ID retrieves from this archive.
        self.retrieve = ctk.CTkOptionMenu(
            self, values=list(_RETRIEVE), width=88,
            command=lambda _v: self.changed())
        self.retrieve.set(next(k for k, v in _RETRIEVE.items()
                               if v == node.retrieve))
        self.retrieve.grid(row=0, column=7, padx=2, pady=2)
        Tooltip(self.retrieve, "How Q/R De-ID pulls studies from this archive."
                "\nC-GET: over the same connection (simplest).\nC-MOVE: the "
                "archive sends them back to the receiver AE title (Settings > "
                "Receiver), which it must have registered with this "
                "computer's address and port.")
        self.tls = ctk.CTkCheckBox(self, text="TLS", width=48,
                                   command=self.changed)
        if node.tls:
            self.tls.select()
        self.tls.grid(row=0, column=8, padx=2, pady=2)
        self.tls_btn = ctk.CTkButton(self, text="⚙", width=28,
                                     fg_color="gray40", hover_color="gray30",
                                     command=self._open_options)
        self.tls_btn.grid(row=0, column=9, padx=2)
        ctk.CTkButton(self, text="X", width=28, fg_color="#a33",
                      hover_color="#c44",
                      command=lambda: on_delete(self)).grid(row=0, column=10,
                                                            padx=2)
        self._border = self.aet.cget("border_color")
        for e in (self.aet, self.calling, self.port, self.url):
            e.bind("<KeyRelease>", lambda _e: self.validate())
        self._show_kind()
        self.validate()

    @property
    def is_web(self) -> bool:
        return _KINDS.get(self.kind.get()) == "dicomweb"

    def _show_kind(self) -> None:
        web = self.is_web
        for w in (self.aet, self.host, self.port, self.calling,
                  self.retrieve, self.tls):
            (w.grid_remove if web else w.grid)()
        (self.url.grid if web else self.url.grid_remove)()

    def _kind_changed(self) -> None:
        if self.is_web and not self.url.get().strip():
            # A new DICOMweb destination: HTTPS checks the server name, as
            # a browser does.
            self.tls_verify_hostname = True
        self._show_kind()
        self.changed()

    def _open_options(self) -> None:
        (WebDialog if self.is_web else TlsDialog)(self, self)

    def is_blank(self) -> bool:
        if self.is_web:
            return not self.url.get().strip()
        return not self.aet.get().strip() and not self.host.get().strip()

    def validate(self) -> None:
        if self.is_web:
            url = self.url.get().strip().lower()
            self.url.configure(border_color=self._border if url.startswith(
                ("https://", "http://")) else _RED)
            self.tls_btn.configure(state="normal")
            return
        self.aet.configure(border_color=_RED if validate_aetitle(
            self.aet.get().strip()) else self._border)
        self.calling.configure(border_color=_RED if validate_aetitle(
            self.calling.get().strip(), allow_empty=True) else self._border)
        try:
            ok = 1 <= int(self.port.get().strip()) <= 65535
        except ValueError:
            ok = False
        self.port.configure(border_color=self._border if ok else _RED)
        self.tls_btn.configure(state="normal" if self.tls.get()
                               else "disabled")

    def changed(self) -> None:
        self.validate()
        self._on_change()

    def to_node(self) -> Node:
        def num(entry, default):
            try:
                return int(entry.get().strip())
            except ValueError:
                return default
        aet = self.aet.get().strip()
        web = self.is_web
        url = self.url.get().strip()
        return Node(name=self.name.get().strip() or (url if web else aet),
                    aetitle=aet, host=self.host.get().strip(),
                    port=num(self.port, 104),
                    timeout=num(self.timeout, 30), note=self.note,
                    tls=bool(self.tls.get()),
                    retrieve=_RETRIEVE.get(self.retrieve.get(), "get"),
                    calling_aetitle=self.calling.get().strip(),
                    tls_verify=self.tls_verify,
                    tls_verify_hostname=self.tls_verify_hostname,
                    tls_ca_file=self.tls_ca_file,
                    kind="dicomweb" if web else "dimse", url=url,
                    auth=self.auth if web else "none",
                    username=self.username if web else "",
                    secret=self.secret if web else "")


class _Form:
    """A Toolkit-style panel: optional bold title, then label | control rows."""

    def __init__(self, parent, row: int, title: str = "", label_w: int = 130):
        self.frame = _panel(parent)
        self.frame.grid(row=row, column=0, sticky="ew", padx=PAD, pady=(0, PAD))
        self.frame.grid_columnconfigure(1, weight=1)
        self._r = 0
        self._w = label_w
        if title:
            ctk.CTkLabel(self.frame, text=title, anchor="w",
                         font=ctk.CTkFont(size=15, weight="bold")).grid(
                row=0, column=0, columnspan=2, sticky="w", padx=PAD,
                pady=(PAD, 2))
            self._r = 1

    def row(self, label: str) -> ctk.CTkFrame:
        top = PAD if self._r == 0 else 4
        ctk.CTkLabel(self.frame, text=label, anchor="w", width=self._w).grid(
            row=self._r, column=0, padx=PAD, pady=(top, 4), sticky="w")
        cell = ctk.CTkFrame(self.frame, fg_color="transparent")
        cell.grid(row=self._r, column=1, padx=PAD, pady=(top, 4), sticky="w")
        self._r += 1
        return cell

    def end(self) -> None:
        ctk.CTkFrame(self.frame, width=1, height=PAD // 2,
                     fg_color="transparent").grid(row=self._r, column=0)


class SettingsView(View):
    key = "settings"
    title = "Settings"
    description = ("Local AE identity, appearance, the receiver, and saved "
                   "destinations (all kept on this computer).")

    def build(self) -> None:
        self._loaded = False
        self.body.grid_rowconfigure(0, weight=1)
        self.body.grid_columnconfigure(0, weight=1)
        self.form = ctk.CTkScrollableFrame(self.body, fg_color="transparent")
        self.form.grid(row=0, column=0, sticky="nsew", padx=0, pady=(PAD, 0))
        self.form.grid_columnconfigure(0, weight=1)
        self._build_identity()
        self._build_receiver()
        self._build_destinations()
        self._build_ondisk()
        # Everything autosaves; this line just confirms it.
        self.saved_lbl = ctk.CTkLabel(self.body, text="Changes save "
                                      "automatically", anchor="w", **_HINT)
        self.saved_lbl.grid(row=1, column=0, sticky="w", padx=PAD * 2,
                            pady=(4, PAD))
        self._loaded = True

    # -- panels ----------------------------------------------------------
    def _build_identity(self) -> None:
        from .. import __version__
        s = self.app.settings
        f = _Form(self.form, 0)

        c = f.row("My AE Title")
        self.my_ae = ctk.CTkEntry(c, width=220)
        self.my_ae.insert(0, s.my_aetitle)
        self.my_ae.pack(side="left")
        self._ae_border = self.my_ae.cget("border_color")
        self.my_ae.bind("<FocusOut>", lambda _e: self._save_prefs())
        self.my_ae.bind("<KeyRelease>", lambda _e: self._validate_my_ae())
        self.ae_warn = ctk.CTkLabel(c, text="", text_color=_RED, anchor="w")
        self.ae_warn.pack(side="left", padx=10)
        ctk.CTkLabel(c, text="calling AE for queries, retrieves, sends and "
                     "echoes", **_HINT).pack(side="left", padx=4)

        c = f.row("Appearance")
        self.appearance = ctk.CTkOptionMenu(
            c, values=["System", "Light", "Dark"], command=self._set_appearance)
        self.appearance.set(s.appearance)
        self.appearance.pack(side="left")

        c = f.row("Text size")
        self.scale = ctk.CTkOptionMenu(c, width=90,
                                       values=[AUTO_SCALE, *SCALE_OPTIONS],
                                       command=self._set_scale)
        self.scale.set(AUTO_SCALE if s.ui_scale_auto
                       else scale_name(s.ui_scale))
        self.scale.pack(side="left")
        ctk.CTkLabel(c, text="Auto fits the text to the window", **_HINT).pack(
            side="left", padx=10)

        c = f.row("Bug report email")
        self.bug_email = ctk.CTkEntry(
            c, width=260, placeholder_text="where 'Report a Bug' sends")
        if s.bug_report_email:
            self.bug_email.insert(0, s.bug_report_email)
        self.bug_email.pack(side="left")
        self.bug_email.bind("<FocusOut>", lambda _e: self._save_prefs())
        ctk.CTkButton(c, text="Report a Bug", width=120, fg_color="#b5651d",
                      hover_color="#c8761f",
                      command=self.app._report_bug).pack(side="left", padx=10)

        c = f.row(f"Version {__version__}")
        ctk.CTkButton(
            c, text="Check for updates", width=150,
            command=lambda: self.app.check_for_updates(manual=True)).pack(
            side="left")
        ctk.CTkLabel(c, text=f"Data folder: {paths.data_dir()}",
                     **_HINT).pack(side="left", padx=10)
        f.end()

    def _build_receiver(self) -> None:
        s = self.app.settings
        f = _Form(self.form, 1, "Receiver (C-STORE inbox and C-MOVE)")

        def field(label, value, width, hint=""):
            c = f.row(label)
            e = ctk.CTkEntry(c, width=width)
            e.insert(0, value)
            e.pack(side="left")
            e.bind("<FocusOut>", lambda _e: self._save_prefs())
            if hint:
                ctk.CTkLabel(c, text=hint, **_HINT).pack(side="left", padx=10)
            return e

        self.recv_ae = field("AE Title", s.receiver_aetitle, 200)
        self.recv_port = field("Port", str(s.receiver_port), 90)
        self.recv_bind = field("Bind address", s.receiver_bind_host
                               or "127.0.0.1", 200,
                               "127.0.0.1 = this computer only; 0.0.0.0 = "
                               "all networks")
        self.recv_aets = field("Allowed callers",
                               ", ".join(s.receiver_allowed_aets), 260,
                               "calling AE titles, comma-separated; blank = "
                               "any")
        self.move_bind = field("C-MOVE listens on", s.move_bind_host
                               or "0.0.0.0", 200,
                               "Q/R De-ID from a C-MOVE archive only: the "
                               "archive connects back here")
        f.end()

    def _build_destinations(self) -> None:
        box = _panel(self.form)
        box.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(0, PAD))
        box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text="Destinations  (Tmo = timeout secs)",
                     font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 2))
        bar = ctk.CTkFrame(box, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(0, 4))
        ctk.CTkButton(bar, text="+ PACS / VNA", width=120,
                      command=self._add_blank).pack(side="left")
        ctk.CTkButton(bar, text="Test all in Echo All", width=150,
                      command=self._echo_all).pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Export…", width=80,
                      command=self._export).pack(side="right", padx=(4, 0))
        ctk.CTkButton(bar, text="Import from DICOM Toolkit…", width=200,
                      command=self._import_toolkit).pack(side="right", padx=4)
        ctk.CTkButton(bar, text="Import file…", width=110,
                      command=self._import_file).pack(side="right", padx=4)
        self.rows_frame = ctk.CTkFrame(box, fg_color="transparent")
        self.rows_frame.grid(row=2, column=0, sticky="ew", padx=PAD - 2)
        self.rows_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(box, text="Edit in place — ⚙ sets a TLS destination's "
                     "certificate checks, or a DICOMweb destination's sign-in."
                     f" Stored locally in "
                     f"{paths.destinations_path()}", anchor="w", justify="left",
                     wraplength=900,
                     **_HINT).grid(row=3, column=0, sticky="w", padx=PAD,
                                   pady=(2, PAD))
        self._rows: list[_DestRow] = []
        self._empty = None
        self._load_rows()

    def _build_ondisk(self) -> None:
        from ..engine import ondisk
        f = _Form(self.form, 3, "De-ID in Place local data")
        c = f.row("Resume indexes")
        self.ondisk_lbl = ctk.CTkLabel(c, text="")
        self.ondisk_lbl.pack(side="left")
        ctk.CTkButton(c, text="Clear…", width=80, fg_color="#a33",
                      hover_color="#c44",
                      command=self._clear_ondisk).pack(side="left", padx=PAD)
        ctk.CTkLabel(f.frame, anchor="w", justify="left", wraplength=760,
                     text=(f"Held-study reports and resume indexes (PHI — kept "
                           f"on this computer only). Removed automatically "
                           f"when a De-ID in Place completes, or after "
                           f"{ondisk.STALE_DAYS} days unused."),
                     **_HINT).grid(row=f._r, column=0, columnspan=2,
                                   sticky="w", padx=PAD, pady=(0, PAD))
        self._refresh_ondisk_usage()

    # -- De-ID in Place data ----------------------------------------------
    def _refresh_ondisk_usage(self) -> None:
        from ..engine import ondisk
        n, size = ondisk.local_usage()
        self.ondisk_lbl.configure(
            text=f"{n} run folder(s), {size / 1e6:.1f} MB")

    def _clear_ondisk(self) -> None:
        from ..engine import ondisk
        rv = self.app.views.get("ondisk")
        if rv is not None and getattr(rv, "running", False):
            messagebox.showinfo("De-ID in Place", "A De-ID in Place is running "
                                "— stop it first.", parent=self)
            return
        n, size = ondisk.local_usage()
        if not n:
            messagebox.showinfo("De-ID in Place", "There is no local De-ID on "
                                "Disk data.", parent=self)
            return
        if not messagebox.askyesno(
                "Clear De-ID in Place indexes",
                f"Delete {n} local De-ID in Place run folder(s) "
                f"({size / 1e6:.1f} MB): resume indexes and held-study "
                f"reports?\n\nUnfinished De-ID in Place runs can still resume "
                f"— they re-read file headers first. The logs in the data "
                f"folders are not touched.", parent=self):
            return
        removed, freed = ondisk.clear_local()
        self._refresh_ondisk_usage()
        messagebox.showinfo("De-ID in Place", f"Removed {removed} run "
                            f"folder(s) ({freed / 1e6:.1f} MB).", parent=self)

    # -- destinations (edited in place, autosaved) ------------------------
    def _new_row(self, node: Node, *, top: bool = False) -> _DestRow:
        row = _DestRow(self.rows_frame, node, on_delete=self._delete_row,
                       on_change=self._save_dests)
        if top:                          # a new destination: first, in view
            self._rows.insert(0, row)
            self._regrid()
        else:
            self._rows.append(row)
            row.grid(row=len(self._rows) - 1, column=0, sticky="ew", pady=1)
        return row

    def _load_rows(self) -> None:
        for r in self._rows:
            r.destroy()
        self._rows = []
        for node in sorted(self.app.destinations,
                           key=lambda n: n.name.lower()):
            self._new_row(node)
        self._empty_hint()

    def _empty_hint(self) -> None:
        if getattr(self, "_empty", None) is not None:
            self._empty.destroy()
            self._empty = None
        if not self._rows:
            self._empty = ctk.CTkLabel(
                self.rows_frame, anchor="w", text="No destinations yet — "
                "click + PACS / VNA, or import them.", **_HINT)
            self._empty.grid(row=0, column=0, sticky="w", padx=2, pady=4)

    def _regrid(self) -> None:
        for i, r in enumerate(self._rows):
            r.grid(row=i, column=0, sticky="ew", pady=1)
        self._empty_hint()

    def _add_blank(self) -> None:
        if self._empty is not None:
            self._empty.destroy()
            self._empty = None
        row = self._new_row(Node(name="", aetitle="", host="", port=104),
                            top=True)
        row.name.focus_set()
        self._flash("Added a blank row — fill it in (it saves once it has "
                    "an AE title or host)")

    def _delete_row(self, row: _DestRow) -> None:
        label = row.name.get().strip() or row.aet.get().strip()
        if label and not messagebox.askyesno(
                "Delete", f"Delete destination '{label}'?", parent=self):
            return
        row.destroy()
        self._rows.remove(row)
        self._regrid()
        self._save_dests()

    def _save_dests(self) -> None:
        if not self._loaded:
            return
        nodes = [r.to_node() for r in self._rows if not r.is_blank()]
        problems = []
        seen = set()
        for n in nodes:
            problems += [f"{n.name or n.aetitle}: {p}" for p in n.validate()]
            if n.name in seen:
                problems.append(f"Two destinations are named '{n.name}'.")
            seen.add(n.name)
        try:
            config.save_destinations(nodes)
        except OSError as exc:
            self._flash(f"Save failed: {exc}", ok=False)
            return
        self.app.destinations = nodes
        self.app.broadcast_destinations_changed()
        if problems:
            self._flash(f"Saved — check: {problems[0]}"
                        + (f" (+{len(problems) - 1} more)"
                           if len(problems) > 1 else ""), ok=False)
        else:
            self._flash(f"Saved ({len(nodes)} destination(s))")

    def _echo_all(self) -> None:
        self.app.select("echoall")
        view = self.app.views.get("echoall")
        if view is not None:
            view.test_all()

    def _flash(self, text: str, ok: bool = True) -> None:
        if hasattr(self, "saved_lbl"):
            self.saved_lbl.configure(
                text=f"✓ {text}" if ok else f"⚠ {text}",
                text_color=MUTED if ok else _RED)

    def on_destinations_changed(self) -> None:
        # Imports elsewhere (or our own save) - rebuild only if they differ.
        mine = [r.to_node().to_dict() for r in self._rows if not r.is_blank()]
        theirs = [n.to_dict() for n in self.app.destinations]
        if sorted(map(str, mine)) != sorted(map(str, theirs)):
            self._load_rows()

    def _export(self) -> None:
        from tkinter import filedialog
        from .. import destio
        nodes = list(self.app.destinations)
        if not nodes:
            messagebox.showinfo("Export", "No destinations to export.",
                                parent=self)
            return
        path = filedialog.asksaveasfilename(
            title="Export destinations", defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("JSON", "*.json")],
            initialfile="destinations.csv", parent=self)
        if not path:
            return
        note = ""
        try:
            if path.lower().endswith(".json"):
                n = destio.export_json(nodes, path)
                if n:
                    note = (f"\n\n{n} saved password(s) / token(s) were left "
                            "out; enter them again (⚙) after importing.")
                count = len(nodes)
            else:
                n = destio.export_csv(nodes, path)
                count = len(nodes) - n
                if n:
                    note = (f"\n\n{n} DICOMweb destination(s) were left out "
                            "(the CSV layout has no place for them); export "
                            "as JSON to include them.")
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc), parent=self)
            return
        messagebox.showinfo(
            "Export", f"Exported {count} destination(s) to:\n{path}{note}",
            parent=self)

    def _import_file(self) -> None:
        from tkinter import filedialog
        from .. import destio
        path = filedialog.askopenfilename(
            title="Import destinations (CSV or JSON)",
            filetypes=[("Destinations", "*.csv *.json"),
                       ("CSV", "*.csv"), ("JSON", "*.json"),
                       ("All files", "*.*")], parent=self)
        if not path:
            return
        try:
            result = destio.import_any(Path(path))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Import failed", str(exc), parent=self)
            return
        added, skipped = destio.merge_into_saved(result)
        self.app.destinations = config.load_destinations()
        self.app.broadcast_destinations_changed()
        self._load_rows()
        msg = [f"Imported {added} new destination(s)."]
        if skipped:
            msg.append(f"Skipped {skipped} already present.")
        if result.skipped_nonstorage:
            n = result.skipped_nonstorage
            msg.append(f"Ignored {n} non-storage (worklist / HL7) "
                       f"entr{'y' if n == 1 else 'ies'}.")
        if result.warnings:
            msg.append("")
            msg.append("Check these entries:")
            msg.extend(result.warnings[:10])
        messagebox.showinfo("Import complete", "\n".join(msg), parent=self)

    def _import_toolkit(self) -> None:
        from tkinter import filedialog
        from .. import toolkit_import as ti
        folder = ti.find_toolkit_data()
        if folder is not None:
            if not messagebox.askyesno(
                    "Import from DICOM Toolkit",
                    f"Found Toolkit data at:\n{folder}\n\nImport destinations, "
                    "settings, and any profiles from here?", parent=self):
                folder = None
        if folder is None:
            chosen = filedialog.askdirectory(
                title="Select the DICOMToolkit-data folder")
            if not chosen:
                return
            folder = chosen
        try:
            summary = ti.import_all(folder)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Import", f"Import failed: {exc}", parent=self)
            return
        # Reload app state from disk and refresh the UI.
        self.app.destinations = config.load_destinations()
        self.app.settings = config.Settings.load()
        self.app.broadcast_destinations_changed()
        self.app.refresh_project_menu()
        self._load_rows()
        self._reload_prefs_widgets()
        ctk.set_appearance_mode(self.app.settings.appearance)
        self.app.refit()
        messagebox.showinfo(
            "Import complete",
            f"Destinations added: {summary['destinations_added']} "
            f"(skipped {summary['destinations_skipped']})\n"
            f"Settings applied: {', '.join(summary['settings']) or 'none'}\n"
            f"Profiles added: {summary['projects_added']}", parent=self)

    def _reload_prefs_widgets(self) -> None:
        s = self.app.settings
        self._loaded = False
        self.appearance.set(s.appearance)
        self.scale.set(AUTO_SCALE if s.ui_scale_auto
                       else scale_name(s.ui_scale))
        for entry, value in ((self.my_ae, s.my_aetitle),
                             (self.bug_email, s.bug_report_email),
                             (self.recv_ae, s.receiver_aetitle),
                             (self.recv_port, str(s.receiver_port)),
                             (self.recv_bind, s.receiver_bind_host),
                             (self.recv_aets,
                              ", ".join(s.receiver_allowed_aets))):
            entry.delete(0, "end")
            if value:
                entry.insert(0, value)
        self._loaded = True
        self._validate_my_ae()

    # -- preferences (autosaved) -----------------------------------------
    def _set_appearance(self, mode: str) -> None:
        ctk.set_appearance_mode(mode)
        from .table import restyle_all
        self.after(50, restyle_all)            # results tables follow the theme
        self.app.settings.appearance = mode
        self.app.settings.save()
        self._flash("Saved")

    def _set_scale(self, name: str) -> None:
        self.app.settings.ui_scale_auto = name == AUTO_SCALE
        if name != AUTO_SCALE:
            self.app.settings.ui_scale = SCALE_OPTIONS.get(name, 1.15)
        self.app.settings.save()
        self.app.refit()
        self._flash("Saved")

    def _validate_my_ae(self) -> str:
        problem = validate_aetitle(self.my_ae.get().strip())
        self.my_ae.configure(border_color=_RED if problem
                             else self._ae_border)
        self.ae_warn.configure(text=f"Invalid AE Title: {problem}"
                               if problem else "")
        return problem

    def _save_prefs(self) -> None:
        if not self._loaded:
            return
        s = self.app.settings
        if not self._validate_my_ae():
            s.my_aetitle = self.my_ae.get().strip()
        s.bug_report_email = self.bug_email.get().strip()
        s.receiver_aetitle = self.recv_ae.get().strip() or "DEID_SCP"
        try:
            s.receiver_port = int(self.recv_port.get().strip() or "11112")
        except ValueError:
            pass
        s.receiver_bind_host = self.recv_bind.get().strip() or "127.0.0.1"
        s.move_bind_host = self.move_bind.get().strip() or "0.0.0.0"
        s.receiver_allowed_aets = [a.strip() for a in
                                   self.recv_aets.get().split(",")
                                   if a.strip()]
        try:
            s.save()
        except OSError as exc:
            self._flash(f"Save failed: {exc}", ok=False)
            return
        self._flash("Saved")

