"""Remembered fixes: corrections reviewers made, offered again as suggestions when the same item turns up in a
later upload, by anyone (the owner's choice, 12-20). A suggestion is never final: a person still approves it, and
no reviewer's name is kept.

  pictures   the exact picture (hash of its bytes) -> the alt text, description, and decorative choice
  formulas   the printed characters plus the three words before and after (short formulas such as "S" mean
             different things in different papers; the nearby words tell them apart) -> the LaTeX

One JSON file, its path in REMEMBERED_FIXES (none: nothing is remembered or suggested). Only hashes of the
pictures and printed characters are kept as keys."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

MAX_ENTRIES = 50000          # per kind; the oldest are dropped beyond this
_cache: dict = {"path": None, "mtime": None, "data": None}


def path() -> str:
    return os.environ.get("REMEMBERED_FIXES", "").strip()


def picture_key(png: bytes) -> str:
    return hashlib.sha256(png or b"").hexdigest()


NEAR_WORDS = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+")


def near_words(before: str, after: str, n: int = 3) -> str:
    """The n words before and after a formula, lower case: what tells two look-alike formulas apart."""
    b = NEAR_WORDS.findall(before)[-n:]
    a = NEAR_WORDS.findall(after)[:n]
    return " ".join(w.lower() for w in b) + " | " + " ".join(w.lower() for w in a)


def formula_key(f: dict) -> str | None:
    """None when the formula can't be told apart safely (no printed characters, or an inline one without words)."""
    orig = " ".join((f.get("orig_text") or "").split())
    if not orig:
        return None
    if f.get("display"):
        near = "display"                       # a whole numbered equation: its characters are enough
    else:
        near = f.get("near") or ""
        if not near.replace("|", "").strip():
            return None
    return hashlib.sha256(f"{orig}\n{near}".encode()).hexdigest()


def load() -> dict:
    p = path()
    if not p:
        return {}
    try:
        mtime = os.path.getmtime(p)
    except OSError:
        return {}
    if _cache["path"] == p and _cache["mtime"] == mtime:
        return _cache["data"]
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    _cache.update(path=p, mtime=mtime, data=data)
    return data


def _save(kind: str, key: str, value: dict | None) -> None:
    p = path()
    if not p or not key:
        return
    data = dict(load())
    table = dict(data.get(kind) or {})
    if value is None:
        table.pop(key, None)
    else:
        table[key] = {**value, "t": int(time.time())}
        if len(table) > MAX_ENTRIES:
            for k, _ in sorted(table.items(), key=lambda kv: kv[1].get("t", 0))[:len(table) - MAX_ENTRIES]:
                table.pop(k)
    data[kind] = table
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, p)
    _cache.update(path=p, mtime=os.path.getmtime(p), data=data)


def picture(png: bytes) -> dict | None:
    return (load().get("pictures") or {}).get(picture_key(png))


def remember_picture(png: bytes, entry: dict) -> None:
    if not png:
        return
    keep = {k: entry[k] for k in ("alt", "description", "decorative", "latex") if entry.get(k)}
    keep["decorative"] = bool(entry.get("decorative"))
    _save("pictures", picture_key(png), keep)


def formula(f: dict) -> str | None:
    k = formula_key(f)
    hit = (load().get("formulas") or {}).get(k) if k else None
    return hit.get("latex") if hit else None


def remember_formula(f: dict, latex: str | None) -> None:
    """latex None: forget (the reviewer went back to what the tool read)."""
    k = formula_key(f)
    if k:
        _save("formulas", k, {"latex": latex} if latex else None)
