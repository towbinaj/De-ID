"""Optional bundles the official build ships, and a check that they are there.

The release workflow stages these before PyInstaller (``scripts/fetch_ohif.py``,
``scripts/fetch_tesseract.py``) and runs ``scripts/check_bundle.py`` on the
built folder; the installed app runs the same :func:`missing` check (see
``updater.missing_components``) so a component lost after install (antivirus
quarantine, a partial copy) is noticed and can be repaired by reinstalling the
official release.

Only the BUNDLED copy counts: a system-installed Tesseract on PATH still lets
OCR run, but must not hide that the app's own copy is gone. Standard library
only, so the build script can import it without the app's dependencies.
"""

from __future__ import annotations

from pathlib import Path

# (friendly name, files that must all exist, relative to the bundle root)
COMPONENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("OHIF viewer", ("assets/ohif-viewer/index.html",)),
    ("OCR engine (Tesseract)", ("assets/tesseract/tesseract.exe",
                                "assets/tesseract/tessdata/eng.traineddata")),
)


def missing(root: Path) -> list[str]:
    """Friendly names of the components not complete under ``root``."""
    root = Path(root)
    out = []
    for name, files in COMPONENTS:
        try:
            ok = all((root / f).is_file() for f in files)
        except OSError:
            ok = False
        if not ok:
            out.append(name)
    return out


def unavailable_text(name: str, script: str, *, frozen: bool | None = None) -> str:
    """What to tell the user when a bundled component can't be found.

    Built app: it was lost after install, so point at Repair. Source run:
    point the developer at the fetch script.
    """
    if frozen is None:
        from . import paths
        frozen = paths.is_frozen()
    if frozen:
        return (f"The {name} is missing from this installation (antivirus "
                "may have removed it).\n\nRepair it with “⚠ Repair components” "
                "in the bottom bar, or Settings → Check for updates; that "
                "reinstalls the official release and keeps your settings.")
    return (f"The {name} is not bundled in this source checkout.\n\n"
            f"Developers: run  python scripts/{script}")
