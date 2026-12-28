"""Background job runner.

Each worker thread takes the oldest waiting job and runs the remediation engine in a separate process
(python -m pdfa11y.pipeline), so a document that crashes or hangs the engine can't take the web app down
with it. JOB_TIMEOUT_SECONDS stops a run that takes too long.
"""
from __future__ import annotations
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback

from . import ai_settings, db, jobs, math_settings, problems, users
from .config import settings

log = logging.getLogger("webapp.worker")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_stop = threading.Event()


def run_job(job_id: str) -> None:
    job = db.get(job_id)
    n = job["run_no"] + 1
    rdir = jobs.run_dir(job_id, n)
    os.makedirs(rdir, exist_ok=True)
    review = jobs.load_review(job_id)
    if n > 1 and review.get("table_fixes"):
        jobs.note_table_reads(review, jobs.load_result(job), fill_only=True)
    alt_path, fixes_path = jobs.write_sidecars(job_id, review, rdir) if n > 1 else (None, None)
    cmd = [sys.executable, "-m", "pdfa11y.pipeline", jobs.source_path(job_id), rdir, "--name", job["short_name"]]
    if alt_path:
        cmd += ["--alt", alt_path]
    if fixes_path:
        cmd += ["--fixes", fixes_path]
    if review.get("fair_use_notice"):
        cmd.append("--notice")
    math_before = jobs.load_math(job) if n > 1 else {}       # that run's files are deleted once this one is done
    math_path = jobs.write_math_sidecar(job_id, job, review, rdir) if n > 1 else None
    if math_path:
        cmd += ["--math", math_path]      # reuse the earlier math reading (it takes minutes), with the reviewer's edits
    env = dict(os.environ)
    # math reading is AI too: it runs only when the admin has turned it on AND the document's AI switch is on
    env.update(math_settings.env_for_jobs() if job["ai_allowed"] else {"MATH_READER": "none"})
    env["MATH_CACHE_DIR"] = jobs.math_cache_dir()   # the same PDF uploaded again reuses its formula reading
    env["ALT_CACHE_DIR"] = jobs.alt_cache_dir()     # ... and its AI alt-text drafts
    env["REMEMBERED_FIXES"] = jobs.remembered_path()  # reviewers' earlier fixes, offered as suggestions
    env["SCAN_CACHE_DIR"] = jobs.scan_cache_dir()   # ... and a scan's OCR and layout reading (also on review rebuilds)
    if job["ai_allowed"] and ai_settings.available():
        env.update(ai_settings.env_for_jobs())      # the AI settings in force right now (page, else .env)
    else:
        cmd.append("--no-ai")
    env.setdefault("CHROME", "/usr/bin/google-chrome")
    # The engine already OCRs pages in parallel; Tesseract's own threading on top of that oversubscribes the CPU.
    env.setdefault("OMP_THREAD_LIMIT", "1")
    log.info("job %s run %s started", job_id, n)   # no file name: the log outlives the document
    t0 = time.time()
    try:
        with open(os.path.join(rdir, "run.log"), "w") as lf:
            # its own process group, so a stop also ends the programs it started (the math reader)
            proc = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT, env=env,
                                    start_new_session=True)
            try:
                rc = proc.wait(timeout=settings.job_timeout)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                raise
        ok = rc == 0
        err = "" if ok else _tail(os.path.join(rdir, "run.log"))
    except subprocess.TimeoutExpired:
        ok, err = False, f"Processing took longer than {settings.job_timeout // 60} minutes and was stopped."
    if not ok and _stop.is_set():
        db.update(job_id, status="queued")      # the server is shutting down: run it again after the restart
        return
    if not ok:
        db.update(job_id, status="failed", error=err or "The tool stopped with an error.",
                  finished_at=time.time())
        _note([problems.of_failure(err)], job_id)
        log.warning("job %s failed after %.0fs", job_id, time.time() - t0)
        return
    if db.get(job_id) is None:      # deleted (or its account removed) while it ran
        jobs.remove(job_id)
        return
    db.update(job_id, run_no=n)
    job = db.get(job_id)
    result = jobs.load_result(job)
    jobs.compact_run(job_id, n, job["short_name"])
    jobs.prune_old_runs(job_id, n)
    review = jobs.merge_result_into_review(job_id, result, math_before, jobs.load_math(job))
    built = jobs.inputs_hash(review)
    status = jobs.review_status({**job, "inputs_hash": built}, result, review)
    db.update(job_id, status=jobs.settled_status(status), inputs_hash=built,
              finished_at=time.time())
    _log_run(job_id, n, result)
    _note(problems.in_result(result), job_id)
    users.add_usage(job.get("owner_id"), runs=1, ai_requests=int((result.get("ai") or {}).get("requests") or 0))
    log.info("job %s run %s finished in %.0fs", job_id, n, time.time() - t0)


