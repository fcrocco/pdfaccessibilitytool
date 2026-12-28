"""Run every sample PDF in a folder through the tool the way the live tool does, and say whether any got worse.

    python tools/check_samples.py /path/to/samples                 # compare with the saved numbers
    python tools/check_samples.py /path/to/samples --update        # accept this run's numbers
    python tools/check_samples.py /path/to/samples --only calabi   # samples whose file name contains this

Each sample is uploaded to a private copy of the web app (its own data folder under --out, nobody else's documents),
processed, "reviewed" (answers written the way the review pages save them), and built again. So one command covers
both halves of what a person does, and the second half is where saved answers have gone wrong before:

  first upload   the checks of tests/regression (text identical, allowed changes only, pictures kept, axe, PDF
                 structure), the counts of blocks, pictures, and formulas, and the seconds of every step
  after review   every answer is still with the item it was given for (picture descriptions, formula answers,
                 checked numbers of scanned tables), nothing is asked twice, and the document didn't change shape

Formulas are read as the live tool reads them (the free reader; --arxiv adds the article's LaTeX). Pictures get no AI
description unless --ai is given (it is most of a first upload's time, and it doesn't change with the engine).

The numbers of an accepted run are kept OUTSIDE the repository (they name the sample files): by default in
data/sample-check/baseline.json, beside the run's own files. Exit code 1 when a sample got worse.

The samples are copyrighted: nothing of them is printed but file names and counts.
"""
from __future__ import annotations
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# the checks every sample is held to (name -> does this result pass); a sample that fails one in the accepted
# numbers isn't "worse" while it keeps failing the same one
CHECKS = {
    "text identical (web page)": lambda r: bool(r["content_check"]["identical"]),
    "text identical (PDF)": lambda r: bool(r["pdf_text_check"]["identical"]),
    "allowed changes only": lambda r: bool(r["allowed_changes_check"]["ok"]),
    "title, author, and notices kept": lambda r: bool(r["attribution_check"]["ok"]),
    "pictures kept": lambda r: bool(r["image_check"]["ok"]),
    "web page accessibility (axe)": lambda r: r["axe"].get("violations") == [],
    "PDF/UA marker, title, and language": lambda r: all(r["pdf_structure"].get(k) for k in ("pdfua_identifier", "title", "lang")),
    "no empty tags, headings in order": lambda r: not r["pdf_structure"].get("empty_tags") and not r["pdf_structure"].get("heading_order_problems"),
    "reading order": lambda r: not [j for j in r["pdf_structure"].get("reading_order_jumps") or [] if not j.get("in_table")]
                               and not r["pdf_structure"].get("mcid_order_pages"),
}
# counts that may only fall (a rise is "worse") and counts that may only rise
LOWER_IS_BETTER = ("unexplained differences", "PDF text differences", "problems left in the PDF", "formulas left as text")
HIGHER_IS_BETTER = ("formulas read as math",)


def numbers(r: dict, math: dict | None = None) -> dict:
    """What is compared between runs: no text of the document, only counts and check results.
    math: the run's math reading (its list of formulas left as text)."""
    m = (r.get("math") or {}).get("counts") or {}
    return {
        "kind": r["kind"],
        "blocks": r["blocks"],
        "pictures": len(r["alts"]),
        "words in the original": r["content_check"]["original_tokens"],
        "unexplained differences": len(r["content_check"].get("unexplained") or []),
        "PDF text differences": len(r["pdf_text_check"].get("differences") or []),
        "problems found in the original": sorted({i["check"] for i in r["before"]["issues"]}),
        "problems left in the PDF": len(r["after_pdf"]["issues"]),
        "formulas read as math": int(m.get("used") or 0) + int((m.get("display") or {}).get("used") or 0),
        "formulas left as text": len((math or {}).get("unmatched") or []),
        "numbers to check in scanned tables": len(r.get("table_suspects") or []),
        "failed": sorted(name for name, ok in CHECKS.items() if not _safe(ok, r)),
    }


def _safe(check, r) -> bool:
    try:
        return bool(check(r))
    except (KeyError, TypeError, AttributeError):
        return False


