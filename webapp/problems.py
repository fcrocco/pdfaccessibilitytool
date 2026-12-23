"""Problems in the tool itself: the Error Log on the Admin Settings page, and "Report This Problem".

The log says when, what went wrong, and how many documents it touched. It never holds a file name, a person, or a
document's text: each entry is one of this module's own phrases, an accessibility rule's name, or the place in the
program that failed.

Report This Problem opens an email in the person's own mail program with a link to the document. The link carries a code
made for that document, and an administrator can open the document only with that link: without the email nobody can,
and nothing in the app shows that a report was started. Marking the problem fixed throws the code away, and so does
deleting the document (the code is kept with the document's files)."""
from __future__ import annotations

import datetime
import hmac
import json
import os
import re
import secrets
import time

from . import contact, db, jobs
from .wording import lock_reason, lost_details, lost_images, lost_notices

KEEP_DAYS = 90
SCHEMA = """
CREATE TABLE IF NOT EXISTS problems (
  day TEXT NOT NULL,              -- 2026-12-22
  what TEXT NOT NULL,             -- in this module's own words
  document TEXT NOT NULL,         -- the document's random ID, to count documents and not repeats
  at REAL NOT NULL,
  PRIMARY KEY (day, what, document)
);
"""
# problems with the original's own words, or that a person's review settles, aren't the tool's
_NOT_THE_TOOL = {"th-too-long", "link-text-vague", "adjacent-same-url", "invalid-mailto", "alt-too-long"}
_ALT = {"image-alt", "role-img-alt", "svg-img-alt"}
_LMS = {"table-caption": "A table has no caption", "table-uneven-rows": "A table has uneven rows",
        "th-no-scope": "A table header doesn’t say what it labels", "link-empty": "A link has no text",
        "link-text-url": "A link shows its web address"}


def in_result(result: dict) -> list:
    """What went wrong in the tool with one document, in plain words."""
    out = []
    if lost_notices(result):
        out.append("A copyright notice was lost, so the document is locked")
    elif lock_reason(result):
        out.append("The tool made a change it isn’t allowed to make, so the document is locked")
    if lost_images(result):
        out.append("An image was lost or changed")
    if lost_details(result):
        out.append("The title or author in the file’s properties was lost")
    if not (result.get("pdf_text_check") or {"identical": True}).get("identical"):
        out.append("The PDF’s text differs from the HTML page")
    axe = result.get("axe") or {}
    if "violations" not in axe:
        out.append("The accessibility test of the HTML page didn’t run")
    out += [f"HTML page: {v.get('help')}" for v in axe.get("violations") or [] if v.get("id") not in _ALT]
    if (axe.get("reflow") or {}).get("textOverflowing"):
        out.append("Text is too wide for a phone screen")
    out += [f"PDF audit: {i['check'].replace('-', ' ')}" for i in (result.get("after_pdf") or {}).get("issues") or []
            if i.get("check") not in ("figure-alt", "image-of-text-review")]
    ps = result.get("pdf_structure") or {}
    if ps.get("empty_tags"):
        out.append("The PDF has empty tags")
    if ps.get("heading_order_problems"):
        out.append("The PDF’s heading levels are out of order")
    if ps.get("mcid_order_pages") or [j for j in ps.get("reading_order_jumps") or [] if not j.get("in_table")]:
        out.append("The PDF’s reading order has a problem")
    out += [_LMS.get(f.get("rule"), f"LMS checker rule: {f.get('rule')}") for f in result.get("lms") or []
            if f.get("rule") not in _NOT_THE_TOOL]
    if any("Math reading didn’t finish" in n for n in result.get("notes") or []):
        out.append("The formula reading didn’t finish")
    return list(dict.fromkeys(out))


def of_failure(error: str) -> str:
    """A failed run, by the kind of error and the place in the program (never its message, which can quote the document)."""
    if "Processing took longer than" in error:
        return "Processing took too long and was stopped"
    kind = re.findall(r"^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit|Warning))\b", error, re.M)
    place = re.findall(r'File "[^"\n]*?(\w+\.py)", line (\d+)', error)
    detail = ", ".join(([kind[-1].rsplit(".", 1)[-1]] if kind else []) + ([f"{place[-1][0]} line {place[-1][1]}"] if place else []))
    return "Processing failed" + (f" ({detail})" if detail else "")


def record(what: list, document: str = "") -> None:
    day = datetime.date.today().isoformat()
    with db.connect() as con:
        con.executescript(SCHEMA)
        con.executemany("INSERT OR IGNORE INTO problems VALUES (?, ?, ?, ?)",
                        [(day, w[:200], document, time.time()) for w in what])
        con.execute("DELETE FROM problems WHERE at < ?", (time.time() - KEEP_DAYS * 86400,))


KINDS = {"stopped": "Processing failed or didn’t finish", "content": "Content lost or changed",
         "accessibility": "Accessibility problems left", "app": "A page of the tool failed"}


def kind_of(what: str) -> str:
    """Which of KINDS an entry belongs to, from the phrases this module and the app write."""
    if what.startswith("A page of the tool failed"):
        return "app"
    if what.startswith("Processing ") or what.endswith(("didn’t finish", "didn’t run")):
        return "stopped"
    if what.startswith(("A copyright notice", "The tool made a change", "An image was lost", "The title or author",
                        "The PDF’s text differs")):
        return "content"
    return "accessibility"


def logged(kind: str = "") -> list:
    """The log, newest day first, of one kind or all: [{"at", "what", "documents"}]. A row is one problem on one day."""
    with db.connect() as con:
        con.executescript(SCHEMA)
        rows = [dict(r) for r in con.execute(
            "SELECT MAX(at) AS at, what, COUNT(NULLIF(document, '')) AS documents FROM problems WHERE at >= ? "
            "GROUP BY day, what ORDER BY day DESC, documents DESC, what", (time.time() - KEEP_DAYS * 86400,))]
    return [r for r in rows if not kind or kind_of(r["what"]) == kind]


# ---------------------------------------------------------------- Report This Problem
def _path(job_id):
    return os.path.join(jobs.job_dir(job_id), "report_code.json")


def _code(job_id) -> str:
    try:
        with open(_path(job_id)) as f:
            return json.load(f)["code"]
    except (OSError, ValueError, KeyError):
        return ""


def code_for(job_id) -> str:
    """The document's code, made the first time a page offers to report a problem with it."""
    code = _code(job_id)
    if not code:
        code = secrets.token_urlsafe(24)
        tmp = _path(job_id) + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"code": code}, f)
        os.replace(tmp, _path(job_id))
    return code


def opens(job_id, code: str) -> bool:
    kept = _code(job_id)
    return bool(kept) and hmac.compare_digest(kept.encode(), (code or "").encode())


def close(job_id) -> None:
    """The problem is fixed: the link in the email stops working."""
    try:
        os.remove(_path(job_id))
    except OSError:
        pass


def report_link(problem: str, job_id: str, site: str) -> str:
    """The email's address and text for one document's problem; "" when no contact address is set."""
    if not contact.address():
        return ""
    return contact.link(f"A problem in the {contact.settings.site_name}",
                        f"What went wrong: {problem}\n\nOpen the document (administrators only):\n"
                        f"{site.rstrip('/')}/reported/{job_id}/{code_for(job_id)}\n\n")