def _log_run(job_id, n, result):
    """The change log entry for a run: every change the tool made, by kind, and what the checks found."""
    try:
        from pdfa11y.allowed_changes import ALLOWED
        ac = result.get("allowed_changes_check") or {}
        cc = result.get("content_check") or {}
        at = result.get("attribution_check") or {}
        jobs.log_change(job_id, "run", run=n,
                        changes={ALLOWED[k][0]: v for k, v in (ac.get("counts") or {}).items() if k in ALLOWED},
                        corrections=[f"{c.get('category')}: “{c.get('before')}” → “{c.get('after')}”"
                                     for c in result.get("corrections") or []],
                        left_out=[(f"Page {d['page']}, " if d.get("page") else "") + f"{d.get('category')}: “{d.get('text')}”" for d in result.get("dispositions") or []],
                        differences=[f"Page {d['page']}: " + "; ".join(
                            f"{side} “{' '.join(x for x in words if x)}”" for side, words in
                            (("original", d.get("original")), ("accessible version", d.get("accessible"))) if words)
                            for d in cc.get("differences") or []],
                        text_unchanged=bool(cc.get("identical")), only_allowed_changes=bool(ac.get("ok", True)),
                        attribution_kept=bool(at.get("ok", True)), ai_requests=(result.get("ai") or {}).get("requests", 0))
    except Exception as e:  # the log must never fail a job
        log.warning("change log for %s failed: %s", job_id, type(e).__name__)


def _note(what, job_id):
    """The Error Log on the Admin Settings page; it must never fail a job."""
    try:
        problems.record(what, job_id)
    except Exception as e:
        log.warning("error log failed: %s", type(e).__name__)


def _log_error(what, e):
    """Where an error happened, without its message: a message can name a document's file, and the server log
    outlives the document."""
    log.error("%s: %s\n%s", what, type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))


def _tail(path, n=1500):
    try:
        with open(path, errors="replace") as f:
            return f.read()[-n:]
    except OSError:
        return ""


def _loop():
    while not _stop.is_set():
        job_id = None
        try:
            # documents that may ask the AI model take turns on it (AI_WORKERS at a time); others don't wait
            job_id = db.claim_next(ai_limit=max(1, settings.ai_workers) if ai_settings.available() else None)
            if job_id:
                run_job(job_id)
                continue
        except Exception as e:
            _log_error("worker error", e)
            if job_id:
                db.update(job_id, status="failed", error=f"Internal error: {e}")
                _note([problems.of_failure("".join(traceback.format_exception(e)))], job_id)
        _stop.wait(2)


def _kill_group(proc):
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.wait()


def cleanup_old():
    """Delete jobs (files and records) older than RETENTION_DAYS."""
    if settings.retention_days <= 0:
        return 0
    cutoff = time.time() - settings.retention_days * 86400
    ids = db.older_than(cutoff)
    for jid in ids:
        jobs.remove(jid)
        db.delete(jid)
    jobs.prune_math_cache(cutoff)
    return len(ids)


def _janitor():
    while not _stop.is_set():
        try:
            n = cleanup_old()
            if n:
                log.info("deleted %d jobs older than %d days", n, settings.retention_days)
        except Exception as e:
            _log_error("cleanup error", e)
        _stop.wait(3600)


def start():
    for i in range(max(1, settings.workers)):
        threading.Thread(target=_loop, name=f"worker-{i}", daemon=True).start()
    threading.Thread(target=_janitor, name="janitor", daemon=True).start()


def stop():
    _stop.set()