def compare(name: str, got: dict, exp: dict | None) -> tuple[list, list]:
    """(worse, changed) between this run's numbers and the accepted ones."""
    if exp is None:
        return [], ["no accepted numbers yet (run with --update)"]
    worse, changed = [], []
    for c in got["failed"]:
        if c not in exp.get("failed", []):
            worse.append(f"now fails: {c}")
    for c in exp.get("failed", []):
        if c not in got["failed"]:
            changed.append(f"now passes: {c}")
    for k in LOWER_IS_BETTER + HIGHER_IS_BETTER:
        a, b = exp.get(k), got.get(k)
        if a is None or a == b:
            continue
        up_is_bad = k in LOWER_IS_BETTER
        (worse if (b > a) == up_is_bad else changed).append(f"{k}: {a} -> {b}")
    for k in ("kind", "blocks", "pictures", "words in the original", "problems found in the original",
              "numbers to check in scanned tables"):
        if exp.get(k) is not None and exp.get(k) != got.get(k):
            (worse if k == "kind" else changed).append(f"{k}: {exp.get(k)} -> {got.get(k)}")
    # a problem after review that the accepted run didn't have is worse, also for a sample that already had another
    was = set(exp.get("round trip") or [])
    worse += [f"after review: {p}" for p in got.get("round trip") or [] if p not in was]
    changed += [f"after review, now right: {p}" for p in sorted(was - set(got.get("round trip") or []))]
    return worse, changed


