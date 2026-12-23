"""Fail the build if the packaged app is missing a component, or its bundled
OCR engine can't read text.

    python scripts/check_bundle.py dist/De-ID/_internal

Uses the same component list the installed app checks at run time
(``deid/components.py``), then runs the BUNDLED ``tesseract.exe`` through the
app's own OCR code on a synthetic image. That proves every DLL and data file
it needs was packaged (``fetch_tesseract.py`` leaves out the DLLs it believes
are unused). When the console twin ``De-ID-cli.exe`` sits next to the
``_internal`` folder it must start and answer ``profiles`` (exit 0).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def check(bundle: Path, *, run_ocr: bool = True) -> list[str]:
    from deid import components
    problems = [f"missing: {name}" for name in components.missing(bundle)]
    if problems or not run_ocr:
        return problems
    exe = bundle / "assets" / "tesseract" / "tesseract.exe"
    os.environ["DEID_TESSERACT"] = str(exe)
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from deid.engine import ocr
    if ocr.tesseract_path() != str(exe):
        return [f"OCR resolved to {ocr.tesseract_path()}, not the bundle"]
    im = Image.new("L", (900, 160), 255)
    ImageDraw.Draw(im).text((20, 40), "PATIENT SMITH 12345", fill=0,
                            font=ImageFont.load_default(size=48))
    try:
        words = ocr._ocr_words(np.asarray(im), 0.0)
    except Exception as exc:  # noqa: BLE001
        return [f"bundled OCR failed to run: {exc}"]
    text = " ".join(str(w.get("text", "")) for w in words).upper()
    if "SMITH" not in text or "12345" not in text:
        return [f"bundled OCR did not read the test image (got {text!r})"]
    print(f"Bundled OCR read: {text}")
    return []


def check_cli(bundle: Path) -> list[str]:
    """Run ``De-ID-cli.exe profiles`` beside the bundle with a throwaway
    data folder. Skipped when there is no such exe (non-Windows builds)."""
    exe = bundle.parent / "De-ID-cli.exe"
    if not exe.is_file():
        return []
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as data:
        env = dict(os.environ, DEID_DATA=data)
        try:
            proc = subprocess.run([str(exe), "profiles"], env=env,
                                  capture_output=True, text=True,
                                  timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return [f"De-ID-cli.exe did not run: {exc}"]
    if proc.returncode != 0:
        return [f"De-ID-cli.exe profiles exited {proc.returncode}: "
                f"{(proc.stdout + proc.stderr).strip()[-400:]}"]
    print(f"De-ID-cli.exe profiles: {proc.stdout.strip()!r}")
    return []


def check_pool(bundle: Path) -> list[str]:
    """Run ``selfcheck-pool`` in both exes: a PHI scan on worker processes,
    which start the exe again. A missing ``freeze_support`` would open new
    copies of the app instead; the timeout catches that. Windows only."""
    import subprocess
    import tempfile
    problems = []
    for name in ("De-ID-cli.exe", "De-ID.exe"):
        exe = bundle.parent / name
        if not exe.is_file():
            continue
        with tempfile.TemporaryDirectory() as data:
            env = dict(os.environ, DEID_DATA=data)
            try:
                proc = subprocess.run([str(exe), "selfcheck-pool"], env=env,
                                      capture_output=True, text=True,
                                      timeout=180)
            except (OSError, subprocess.TimeoutExpired) as exc:
                problems.append(f"{name} selfcheck-pool did not finish: {exc}")
                continue
        if proc.returncode != 0:
            problems.append(f"{name} selfcheck-pool exited {proc.returncode}: "
                            f"{(proc.stdout + proc.stderr).strip()[-400:]}")
        else:
            print(f"{name} selfcheck-pool: {proc.stdout.strip() or 'OK'}")
    return problems


def main(argv) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    bundle = Path(argv[0])
    problems = check(bundle) + check_cli(bundle) + check_pool(bundle)
    for p in problems:
        print(f"::error::{p}")
    if problems:
        return 1
    print(f"Bundle complete: {bundle}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
