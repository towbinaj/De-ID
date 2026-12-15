"""DICOMweb client: QIDO-RS (query), WADO-RS (retrieve), STOW-RS (send).

A destination with ``kind == "dicomweb"`` is reached over HTTP(S) at its
``url`` (the service base, e.g. ``https://pacs.example.org/dicom-web``)
instead of a DICOM association. :mod:`deid.net.scu` hands such nodes to
the functions here, which return the same result types as their DIMSE
counterparts, so every workflow (Q/R De-ID, Echo All, sending) works with
either.

Standard library only (``urllib``). Retrieved studies stream to disk part by
part, so a large study never sits in memory. Nothing is logged here:
URLs carry query values (accession numbers, MRNs) and are PHI, and error
messages name the HTTP status, never the URL.
"""

from __future__ import annotations

import base64
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from pydicom import dcmread
from pydicom.dataset import Dataset

CHUNK = 1 << 20                 # read size while streaming a study
STOW_BATCH_BYTES = 64 << 20     # one STOW request holds up to this much...
STOW_BATCH_FILES = 100          # ...or this many files
_DICOM_JSON = "application/dicom+json"

_HTTP_HINTS = {
    401: "not authorized: check the user name / password or token",
    403: "forbidden: the account may not do this",
    404: "not found: check the DICOMweb URL",
    406: "the server can't send this format",
    413: "too large for the server",
    415: "the server doesn't accept this format",
}


class WebError(Exception):
    pass


# -- connection ---------------------------------------------------------------
def _base(node) -> str:
    url = (node.url or "").strip().rstrip("/")
    if not url.lower().startswith(("https://", "http://")):
        raise WebError("the DICOMweb URL must start with https:// "
                       "(or http://)")
    return url


def _ssl_context(node) -> ssl.SSLContext | None:
    if not (node.url or "").lower().startswith("https://"):
        return None
    from .tls import client_context
    return client_context(ca_file=node.tls_ca_file or "",
                          verify=bool(node.tls_verify),
                          check_hostname=bool(node.tls_verify_hostname))


def _headers(node, accept: str) -> dict:
    h = {"Accept": accept, "User-Agent": "De-ID"}
    if node.auth in ("basic", "bearer"):
        from ..secretstore import reveal
        secret = reveal(node.secret)
        if node.auth == "basic":
            raw = f"{node.username}:{secret}".encode("utf-8")
            h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        elif secret:
            h["Authorization"] = "Bearer " + secret
    return h


def _open(node, url: str, *, accept: str, method: str = "GET",
          data: bytes | None = None, content_type: str = "",
          timeout: int | None = None):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=_headers(node, accept))
    if content_type:
        req.add_header("Content-Type", content_type)
    ctx = _ssl_context(node)
    handlers = [urllib.request.HTTPSHandler(context=ctx)] if ctx else []
    opener = urllib.request.build_opener(*handlers)
    try:
        return opener.open(req, timeout=timeout or node.timeout or 30)
    except urllib.error.HTTPError as exc:
        hint = _HTTP_HINTS.get(exc.code, exc.reason or "")
        raise WebError(f"HTTP {exc.code}" + (f" ({hint})" if hint else "")) \
            from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise WebError("the server's certificate could not be verified "
                           "(see the destination's ⚙ options)") from None
        raise WebError(f"could not connect ({type(reason).__name__})") \
            from None
    except (OSError, ValueError) as exc:
        raise WebError(f"could not connect ({type(exc).__name__})") from None


# -- echo -----------------------------------------------------------------------
def echo(node, timeout: int = 30):
    from .scu import EchoResult
    t0 = time.monotonic()
    try:
        with _open(node, _base(node) + "/studies?limit=1",
                   accept=_DICOM_JSON, timeout=timeout) as resp:
            resp.read(1 << 16)
            code = resp.status
    except WebError as exc:
        return EchoResult(False, str(exc))
    ms = (time.monotonic() - t0) * 1000
    return EchoResult(code in (200, 204), f"HTTP {code} ({ms:.0f} ms)")


# -- QIDO-RS --------------------------------------------------------------------
def _qido_params(identifier: Dataset) -> list:
    params, fields = [], []
    for elem in identifier:
        kw = elem.keyword
        if not kw or kw == "QueryRetrieveLevel":
            continue
        value = "" if elem.value is None else str(elem.value)
        if value:
            params.append((kw, value))
        else:
            fields.append(kw)
    params += [("includefield", f) for f in fields]
    return params


def find(node, identifier: Dataset, timeout: int = 60):
    """QIDO-RS study search. Same result as :func:`scu.c_find`."""
    from .scu import FindResult
    res = FindResult()
    try:
        url = (_base(node) + "/studies?"
               + urllib.parse.urlencode(_qido_params(identifier)))
        with _open(node, url, accept=_DICOM_JSON, timeout=timeout) as resp:
            body = resp.read()
            code = resp.status
    except WebError as exc:
        res.message = str(exc)
        return res
    if code == 204 or not body.strip():
        items = []
    else:
        try:
            items = json.loads(body)
        except ValueError:
            res.message = "the server's answer was not DICOM JSON"
            return res
    for item in items if isinstance(items, list) else []:
        try:
            res.datasets.append(Dataset.from_json(item))
        except Exception:  # noqa: BLE001 - skip a malformed match
            continue
    res.ok = True
    res.message = f"{len(res.datasets)} match(es)."
    return res


