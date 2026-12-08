"""Where a job's files live, and the review state that drives each rebuild.

data/jobs/<id>/
  source.pdf            the upload
  review.json           reviewer decisions: alt text, approvals, OCR corrections
  runs/<n>/             each remediation run (n = 1, 2, ...): outputs, result JSON, AI log, images
  runs/<n>/run.log      what the engine printed (for troubleshooting)
"""
from __future__ import annotations
import hashlib
import json
import os
import re
import shutil

from .config import settings


def job_dir(job_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id or ""):
        raise ValueError("bad job id")
    return os.path.join(settings.jobs_dir, job_id)


def source_path(job_id):
    return os.path.join(job_dir(job_id), "source.pdf")


def run_dir(job_id, n):
    return os.path.join(job_dir(job_id), "runs", str(n))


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


def save_review(job_id, review: dict):
    p = os.path.join(job_dir(job_id), "review.json")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(review, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


def merge_result_into_review(job_id, result: dict) -> dict:
    """After a run: every image the engine found gets a review entry; existing decisions are kept."""
    review = load_review(job_id)
    for key, a in (result.get("alts") or {}).items():
        if key in review["alts"]:
            continue
        review["alts"][key] = {
            "alt": a.get("alt", ""), "description": a.get("description", ""),
            "decorative": bool(a.get("decorative")), "latex": a.get("latex", ""),
            "source": a.get("source", ""), "approved": False,
            "kind": (result.get("alt_kinds") or {}).get(key, "figure"),
        }
    save_review(job_id, review)
    return review


def inputs_hash(review: dict) -> str:
    """Fingerprint of everything that changes the output (approvals alone do not)."""
    content = {"alts": {k: [v.get("alt", ""), v.get("description", ""), bool(v.get("decorative")), v.get("latex", "")]
                        for k, v in sorted(review.get("alts", {}).items())},
               "fixes": dict(sorted((review.get("fixes") or {}).items()))}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def write_sidecars(job_id, review: dict, rdir: str):
    """The engine's input files for a rebuild: the reviewed alt text and the OCR corrections."""
    alt = {}
    for k, v in review.get("alts", {}).items():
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
    fixes_path = None
    if fixes:
        fixes_path = os.path.join(rdir, "fixes.json")
        with open(fixes_path, "w") as f:
            json.dump(fixes, f, indent=1, ensure_ascii=False)
    return (alt_path if alt else None), fixes_path


def review_status(job, result, review) -> dict:
    """What still needs a person before the files can be called final."""
    alts = review.get("alts", {})
    pending = [k for k, v in alts.items() if not v.get("approved")]
    missing = [k for k, v in alts.items() if not v.get("decorative") and not (v.get("alt") or "").strip()]
    scanned = bool(result and result.get("kind") == "scanned")
    ocr_pending = scanned and not review.get("ocr_reviewed")
    content_ok = bool(result and result.get("content_check", {}).get("identical")
                      and (result.get("parts_content_check") is None or result["parts_content_check"].get("identical"))
                      and result.get("pdf_text_check", {}).get("identical"))
    axe = (result or {}).get("axe") or {}
    axe_ok = isinstance(axe, dict) and "violations" in axe and not axe["violations"]
    return {"alts_total": len(alts), "alts_pending": len(pending), "alts_missing": len(missing),
            "scanned": scanned, "ocr_pending": ocr_pending, "content_ok": content_ok, "axe_ok": axe_ok,
            "complete": not pending and not missing and not ocr_pending}


def outputs(job) -> dict:
    """Downloadable files of the latest run: label -> path."""
    if not job["run_no"]:
        return {}
    d = run_dir(job["id"], job["run_no"])
    n = job["short_name"]
    out = {}
    for label, fn in (("html", f"{n}_accessible.html"), ("pdf", f"{n}_accessible.pdf"),
                      ("report", "content_check_report.html"), ("parts_zip", f"{n}_parts.zip")):
        p = os.path.join(d, fn)
        if os.path.exists(p):
            out[label] = p
    return out


def remove(job_id):
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
