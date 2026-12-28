"""Where a job's files live, and the review state that drives each rebuild.

data/jobs/<id>/
  source.pdf            the upload
  review.json           reviewer decisions: alt text, approvals, OCR corrections, cover page on/off
  changes.jsonl         the server's own history of the document: every run and every change a person made
  runs/<n>/             each remediation run (n = 1, 2, ...): outputs, result JSON, AI log, images
  runs/<n>/run.log      what the engine printed (for troubleshooting)
"""
from __future__ import annotations
import glob
import hashlib
import json
import os
import re
import shutil

from .config import settings
from .wording import lock_reason


def job_dir(job_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id or ""):
        raise ValueError("bad job id")
    return os.path.join(settings.jobs_dir, job_id)


def source_path(job_id):
    return os.path.join(job_dir(job_id), "source.pdf")


def run_dir(job_id, n):
    return os.path.join(job_dir(job_id), "runs", str(n))


def log_change(job_id, event: str, **details):
    """Append to the document's change log. It lives with the document's files, so it is deleted with them
    after the retention period (RETENTION_DAYS)."""
    import time
    entry = {"time": time.time(), "event": event, **details}
    with open(os.path.join(job_dir(job_id), "changes.jsonl"), "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_changes(job_id) -> list:
    p = os.path.join(job_dir(job_id), "changes.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    with open(p) as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def delete_on(job) -> float | None:
    """When the document and all its files, change log included, are deleted automatically."""
    if settings.retention_days <= 0:
        return None
    return job["created_at"] + settings.retention_days * 86400


def review_changes(before: dict, after: dict) -> list:
    """What a review save changed, in words, for the change log."""
    out = []
    keys = list(after.get("alts", {}))
    for i, k in enumerate(keys):
        a, b = before.get("alts", {}).get(k, {}), after["alts"][k]
        n = f"Image {i + 1}"
        if (a.get("alt") or "") != (b.get("alt") or ""):
            out.append(f"{n}: alt text changed from “{a.get('alt') or ''}” to “{b.get('alt') or ''}”")
        if (a.get("description") or "") != (b.get("description") or ""):
            out.append(f"{n}: long description changed to “{b.get('description') or ''}”")
        if bool(a.get("decorative")) != bool(b.get("decorative")):
            out.append(f"{n}: marked {'decorative' if b.get('decorative') else 'not decorative'}")
        if (a.get("latex") or "") != (b.get("latex") or ""):
            out.append(f"{n}: equation LaTeX changed to “{b.get('latex') or ''}”")
        if bool(a.get("approved")) != bool(b.get("approved")):
            out.append(f"{n}: {'approved' if b.get('approved') else 'approval withdrawn'}")
    fa, fb = before.get("fixes") or {}, after.get("fixes") or {}
    for w in sorted(set(fa) | set(fb)):
        if fa.get(w) != fb.get(w):
            out.append(f"OCR correction: “{w}” → “{fb[w]}”" if w in fb else f"OCR correction removed: “{w}” → “{fa[w]}”")
    for k, b in (after.get("unread_pages") or {}).items():
        a = (before.get("unread_pages") or {}).get(k) or {}
        if a.get("alt") != b.get("alt"):
            out.append(f"Scanned page {b.get('page')} that couldn’t be read: description changed from “{a.get('alt') or ''}” to “{b.get('alt') or ''}”")
    ra, rb = before.get("text_review") or {}, after.get("text_review") or {}
    for k in sorted(rb):
        a, b = ra.get(k) or {}, rb[k]
        where = f"Text difference on page {b.get('page')}" if b.get("page") else "Text difference"
        if b.get("changes") and b.get("text") != a.get("text"):
            out.append(f"{where}: text set to “{b['text']}”")
        if bool(a.get("approved")) != bool(b.get("approved")):
            out.append(f"{where}: {'approved' if b.get('approved') else 'approval withdrawn'}")
    ta, tb = before.get("table_fixes") or {}, after.get("table_fixes") or {}
    for k in sorted(set(ta) | set(tb)):
        if ta.get(k) != tb.get(k):
            out.append(f"Scanned table number {k}: printed as “{tb[k]}”" if k in tb else f"Scanned table number {k}: correction removed")
    ka, kb = before.get("keep_as_read") or {}, after.get("keep_as_read") or {}
    for w in sorted(set(ka) | set(kb)):
        if (w in ka) != (w in kb):
            out.append(f"Automatic correction “{w}” → “{kb.get(w) or ka.get(w)}” "
                       + ("undone (kept as OCR read)" if w in kb else "restored"))
    ma, mb = before.get("math_edits") or {}, after.get("math_edits") or {}
    for fid in sorted(set(ma) | set(mb)):
        if ma.get(fid) != mb.get(fid):
            out.append(f"Formula {fid}: LaTeX changed to “{mb[fid]}”" if fid in mb else f"Formula {fid}: edit removed")
    kta, ktb = set(before.get("math_keep_text") or []), set(after.get("math_keep_text") or [])
    for fid in sorted(kta ^ ktb):
        out.append(f"Formula {fid}: left as styled text" if fid in ktb else f"Formula {fid}: used as math again")
    oa, ob = set(before.get("math_layout_ok") or []), set(after.get("math_layout_ok") or [])
    for fid in sorted(oa ^ ob):
        out.append(f"Formula {fid}: used as math as it was read" if fid in ob else f"Formula {fid}: back to as printed")
    ca, cb = set(before.get("math_checked") or []), set(after.get("math_checked") or [])
    for fid in sorted(ca ^ cb):
        out.append(f"Formula {fid}: approved" if fid in cb else f"Formula {fid}: approval withdrawn")
    ta, tb = set(before.get("math_text_ok") or []), set(after.get("math_text_ok") or [])
    for fid in sorted(ta ^ tb):
        out.append(f"Formula {fid}: left as text" if fid in tb else f"Formula {fid}: approval withdrawn")
    la, lb = before.get("field_labels") or {}, after.get("field_labels") or {}
    for k in sorted(set(la) | set(lb)):
        if la.get(k) != lb.get(k):
            out.append(f"Form box {k}: named “{lb[k]}”" if k in lb else f"Form box {k}: back to the tool’s name")
    fa_, fb_ = set(before.get("fields_checked") or []), set(after.get("fields_checked") or [])
    for k in sorted(fa_ ^ fb_):
        out.append(f"Form box {k}: name approved" if k in fb_ else f"Form box {k}: approval withdrawn")
    if bool(before.get("ocr_reviewed")) != bool(after.get("ocr_reviewed")):
        out.append("Scanned text marked as proofread" if after.get("ocr_reviewed") else "Proofreading mark withdrawn")
    return out


def short_name(original: str) -> str:
    base = os.path.splitext(os.path.basename(original))[0]
    s = re.sub(r"[^A-Za-z0-9]+", "_", base).strip("_")[:60]
    return s or "document"


def load_result(job):
    if not job or not job["run_no"]:
        return None
    p = os.path.join(run_dir(job["id"], job["run_no"]), f"{job['short_name']}_result.json")
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


def load_review(job_id) -> dict:
    p = os.path.join(job_dir(job_id), "review.json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return {"alts": {}, "fixes": {}, "ocr_reviewed": False}


def _seen_runs(job) -> dict:
    try:
        with open(os.path.join(job_dir(job["id"]), "seen.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def seen(job) -> dict:
    """Which of the to-do list's "read" and "download" steps are done for the current version of the files.
    "report_before": the report of this or an earlier version was read; "download_before": the same for the files."""
    runs = _seen_runs(job)
    return {**{k: runs.get(k) == job["run_no"] for k in ("report", "download")}, "report_before": bool(runs.get("report")),
            "download_before": bool(runs.get("download"))}


def mark_seen(job, step: str) -> None:
    runs = _seen_runs(job)
    if runs.get(step) == job["run_no"]:
        return
    p = os.path.join(job_dir(job["id"]), "seen.json")
    with open(p + ".tmp", "w") as f:
        json.dump({**runs, step: job["run_no"]}, f)
    os.replace(p + ".tmp", p)


def save_review(job_id, review: dict):
    p = os.path.join(job_dir(job_id), "review.json")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(review, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def merge_result_into_review(job_id, result: dict, math_before: dict | None = None, math_after: dict | None = None) -> dict:
    """After a run: every image the engine found gets a review entry; existing decisions are kept, those about formulas
    under the ids the formulas have now (math_before, math_after: the readings of the runs before and after)."""
    review = load_review(job_id)
    if math_before and math_after:
        carry_formula_answers(review, math_before, math_after)
    drop_stale_table_answers(review, result)
    # an entry whose picture this build doesn't have (it is cut differently now, or its equation is read as math) is
    # set aside: it isn't shown or counted, and it comes back with its answer if the picture does
    built, aside = result.get("alts") or {}, dict(review.get("alts_set_aside") or {})
    for key in [k for k in review["alts"] if k not in built]:
        aside[key] = review["alts"].pop(key)
    for key in [k for k in aside if k in built]:
        review["alts"][key] = aside.pop(key)
    if aside:
        review["alts_set_aside"] = aside
    else:
        review.pop("alts_set_aside", None)
    # scanned pages that couldn't be read, with the description filled in; a page not asked about before opens the step
    known, unread = review.get("unread_pages") or {}, result.get("unreadable_pages") or []
    if any(u["key"] not in known for u in unread):
        review["ocr_reviewed"] = False
    review.pop("unread_pages", None)
    if unread:
        review["unread_pages"] = {u["key"]: known.get(u["key"]) or {"page": u["page"], "alt": u["alt"], "filled_in": u["filled_in"]}
                                  for u in unread}
    for key, a in (result.get("alts") or {}).items():
        if key in review["alts"]:
            continue
        review["alts"][key] = {
            "alt": a.get("alt", ""), "description": a.get("description", ""),
            "decorative": bool(a.get("decorative")), "latex": a.get("latex", ""),
            # a picture of the tool's own copy uploaded again keeps the approval it had in the first review
            "source": a.get("source", ""), "approved": a.get("source") == "carried" and bool(a.get("approved")),
            "kind": (result.get("alt_kinds") or {}).get(key, "figure"),
        }
    save_review(job_id, review)
    return review


def note_table_reads(review: dict, result, fill_only: bool = False) -> None:
    """Beside each checked number of a scanned table, what its cell read when the person answered (from the build they
    looked at). A cell is known by its place, so the engine gives the answer only to a cell that still reads the same.
    fill_only: only for answers saved before this was kept."""
    fixes = review.get("table_fixes") or {}
    reads = {sp.get("key"): sp.get("read_as") for sp in (result or {}).get("table_suspects") or []}
    kept = {k: v for k, v in (review.get("table_read") or {}).items() if k in fixes}
    for k in fixes:
        if k in reads and not (fill_only and k in kept):
            kept[k] = reads[k]
    if kept:
        review["table_read"] = kept
    else:
        review.pop("table_read", None)


def drop_stale_table_answers(review: dict, result: dict) -> list:
    """After a build: a checked number whose cell is gone, or reads differently from when the person answered, was not
    used (pipeline.apply_fixes), so it is dropped and the cell is asked about again. Returns the dropped keys."""
    fixes, reads = review.get("table_fixes") or {}, review.get("table_read") or {}
    now = {sp.get("key"): sp.get("read_as") for sp in result.get("table_suspects") or []}
    gone = [k for k in fixes if k not in now or (k in reads and reads[k] != now[k])]
    for k in gone:
        fixes.pop(k, None)
        reads.pop(k, None)
    if "table_read" in review and not reads:
        review.pop("table_read")
    return gone


def _described(review: dict) -> dict:
    """The descriptions of unreadable scanned pages that a person changed from the one filled in, by picture."""
    return {k: v["alt"] for k, v in sorted((review.get("unread_pages") or {}).items()) if v.get("alt") != v.get("filled_in")}


def inputs_hash(review: dict) -> str:
    """Fingerprint of everything that changes the output (approvals alone do not)."""
    # An equation's approval does change the output: AI-drafted LaTeX is shown as MathML only once approved.
    content = {"alts": {k: [v.get("alt", ""), v.get("description", ""), bool(v.get("decorative")), v.get("latex", "")]
                        + ([bool(v.get("approved"))] if v.get("latex") else [])
                        for k, v in sorted(review.get("alts", {}).items())},
               "fixes": dict(sorted((review.get("fixes") or {}).items()))}
    described = _described(review)
    if described:
        content["unread_pages"] = described
    if review.get("keep_as_read"):
        content["keep_as_read"] = sorted(review["keep_as_read"])
    if review.get("table_fixes"):
        content["table_fixes"] = dict(sorted(review["table_fixes"].items()))
    if review.get("fair_use_notice"):
        content["fair_use_notice"] = True
    if review.get("math_edits"):
        content["math_edits"] = dict(sorted(review["math_edits"].items()))
    if review.get("math_keep_text"):
        content["math_keep_text"] = sorted(review["math_keep_text"])
    if review.get("math_layout_ok"):
        content["math_layout_ok"] = sorted(review["math_layout_ok"])
    # approving text as it stands changes nothing in the files; only an approved wording that differs does
    changed_text = {k: v["text"] for k, v in (review.get("text_review") or {}).items() if v.get("approved") and v.get("changes")}
    if changed_text:
        content["text_review"] = dict(sorted(changed_text.items()))
    if review.get("field_labels"):
        content["field_labels"] = dict(sorted(review["field_labels"].items()))
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def write_sidecars(job_id, review: dict, rdir: str):
    """The engine's input files for a rebuild: the reviewed alt text and the OCR corrections."""
    alt = {}
    # (with the answers set aside: a picture that comes back in this build takes its answer straight away)
    for k, v in {**(review.get("alts_set_aside") or {}), **review.get("alts", {})}.items():
        e = {"alt": v.get("alt", ""), "decorative": bool(v.get("decorative")),
             "source": "reviewer" if v.get("approved") else (v.get("source") or "ai-draft"),
             "needs_review": not v.get("approved"), "approved": bool(v.get("approved"))}
        if v.get("description"):
            e["description"] = v["description"]
        if v.get("latex"):
            e["latex"] = v["latex"]
        alt[k] = e
    alt_path = os.path.join(rdir, "reviewed.alt.json")
    with open(alt_path, "w") as f:
        json.dump(alt, f, indent=1, ensure_ascii=False)
    fixes = {k: v for k, v in (review.get("fixes") or {}).items() if k and v and k != v}
    if review.get("keep_as_read"):
        # automatic look-alike corrections the reviewer undid: keep these words exactly as OCR read them
        fixes["__keep_as_read__"] = sorted(review["keep_as_read"])
    if review.get("table_fixes"):
        # numbers in scanned tables, checked against the page one cell at a time
        fixes["__table_cells__"] = dict(review["table_fixes"])
        if review.get("table_read"):
            fixes["__table_read__"] = dict(review["table_read"])
    described = _described(review)
    if described:
        # what the reviewer says about scanned pages that couldn't be read (Review Scanned Text)
        fixes["__unread_pages__"] = described
    if review.get("field_labels"):
        # names the reviewer gave a form's fill-in boxes (Review Form Boxes)
        fixes["__field_labels__"] = dict(review["field_labels"])
    if any(v.get("approved") for v in (review.get("text_review") or {}).values()):
        # approved text of the places where the accessible version differs (pdfa11y/text_review.py)
        fixes["__text_review__"] = {k: {"text": v["text"], "approved": True}
                                    for k, v in review["text_review"].items() if v.get("approved")}
    fixes_path = None
    if fixes:
        fixes_path = os.path.join(rdir, "fixes.json")
        with open(fixes_path, "w") as f:
            json.dump(fixes, f, indent=1, ensure_ascii=False)
    return (alt_path if alt else None), fixes_path


def load_math(job) -> dict:
    """The latest run's math reading (formulas used, and those left as text), or {}."""
    if not job or not job["run_no"]:
        return {}
    p = os.path.join(run_dir(job["id"], job["run_no"]), f"{job['short_name']}_math.json")
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


FORMULA_ANSWERS = ("math_edits", "math_checked", "math_keep_text", "math_text_ok", "math_layout_ok")


def carry_formula_answers(review: dict, before: dict, after: dict) -> bool:
    """After a rebuild: every answer on Review Formulas moves to the id its formula has now, and an answer whose formula
    is gone is dropped, so it can't land on another one. Changes the review; True when anything moved.
    before, after: the math readings of the run that was reviewed and of the new one."""
    records = lambda m: (m.get("formulas") or []) + (m.get("unmatched") or [])
    read = lambda f: "".join(str(f.get("read_latex") or f.get("latex") or "").split())
    text = lambda f: "".join(str(f.get("orig_text") or "").split())
    old, new = {f["id"]: f for f in records(before)}, {f["id"]: f for f in records(after)}
    moved = after.get("moved") or {}                    # what the rebuild itself did with the answers it was given
    places = {}
    for f in new.values():
        places.setdefault((f.get("page"), read(f)), []).append(f["id"])
        if text(f):
            places.setdefault((f.get("page"), "printed", text(f)), []).append(f["id"])
    given = {i for k in FORMULA_ANSWERS for i in review.get(k) or []}
    same = {i for i in given if i in old and i in new and i not in moved
            and (old[i].get("page"), read(old[i])) == (new[i].get("page"), read(new[i]))}
    now, taken = {i: i for i in same}, set(same)
    for i in sorted(given - same):
        f = old.get(i)
        if i in moved:
            now[i] = moved[i]
        elif f:
            spots = places.get((f.get("page"), read(f))) or places.get((f.get("page"), "printed", text(f))) or []
            now[i] = next((s for s in spots if s not in taken), spots[0] if spots else None)
        taken.add(now.get(i))
    if all(now.get(i) == i for i in given):
        return False
    # LaTeX the rebuild didn't use isn't in the files, so it is asked about again
    edits = {now[i]: v for i, v in (review.get("math_edits") or {}).items() if now.get(i) and (i in same or i in moved)}
    lost = {now.get(i) for i in review.get("math_edits") or {}} - set(edits)
    review["math_edits"] = edits
    for k in FORMULA_ANSWERS[1:]:
        if review.get(k):
            review[k] = sorted({now[i] for i in review[k] if now.get(i)} - lost)
    return True


def write_math_sidecar(job_id, job, review: dict, rdir: str):
    """For a rebuild: the previous run's math reading plus the reviewer's LaTeX edits, so the math-reading
    program doesn't run again."""
    prev = load_math(job)
    # an earlier reading of any kind: the pictures' readings of a scan, the article's arXiv LaTeX, the pages of an
    # older version's reader (Marker), or the tool's own rules and models (which keep no pages: their formulas are
    # read again from the document, and the choices still apply)
    if not (prev.get("pages") or prev.get("scan_readings") or (prev.get("arxiv") or {}).get("pages")
            or prev.get("counts")):
        return None
    # the answers are saved under the formulas' ids, so a reviewed document keeps the reading it was reviewed with, and
    # each answer goes only to the formula it was given for (pipeline.carry_answers); one for a formula that isn't in
    # that reading goes nowhere
    known = {f["id"] for f in (prev.get("formulas") or []) + (prev.get("unmatched") or [])}
    prev["edits"] = {i: v for i, v in (review.get("math_edits") or {}).items() if i in known}
    prev["keep_text"] = sorted(known & set(review.get("math_keep_text") or []))
    prev["layout_ok"] = sorted(known & set(review.get("math_layout_ok") or []))
    prev["reviewed"] = any(review.get(k) for k in FORMULA_ANSWERS)
    prev["answered"] = {f["id"]: {"page": f.get("page"), "latex": f.get("read_latex") or f.get("latex")}
                        for f in (prev.get("formulas") or []) + (prev.get("unmatched") or [])
                        if any(f["id"] in (prev[k] or ()) for k in ("edits", "keep_text", "layout_ok"))}
    p = os.path.join(rdir, "reviewed.math.json")
    with open(p, "w") as f:
        json.dump(prev, f, ensure_ascii=False)
    return p


def text_items(result, review) -> list:
    """The places where the accessible version's text differs from the original, for the review step (none for older
    results): each with what the person has written and approved. Formulas the tool left as printed are approved in
    Review Formulas, so they aren't asked about twice."""
    answers = (review or {}).get("text_review") or {}
    out = []
    for it in ((result or {}).get("content_check") or {}).get("review_items") or []:
        if it.get("formulas_page"):
            continue
        a = answers.get(it["id"]) or {}
        out.append({**it, "text": a.get("text", it["text"]), "approved": bool(a.get("approved"))})
    return out


def text_matches(result, review, formulas_left: int) -> bool:
    """Whether the accessible version's text is the original's, or a person approved each place where it differs."""
    cc = (result or {}).get("content_check") or {}
    places = cc.get("review_items") or []
    return bool(cc.get("identical")) or bool(places) and all(it["approved"] for it in text_items(result, review)) \
        and not (formulas_left and any(it.get("formulas_page") for it in places))


# the review steps, in the order of a document's to-do list: the page's address, and the step's name
REVIEW_STEPS = {"text": "Review Text", "review": "Review Alt Text", "scanned": "Review Scanned Text",
                "fields": "Review Form Boxes", "formulas": "Review Formulas"}


def review_status(job, result, review) -> dict:
    """What still needs a person before the files can be called final."""
    alts = review.get("alts", {})
    pending = [k for k, v in alts.items() if not v.get("approved")]
    missing = [k for k, v in alts.items() if not v.get("decorative") and not (v.get("alt") or "").strip()]
    scanned = bool(result and result.get("kind") == "scanned")
    ocr_pending = scanned and not review.get("ocr_reviewed")
    texts = text_items(result, review)
    text_left = sum(not it["approved"] for it in texts)
    math = formulas_status(load_math(job), review)
    text_ok = text_matches(result, review, math["left"])
    content_ok = bool(text_ok
                      and result.get("pdf_text_check", {}).get("identical")
                      and (result.get("image_check") or {"ok": True}).get("ok"))     # older results have no image check
    # every change is on the itemized list of allowed accessibility changes (pdfa11y/allowed_changes.py);
    # a change outside the list keeps the files locked. A text or image difference doesn't: the report lists it
    # and neither does a lost title or author in the file's properties. A lost copyright notice does
    allowed_ok = bool(result) and not lock_reason(result)
    content_ok = content_ok and allowed_ok and (result.get("attribution_check") or {"ok": True}).get("ok")
    axe = (result or {}).get("axe") or {}
    axe_ok = isinstance(axe, dict) and "violations" in axe and not axe["violations"]
    # tag checks on the PDF that LMS checkers such as YuJa Panorama run (older results lack these keys)
    ps = (result or {}).get("pdf_structure") or {}
    pdf_ok = not ps.get("empty_tags") and not ps.get("heading_order_problems") and not [j for j in ps.get("reading_order_jumps") or [] if not j.get("in_table")] \
        and not ps.get("mcid_order_pages") and not ps.get("nested_link_pages")
    axe_ok = axe_ok and pdf_ok
    fields_left = fields_pending(result, review)
    # a change that isn't in the built files yet (the page it was made on, or Review Formulas, rebuilds them)
    unbuilt = bool(result) and inputs_hash(review) != job["inputs_hash"]
    s = seen(job)
    # read once: the report informs, and the other steps are where things get fixed, so a rebuild asks for no second look
    report_read = s["report_before"]
    # steps changed since their last Save Review: not done, even with nothing left to approve
    unsaved = [k for k in REVIEW_STEPS if k in (review.get("unsaved") or [])]
    left = bool(pending or missing or ocr_pending or text_left or fields_left or math["left"] or unsaved)
    return {"pdf_ok": pdf_ok, "fields_pending": len(fields_left),
            "fields_missing": sum(not field_answer(b, review).strip() for b in fields_left), "alts_total": len(alts), "alts_pending": len(pending), "alts_missing": len(missing),
            "scanned": scanned, "ocr_pending": ocr_pending, "content_ok": content_ok, "axe_ok": axe_ok,
            "allowed_ok": allowed_ok,
            "formulas_total": math["total"], "formulas_left": math["left"], "formulas_missing": math["missing"], "unbuilt": unbuilt,
            "text_total": len(texts), "text_pending": text_left, "text_ok": text_ok,
            "report_read": report_read, "unsaved": unsaved, "review_left": left,
            "complete": allowed_ok and not left and not unbuilt and report_read}


def settled_status(status: dict) -> str:
    """The document's status once its files are built: finished, waiting for a review, or locked because of a problem
    in the tool that no review can settle."""
    return "ready" if status["complete"] else "review" if status["allowed_ok"] else "locked"


def formulas_asked(math: dict) -> list:
    """The formulas the tool left as printed that a person is asked about: all but a lone letter ("a", or an accented
    letter of a French word) or plain words ("* Corresponding authors") that couldn't be confirmed, which read the same
    as text."""
    return [u for u in math.get("unmatched") or [] if u.get("kept") or u.get("display") or u.get("layout")
            or not (re.fullmatch(r"\s*[A-Za-z]\s*", u.get("latex") or "")
                    or re.fullmatch(r"[*†‡]?\s*[A-Za-z]{4,}(?:\s+[A-Za-z]{4,})+\.?", u.get("orig_text") or ""))]


def formula_unread(f: dict) -> bool:
    """The tool wasn't sure of this formula: its reading differs from the page, sits differently on it, or couldn't be
    compared with it. It stays as printed unless a person gives its LaTeX (or takes the tool's guess)."""
    return "why" in f and (not f.get("kept") or bool(f.get("held")))


def formula_confirmed(f: dict) -> bool:
    """The tool proved this reading against the page: the same characters, and its parts where they are printed. Nobody
    has to approve it. A scan has no characters to compare with, and a person's own LaTeX is theirs to approve."""
    return "why" not in f and "scanned" not in (f.get("check") or []) and not f.get("edited")


def with_sets(review: dict) -> dict:
    """The review with its formula lists as sets: a long article has thousands of formulas."""
    return dict(review, **{k: set(review.get(k) or []) for k in ("math_keep_text", "math_text_ok", "math_checked", "math_layout_ok")})


def formula_state(f: dict, review: dict) -> str:
    """Where one formula stands: "approved", "text" (a person left it as text), "confirmed" (it matches the
    page, so it needs no approval), "open" (it has LaTeX, and waits for approval), or "missing" (the tool
    wasn't sure of it, and it stays as printed unless a person says otherwise)."""
    has = lambda key: f["id"] in (review.get(key) or [])
    if has("math_keep_text") or has("math_text_ok"):
        return "text"
    if has("math_checked") or "why" in f and has("math_layout_ok"):
        return "approved"
    if formula_confirmed(f) and f["id"] not in (review.get("math_edits") or {}):
        return "confirmed"
    return "missing" if formula_unread(f) and f["id"] not in (review.get("math_edits") or {}) else "open"


def formulas_status(math: dict, review: dict) -> dict:
    """How many formulas a person is asked about, how many still wait for approval, and how many of those have no LaTeX
    yet. Those that match the page aren't asked about. The same formula used several times counts once."""
    formulas, unmatched = math.get("formulas") or [], formulas_asked(math)
    quick = with_sets(review)
    every = {(f.get("latex"), f.get("orig_text")) for f in formulas if formula_state(f, quick) != "confirmed"}
    left = {(f.get("latex"), f.get("orig_text")) for f in formulas if formula_state(f, quick) == "open"}
    states = [formula_state(u, quick) for u in unmatched]
    missing = states.count("missing")
    return {"total": len(every) + len(unmatched), "left": len(left) + missing + states.count("open"), "missing": missing}


def fields_pending(result, review) -> list:
    """A fillable form's boxes whose spoken name nobody approved yet."""
    checked = set(review.get("fields_checked") or [])
    return [b for b in ((result or {}).get("form_fields") or {}).get("boxes") or [] if b["key"] not in checked]


def field_answer(box: dict, review: dict) -> str:
    """The spoken name a person can approve: the one they typed, or the tool's. A box with no printed words, or only a
    number, has none until they type it."""
    return (review.get("field_labels") or {}).get(box["key"]) or ("" if box.get("flag") in ("none", "number") else box["label"])


def outputs(job) -> dict:
    """Downloadable files of the latest run: label -> path (the report is made from the result when it's asked for)."""
    if not job["run_no"]:
        return {}
    d = run_dir(job["id"], job["run_no"])
    n = job["short_name"]
    out = {}
    for label, fn in (("html", f"{n}_accessible.html"), ("pdf", f"{n}_accessible.pdf"),
                      ("report", f"{n}_result.json")):
        p = os.path.join(d, fn)
        if os.path.exists(p):
            out[label] = p
    return out


# a stored web copy names each picture of the review folder instead of holding a second copy of it; the file
# a person downloads or previews is put back together, byte for byte (html_bytes)
STORED_PICTURE = re.compile(r"data:(image/[a-z+.-]+);base64,([A-Za-z0-9+/=]+)")
PICTURE_REF = re.compile(r"pdfa11y-picture:(image/[a-z+.-]+):([0-9a-f]{16}\.png)")


def compact_run(job_id, n, short_name) -> None:
    """After a run: the web copy keeps one copy of each picture (the review folder's), and the page screenshot
    of the accessibility check (not shown anywhere in the app) is removed. The files people get are unchanged."""
    import base64
    d = run_dir(job_id, n)
    try:
        os.remove(os.path.join(d, f"{short_name}_html_view.png"))
    except OSError:
        pass
    html_p = os.path.join(d, f"{short_name}_accessible.html")
    idx_p = os.path.join(d, "images", "index.json")
    if not (os.path.exists(html_p) and os.path.exists(idx_p)):
        return
    try:
        with open(idx_p, encoding="utf-8") as f:
            names = set(json.load(f).values())
        by_b64 = {}
        for fn in names:
            p = os.path.join(d, "images", fn)
            if re.fullmatch(r"[0-9a-f]{16}\.png", fn) and os.path.exists(p):
                with open(p, "rb") as f:
                    by_b64[base64.b64encode(f.read()).decode()] = fn
        with open(html_p, encoding="utf-8") as f:
            html_s = f.read()
        out = STORED_PICTURE.sub(lambda m: f"pdfa11y-picture:{m.group(1)}:{by_b64[m.group(2)]}"
                                 if m.group(2) in by_b64 else m.group(0), html_s)
        if out != html_s and expand_html(out, d) == html_s:      # never store what can't be put back exactly
            tmp = html_p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(out)
            os.replace(tmp, html_p)
    except (OSError, ValueError, KeyError):
        pass


def expand_html(html_s: str, d: str) -> str:
    import base64

    def back(m):
        with open(os.path.join(d, "images", m.group(2)), "rb") as f:
            return f"data:{m.group(1)};base64," + base64.b64encode(f.read()).decode()
    return PICTURE_REF.sub(back, html_s) if "pdfa11y-picture:" in html_s else html_s


def html_bytes(job) -> bytes | None:
    """The accessible web copy as people get it (pictures put back in)."""
    p = outputs(job).get("html")
    if not p:
        return None
    with open(p, encoding="utf-8") as f:
        return expand_html(f.read(), os.path.dirname(p)).encode("utf-8")


def prune_old_runs(job_id, n) -> None:
    """Only the latest run's files are used (downloads, review, reports); an earlier run keeps only its
    record of AI requests, which tells the report whether AI was used."""
    for d in glob.glob(os.path.join(job_dir(job_id), "runs", "*")):
        try:
            if not os.path.basename(d).isdigit() or int(os.path.basename(d)) >= n:
                continue
        except ValueError:
            continue
        for root, dirs, files in os.walk(d, topdown=False):
            for fn in files:
                if root == d and fn.endswith("_ai_log.json"):
                    continue
                try:
                    os.remove(os.path.join(root, fn))
                except OSError:
                    pass
            for dn in dirs:
                try:
                    os.rmdir(os.path.join(root, dn))
                except OSError:
                    pass


def own_copy_of(owner_id, data: bytes):
    """The account's document that an uploaded PDF is the tool's own accessible copy of, or None.
    A copy made since the stamp was added carries its original's fingerprint (render.stamped_source); an older
    copy is recognized by its bytes, when they equal the PDF of one of the account's runs."""
    from pdfa11y.render import stamped_source
    from . import db
    fp, ours = stamped_source(data)
    if not ours:
        return None                                  # not made by the tool
    mine = db.all_jobs(owner_id, limit=100000)
    if fp:
        for j in mine:
            if fp in _scan_fingerprints(job_dir(j["id"])):
                return j
        return None
    h = hashlib.sha256(data).hexdigest()
    size = len(data)
    for j in mine:
        for p in glob.glob(os.path.join(job_dir(j["id"]), "runs", "*", "*_accessible.pdf")):
            try:
                if os.path.getsize(p) != size:
                    continue
                with open(p, "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() == h:
                        return j
            except OSError:
                continue
    return None


def printed_copy_of(owner_id, data: bytes):
    """For a PDF that is the tool's own accessible copy after Print or Save as PDF (which drops everything the
    tool added): (the account's document it was printed from, or None; True). (None, False) for any other PDF.
    It is known by the tool's cover page on its first page, or by printing the same pages, word for word, as one
    of the account's accessible copies (a copy made without the cover page)."""
    from pdfa11y.carried import printed_copy, same_pages
    from pdfa11y.render import stamped_source
    from . import db
    if stamped_source(data)[1]:
        return None, False                           # the tool's own file as downloaded (own_copy_of)
    cover = printed_copy(data)
    for j in db.all_jobs(owner_id, limit=100000):
        for p in sorted(glob.glob(os.path.join(job_dir(j["id"]), "runs", "*", "*_accessible.pdf")), reverse=True):
            if same_pages(data, p):
                return j, True
    return None, cover


def math_cache_dir() -> str:
    """Saved formula readings by PDF fingerprint, so an upload of the same PDF doesn't read it again."""
    return os.path.join(settings.data_dir, "math_cache")


def _math_fingerprints(jdir: str) -> set:
    """The PDF fingerprints a job's math readings were saved under (read from the top of each file)."""
    out = set()
    for p in glob.glob(os.path.join(jdir, "runs", "*", "*_math.json")):
        try:
            with open(p, encoding="utf-8") as f:
                m = re.search(r'"fingerprint":\s*"([0-9a-f]{64})"', f.read(300))
        except OSError:
            continue
        if m:
            out.add(m.group(1))
    return out


def alt_cache_dir() -> str:
    """Saved AI alt-text drafts by PDF fingerprint, so an upload of the same PDF doesn't ask the AI again."""
    return os.path.join(settings.data_dir, "alt_cache")


def _alt_fingerprints(jdir: str) -> set:
    """The PDF fingerprints a job's alt-text drafts were saved under (read from the top of its AI use logs)."""
    out = set()
    for p in glob.glob(os.path.join(jdir, "runs", "*", "*_ai_log.json")):
        try:
            with open(p, encoding="utf-8") as f:
                m = re.search(r'"alt_fingerprint":\s*"([0-9a-f]{64})"', f.read(300))
        except OSError:
            continue
        if m:
            out.add(m.group(1))
    return out


def remembered_path() -> str:
    """Reviewers' fixes offered again as suggestions on later uploads (pdfa11y/remembered.py). Not tied to one
    document, so not deleted with documents."""
    return os.path.join(settings.data_dir, "remembered_fixes.json")


def use_remembered() -> None:
    os.environ["REMEMBERED_FIXES"] = remembered_path()


def remember_alts(job, result, before: dict, review: dict) -> int:
    """Alt text a person approved that differs from what the tool drafted: remembered for the same picture in
    later uploads. Returns how many were remembered."""
    from pdfa11y import remembered
    use_remembered()
    idx_path = os.path.join(run_dir(job["id"], job["run_no"]), "images", "index.json")
    try:
        with open(idx_path) as f:
            idx = json.load(f)
    except (OSError, ValueError):
        return 0
    drafts = (result or {}).get("alts") or {}
    n = 0
    for key, v in review.get("alts", {}).items():
        was = (before.get("alts") or {}).get(key) or {}
        if not v.get("approved") or not idx.get(key):
            continue
        fields = ("alt", "description", "decorative", "latex")
        now = [v.get(k) or "" for k in fields]
        if was.get("approved") and [was.get(k) or "" for k in fields] == now:
            continue                                   # nothing new from this save
        d = drafts.get(key) or {}
        if [d.get(k) or "" for k in fields] == now and d.get("source") != "remembered":
            continue                                   # the tool's own draft, approved as it was
        try:
            with open(os.path.join(os.path.dirname(idx_path), idx[key]), "rb") as f:
                png = f.read()
        except OSError:
            continue
        remembered.remember_picture(png, v)
        n += 1
    return n


def scan_cache_dir() -> str:
    """Saved results of a scan's slow steps (OCR, layout and table models) by PDF fingerprint, one folder each."""
    return os.path.join(settings.data_dir, "scan_cache")


def _scan_fingerprints(jdir: str) -> set:
    """The fingerprint (hash of the bytes) of a job's uploaded PDF, worked out once and kept beside it."""
    note = os.path.join(jdir, "source.sha256")
    try:
        with open(note, encoding="utf-8") as f:
            key = f.read().strip()
        if re.fullmatch(r"[0-9a-f]{64}", key):
            return {key}
    except OSError:
        pass
    src = os.path.join(jdir, "source.pdf")
    if not os.path.exists(src):
        return set()
    h = hashlib.sha256()
    try:
        with open(src, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        with open(note, "w", encoding="utf-8") as f:
            f.write(h.hexdigest())
    except OSError:
        pass
    return {h.hexdigest()}


def remove(job_id):
    """Delete a document's files. Its saved formula reading, alt-text drafts, and scan results go too, unless
    another document is the same PDF."""
    mine = _math_fingerprints(job_dir(job_id))
    mine_alt = _alt_fingerprints(job_dir(job_id))
    mine_scan = _scan_fingerprints(job_dir(job_id)) if os.path.isdir(scan_cache_dir()) else set()
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
    for keys, finder, folder in ((mine, _math_fingerprints, math_cache_dir()),
                                 (mine_alt, _alt_fingerprints, alt_cache_dir()),
                                 (mine_scan, _scan_fingerprints, scan_cache_dir())):
        if not keys:
            continue
        others = set()
        for d in glob.glob(os.path.join(settings.jobs_dir, "*")):
            others |= finder(d)
        for key in keys - others:
            if folder == scan_cache_dir():
                shutil.rmtree(os.path.join(folder, key), ignore_errors=True)
                continue
            try:
                os.remove(os.path.join(folder, key + ".json"))
            except OSError:
                pass


def prune_math_cache(cutoff: float) -> None:
    """Saved formula readings, alt-text drafts, and scan results not used since the retention cutoff are deleted,
    like the documents."""
    for p in glob.glob(os.path.join(math_cache_dir(), "*.json")) + glob.glob(os.path.join(alt_cache_dir(), "*.json")):
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
        except OSError:
            pass
    for d in glob.glob(os.path.join(scan_cache_dir(), "*")):
        try:
            if os.path.isdir(d) and os.path.getmtime(d) < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
