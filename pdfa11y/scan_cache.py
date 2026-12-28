"""Saved results of a scan's slow steps (Tesseract OCR, the layout and table models), so the same PDF uploaded
again, or rebuilt after review, doesn't read every page again.

Each result is saved under the PDF's fingerprint (the hash of its bytes), keyed by the exact picture the step
looked at and its settings: the code that turns them into a document always runs afresh, so improvements to it
still apply. Settings, from the environment:
  SCAN_CACHE_DIR   the folder (none: nothing is saved)
  SCAN_CACHE_KEY   the current PDF's fingerprint (set by start(); worker processes inherit it)
Deleted with the last document that is this PDF, or after the retention period (webapp/jobs.py)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading

VERSION = 1


def fingerprint(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def start(path: str) -> str:
    """Use the saved results of this PDF from now on (in this process and the workers it starts)."""
    key = fingerprint(path) if os.environ.get("SCAN_CACHE_DIR", "").strip() else ""
    os.environ["SCAN_CACHE_KEY"] = key
    return key


def _folder() -> str | None:
    d, key = os.environ.get("SCAN_CACHE_DIR", "").strip(), os.environ.get("SCAN_CACHE_KEY", "").strip()
    if not d or not re.fullmatch(r"[0-9a-f]{64}", key):
        return None
    return os.path.join(d, key)


def _image_bytes(img) -> bytes:
    return f"{img.mode}{img.size}".encode() + img.tobytes()


def memo(kind: str, img, params, compute):
    """compute() once for this picture and these settings; its JSON result is saved and returned again later."""
    folder = _folder()
    if folder is None:
        return compute()
    h = hashlib.sha256(json.dumps([VERSION, kind, params], sort_keys=True, default=str).encode())
    h.update(_image_bytes(img))
    p = os.path.join(folder, h.hexdigest() + ".json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)["v"]
    except (OSError, ValueError, KeyError):
        pass
    value = compute()
    try:
        os.makedirs(folder, exist_ok=True)
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": value}, f, ensure_ascii=False)
        os.replace(tmp, p)
        os.utime(folder)               # kept while it is used; deleted after the retention period otherwise
    except (OSError, TypeError, ValueError):
        pass
    return value


def memo_pdf(kind: str, path: str, stamp: str, compute):
    """compute() once for this PDF file (by its bytes) and this stamp (what the result depends on besides the file:
    the code that makes it); its JSON result is saved with the PDF's other results and returned again later, so a
    rebuild after review doesn't work it out again. Nothing is saved without SCAN_CACHE_DIR."""
    d = os.environ.get("SCAN_CACHE_DIR", "").strip()
    if not d:
        return compute()
    folder = os.path.join(d, fingerprint(path))
    p = os.path.join(folder, hashlib.sha256(json.dumps([VERSION, kind, stamp]).encode()).hexdigest() + ".json")
    try:
        with open(p, encoding="utf-8") as f:
            value = json.load(f)["v"]
        os.utime(folder)
        return value
    except (OSError, ValueError, KeyError):
        pass
    value = compute()
    try:
        if json.loads(json.dumps(value)) != value:
            return value               # it wouldn't come back the same: not saved
        os.makedirs(folder, exist_ok=True)
        tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"v": value}, f, ensure_ascii=False)
        os.replace(tmp, p)
        os.utime(folder)
    except (OSError, TypeError, ValueError):
        pass
    return value


def code_stamp(*modules) -> str:
    """A stamp that changes when any of these modules' code does, or the PDF libraries are updated: a saved result
    made by other code is never used."""
    import pikepdf
    import pymupdf
    h = hashlib.sha256(f"{pymupdf.__version__} {pikepdf.__version__}".encode())
    for m in modules:
        with open(m.__file__, "rb") as f:
            h.update(f.read())
    return h.hexdigest()