# -- WADO-RS --------------------------------------------------------------------
def _boundary(content_type: str) -> bytes | None:
    for part in content_type.split(";"):
        key, _, value = part.strip().partition("=")
        if key.lower() == "boundary":
            return value.strip().strip('"').encode("latin-1")
    return None


def _save_part(tmp: Path, out_dir: Path) -> Path | None:
    """Name a received part by its SOP Instance UID (never a server path)."""
    try:
        ds = dcmread(str(tmp), stop_before_pixels=True,
                     specific_tags=["SOPInstanceUID"])
        sop = str(getattr(ds, "SOPInstanceUID", "") or "")
    except Exception:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        return None
    if not sop or not all(c.isdigit() or c == "." for c in sop):
        sop = uuid.uuid4().hex
    dest = out_dir / f"{sop}.dcm"
    tmp.replace(dest)
    return dest


def read_multipart(stream, boundary: bytes, out_dir: Path, *,
                   on_part: Callable[[Path], None] | None = None,
                   should_cancel: Callable[[], bool] | None = None
                   ) -> tuple[list, int, bool]:
    """Stream a ``multipart/related`` body into ``out_dir``, one file per
    DICOM part. Returns ``(saved paths, parts that weren't DICOM,
    cancelled)``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    delim = b"--" + boundary
    body_end = b"\r\n" + delim
    keep = len(body_end) + 4
    buf = b""
    state = "preamble"
    saved: list = []
    bad = 0
    fh = None
    tmp = None
    part_is_dicom = False
    eof = False
    try:
        while True:
            if should_cancel and should_cancel():
                return saved, bad, True
            if not eof:
                chunk = stream.read(CHUNK)
                if chunk:
                    buf += chunk
                else:
                    eof = True
            progressed = True
            while progressed:
                progressed = False
                if state == "preamble":
                    i = buf.find(delim)
                    if i == -1:
                        buf = buf[-keep:]
                        break
                    buf = buf[i:]
                    state = "delim"
                if state == "delim":
                    if len(buf) < len(delim) + 2:
                        break
                    rest = buf[len(delim):]
                    if rest.startswith(b"--"):
                        return saved, bad, False      # closing delimiter
                    j = rest.find(b"\r\n")
                    if j == -1:
                        break
                    buf = rest[j + 2:]
                    state = "headers"
                if state == "headers":
                    j = buf.find(b"\r\n\r\n")
                    if j == -1:
                        break
                    head = buf[:j].decode("latin-1").lower()
                    buf = buf[j + 4:]
                    ctype = ""
                    for line in head.split("\r\n"):
                        k, _, v = line.partition(":")
                        if k.strip() == "content-type":
                            ctype = v.strip()
                    tmp = out_dir / f".part-{uuid.uuid4().hex}"
                    fh = open(tmp, "wb")
                    part_is_dicom = (ctype.startswith("application/dicom")
                                     or not ctype)
                    state = "body"
                if state == "body":
                    i = buf.find(body_end)
                    if i == -1:
                        if len(buf) > keep:
                            fh.write(buf[:-keep])
                            buf = buf[-keep:]
                        break
                    fh.write(buf[:i])
                    fh.close()
                    fh = None
                    if part_is_dicom:
                        path = _save_part(tmp, out_dir)
                        if path is not None:
                            saved.append(path)
                            if on_part:
                                on_part(path)
                        else:
                            bad += 1
                    else:
                        tmp.unlink(missing_ok=True)
                        bad += 1
                    tmp = None
                    buf = buf[i + 2:]
                    state = "delim"
                    progressed = True
            if eof:              # everything available has been parsed
                if state in ("body", "headers"):
                    raise WebError("the server's answer ended early")
                return saved, bad, False
    finally:
        if fh is not None:
            fh.close()
        if tmp is not None and tmp.exists():
            tmp.unlink(missing_ok=True)


_ACCEPTS = ('multipart/related; type="application/dicom"; transfer-syntax=*',
            'multipart/related; type="application/dicom"')


def retrieve_study(node, study_uid: str, out_dir: Path, timeout: int = 300,
                   on_object=None,
                   should_cancel: Callable[[], bool] | None = None):
    """WADO-RS: the whole study into ``out_dir``. Same result as
    :func:`scu.c_get` (``on_object(saved, remaining)``; remaining is 0 as
    WADO doesn't say)."""
    from .scu import GetResult
    res = GetResult()
    out_dir = Path(out_dir)
    try:
        url = f"{_base(node)}/studies/{urllib.parse.quote(study_uid)}"
    except WebError as exc:
        res.message = str(exc)
        return res
    resp = None
    for accept in _ACCEPTS:
        try:
            resp = _open(node, url, accept=accept, timeout=timeout)
            break
        except WebError as exc:
            res.message = str(exc)
            if not str(exc).startswith(("HTTP 406", "HTTP 400")):
                return res
    if resp is None:
        return res
    count = {"n": 0}

    def got(_path):
        count["n"] += 1
        if on_object:
            on_object(count["n"], 0)

    try:
        with resp:
            ctype = resp.headers.get("Content-Type", "")
            if ctype.lower().startswith("application/dicom"):
                out_dir.mkdir(parents=True, exist_ok=True)
                tmp = out_dir / f".part-{uuid.uuid4().hex}"
                with open(tmp, "wb") as fh:
                    while chunk := resp.read(CHUNK):
                        fh.write(chunk)
                path = _save_part(tmp, out_dir)
                saved, bad, cancelled = ([path] if path else []), \
                    (0 if path else 1), False
                if path:
                    got(path)
            else:
                boundary = _boundary(ctype)
                if not boundary:
                    res.message = "the server's answer was not multipart"
                    return res
                saved, bad, cancelled = read_multipart(
                    resp, boundary, out_dir, on_part=got,
                    should_cancel=should_cancel)
    except WebError as exc:
        res.message = str(exc)
        res.saved = count["n"]
        return res
    except OSError as exc:
        res.message = f"retrieve interrupted ({type(exc).__name__})"
        res.saved = count["n"]
        return res
    res.saved_files = [str(p) for p in saved]
    res.saved = res.completed = len(saved)
    res.failed = bad
    res.cancelled = cancelled
    res.ok = not cancelled and not bad and bool(saved)
    res.message = ("Cancelled." if cancelled else
                   f"Saved {res.saved} object(s)" + (
                       f", {bad} part(s) unreadable." if bad else "."))
    return res


# -- STOW-RS --------------------------------------------------------------------
def _sop_of(path: Path) -> str:
    try:
        ds = dcmread(str(path), stop_before_pixels=True,
                     specific_tags=["SOPInstanceUID"])
        return str(getattr(ds, "SOPInstanceUID", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def _batches(files: list):
    batch, size = [], 0
    for f in files:
        try:
            n = Path(f).stat().st_size
        except OSError:
            n = 0
        if batch and (size + n > STOW_BATCH_BYTES
                      or len(batch) >= STOW_BATCH_FILES):
            yield batch
            batch, size = [], 0
        batch.append(f)
        size += n
    if batch:
        yield batch


def _failed_sops(body: bytes) -> dict:
    """SOP Instance UID -> reason, from a STOW response's Failed SOP
    Sequence (0008,1198)."""
    try:
        ds = Dataset.from_json(json.loads(body)) if body.strip() else None
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for item in getattr(ds, "FailedSOPSequence", []) if ds else []:
        uid = str(getattr(item, "ReferencedSOPInstanceUID", "") or "")
        reason = getattr(item, "FailureReason", None)
        out[uid] = f"failure reason {int(reason):#06x}" if reason else \
            "refused"
    return out


def store(node, files, *, timeout: int = 30, on_file=None,
          should_cancel: Callable[[], bool] | None = None):
    """STOW-RS ``files`` in batches. Same result as :func:`scu.c_store`."""
    from .scu import StoreResult
    files = [Path(f) for f in files]
    res = StoreResult()
    total = len(files)
    if not files:
        res.errors.append("No files selected.")
        return res
    try:
        url = _base(node) + "/studies"
    except WebError as exc:
        res.errors.append(str(exc))
        res.failed = total
        for i, f in enumerate(files, 1):
            if on_file:
                on_file(i, total, f, False, str(exc))
        return res
    i = 0
    for batch in _batches(files):
        if should_cancel and should_cancel():
            res.cancelled = True
            break
        boundary = "deid-" + uuid.uuid4().hex
        parts, sops = [], []
        for f in batch:
            try:
                data = f.read_bytes()
            except OSError:
                data = b""
            sops.append(_sop_of(f))
            parts.append(b"--" + boundary.encode() + b"\r\n"
                         b"Content-Type: application/dicom\r\n\r\n"
                         + data + b"\r\n")
        body = b"".join(parts) + b"--" + boundary.encode() + b"--\r\n"
        ctype = (f'multipart/related; type="application/dicom"; '
                 f'boundary={boundary}')
        failed: dict = {}
        batch_error = ""
        try:
            with _open(node, url, accept=_DICOM_JSON, method="POST",
                       data=body, content_type=ctype,
                       timeout=timeout) as resp:
                failed = _failed_sops(resp.read())
        except WebError as exc:
            batch_error = str(exc)
        for f, sop in zip(batch, sops):
            i += 1
            if batch_error:
                ok, detail = False, batch_error
            elif not sop:
                ok, detail = False, "not a DICOM object"
            elif sop in failed:
                ok, detail = False, failed[sop]
            else:
                ok, detail = True, "stored"
            if ok:
                res.sent += 1
            else:
                res.failed += 1
                if len(res.errors) < 5000:
                    res.errors.append(f"{f}: {detail}")
            if on_file:
                on_file(i, total, f, ok, detail)
    return res
