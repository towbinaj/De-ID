"""Entry point for De-ID.

Normal use: double-click the executable (or ``python main.py``) to open the GUI.
Unattended use: ``De-ID-cli.exe run ...`` (or ``python main.py run ...``);
see ``deid/cli.py``. ``De-ID-cli.exe`` is the same program built as a console
app, so its output shows and scripts can wait for its exit code.
"""

import sys


def _selfcheck() -> int:
    """Headless diagnostic: write step-by-step progress to selfcheck.txt so a
    crash (even a native abort) is pinpointed by the last line written."""
    from deid import paths
    out = paths.data_dir() / "selfcheck.txt"
    out.write_text("", encoding="utf-8")

    def w(line: str) -> None:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    w("start")
    w("building app...")
    try:
        from deid.gui.app import App
        app = App()
        app.withdraw()
        app.update()
        w("app built; select projects")
        app.select("projects")
        app.update()
        w("select rules")
        app.select("rules")
        app.update()
        w("rules OK")
        app.destroy()
    except Exception:  # noqa: BLE001
        import traceback
        w("APP EXCEPTION:\n" + traceback.format_exc())
    w("ocr check...")
    try:
        from deid.engine import ocr
        w(f"tesseract resolved: {ocr.tesseract_path()}")
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from pydicom.dataset import Dataset, FileMetaDataset
        from pydicom.uid import (generate_uid, ExplicitVRLittleEndian,
                                 SecondaryCaptureImageStorage)
        img = Image.new("L", (420, 100), 255)
        drw = ImageDraw.Draw(img)
        try:
            fnt = ImageFont.truetype("arial.ttf", 36)
        except Exception:  # noqa: BLE001
            fnt = ImageFont.load_default()
        drw.text((10, 30), "PATIENT SMITH JOHN", fill=0, font=fnt)
        arr = np.array(img)
        ds = Dataset()
        ds.Rows, ds.Columns = arr.shape
        ds.BitsAllocated = ds.BitsStored = 8
        ds.HighBit = 7
        ds.PixelRepresentation = 0
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.Modality = "OT"
        ds.SOPClassUID = SecondaryCaptureImageStorage
        ds.SOPInstanceUID = generate_uid()
        ds.PixelData = arr.tobytes()
        fm = FileMetaDataset()
        fm.MediaStorageSOPClassUID = ds.SOPClassUID
        fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        fm.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta = fm
        n = ocr.redact_burned_in_text(ds, min_confidence=0.5)
        w(f"ocr redacted regions: {n}")
    except Exception:  # noqa: BLE001
        import traceback
        w("OCR EXCEPTION:\n" + traceback.format_exc())
    w("done")
    return 0


def _is_cli_exe() -> bool:
    from pathlib import Path
    return Path(sys.executable).stem.lower().endswith("-cli") and \
        getattr(sys, "frozen", False)


def _selfcheck_pool() -> int:
    """Build check: a PHI scan on worker processes inside the packaged exe
    (each worker starts the exe again, which ``freeze_support`` must catch).
    Exit 0 only if the workers really read every file."""
    import tempfile
    from pathlib import Path
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid
    from deid.engine import headerscan as hs
    n = 40
    with tempfile.TemporaryDirectory() as d:
        for i in range(n):
            ds = Dataset()
            ds.PatientID, ds.PatientName = f"TR_{i % 4:03d}", "TRIAL^TEST"
            ds.StudyInstanceUID = f"2.25.{1000 + i % 4}"
            ds.SeriesInstanceUID = f"2.25.{2000 + i % 4}"
            ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, generate_uid()
            ds.file_meta = FileMetaDataset()
            ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
            ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
            ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
            ds.save_as(Path(d) / f"{i:03d}.dcm", enforce_file_format=True)
        hs.PROCESS_MIN, hs.CHUNK_FILES = 1, 5
        sc = hs.HeaderScan(workers=2)
        sc.scan(sorted(Path(d).glob("*.dcm")), Path(d))
    ok = sc.parallel and sc.files_read == n
    if sys.stdout is not None:
        print(f"pool: parallel={sc.parallel} read={sc.files_read}/{n}")
    return 0 if ok else 1


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "selfcheck-pool":
        return _selfcheck_pool()
    from deid.cli import VERBS
    if (argv and argv[0] in VERBS + ("-h", "--help")) or _is_cli_exe():
        from deid.cli import main as cli_main
        return cli_main(argv)
    if argv and argv[0] == "selfcheck":
        return _selfcheck()
    # Self-update swap helper: invoked on the freshly-extracted exe. It waits for
    # the old process to exit, swaps the new build into place, and relaunches.
    if argv and argv[0] == "apply-update" and len(argv) >= 4:
        from deid.updater import run_apply_update
        return run_apply_update(argv[1], int(argv[2]), argv[3])
    from deid.gui.icon import set_taskbar_identity
    set_taskbar_identity()      # before the first window exists
    from deid.gui.app import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    # First, before anything else: in the packaged app a worker process (the
    # PHI scan reads headers on several) starts this same exe, and this hands
    # it to multiprocessing instead of opening the app again.
    import multiprocessing
    multiprocessing.freeze_support()
    sys.exit(main())