# ---------------------------------------------------------------- the private copy of the web app
def start_app(data_dir: str, arxiv: bool, ai: bool):
    os.environ.update({"DATA_DIR": data_dir, "START_WORKERS": "0", "AUTH_MODE": "none", "PILOT_USERNAME": "",
                       "PILOT_PASSWORD": "", "RETENTION_DAYS": "0"})
    if not ai:
        os.environ["ALT_PROVIDER"] = "none"
    import logging
    import webapp.main
    for noisy in ("httpx", "httpx2", "webapp.worker", "pikepdf._core"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    from webapp import math_settings
    from fastapi.testclient import TestClient
    math_settings.save(arxiv)
    return TestClient(webapp.main.app), webapp


def upload(client, webapp, path: str, formulas: bool) -> str:
    page = client.get("/").text
    tok = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    with open(path, "rb") as f:
        r = client.post("/upload", data={"csrf": tok, "ai_allowed": "1"},
                        files={"file": (os.path.basename(path), f, "application/pdf")}, follow_redirects=False)
    if r.status_code not in (302, 303):
        raise RuntimeError(f"upload refused ({r.status_code})")
    job_id = r.headers["location"].split("/jobs/")[1].split("?")[0].split("/")[0]
    # formulas are read for documents uploaded with AI allowed, also when no picture model is set up here
    webapp.db.update(job_id, ai_allowed=1 if formulas else 0)
    return job_id


def run(webapp, job_id: str) -> tuple[dict, dict, float]:
    t0 = time.time()
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    if job["status"] == "failed":
        raise RuntimeError("processing failed: " + (job["error"] or "")[-300:])
    return webapp.jobs.load_result(job), webapp.jobs.load_math(job), time.time() - t0


# ---------------------------------------------------------------- the review, and what must hold after the rebuild
def _formula_place(f: dict) -> tuple:
    return (f.get("page"), "".join(str(f.get("read_latex") or f.get("latex") or "").split()),
            "".join(str(f.get("orig_text") or "").split()))


def _spread(items: list, n: int) -> list:
    return items if len(items) <= n else [items[i * len(items) // n] for i in range(n)]


def answer_review(webapp, job_id: str, result: dict, math: dict) -> dict:
    """Write answers the way the review pages save them, each one marked so that it can be told apart afterwards.
    Returns what was answered: {"alts": {key: (marker, context)}, "formulas": {id: place}, "tables": {key: read}}."""
    jobs = webapp.jobs
    review = jobs.load_review(job_id)
    given = {"alts": {}, "formulas": {}, "tables": {}}
    for n, (key, v) in enumerate(review["alts"].items(), 1):
        marker = f"Sample check description {n} {hashlib.sha1(key.encode()).hexdigest()[:8]}"
        v.update(alt=marker, approved=True, decorative=False)
        given["alts"][key] = (marker, (result.get("contexts") or {}).get(key) or "")
    # formulas: "leave as text" for some the tool couldn't read, "the layout is right" for some it could
    unread = [f for f in math.get("unmatched") or [] if f.get("id")]
    read = [f for f in math.get("formulas") or [] if f.get("id")]
    keep, layout = _spread(unread, 40), _spread(read, 40)
    if keep:
        review["math_keep_text"] = sorted(f["id"] for f in keep)
    if layout:
        review["math_layout_ok"] = sorted(f["id"] for f in layout)
    given["formulas"] = {f["id"]: _formula_place(f) for f in keep + layout}
    given["kept"] = len(keep)
    # scanned tables: the reviewer confirms what the tool shows (so the text doesn't change), for a few cells
    cells = _spread(result.get("table_suspects") or [], 10)
    if cells:
        review["table_fixes"] = {sp["key"]: sp.get("changed_to") or sp["read_as"] for sp in cells}
        if hasattr(jobs, "note_table_reads"):        # (not in versions before the answers were kept with their reading)
            jobs.note_table_reads(review, result)
        given["tables"] = {sp["key"]: sp["read_as"] for sp in cells}
    jobs.save_review(job_id, review)
    return given


def round_trip_problems(webapp, job_id: str, given: dict, first: dict, second: dict, math1: dict, math2: dict) -> list:
    """After the rebuild: is every answer still with its item? A list of what isn't (empty = all good)."""
    review, out = webapp.jobs.load_review(job_id), []
    # pictures: the same ones, each with its own description, in the review and in the built files
    lost = [k for k in given["alts"] if k not in review["alts"]]
    new = [k for k in review["alts"] if k not in given["alts"]]
    if lost or new:
        out.append(f"pictures changed between the builds: {len(lost)} gone, {len(new)} new")
    wrong = [k for k, (marker, ctx) in given["alts"].items() if k in review["alts"] and (
        review["alts"][k].get("alt") != marker or (second["alts"].get(k) or {}).get("alt") != marker
        or ((second.get("contexts") or {}).get(k) or "") != ctx)]
    if wrong:
        out.append(f"{len(wrong)} picture descriptions are not with their picture after the rebuild")
    asked = [k for k, v in review["alts"].items() if k in given["alts"] and not v.get("approved")]
    if asked:
        out.append(f"{len(asked)} approved pictures are asked about again")
    # formulas: each answer is on a formula at the same place that reads the same
    now = {f["id"]: _formula_place(f) for f in (math2.get("formulas") or []) + (math2.get("unmatched") or []) if f.get("id")}
    kept = set(review.get("math_keep_text") or []) | set(review.get("math_layout_ok") or [])
    if given["formulas"]:
        before = sorted(map(repr, given["formulas"].values()))
        after = sorted(repr(now.get(i)) for i in kept)
        if len(kept) != len(given["formulas"]):
            out.append(f"formula answers: {len(given['formulas'])} given, {len(kept)} left after the rebuild")
        elif before != after:
            n = sum(1 for a, b in zip(before, after) if a != b)
            out.append(f"{n} formula answers are on another formula after the rebuild")
    # scanned tables: the checked cells are still checked, and read what they read
    cells = {sp["key"]: sp for sp in second.get("table_suspects") or []}
    gone = [k for k in given["tables"] if k not in (review.get("table_fixes") or {})]
    moved = [k for k, read in given["tables"].items() if k in cells and cells[k].get("read_as") != read]
    if gone or moved:
        out.append(f"checked table numbers: {len(gone)} dropped, {len(moved)} on a cell that reads differently")
    # the document itself: the review changed descriptions only, so its shape and its text checks are the same
    a, b = numbers(first, math1), numbers(second, math2)
    # (not the formula counts: "leave as text" and "the layout is right" settle formulas, which moves them)
    for k in ("blocks", "pictures", "words in the original", "unexplained differences", "PDF text differences", "failed"):
        if k == "failed":
            # a picture without a description is a failure of the first build that the review is there to end
            a[k] = [c for c in a[k] if c in b[k] or "axe" not in c]
        if k == "blocks" and a[k] != b[k]:
            # "leave as text" puts back a scanned formula's printed text that the first build left out as scanner
            # noise (pipeline.py, by design): up to one more paragraph for each formula left as text
            more = b[k].get("para", 0) - a[k].get("para", 0)
            if 0 < more <= given.get("kept", 0) and {**a[k], "para": 0} == {**b[k], "para": 0}:
                continue
        if a[k] != b[k]:
            out.append(f"{k} changed in the rebuild: {a[k]} -> {b[k]}")
    return out


# ---------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("samples", help="folder with the sample PDFs")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "sample-check"),
                    help="where this check keeps its files (default: data/sample-check; safe to delete)")
    ap.add_argument("--baseline", help="the accepted numbers (default: <out>/baseline.json)")
    ap.add_argument("--update", action="store_true", help="accept this run's numbers")
    ap.add_argument("--only", action="append", default=[], help="only samples whose file name contains this")
    ap.add_argument("--no-formulas", action="store_true", help="don't read formulas as math")
    ap.add_argument("--arxiv", action="store_true", help="use the article's LaTeX from arXiv when there is one")
    ap.add_argument("--ai", action="store_true", help="draft picture descriptions with the AI model set up in .env")
    ap.add_argument("--no-round-trip", action="store_true", help="first upload only")
    ap.add_argument("--keep", action="store_true", help="keep each sample's files (both builds, review) in <out>/work")
    a = ap.parse_args()

    pdfs = sorted(p for p in glob.glob(os.path.join(a.samples, "*.pdf"))
                  if not a.only or any(s.lower() in os.path.basename(p).lower() for s in a.only))
    if not pdfs:
        print("No sample PDFs found in", a.samples)
        return 2
    baseline_path = a.baseline or os.path.join(a.out, "baseline.json")
    try:
        with open(baseline_path) as f:
            baseline = json.load(f)
    except (OSError, ValueError):
        baseline = {}
    work = os.path.join(a.out, "work")
    shutil.rmtree(work, ignore_errors=True)          # documents of an earlier check (saved answers would be reused)
    os.makedirs(work, exist_ok=True)
    client, webapp = start_app(work, a.arxiv, a.ai)

    report, any_worse, t_first, t_again = {}, False, 0.0, 0.0
    with client:
        for i, pdf in enumerate(pdfs, 1):
            name = os.path.basename(pdf)
            print(f"[{i}/{len(pdfs)}] {name}", flush=True)
            entry = {}
            try:
                job_id = upload(client, webapp, pdf, not a.no_formulas)
                first, math1, s1 = run(webapp, job_id)
                got = numbers(first, math1)
                entry = {"numbers": got, "seconds": round(s1, 1), "steps": first.get("step_seconds") or {}}
                t_first += s1
                if not a.no_round_trip:
                    given = answer_review(webapp, job_id, first, math1)
                    second, math2, s2 = run(webapp, job_id)
                    got["round trip"] = round_trip_problems(webapp, job_id, given, first, second, math1, math2)
                    entry.update(seconds_rebuild=round(s2, 1), steps_rebuild=second.get("step_seconds") or {})
                    t_again += s2
                if not a.keep:
                    webapp.jobs.remove(job_id)
                    webapp.db.delete(job_id)
            except Exception as e:
                entry["error"] = f"{type(e).__name__}: {e}"[:400]
                entry["worse"] = [entry["error"]]
                any_worse = True
                print("    ERROR", entry["error"], flush=True)
                report[name] = entry
                continue
            worse, changed = compare(name, entry["numbers"], baseline.get(name))
            was = (baseline.get(name) or {}).get("seconds")
            entry.update(worse=worse, changed=changed)
            report[name] = entry
            any_worse |= bool(worse)
            timing = f"{entry['seconds']:.0f} s" + (f" (was {was:.0f})" if was else "") + (
                f", rebuild {entry['seconds_rebuild']:.0f} s" if "seconds_rebuild" in entry else "")
            print(f"    {'WORSE' if worse else 'changed' if changed else 'same'}  {timing}", flush=True)
            for line in worse + changed:
                print("      -", line, flush=True)

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "last-run.json"), "w") as f:
        json.dump({"when": time.strftime("%Y-%m-%d %H:%M"), "first_upload_seconds": round(t_first),
                   "rebuild_seconds": round(t_again), "samples": report}, f, indent=1, ensure_ascii=False)
    if a.update:
        for name, e in report.items():
            if "numbers" in e:
                baseline[name] = dict(e["numbers"], seconds=e["seconds"], seconds_rebuild=e.get("seconds_rebuild"))
        with open(baseline_path, "w") as f:
            json.dump(baseline, f, indent=1, sort_keys=True, ensure_ascii=False)
    if not a.keep:
        shutil.rmtree(work, ignore_errors=True)      # the copies of the samples made for this check
    n_worse = sum(1 for e in report.values() if e.get("worse"))
    print(f"\n{len(report)} samples: {n_worse} worse, {sum(1 for e in report.values() if e.get('changed') and not e.get('worse'))} "
          f"changed, first uploads {t_first:.0f} s, rebuilds {t_again:.0f} s. Details: {os.path.join(a.out, 'last-run.json')}")
    if a.update:
        print("Accepted numbers saved to", baseline_path)
    return 1 if any_worse and not a.update else 0


if __name__ == "__main__":
    sys.exit(main())
