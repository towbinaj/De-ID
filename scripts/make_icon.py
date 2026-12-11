"""Draw the De-ID app icon (assets/icon.ico + assets/icon.png).

A sibling of the DICOM Toolkit's tile icon: a rounded square in De-ID's
identity colour framing a dark panel, with a head-and-shoulders silhouette
whose eyes are covered by a redaction bar - "de-identified". Drawn at 1024 px
and downsampled; the 16/24/32 px sizes use a bolder variant (thicker frame,
bigger figure) so they stay legible in the title bar and taskbar.

    python scripts/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

OUTER = (196, 84, 136)     # identity pink (nav "Profiles" colour, deepened)
INNER = (38, 22, 46)       # deep plum panel
FIGURE = (255, 255, 255)
BAR = (24, 14, 30)         # redaction bar
BAR_EDGE = (236, 128, 176)  # thin highlight so the bar reads on the panel

S = 1024


def _draw(bold: bool) -> Image.Image:
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    m = 24 if not bold else 0
    d.rounded_rectangle([m, m, S - m, S - m], radius=200, fill=OUTER)
    f = 150 if not bold else 120          # frame thickness
    d.rounded_rectangle([f, f, S - f, S - f], radius=110, fill=INNER)
    cx = S // 2
    # figure: head + shoulders, clipped to the panel
    hr = 150 if not bold else 175         # head radius
    hy = 440 if not bold else 430         # head centre
    fig = Image.new("L", (S, S), 0)
    fd = ImageDraw.Draw(fig)
    fd.ellipse([cx - hr, hy - hr, cx + hr, hy + hr], fill=255)
    sw = 290 if not bold else 330         # shoulder half-width
    top = hy + hr + (40 if not bold else 30)
    fd.rounded_rectangle([cx - sw, top, cx + sw, top + 2 * sw],
                         radius=sw, fill=255)
    panel = Image.new("L", (S, S), 0)
    ImageDraw.Draw(panel).rounded_rectangle([f, f, S - f, S - f],
                                            radius=110, fill=255)
    fig = Image.composite(fig, Image.new("L", (S, S), 0), panel)
    im.paste(FIGURE, (0, 0), fig)
    # redaction bar across the eyes, overhanging the head
    bh = 96 if not bold else 130
    bw = hr + (120 if not bold else 110)
    by = hy - (30 if not bold else -5)
    e = 18 if not bold else 0
    if e:
        d.rounded_rectangle([cx - bw - e, by - bh // 2 - e,
                             cx + bw + e, by + bh // 2 + e],
                            radius=24, fill=BAR_EDGE)
    d.rounded_rectangle([cx - bw, by - bh // 2, cx + bw, by + bh // 2],
                        radius=16, fill=BAR if e else OUTER)
    return im


def main() -> None:
    out = Path(__file__).resolve().parent.parent / "assets"
    out.mkdir(exist_ok=True)
    fine, bold = _draw(False), _draw(True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [(bold if s <= 32 else fine).resize((s, s), Image.LANCZOS)
              for s in sizes]
    # Classic BMP (DIB) frames, not Pillow's default PNG-compressed ones: Tk's
    # Windows .ico reader (wm iconbitmap) parses each frame as a DIB header,
    # so PNG frames give it nonsense sizes and the taskbar's large icon can
    # fall back to the old default. The shell reads BMP frames everywhere.
    frames[-1].save(out / "icon.ico", sizes=[(s, s) for s in sizes],
                    append_images=frames[:-1], bitmap_format="bmp")
    fine.resize((256, 256), Image.LANCZOS).save(out / "icon.png")
    print("wrote", out / "icon.ico", "and", out / "icon.png")


if __name__ == "__main__":
    main()
