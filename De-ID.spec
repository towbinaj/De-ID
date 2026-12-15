# PyInstaller spec for De-ID (onedir).
# Build:  pyinstaller De-ID.spec --noconfirm --clean
# Output: dist/De-ID/De-ID.exe  (a folder; double-click the exe inside it)
#
# onedir (not onefile) by design: faster launch/close, and room for a bundled
# Tesseract OCR engine without re-extracting ~100 MB to %TEMP% each run.

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata
import os

datas = []
binaries = []
hiddenimports = []

# App icon (drawn by scripts/make_icon.py, committed): the .ico is the exe's
# icon (taskbar / Explorer) and, with the .png, the window icon at runtime.
_icon = os.path.join("assets", "icon.ico")
for _f in (_icon, os.path.join("assets", "icon.png")):
    if os.path.exists(_f):
        datas.append((_f, "assets"))

# Bundled CTP-style known-region pixel library (MIRC CTP DicomPixelAnonymizer),
# committed in the repo. Shipped as data so pixelregions.default_rules() can load
# it in the frozen app; located via paths.resource_dir() at runtime.
_regions = os.path.join("deid", "engine", "recipes")
if os.path.isdir(_regions):
    for _f in os.listdir(_regions):
        if _f.endswith(".script"):
            datas.append((os.path.join(_regions, _f), _regions))

# Bundled Tesseract OCR engine (tesseract.exe + the DLLs it loads + tessdata),
# staged by scripts/fetch_tesseract.py; not in git. Release builds always
# include it (scripts/check_bundle.py fails the build otherwise). If absent,
# OCR falls back to a system-installed / PATH tesseract; with neither, runs
# that have OCR on warn first. Tesseract
# runs as a subprocess, so bundling it is just data files - no native-lib import.
# Added to a.datas AFTER Analysis (below): passed in as Analysis datas,
# PyInstaller would scan these DLLs and copy them a second time into
# _internal/ (about 100 MB of duplicates).
tesseract_files = []
for _root, _dirs, _files in os.walk(os.path.join("assets", "tesseract")):
    for _f in _files:
        _src = os.path.join(_root, _f)
        tesseract_files.append((_src, _src, "DATA"))

# Bundled OHIF viewer build (static web app), staged by scripts/fetch_ohif.py;
# not in git. If absent, the Pixel PHI Scan's "View" buttons are hidden (OCR-only
# review still works) and the Viewer tool explains how to add it. Served
# offline from 127.0.0.1 by deid/ohif.py.
for _root, _dirs, _files in os.walk(os.path.join("assets", "ohif-viewer")):
    for _f in _files:
        datas.append((os.path.join(_root, _f), _root))

# CustomTkinter ships theme JSON + assets; tkinterdnd2 ships the tkdnd binaries.
for pkg in ("customtkinter", "tkinterdnd2"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# pynetdicom registers SOP classes dynamically; pull in all submodules.
hiddenimports += collect_submodules("pynetdicom")
hiddenimports += collect_submodules("pydicom")
hiddenimports += collect_submodules("openpyxl")   # master lists (.xlsx)

# dicom-anonymizer (PS3.15 Basic Profile) ships action-table data files.
_da, _db, _dh = collect_all("dicomanonymizer")
datas += _da
binaries += _db
hiddenimports += _dh

# Compressed-pixel decoders (OCR/preview on compressed images). pylibjpeg
# discovers its plugins via entry-point metadata, so collect the packages AND
# their metadata, plus the compiled plugin modules and pydicom's pixel handlers.
for pkg in ("pylibjpeg", "pylibjpeg_libjpeg", "pylibjpeg_openjpeg"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
for dist in ("pylibjpeg", "pylibjpeg-libjpeg", "pylibjpeg-openjpeg"):
    try:
        datas += copy_metadata(dist)
    except Exception:
        pass
hiddenimports += ["openjpeg", "libjpeg"]
hiddenimports += collect_submodules("pydicom.pixels")
hiddenimports += collect_submodules("pydicom.pixel_data_handlers")

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "tkinter.test", "test",
              "PIL._avif", "PIL.AvifImagePlugin"],
    noarchive=False,
)

a.datas += tesseract_files     # plain copies, no dependency analysis
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,       # onedir: binaries/datas go in COLLECT below
    name="De-ID",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,               # windowed GUI; no console flashes on launch
    disable_windowed_traceback=False,
    icon=_icon if os.path.exists(_icon) else None,
)

# The same program as a console app, for scripts / Task Scheduler
# (``De-ID-cli.exe run ...``): its output shows, and callers wait for its exit
# code (a windowed exe returns to the prompt at once). main.py routes it to
# deid/cli.py by its name.
exe_cli = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="De-ID-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    icon=_icon if os.path.exists(_icon) else None,
)

coll = COLLECT(
    exe,
    exe_cli,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="De-ID",
)

# Ship the licenses at the top of the app folder, next to De-ID.exe, so the
# released zip carries them (MIT for De-ID; third-party terms incl. GPL parts).
import shutil
for _f in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
    if os.path.exists(_f):
        shutil.copy2(_f, os.path.join(DISTPATH, "De-ID", _f))
