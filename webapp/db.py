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
  status TEXT NOT NULL,          -- queued | running | review | ready | failed
  ai_allowed INTEGER NOT NULL DEFAULT 0,
  submitter TEXT DEFAULT '',
  course TEXT DEFAULT '',        -- shown as "Folder" in the app (kept as course so existing data carries over)
  run_no INTEGER NOT NULL DEFAULT 0,
  inputs_hash TEXT DEFAULT '',
  error TEXT DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
"""

STATUS_LABELS = {
    "queued": "Waiting in line",
    "running": "Being remediated",
    "review": "Needs review",
    "ready": "Reviewed and ready",
    "failed": "Failed",
}


@contextmanager
def connect():
    con = sqlite3.connect(settings.db_path, timeout=30)
    con.row_factory = sqlite3.Row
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
        # jobs interrupted by a restart go back in the queue
        con.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'", (time.time(),))


def create(job_id, original_name, short_name, ai_allowed, submitter="", course=""):
    now = time.time()
    with connect() as con:
        con.execute("INSERT INTO jobs(id, original_name, short_name, status, ai_allowed, submitter, course,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (job_id, original_name, short_name, "queued", int(ai_allowed), submitter, course, now, now))


def get(job_id):
    with connect() as con:
        r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None


NO_COURSE = "__none__"


def all_jobs(limit=200, course=None):
    """Newest first. course=None: all; NO_COURSE: documents with no course; else that course (any case)."""
    sql, args = "SELECT * FROM jobs", []
    if course == NO_COURSE:
        sql += " WHERE TRIM(COALESCE(course, '')) = ''"
    elif course:
        sql += " WHERE LOWER(TRIM(course)) = LOWER(TRIM(?))"
        args.append(course)
    with connect() as con:
        return [dict(r) for r in con.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*args, limit))]


def courses():
    """Distinct course names (as first typed), sorted, with how many documents each has."""
    with connect() as con:
        rows = con.execute("SELECT MIN(TRIM(course)) AS name, COUNT(*) AS n FROM jobs "
                           "WHERE TRIM(COALESCE(course, '')) != '' GROUP BY LOWER(TRIM(course)) "
                           "ORDER BY LOWER(TRIM(course))").fetchall()
        none = con.execute("SELECT COUNT(*) FROM jobs WHERE TRIM(COALESCE(course, '')) = ''").fetchone()[0]
    return [(r["name"], r["n"]) for r in rows], none


def update(job_id, **fields):
    fields["updated_at"] = time.time()
    keys = ", ".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE jobs SET {keys} WHERE id=?", (*fields.values(), job_id))


def claim_next():
    """Atomically take the oldest queued job."""
    with _lock, connect() as con:
        con.execute("BEGIN IMMEDIATE")
        r = con.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY updated_at LIMIT 1").fetchone()
        if not r:
            return None
        con.execute("UPDATE jobs SET status='running', started_at=?, updated_at=?, error='' WHERE id=?",
                    (time.time(), time.time(), r["id"]))
        return r["id"]


def queue_position(job_id):
    with connect() as con:
        j = con.execute("SELECT updated_at FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not j:
            return None
        return con.execute("SELECT COUNT(*) FROM jobs WHERE status='queued' AND updated_at < ?",
                           (j["updated_at"],)).fetchone()[0] + 1


def delete(job_id):
    with connect() as con:
        con.execute("DELETE FROM jobs WHERE id=?", (job_id,))


def older_than(cutoff):
    with connect() as con:
        return [r["id"] for r in con.execute("SELECT id FROM jobs WHERE created_at < ? AND status != 'running'",
                                              (cutoff,))]
