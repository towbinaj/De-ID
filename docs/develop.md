# Develop and build (Windows)

```bash
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python main.py
```

Build the double-click app (a `dist/De-ID/` folder containing `De-ID.exe`):

```bash
.venv\Scripts\pyinstaller De-ID.spec --noconfirm --clean
```

Close a running `De-ID.exe` first: the folder can't be rebuilt while it runs.

The Viewer (and the Pixel PHI Scan review window) needs the OHIF build: run
`python scripts/fetch_ohif.py` once. It downloads the pinned `@ohif/app`
package from npm and checks its SHA-512; no Node is needed. CI does this for
releases.

To bundle the Tesseract OCR engine into the build, run
`python scripts/fetch_tesseract.py` first. It needs a local Tesseract install,
for example `winget install UB-Mannheim.TesseractOCR`.

Releases are cut by CI from a `[release]` marker in a commit subject on
`main` (see `CLAUDE.md`). The test suite runs first, on Windows with the
same Python as the build, and a release is only built if it passes. It also
runs on every push to any other branch and on pull requests.
