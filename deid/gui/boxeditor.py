"""Manual redaction annotator for the Pixel PHI Scan review.

OCR cannot read every burned-in field - e.g. an electronic face sheet whose
input values sit at ~1-6 gray levels of contrast, below what OCR can resolve.
This window steps through every image of a series (◀ ▶) and lets the user draw
redaction rectangles over whatever OCR missed, blank a whole image, or exclude an
object from the output - per image, or copied to every same-size image of the
series in one click (or just the selected box). A slider / "Go to" box jumps
straight to any image. OCR findings are outlined as a guide. The rectangles come back in ORIGINAL
pixel coordinates, so the existing Clean step blanks them with the same no-OCR
path it uses for adjudicated suspects (``ocr.redact_boxes`` / ``imagefile.redact``).
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from .layout import fit_dialog
from .theme import MUTED
from .widgets import PAD

# The image is shown as large as the window allows; boxes are always stored in
# original pixel coordinates, so redaction is exact at any display size.
_MAX_UPSCALE = 3.0        # small frames (e.g. 256px MR) are enlarged to draw on
_BOX_COLOR = "#e05a5a"
_SEL_COLOR = "#ffd84d"    # the selected box (click a box to select it)
_HINT_IGNORED = "#8a8a8a"  # an OCR finding the user chose not to redact
_HINT_PHI, _HINT_SUSPECT = "#3fae5a", "#e0b040"   # OCR finding outlines


def load_display_image(path):
    """``(PIL RGB image, (width, height))`` for a DICOM or plain-image instance.

    For DICOM the representative (first) frame is shown; a drawn box applies to
    every frame when cleaned, matching how burned-in overlays repeat.
    """
    from PIL import Image
    from .. import imagefile
    p = str(path)
    if imagefile.is_image(p):
        with Image.open(p) as im:
            rgb = im.convert("RGB")
        return rgb, rgb.size
    from pydicom import dcmread
    from ..engine import ocr
    ds = dcmread(p, force=True)
    ocr._ensure_transfer_syntax(ds)
    frame, _single = ocr._representative_frame(ds.pixel_array)
    im = Image.fromarray(ocr._to_uint8(frame))
    if im.mode != "RGB":
        im = im.convert("RGB")
    return im, im.size


class BoxEditor(ctk.CTkToplevel):
    """Modal annotator over a series' images. After ``wait_window`` read
    ``.result``: ``None`` if cancelled, else ``{path: {"boxes": [(y0,y1,x0,x1),
    ...], "redact_all": bool, "drop": bool}}`` for every image of every series
    offered (an empty entry means nothing to apply). Boxes are in original
    pixels. ``series`` - optional ``[(label, paths), ...]`` - adds a series
    selector; ``paths`` is the series shown first."""

    def __init__(self, master, paths, existing: dict | None = None,
                 findings: dict | None = None, start: int = 0,
                 series: list | None = None, display: dict | None = None):
        super().__init__(master)
        self.title("Edit redactions")
        self.result = None
        self._paths = [str(p) for p in paths]
        self._series = [(str(lbl), [str(p) for p in ps])
                        for lbl, ps in (series or []) if ps]
        if not any(ps == self._paths for _l, ps in self._series):
            self._series.insert(0, ("This series", self._paths))
        existing = existing or {}
        all_paths = [p for _l, ps in self._series for p in ps]
        self._entries = {p: {"boxes": list((existing.get(p) or {}).get("boxes")
                                           or []),
                             "redact_all": bool((existing.get(p) or {})
                                                .get("redact_all")),
                             "drop": bool((existing.get(p) or {}).get("drop"))}
                         for p in all_paths}
        self._findings = findings or {}
        # Findings the user chose not to redact, per path (by index).
        self._ign = {p: {k for k, f in enumerate(self._findings.get(p, ()))
                         if f.get("ignored")} for p in all_paths}
        # Show an image's corrected copy, once written, so redactions already
        # applied are visible (and new boxes stack on them).
        self._display = {str(k): str(v) for k, v in (display or {}).items()}
        self._sizes: dict[str, tuple] = {}
        self._idx = max(0, min(start, len(self._paths) - 1))
        self._drag_start = None
        self._temp = None
        self._photo = None
        self._sel: int | None = None       # selected box index on this image
        self._fsel: int | None = None      # or selected OCR finding index
        self._slide_job = None

        self.info_lbl = ctk.CTkLabel(
            self, anchor="w", text_color=MUTED, justify="left",
            text="Drag to draw boxes over PHI OCR missed. Click a box or an "
                 "outline to select it: Copy / Delete then act on it alone (an "
                 "ignored outline turns gray and is not redacted). Outlines: "
                 "green = PHI found, yellow = suspect.", wraplength=900)
        self.info_lbl.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(PAD, 2))

        nav = ctk.CTkFrame(self, fg_color="transparent")
        nav.grid(row=1, column=0, sticky="ew", padx=PAD)
        self.prev_btn = ctk.CTkButton(nav, text="◀", width=36,
                                      command=lambda: self._go(-1))
        self.prev_btn.pack(side="left")
        self.next_btn = ctk.CTkButton(nav, text="▶", width=36,
                                      command=lambda: self._go(1))
        self.next_btn.pack(side="left", padx=(4, 0))
        self.pos_lbl = ctk.CTkLabel(nav, text="", anchor="w")
        self.pos_lbl.pack(side="left", padx=PAD)
        # Copy this image's boxes to other images: "all", or a list / ranges
        # ("1-20, 25, 30-40") to leave a few out. Clear image undoes it on one.
        self.copy_range = ctk.CTkEntry(nav, width=150,
                                       placeholder_text="all  (or 1-20, 25)")
        self.copy_range.pack(side="right")
        self.copy_btn = ctk.CTkButton(
            nav, text="Copy boxes to images:", width=170, fg_color="gray40",
            command=self._copy_to_all)
        self.copy_btn.pack(side="right", padx=(0, 6))
        for key, step in (("<Left>", -1), ("<Right>", 1), ("<Prior>", -10),
                          ("<Next>", 10)):
            self.bind(key, lambda e, s_=step: self._key_go(e, s_))
        self.bind("<Home>", lambda e: self._key_go(e, -len(self._paths)))
        self.bind("<End>", lambda e: self._key_go(e, len(self._paths)))
        self.bind("<Delete>", self._key_delete)
        self.bind("<BackSpace>", self._key_delete)

        # Switch series without closing; edits on every series are kept.
        if len(self._series) > 1:
            srow = ctk.CTkFrame(self, fg_color="transparent")
            srow.grid(row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 2))
            ctk.CTkLabel(srow, text="Series:").pack(side="left", padx=(0, 4))
            self._series_labels = [lbl for lbl, _p in self._series]
            cur = next(lbl for lbl, ps in self._series if ps == self._paths)
            self.series_var = ctk.StringVar(value=cur)
            self.series_menu = ctk.CTkOptionMenu(
                srow, values=self._series_labels, variable=self.series_var,
                width=320, dynamic_resizing=False, command=self._pick_series)
            self.series_menu.pack(side="left")
            # The selector takes the top row; the help text moves to the foot.
            self.info_lbl.grid_configure(row=6, pady=(0, PAD))

        # Jump anywhere: drag the slider, or type an image number + Enter.
        jump = ctk.CTkFrame(self, fg_color="transparent")
        jump.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(4, 0))
        n = len(self._paths)
        self.slider = ctk.CTkSlider(jump, from_=1, to=max(2, n),
                                    number_of_steps=max(1, n - 1),
                                    command=self._on_slide)
        self.slider.pack(side="left", fill="x", expand=True)
        if n < 2:
            self.slider.configure(state="disabled")
        self.goto_entry = ctk.CTkEntry(jump, width=60, placeholder_text="#")
        self.goto_entry.pack(side="right")
        self.goto_entry.bind("<Return>", lambda _e: self._goto_typed())
        ctk.CTkLabel(jump, text="Go to image:").pack(side="right",
                                                     padx=(PAD, 4))

        # The stage takes the window's spare room; the canvas inside it is
        # exactly the image, so every canvas point is an image point.
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        self.stage = tk.Frame(self, width=480, height=310,
                              background="#111111")
        self.stage.grid(row=3, column=0, sticky="nsew", padx=PAD, pady=4)
        self.canvas = tk.Canvas(self.stage, highlightthickness=0,
                                cursor="crosshair", background="#111111")
        self.canvas.place(relx=0.5, rely=0.5, anchor="center")
        self._img = None
        self._fit_job = None
        self.stage.bind("<Configure>", self._on_stage)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=4, column=0, sticky="ew", padx=PAD, pady=PAD)
        self.whole_btn = ctk.CTkButton(bar, text="Redact whole image", width=150,
                                       fg_color="#b5651d", hover_color="#c8761f",
                                       command=self._toggle_whole)
        self.whole_btn.pack(side="left")
        ctk.CTkButton(bar, text="Undo last", width=90, fg_color="gray40",
                      command=self._undo).pack(side="left", padx=PAD)
        self.del_btn = ctk.CTkButton(bar, text="Delete box", width=90,
                                     fg_color="gray40", state="disabled",
                                     command=self._delete_selected)
        self.del_btn.pack(side="left", padx=(0, PAD))
        ctk.CTkButton(bar, text="Clear image", width=100, fg_color="gray40",
                      command=self._clear).pack(side="left")
        self.drop_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(bar, text="Exclude this image from output",
                        variable=self.drop_var,
                        command=self._toggle_drop).pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Save", width=90,
                      command=self._save).pack(side="right")
        ctk.CTkButton(bar, text="Cancel", width=80, fg_color="gray40",
                      command=self._cancel).pack(side="right", padx=PAD)

        self.count_lbl = ctk.CTkLabel(self, text="", anchor="w",
                                      text_color=MUTED)
        self.count_lbl.grid(row=5, column=0, sticky="ew", padx=PAD,
                            pady=(0, PAD))

        fit_dialog(self, 1180, 940)
        self.update_idletasks()              # the stage gets its real size
        if not self._load():
            self.after(0, self.destroy)
            return
        self.transient(master)
        self.update_idletasks()
        self.grab_set()
        self.focus_set()

    # -- images -----------------------------------------------------------
    @property
    def _path(self) -> str:
        return self._paths[self._idx]

    @property
    def _entry(self) -> dict:
        return self._entries[self._path]

    def _load(self) -> bool:
        """Show the current image; False if it cannot be read."""
        try:
            img, (w, h) = load_display_image(
                self._display.get(self._path, self._path))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Edit redactions",
                                 f"Could not open the image:\n{exc}",
                                 parent=self.master)
            return False
        self._img_w, self._img_h = w, h
        self._sizes[self._path] = (w, h)
        self._img = img
        self._fit_image()
        self.drop_var.set(self._entry["drop"])
        self.whole_btn.configure(text="Undo whole image"
                                 if self._entry["redact_all"]
                                 else "Redact whole image")
        n = len(self._paths)
        copy = ("  ·  corrected copy (applied redactions show black)"
                if self._path in self._display else "")
        self.pos_lbl.configure(text=f"Image {self._idx + 1} of {n}  ·  "
                                    f"{w}×{h}px  ·  {Path(self._path).name}"
                                    f"{copy}")
        self.prev_btn.configure(state="normal" if self._idx > 0 else "disabled")
        self.next_btn.configure(state="normal" if self._idx < n - 1
                                else "disabled")
        self.copy_btn.configure(state="normal" if n > 1 else "disabled")
        if n > 1:
            self.slider.set(self._idx + 1)
        self._sel = self._fsel = None
        self._redraw()
        return True

    def _fit_image(self) -> None:
        """Scale the current image to the stage."""
        from PIL import ImageTk
        w, h = self._img_w, self._img_h
        self._scale = min(max(50, self.stage.winfo_width()) / w,
                          max(50, self.stage.winfo_height()) / h,
                          _MAX_UPSCALE)
        dw, dh = max(1, int(w * self._scale)), max(1, int(h * self._scale))
        self._photo = ImageTk.PhotoImage(self._img.resize((dw, dh)))
        self.canvas.configure(width=dw, height=dh)

    def _on_stage(self, _e) -> None:
        """The window was resized: refit once it rests."""
        if self._fit_job is not None:
            self.after_cancel(self._fit_job)
        self._fit_job = self.after(100, self._refit)

    def _refit(self) -> None:
        self._fit_job = None
        if self._img is None:
            return
        if self._temp is not None:           # mid-drag: after the release
            self._on_stage(None)
            return
        self._fit_image()
        self._redraw()

    def _pick_series(self, label: str) -> None:
        """Show another series, at its first image with an OCR finding."""
        paths = next(ps for lbl, ps in self._series if lbl == label)
        if paths == self._paths:
            return
        old_paths, old_idx = self._paths, self._idx
        self._paths = paths
        self._idx = next((k for k, p in enumerate(paths)
                          if self._findings.get(p)), 0)
        n = len(paths)
        self.slider.configure(to=max(2, n), number_of_steps=max(1, n - 1),
                              state="normal" if n > 1 else "disabled")
        self.copy_range.delete(0, "end")     # ranges were for the old series
        if not self._load():
            self._paths, self._idx = old_paths, old_idx
            n = len(old_paths)
            self.slider.configure(to=max(2, n), number_of_steps=max(1, n - 1),
                                  state="normal" if n > 1 else "disabled")
            self.series_var.set(next(lbl for lbl, ps in self._series
                                     if ps == old_paths))
            self._load()

    def _go(self, step: int) -> None:
        self._goto(max(0, min(len(self._paths) - 1, self._idx + step)))

    def _goto(self, idx: int) -> None:
        if idx == self._idx or not 0 <= idx < len(self._paths):
            return
        old = self._idx
        self._idx = idx
        if not self._load():
            self._idx = old
            self._load()

    def _typing(self, e) -> bool:
        """True while the focus is in a text field (keys belong to it)."""
        w = self.focus_get()
        return isinstance(w, (tk.Entry, ctk.CTkEntry))

    def _key_go(self, e, step: int) -> None:
        if not self._typing(e):
            self._go(step)

    def _on_slide(self, value) -> None:
        # Load once the slider rests a moment, not for every pixel dragged.
        if self._slide_job is not None:
            self.after_cancel(self._slide_job)
        self._slide_job = self.after(
            120, lambda: (setattr(self, "_slide_job", None),
                          self._goto(int(round(float(value))) - 1)))

    def _goto_typed(self) -> None:
        text = self.goto_entry.get().strip()
        n = len(self._paths)
        try:
            k = int(text)
            if not 1 <= k <= n:
                raise ValueError
        except ValueError:
            messagebox.showerror("Go to image",
                                 f"Type an image number from 1 to {n}.",
                                 parent=self)
            return
        self.goto_entry.delete(0, "end")
        self.focus_set()                    # arrow keys navigate again
        self._goto(k - 1)

    def _image_size(self, path: str):
        if path not in self._sizes:
            try:
                self._sizes[path] = load_display_image(path)[1]
            except Exception:  # noqa: BLE001
                self._sizes[path] = None
        return self._sizes[path]

    def _copy_to_all(self) -> None:
        """Copy this image's boxes (or whole-image blank) to the chosen images
        of the same size - a fixed overlay sits at the same place on each."""
        src = self._entry
        if self._sel is not None and not src["redact_all"]:
            src = {"boxes": [src["boxes"][self._sel]], "redact_all": False}
        elif self._fsel is not None:             # an OCR finding's region
            f = self._findings[self._path][self._fsel]
            src = {"boxes": [tuple(f["box"])], "redact_all": False}
        if not src["boxes"] and not src["redact_all"]:
            messagebox.showinfo("Copy boxes", "Draw boxes on this image first.",
                                parent=self)
            return
        try:
            targets = parse_ranges(self.copy_range.get(), len(self._paths))
        except ValueError as exc:
            messagebox.showerror("Copy boxes", str(exc), parent=self)
            return
        size = (self._img_w, self._img_h)
        copied = skipped = 0
        for k in targets:
            p = self._paths[k]
            if p == self._path:
                continue
            if self._image_size(p) != size:
                skipped += 1
                continue
            e = self._entries[p]
            e["redact_all"] = src["redact_all"] or e["redact_all"]
            e["boxes"] = list(dict.fromkeys(e["boxes"] + src["boxes"]))
            copied += 1
        what = ("Selected box" if self._sel is not None or self._fsel is not None
                else "Boxes")
        msg = f"{what} copied to {copied} image(s)."
        if skipped:
            msg += f" {skipped} image(s) of a different size were skipped."
        self.count_lbl.configure(text=msg)

    # -- coordinate mapping ---------------------------------------------
    def _to_original(self, x0, y0, x1, y1) -> tuple:
        s = self._scale
        ox0, ox1 = sorted((int(x0 / s), int(x1 / s)))
        oy0, oy1 = sorted((int(y0 / s), int(y1 / s)))
        ox0, ox1 = max(0, ox0), min(self._img_w - 1, ox1)
        oy0, oy1 = max(0, oy0), min(self._img_h - 1, oy1)
        return (oy0, oy1, ox0, ox1)                 # (y0, y1, x0, x1)

    def _to_display(self, box) -> tuple:
        y0, y1, x0, x1 = box
        s = self._scale
        return (x0 * s, y0 * s, (x1 + 1) * s, (y1 + 1) * s)

    # -- drawing --------------------------------------------------------
    def _on_press(self, e) -> None:
        if self._entry["redact_all"]:
            return
        self._drag_start = (e.x, e.y)
        self._temp = self.canvas.create_rectangle(
            e.x, e.y, e.x, e.y, outline=_BOX_COLOR, width=2)

    def _on_drag(self, e) -> None:
        if self._temp is not None and self._drag_start:
            x0, y0 = self._drag_start
            self.canvas.coords(self._temp, x0, y0, e.x, e.y)

    def _on_release(self, e) -> None:
        if self._temp is None or not self._drag_start:
            return
        x0, y0 = self._drag_start
        self.canvas.delete(self._temp)
        self._temp = None
        self._drag_start = None
        if abs(e.x - x0) < 4 or abs(e.y - y0) < 4:     # a click: select
            hit = self._box_at(e.x, e.y)
            if hit is not None:
                self._sel = None if hit == self._sel else hit
                self._fsel = None
            else:
                fhit = self._finding_at(e.x, e.y)
                self._fsel = None if fhit == self._fsel else fhit
                self._sel = None
            self._redraw()
            return
        self._entry["boxes"].append(self._to_original(x0, y0, e.x, e.y))
        self._sel = self._fsel = None
        self._redraw()

    def _finding_at(self, x, y):
        """Index of the smallest OCR finding outline under display point x, y."""
        best, area = None, None
        for k, f in enumerate(self._findings.get(self._path, ())):
            dx0, dy0, dx1, dy1 = self._to_display(f["box"])
            if dx0 - 3 <= x <= dx1 + 3 and dy0 - 3 <= y <= dy1 + 3:
                a = (dx1 - dx0) * (dy1 - dy0)
                if area is None or a < area:
                    best, area = k, a
        return best

    def _box_at(self, x, y):
        """Index of the top-most (last drawn) box under display point x, y."""
        for k in range(len(self._entry["boxes"]) - 1, -1, -1):
            dx0, dy0, dx1, dy1 = self._to_display(self._entry["boxes"][k])
            if dx0 - 3 <= x <= dx1 + 3 and dy0 - 3 <= y <= dy1 + 3:
                return k
        return None

    def _redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        c.create_image(0, 0, anchor="nw", image=self._photo)
        ign = self._ign.get(self._path, set())
        for k, f in enumerate(self._findings.get(self._path, ())):
            dx0, dy0, dx1, dy1 = self._to_display(f["box"])
            color = (_HINT_IGNORED if k in ign else
                     _HINT_SUSPECT if f["category"] == "suspect" else _HINT_PHI)
            if k == self._fsel:
                c.create_rectangle(dx0, dy0, dx1, dy1, width=3, outline=_SEL_COLOR)
            c.create_rectangle(dx0, dy0, dx1, dy1, width=1,
                               dash=(1, 3) if k in ign else (3, 2), outline=color)
        e = self._entry
        if e["redact_all"]:
            w, h = c.winfo_reqwidth(), c.winfo_reqheight()
            c.create_rectangle(0, 0, w, h, fill="#000000", stipple="gray50",
                               outline=_BOX_COLOR, width=3)
            c.create_text(w / 2, h / 2, text="WHOLE IMAGE", fill=_BOX_COLOR,
                          font=("TkDefaultFont", 20, "bold"))
        else:
            for k, box in enumerate(e["boxes"]):
                dx0, dy0, dx1, dy1 = self._to_display(box)
                sel = k == self._sel
                c.create_rectangle(dx0, dy0, dx1, dy1,
                                   outline=_SEL_COLOR if sel else _BOX_COLOR,
                                   width=3 if sel else 2, fill="#000000",
                                   stipple="gray25")
        sel = self._sel is not None or self._fsel is not None
        self.copy_btn.configure(text="Copy selected box to:" if sel
                                else "Copy boxes to images:")
        if self._fsel is not None:
            self.del_btn.configure(state="normal", text="Restore finding"
                                   if self._fsel in ign else "Ignore finding")
        else:
            self.del_btn.configure(state="normal" if sel else "disabled",
                                   text="Delete box")
        self._update_count()

    def _update_count(self) -> None:
        e = self._entry
        if e["drop"]:
            here = "This image will be excluded from the output."
        elif e["redact_all"]:
            here = "Whole image will be blacked out."
        else:
            n = len(e["boxes"])
            here = f"{n} box(es) on this image." if n else "No boxes on this image."
        def touched(p):
            v = self._entries[p]
            return v["boxes"] or v["redact_all"] or v["drop"]
        edited = sum(1 for p in self._paths if touched(p))
        text = f"{here}   ·   {edited} of {len(self._paths)} image(s) edited"
        if len(self._series) > 1:
            total = sum(1 for p in self._entries if touched(p))
            text += f" in this series  ·  {total} across all series"
        self.count_lbl.configure(text=text)

    def _toggle_whole(self) -> None:
        e = self._entry
        e["redact_all"] = not e["redact_all"]
        self.whole_btn.configure(
            text="Undo whole image" if e["redact_all"] else "Redact whole image")
        self._redraw()

    def _toggle_drop(self) -> None:
        self._entry["drop"] = bool(self.drop_var.get())
        self._update_count()

    def _undo(self) -> None:
        if self._entry["boxes"]:
            self._entry["boxes"].pop()
            self._sel = None
            self._redraw()

    def _delete_selected(self) -> None:
        if self._fsel is not None:
            f = self._findings[self._path][self._fsel]
            ign = self._ign.setdefault(self._path, set())
            if f.get("cleaned") and self._fsel not in ign:
                messagebox.showinfo(
                    "Ignore finding", "This region is already blacked out in "
                    "the corrected copy, so it can't be undone here.",
                    parent=self)
                return
            ign.symmetric_difference_update({self._fsel})
            self._redraw()
            return
        if self._sel is not None and self._sel < len(self._entry["boxes"]):
            del self._entry["boxes"][self._sel]
        self._sel = None
        self._redraw()

    def _key_delete(self, e) -> None:
        if not self._typing(e):
            self._delete_selected()

    def _clear(self) -> None:
        e = self._entry
        e["boxes"], e["redact_all"], e["drop"] = [], False, False
        self._sel = self._fsel = None
        self.drop_var.set(False)
        self.whole_btn.configure(text="Redact whole image")
        self._redraw()

    # -- finish ---------------------------------------------------------
    def _save(self) -> None:
        out = {}
        for p, e in self._entries.items():
            boxes = list(e["boxes"])
            if e["redact_all"]:            # one full-image box covers it all
                size = self._image_size(p)
                if size:
                    boxes = [(0, size[1] - 1, 0, size[0] - 1)]
            out[p] = {"boxes": boxes, "redact_all": e["redact_all"],
                      "drop": e["drop"], "ignored": sorted(self._ign.get(p, ()))}
        self.result = out
        self.grab_release()
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.grab_release()
        self.destroy()


def parse_ranges(text: str, n: int) -> list[int]:
    """'all' / '' -> every index; '1-20, 25' -> 0-based indexes (1-based in)."""
    text = (text or "").strip().lower()
    if text in ("", "all"):
        return list(range(n))
    out: set[int] = set()
    for part in text.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        lo, _, hi = part.partition("-")
        try:
            a, b = int(lo), int(hi or lo)
        except ValueError:
            raise ValueError(f"Not an image number or range: “{part}”. "
                             "Use e.g. 1-20, 25.") from None
        if a > b:
            a, b = b, a
        if a < 1 or b > n:
            raise ValueError(f"Images are numbered 1 to {n}.")
        out.update(range(a - 1, b))
    return sorted(out)


def edit_redactions(master, paths, existing: dict | None = None,
                    findings: dict | None = None,
                    start: int = 0, series: list | None = None,
                    display: dict | None = None) -> dict | None:
    """Open the annotator modally over ``paths`` (plus a selector for the other
    ``series``); return ``{path: entry}`` or ``None`` if cancelled."""
    editor = BoxEditor(master, paths, existing, findings, start, series,
                       display)
    if not editor.winfo_exists():            # failed to load the image
        return None
    master.wait_window(editor)
    return editor.result
