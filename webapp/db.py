"""Job records in SQLite. One row per uploaded document."""
from __future__ import annotations
import sqlite3
import threading
import time
from contextlib import contextmanager

from .config import settings

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  original_name TEXT NOT NULL,
  short_name TEXT NOT NULL,
  status TEXT NOT NULL,          -- queued | running | review | locked | ready | failed
  ai_allowed INTEGER NOT NULL DEFAULT 0,
  submitter TEXT DEFAULT '',
  course TEXT DEFAULT '',        -- shown as "Folder" in the app (kept as course so existing data carries over)
  run_no INTEGER NOT NULL DEFAULT 0,
  inputs_hash TEXT DEFAULT '',
  error TEXT DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  owner_id INTEGER               -- the account that uploaded it (webapp/users.py); only it can open the document
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
"""

STATUS_LABELS = {
    "queued": "Waiting in line",
    "running": "Being processed",
    "review": "Needs review",
    "locked": "Locked",             # the tool lost a notice or made a change it isn't allowed to (jobs.settled_status)
    "ready": "Reviewed and ready",
    "failed": "Failed",
}

# A document that already ran once goes back in line only to be rebuilt with the reviewer's changes (for example
# after approving an AI-drafted equation). Say so, so a reviewed document doesn't look as if it were starting over.
REBUILD_LABELS = {
    "queued": "Rebuilding soon with your review",
    "running": "Rebuilding with your review",
}


def status_label(job):
    if job.get("run_no") and job["status"] in REBUILD_LABELS:
        return REBUILD_LABELS[job["status"]]
    return STATUS_LABELS.get(job["status"], job["status"])


@contextmanager
def connect():
    con = sqlite3.connect(settings.db_path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA secure_delete=ON")      # a deleted document's file name is overwritten, not left in unused space
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init():
    import os
    os.makedirs(settings.jobs_dir, exist_ok=True)
    with connect() as con:
        con.executescript(SCHEMA)
        cols = {r["name"] for r in con.execute("PRAGMA table_info(jobs)")}
        if "owner_id" not in cols:       # databases from before accounts existed
            con.execute("ALTER TABLE jobs ADD COLUMN owner_id INTEGER")
        con.execute("CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(owner_id, created_at)")
        from . import users
        users.init(con)
        # jobs interrupted by a restart go back in the queue
        con.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'", (time.time(),))


def create(job_id, original_name, short_name, ai_allowed, submitter="", course="", owner_id=None):
    now = time.time()
    with connect() as con:
        con.execute("INSERT INTO jobs(id, original_name, short_name, status, ai_allowed, submitter, course,"
                    " created_at, updated_at, owner_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (job_id, original_name, short_name, "queued", int(ai_allowed), submitter, course, now, now,
                     owner_id))


def get(job_id):
    with connect() as con:
        r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None


NO_COURSE = "__none__"


def all_jobs(owner_id, limit=200, course=None):
    """One account's documents, newest first. course=None: all; NO_COURSE: documents with no course; else that
    course (any case)."""
    sql, args = "SELECT * FROM jobs WHERE owner_id=?", [owner_id]
    if course == NO_COURSE:
        sql += " AND TRIM(COALESCE(course, '')) = ''"
    elif course:
        sql += " AND LOWER(TRIM(course)) = LOWER(TRIM(?))"
        args.append(course)
    with connect() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit))]


def courses(owner_id):
    """One account's distinct course names (as first typed), sorted, with how many documents each has."""
    with connect() as con:
        rows = con.execute("SELECT MIN(TRIM(course)) AS name, COUNT(*) AS n FROM jobs "
                           "WHERE owner_id=? AND TRIM(COALESCE(course, '')) != '' GROUP BY LOWER(TRIM(course)) "
                           "ORDER BY LOWER(TRIM(course))", (owner_id,)).fetchall()
        none = con.execute("SELECT COUNT(*) FROM jobs WHERE owner_id=? AND TRIM(COALESCE(course, '')) = ''",
                           (owner_id,)).fetchone()[0]
    return [(r["name"], r["n"]) for r in rows], none


def update(job_id, **fields):
    fields["updated_at"] = time.time()
    keys = ", ".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE jobs SET {keys} WHERE id=?", (*fields.values(), job_id))


def _queue_order(con):
    """Waiting documents in the order they will run. People take turns: each person's first waiting document
    comes before anyone's second, so one person uploading twenty readings doesn't hold up everyone else.
    Within a person's documents, rebuilds of documents they already reviewed (run_no > 0) go before new uploads:
    the reviewer is usually waiting for that one. Otherwise the document that has waited longest goes first."""
    queued = con.execute("SELECT id, owner_id, ai_allowed, updated_at, run_no FROM jobs WHERE status='queued' "
                         "ORDER BY (run_no = 0), updated_at").fetchall()
    running = con.execute("SELECT owner_id, ai_allowed FROM jobs WHERE status='running'").fetchall()
    turns = {}
    for r in running:
        turns[r["owner_id"]] = turns.get(r["owner_id"], 0) + 1
    order = []
    for q in queued:
        t = turns.get(q["owner_id"], 0)
        turns[q["owner_id"]] = t + 1
        order.append((t, q["run_no"] == 0, q["updated_at"], q))
    order.sort(key=lambda x: x[:3])
    ai_running = sum(1 for r in running if r["ai_allowed"])
    return [x[3] for x in order], ai_running


def claim_next(ai_limit=None):
    """Atomically take the next waiting job (see _queue_order). ai_limit: how many documents with AI allowed may
    run at once (None: no limit, for example when no AI model is configured)."""
    with _lock, connect() as con:
        con.execute("BEGIN IMMEDIATE")
        order, ai_running = _queue_order(con)
        pick = None
        for q in order:
            if q["ai_allowed"] and ai_limit is not None and ai_running >= ai_limit:
                continue
            pick = q
            break
        if not pick:
            return None
        con.execute("UPDATE jobs SET status='running', started_at=?, updated_at=?, error='' WHERE id=?",
                    (time.time(), time.time(), pick["id"]))
        return pick["id"]


def queue_position(job_id):
    """1 = next to run."""
    with connect() as con:
        order, _ = _queue_order(con)
    for i, q in enumerate(order):
        if q["id"] == job_id:
            return i + 1
    return None


def documents_ahead(job_id) -> int:
    """How many documents run before a waiting one: those running now, and those ahead of it in line."""
    with connect() as con:
        order, _ = _queue_order(con)
        running = con.execute("SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
    ids = [q["id"] for q in order]
    return running + (ids.index(job_id) if job_id in ids else 0)


def waiting_count(owner_id):
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM jobs WHERE owner_id=? AND status IN ('queued','running')",
                           (owner_id,)).fetchone()[0]


def queue_summary():
    with connect() as con:
        return {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}


def delete(job_id):
    with connect() as con:
        con.execute("DELETE FROM jobs WHERE id=?", (job_id,))


def older_than(cutoff):
    with connect() as con:
        return [r["id"] for r in con.execute("SELECT id FROM jobs WHERE created_at < ? AND status != 'running'",
                                              (cutoff,))]
