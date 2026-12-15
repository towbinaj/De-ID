"""Unattended command line: run a saved profile on files / folders / ZIPs.

Made for Windows Task Scheduler and scripts::

    De-ID-cli.exe run --profile "Trial A" --input D:\\drop --output E:\\out
    De-ID-cli.exe run --profile "Trial A" --input D:\\drop --output E:\\out \\
        --send "Research PACS" --skip-done --report E:\\out\\last-run.json
    De-ID-cli.exe profiles
    De-ID-cli.exe destinations

It does what De-ID a Copy does (same engine, pre-run checks, PHI check,
pseudonym index, crosswalk, quarantine and optional send), without asking:
anything the window would ask about makes it stop instead, unless a flag
says to go ahead. Console output, the log and the ``--report`` JSON hold
counts and paths the user chose, never tag values or input file names.

Exit codes: 0 done, 1 some files or sends failed, 2 not started (bad
arguments, unknown profile / destination, nothing to do, or a pre-run check
that needs a decision), 3 the PHI check flagged possible leaks (the output
is written; it is not sent unless ``--send-despite-leaks``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

OK, FAILED, NOT_STARTED, LEAKS = 0, 1, 2, 3

VERBS = ("run", "profiles", "destinations", "help")


class _Out:
    """print() that survives a windowed exe (no console: stdout is None)."""

    def __init__(self, stream=None):
        self.stream = stream if stream is not None else sys.stdout

    def __call__(self, text: str = "") -> None:
        if self.stream is None:
            return
        try:
            self.stream.write(text + "\n")
            self.stream.flush()
        except (OSError, ValueError):
            pass


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="De-ID-cli",
        description="Run De-ID without the window (e.g. from Task "
                    "Scheduler). Exit codes: 0 done, 1 some files or sends "
                    "failed, 2 not started, 3 PHI check flagged possible "
                    "leaks.")
    sub = p.add_subparsers(dest="verb")
    r = sub.add_parser("run", help="De-identify a copy of files / folders / "
                       "ZIPs with a saved profile (like De-ID a Copy).")
    r.add_argument("--profile", help="saved profile name (default: the "
                   "active profile)")
    r.add_argument("--input", action="append", required=True,
                   metavar="PATH", help="file, folder or .zip; repeatable")
    r.add_argument("--output", metavar="DIR", help="output folder (default: "
                   "the profile's, else the data folder's output/)")
    r.add_argument("--send", metavar="DESTINATION", help="then C-STORE the "
                   "output to this saved destination")
    r.add_argument("--skip-done", action="store_true", help="skip input "
                   "files this profile already processed (same path, size "
                   "and time); for re-running on a drop folder")
    r.add_argument("--report", metavar="FILE", help="write a JSON summary "
                   "(counts and paths only)")
    r.add_argument("--accept-warnings", action="store_true",
                   help="run even when a pre-run check would ask (e.g. "
                   "patients merging, OCR engine missing); refusals still "
                   "stop the run")
    r.add_argument("--send-despite-leaks", action="store_true",
                   help="send even if the PHI check flagged possible leaks")
    sub.add_parser("profiles", help="list saved profiles")
    sub.add_parser("destinations", help="list saved destinations")
    sub.add_parser("help", help="show this help")
    return p


def main(argv: list[str], *, stdout=None) -> int:
    out = _Out(stdout)
    parser = _parser()
    if not argv or argv[0] in ("help", "-h", "--help"):
        out(parser.format_help())
        return OK
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:          # argparse: bad arguments
        out(parser.format_usage())
        return NOT_STARTED if exc.code else OK
    import logging
    from .logging_setup import setup
    root = setup()
    for h in root.handlers:          # the console shows our own lines; the
        if type(h) is logging.StreamHandler:     # log file keeps INFO
            h.setLevel(logging.WARNING)
    if args.verb == "profiles":
        from .project import ProjectStore
        for name in ProjectStore().names():
            out(name)
        return OK
    if args.verb == "destinations":
        from . import config
        for n in config.load_destinations():
            out(n.name)
        return OK
    return _run(args, out)


# -- run ------------------------------------------------------------------------
def _ledger_path(project_name: str) -> Path:
    from . import paths
    from .project import _slug
    d = paths.data_dir() / "cli"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_slug(project_name)}-done.txt"


def _fingerprint(f: Path) -> str:
    """A one-way key for an input file (paths can be PHI: never stored)."""
    from .engine import fileops
    split = fileops.zip_split(f)
    try:
        st = (split[0] if split else f).stat()
        stamp = f"{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        stamp = "?"
    raw = f"{Path(f).resolve() if not split else f}|{stamp}"
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


def _load_ledger(path: Path) -> set:
    try:
        return set(path.read_text(encoding="utf-8").split())
    except OSError:
        return set()


def _run(args, out) -> int:
    from . import config, crosswalk, paths, preflight
    from .engine import fileops, fileproc, phicheck, scan
    from .engine.pseudonyms import PseudonymIndex
    from .logging_setup import get_logger
    from .project import ProjectStore, _slug
    log = get_logger("cli")

    settings = config.Settings.load()
    store = ProjectStore()
    name = args.profile or settings.active_project
    project = store.load(name) if name else None
    if project is None:
        out(f"Profile not found: {name or '(no active profile)'}. "
            "List them with: De-ID-cli profiles")
        return NOT_STARTED

    node = None
    if args.send:
        node = next((n for n in config.load_destinations()
                     if n.name == args.send), None)
        if node is None:
            out(f"Destination not found: {args.send}. List them with: "
                "De-ID-cli destinations")
            return NOT_STARTED

    files: list[Path] = []
    notes: list[str] = []
    for raw in args.input:
        p = Path(raw)
        if not p.exists():
            out(f"Input not found: {raw}")
            return NOT_STARTED
        if p.is_file() and not fileops.is_zip(p):
            files.append(p)
        else:
            files.extend(fileops.find_dicom_files(p, zips=True, notes=notes))
    files = list(dict.fromkeys(files))
    for note in notes:              # "<zip name>: ..." - name stays off the log
        out(note)
        log.info("A ZIP file: %s", note.partition(": ")[2])

    ledger = _ledger_path(project.name) if args.skip_done else None
    done_keys = _load_ledger(ledger) if ledger else set()
    keyed = [(f, _fingerprint(f)) for f in files] if ledger else []
    if ledger:
        before = len(files)
        keyed = [(f, k) for f, k in keyed if k not in done_keys]
        files = [f for f, _k in keyed]
        if before - len(files):
            out(f"Skipping {before - len(files):,} file(s) already done.")

    summary = {"profile": project.name, "started": datetime.now().isoformat(
        timespec="seconds"), "files": len(files)}
    if not files:
        out("Nothing new to process." if ledger and keyed == [] and
            done_keys else "No DICOM files to process.")
        summary["result"] = "nothing to do"
        _report(args.report, summary, out)
        return NOT_STARTED if not ledger else OK

    # Pre-run checks: the same ones the window shows.
    preview = scan.scan_files(files, project.effective_drop_rules())
    pf = preflight.check(project, preflight.DEID, scan=preview)
    if pf.refusal is not None:
        out(f"Not started - {pf.refusal.title}: {pf.refusal.message}")
        summary["result"] = f"refused: {pf.refusal.key}"
        _report(args.report, summary, out)
        return NOT_STARTED
    if pf.warnings:
        for w in pf.warnings:
            out(f"Warning - {w.title}: {w.message}")
        if not args.accept_warnings:
            out("Not started: add --accept-warnings to run anyway.")
            summary["result"] = "warnings: " + ", ".join(
                w.key for w in pf.warnings)
            _report(args.report, summary, out)
            return NOT_STARTED

    out_dir = Path(args.output or project.output_dir
                   or paths.data_dir() / "output")
    out(f"De-identifying {len(files):,} file(s) with “{project.name}” "
        f"-> {out_dir}")
    log.info("CLI run started [%s]: %d file(s)", project.name, len(files))

    index = PseudonymIndex()
    try:
        checker = phicheck.RunCheck(project)
        progress = {"last": 0}
        succeeded: set = set()

        def on_item(i, total, path, ok, _detail):
            if ok:
                succeeded.add(str(path))
            step = max(1, total // 20)
            if i == total or i - progress["last"] >= step:
                progress["last"] = i
                out(f"  {i:,}/{total:,}")

        res = fileproc.deidentify_files(
            files, out_dir, project.to_receiver_config(), on_item,
            pseudonymizer=project.build_pseudonymizer(index),
            drop_rules=project.effective_drop_rules(),
            quarantine_root=paths.quarantine_dir() / _slug(project.name),
            checker=checker)
    finally:
        index.close()

    summary.update({k: res[k] for k in ("ok", "failed", "dropped",
                                         "quarantined", "duplicates")})
    summary["output"] = str(out_dir)
    out(f"Done - de-identified {res['ok']:,}, dropped {res['dropped']:,}, "
        f"quarantined {res['quarantined']:,}, failed {res['failed']:,}.")
    log.info("CLI run finished: de-identified %d, dropped %d, quarantined "
             "%d, failed %d", res["ok"], res["dropped"], res["quarantined"],
             res["failed"])

    if res.get("crosswalk"):
        path = crosswalk.default_path(project.name)
        try:
            crosswalk.write_crosswalk_csv(res["crosswalk"], path)
            out(f"Re-ID crosswalk (PHI, keep secure): {path}")
            summary["crosswalk"] = str(path)
        except OSError as exc:
            out(f"Could not write the crosswalk: {type(exc).__name__}")

    summary["phi_check"] = {"checked": checker.checked,
                            "leaks": checker.leaks,
                            "reviews": checker.reviews}
    if checker.checked:
        out(checker.summary())
        log.info(checker.summary())
        try:
            report = checker.write_report(project.name)
            if report is not None:
                out(f"PHI check report (PHI, local only): {report}")
        except OSError:
            pass

    # Remember what was processed (de-identified, dropped or quarantined);
    # failed files are tried again on the next --skip-done run.
    if ledger:
        try:
            with open(ledger, "a", encoding="utf-8") as fh:
                for f, k in keyed:
                    if str(f) in succeeded:
                        fh.write(k + "\n")
        except OSError as exc:
            out(f"Could not update the done list: {type(exc).__name__}")

    code = FAILED if res["failed"] else OK
    leaks = checker.leaks
    if leaks:
        code = LEAKS

    if node is not None and res["written"]:
        if leaks and not args.send_despite_leaks:
            out(f"Not sent to {node.name}: the PHI check flagged {leaks:,} "
                "possible leak(s). Review them, then send, or use "
                "--send-despite-leaks.")
            summary["sent"] = 0
        else:
            from .sendjob import SendJob
            out(f"Sending {len(res['written']):,} file(s) to {node.name}...")
            job = SendJob(settings.my_aetitle, node, res["written"])
            sent = job.run()
            failed = len(job.to_retry())
            summary.update({"sent": sent.sent, "send_failed": failed})
            out(f"Sent {sent.sent:,}" + (f", {failed:,} failed." if failed
                                         else "."))
            log.info("CLI send: sent %d, failed %d", sent.sent, failed)
            if failed and code == OK:
                code = FAILED

    summary["exit_code"] = code
    summary["finished"] = datetime.now().isoformat(timespec="seconds")
    _report(args.report, summary, out)
    return code


def _report(path, summary: dict, out) -> None:
    if not path:
        return
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    except OSError as exc:
        out(f"Could not write the report: {type(exc).__name__}")
