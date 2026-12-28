"""Accounts, sign-in sessions and usage counts for several people sharing one server.

Three sign-in modes (AUTH_MODE, see webapp/config.py and docs/SETUP-IT.md):

  none   One person on their own computer. No sign-in; everything belongs to one built-in account.
  local  Accounts with a password, created by an admin (on the Admin Settings page, or `python -m webapp.users add`).
  sso    University single sign-on. A reverse proxy (Shibboleth, mod_auth_mellon, oauth2-proxy...) signs the
         person in and passes their user name in a header; the app trusts that header only when the proxy also
         sends the shared secret SSO_PROXY_SECRET.

Each document belongs to the account that uploaded it, and only that account can open it. Admins see usage
numbers and manage accounts; they can't open other people's documents.

Command line (on the server, as the app's user):
  python -m webapp.users add <name> [--admin] [--display "Full Name"]   prints a temporary password
  python -m webapp.users reset <name>                                     prints a new temporary password
  python -m webapp.users admin <name> on|off
  python -m webapp.users list
"""
from __future__ import annotations
import gzip
import hashlib
import os
import hmac
import json
import re
import secrets
import threading
import time
import unicodedata

from . import db
from .config import settings

LOCAL_USER = "local"         # the built-in account used when AUTH_MODE=none
MIN_PASSWORD = 15            # NIST SP 800-63B-4: at least 15 when the password is the only factor
MAX_PASSWORD = 256           # NIST: allow at least 64; the cap only stops absurdly long input
_fail_lock = threading.Lock()
_failures: dict[str, list[float]] = {}
FAIL_LIMIT, FAIL_WINDOW = 8, 15 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,     -- sign-in name, lower case (the SSO user name in sso mode)
  display_name TEXT DEFAULT '',
  email TEXT DEFAULT '',
  is_admin INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT DEFAULT '',     -- local mode only
  must_change INTEGER NOT NULL DEFAULT 0,
  blocked INTEGER NOT NULL DEFAULT 0,
  prefs TEXT DEFAULT '{}',
  uploads_total INTEGER NOT NULL DEFAULT 0,
  runs_total INTEGER NOT NULL DEFAULT 0,
  ai_requests_total INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  last_seen REAL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
"""


def init(con):
    """Create the tables; called from db.init() inside its connection."""
    con.executescript(SCHEMA)
    if not con.execute("SELECT 1 FROM users WHERE username=?", (LOCAL_USER,)).fetchone() and (
            settings.auth_mode == "none" or con.execute("SELECT COUNT(*) FROM jobs WHERE owner_id IS NULL").fetchone()[0]):
        con.execute("INSERT INTO users(username, display_name, is_admin, created_at) VALUES (?,?,1,?)",
                    (LOCAL_USER, "Local user", time.time()))
    local = con.execute("SELECT id FROM users WHERE username=?", (LOCAL_USER,)).fetchone()
    if local:   # documents from before accounts existed belong to the built-in account
        con.execute("UPDATE jobs SET owner_id=? WHERE owner_id IS NULL", (local["id"],))
    con.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))


# ---------------------------------------------------------------- passwords
def _nfc(pw: str) -> str:
    """NIST asks for Unicode NFC normalization, so the same password typed on any device matches."""
    return unicodedata.normalize("NFC", pw or "")


def hash_password(pw: str) -> str:
    pw = _nfc(pw)
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str) -> bool:
    # NFC first; the raw form keeps any non-ASCII password saved before normalization working
    return _check(_nfc(pw), stored) or (_nfc(pw) != (pw or "") and _check(pw, stored))


def _check(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, h = (stored or "").split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash():
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_hex(8))
    return _DUMMY


def temporary_password() -> str:
    # easy to read aloud or type: no look-alike characters; 19 characters, so it meets the 15 minimum
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))


# ---------------------------------------------------------------- blocklist (NIST SP 800-63B-4 3.1.1.2)
# Common and breached passwords of 15+ characters, from the public SecLists password lists (MIT licence),
# lower case with spaces and punctuation removed. Checked on this server only; nothing is sent anywhere.
_BLOCKLIST_FILE = os.path.join(os.path.dirname(__file__), "blocklists", "common_passwords.txt.gz")
_blocklist = None
# Words tied to this tool. With the person's email, a password made mostly of these is too easy to guess.
CONTEXT_WORDS = ("pdf", "accessibility", "accessible", "access", "tool", "password", "passwd", "remediation",
                 "university", "faculty", "moodle", "login", "signin", "welcome", "letmein", "admin")


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", _nfc(text).casefold())


def _common_passwords() -> set:
    global _blocklist
    if _blocklist is None:
        try:
            with gzip.open(_BLOCKLIST_FILE, "rt", encoding="utf-8") as f:
                _blocklist = {line.strip() for line in f if line.strip()}
        except OSError:
            _blocklist = set()
    return _blocklist


def _too_simple(sq: str) -> bool:
    """One character or a short pattern repeated (aaaa..., abcabc...), or a run like 123456... or abcdef..."""
    if any(sq == sq[:n] * (len(sq) // n) + sq[:len(sq) % n] for n in range(1, 5)):
        return True
    steps = {ord(b) - ord(a) for a, b in zip(sq, sq[1:])}
    return len(steps) == 1 and steps <= {1, -1}


def _mostly_context(sq: str, username: str) -> bool:
    words = set(CONTEXT_WORDS)
    name = _squash(username)
    if username and "@" in username:
        local, _, domain = username.partition("@")
        words |= {_squash(local), _squash(domain.split(".")[0]), name}
        words |= {_squash(p) for p in re.split(r"[._+-]", local)}
    elif name:
        words.add(name)
    rest = sq
    for w in sorted((w for w in words if len(w) >= 3), key=len, reverse=True):
        rest = rest.replace(w, "")
    rest = re.sub(r"\d", "", rest)
    return len(rest) < 6


def password_problem(pw: str, confirm: str | None = None, username: str = "") -> str | None:
    """Why a new password can't be used (None when it can). No mix-of-characters rules, per NIST."""
    length = len(_nfc(pw))
    if length < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters for the new password. You typed {length}."
    if length > MAX_PASSWORD:
        return f"Use no more than {MAX_PASSWORD} characters for the new password."
    if confirm is not None and _nfc(pw) != _nfc(confirm):
        return "The two new passwords don’t match. Type the same password in both boxes."
    sq = _squash(pw)
    if sq in _common_passwords() or _too_simple(sq):
        return ("That password is on a list of common or leaked passwords, so it’s easy to guess. "
                "Choose a different one, such as a short sentence that means something to you.")
    if _mostly_context(sq, username):
        return ("That password is mostly your email or words about this tool, so it’s easy to guess. "
                "Choose a different one.")
    return None


# ---------------------------------------------------------------- accounts
def normalize(username: str) -> str:
    return (username or "").strip().lower()


def valid_username(username: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9._@+-]{0,99}", username))


def valid_email(address: str) -> bool:
    """A plausible email address that is also a valid sign-in name, such as jsmith@university.edu."""
    return valid_username(address) and bool(re.fullmatch(r"[^@]+@[^@.]+(\.[^@.]+)+", address))


def email_problem(address: str, user_id=None):
    """Why this can't be someone's sign-in email (None when it can). Expects a normalized address."""
    if not address:
        return "Enter their email address."
    if not valid_email(address):
        return "Enter a full email address, such as jsmith@university.edu, with no spaces."
    other = by_name(address)
    if other and other["id"] != user_id:
        return f"There is already an account called {address}."
    return None


def change_username(user_id, new_name):
    """Give an account a new sign-in name (its documents and password stay). Email follows when it is one."""
    new_name = normalize(new_name)
    fields = {"username": new_name}
    if valid_email(new_name):
        fields["email"] = new_name
    update(user_id, **fields)


def _row(r):
    if not r:
        return None
    u = dict(r)
    try:
        u["prefs"] = json.loads(u.get("prefs") or "{}")
    except ValueError:
        u["prefs"] = {}
    u["name"] = u["display_name"] or u["username"]
    return u


def get(user_id):
    with db.connect() as con:
        return _row(con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone())


def by_name(username):
    with db.connect() as con:
        return _row(con.execute("SELECT * FROM users WHERE username=?", (normalize(username),)).fetchone())


def create(username, display_name="", email="", is_admin=False, password=None, must_change=True):
    username = normalize(username)
    if not valid_username(username):
        raise ValueError("A sign-in name can use letters, numbers, and . _ @ + - only, with no spaces.")
    with db.connect() as con:
        if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise ValueError(f"There is already an account called {username}.")
        con.execute("INSERT INTO users(username, display_name, email, is_admin, password_hash, must_change, created_at)"
                    " VALUES (?,?,?,?,?,?,?)", (username, display_name.strip()[:100], email.strip()[:200],
                                                int(is_admin), hash_password(password) if password else "",
                                                int(bool(password) and must_change), time.time()))
    return by_name(username)


def update(user_id, **fields):
    if "prefs" in fields:
        fields["prefs"] = json.dumps(fields["prefs"])
    keys = ", ".join(f"{k}=?" for k in fields)
    with db.connect() as con:
        con.execute(f"UPDATE users SET {keys} WHERE id=?", (*fields.values(), user_id))


def set_password(user_id, pw, must_change=False):
    update(user_id, password_hash=hash_password(pw), must_change=int(must_change))
    end_sessions(user_id)


def all_users():
    """Every account with its current number of documents, for the Admin Settings page."""
    with db.connect() as con:
        rows = con.execute("SELECT u.*, (SELECT COUNT(*) FROM jobs j WHERE j.owner_id=u.id) AS docs_now, "
                           "(SELECT COUNT(*) FROM jobs j WHERE j.owner_id=u.id AND j.status IN ('queued','running'))"
                           " AS docs_waiting FROM users u ORDER BY LOWER(COALESCE(NULLIF(u.display_name,''), u.username))"
                           ).fetchall()
    return [_row(r) for r in rows]


ACTIVE_DAYS, AWAY_DAYS = 30, 90          # "active" on the Admin Settings page; "haven't signed in for a while" on the Accounts page
# what the Accounts page sorts by: {name: (value, whether the largest comes first)}
SORTS = {"name": (lambda u: u["name"].casefold(), False), "email": (lambda u: u["username"].casefold(), False),
         "documents": (lambda u: u["docs_now"], True), "active": (lambda u: u["last_seen"] or 0, True)}


def counts() -> dict:
    with db.connect() as con:
        r = con.execute("SELECT COUNT(*), COALESCE(SUM(last_seen >= ?), 0) FROM users", (time.time() - ACTIVE_DAYS * 86400,)).fetchone()
    return {"total": r[0], "active": r[1]}


def find(q="", show="", sort="active", down=True) -> list:
    """The accounts whose name or email holds every word of q. show: "admins", "away" (no visit for AWAY_DAYS, or never),
    or everyone."""
    words, since = q.casefold().split(), time.time() - AWAY_DAYS * 86400
    found = [u for u in all_users()
             if all(w in f"{u['display_name']} {u['username']} {u['email']}".casefold() for w in words)
             and (show != "admins" or u["is_admin"]) and (show != "away" or (u["last_seen"] or 0) < since)]
    return sorted(found, key=SORTS[sort][0], reverse=down)          # equal ones stay in order of name


def admin_count():
    with db.connect() as con:
        return con.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND blocked=0").fetchone()[0]


def add_usage(user_id, uploads=0, runs=0, ai_requests=0):
    if not user_id:
        return
    with db.connect() as con:
        con.execute("UPDATE users SET uploads_total=uploads_total+?, runs_total=runs_total+?, "
                    "ai_requests_total=ai_requests_total+? WHERE id=?", (uploads, runs, ai_requests, user_id))


def touch(user):
    if not user.get("last_seen") or time.time() - user["last_seen"] > 300:
        update(user["id"], last_seen=time.time())


def remove(user_id):
    """Delete an account, its sessions and all its documents (files and change logs included)."""
    from . import jobs
    with db.connect() as con:
        ids = [r["id"] for r in con.execute("SELECT id FROM jobs WHERE owner_id=?", (user_id,))]
        con.execute("DELETE FROM jobs WHERE owner_id=?", (user_id,))
        con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        con.execute("DELETE FROM users WHERE id=?", (user_id,))
    for j in ids:
        jobs.remove(j)
    return len(ids)


# ---------------------------------------------------------------- sessions (local mode)
def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(user_id) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with db.connect() as con:
        con.execute("INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                    (_h(token), user_id, now, now + settings.session_hours * 3600))
    return token


def session_user(token):
    if not token:
        return None
    with db.connect() as con:
        r = con.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                        "WHERE s.token_hash=? AND s.expires_at>? AND u.blocked=0", (_h(token), time.time())).fetchone()
    return _row(r)


def end_session(token):
    if token:
        with db.connect() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def end_sessions(user_id):
    with db.connect() as con:
        con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def throttled(key: str) -> bool:
    now = time.time()
    with _fail_lock:
        recent = [t for t in _failures.get(key, []) if now - t < FAIL_WINDOW]
        _failures[key] = recent
        return len(recent) >= FAIL_LIMIT


def record_failure(key: str):
    _failed(key)


def _failed(key: str):
    with _fail_lock:
        _failures.setdefault(key, []).append(time.time())


def authenticate(username, password, client_ip=""):
    """The account for this name and password, or (None, reason)."""
    username = normalize(username)
    keys = (f"u:{username}",) + ((f"ip:{client_ip}",) if client_ip else ())
    if any(throttled(k) for k in keys):
        return None, "throttled"
    u = by_name(username)
    ok = check_password(password, u["password_hash"] if u and u["password_hash"] else _dummy_hash())
    if not u or not ok or u["blocked"] or not u["password_hash"]:
        for k in keys:
            _failed(k)
        return None, "blocked" if (u and ok and u["blocked"]) else "wrong"
    with _fail_lock:
        _failures.pop(keys[0], None)
    return u, ""


# ---------------------------------------------------------------- single sign-on
def admin_names() -> set:
    return {normalize(x) for x in settings.admin_users.split(",") if x.strip()}


def sso_user(username, display_name="", email=""):
    """The account for a person the university's sign-on has identified; created on first visit if allowed."""
    username = normalize(username)
    if not username:
        return None, "missing"
    u = by_name(username)
    if not u:
        if not (settings.sso_auto_create or username in admin_names()):
            return None, "no_account"
        try:
            u = create(username, display_name, email, is_admin=username in admin_names())
        except ValueError:      # created by a simultaneous first request, or an unusual name
            u = by_name(username)
            if not u:
                return None, "bad_name"
    if u["blocked"]:
        return None, "blocked"
    changes = {}
    if display_name and display_name != u["display_name"]:
        changes["display_name"] = display_name[:100]
    if email and email != u["email"]:
        changes["email"] = email[:200]
    if username in admin_names() and not u["is_admin"]:
        changes["is_admin"] = 1
    if changes:
        update(u["id"], **changes)
        u = get(u["id"])
    return u, ""


def local_user():
    u = by_name(LOCAL_USER)
    if not u:
        u = create(LOCAL_USER, "Local user", is_admin=True)
    return u


# ---------------------------------------------------------------- command line
def _cli(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m webapp.users", description="Manage accounts (AUTH_MODE=local or sso).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="create an account and print its temporary password")
    a.add_argument("username"), a.add_argument("--admin", action="store_true"), a.add_argument("--display", default="")
    a.add_argument("--email", default="")
    r = sub.add_parser("reset", help="print a new temporary password for an account")
    r.add_argument("username")
    m = sub.add_parser("admin", help="give or take away admin rights")
    m.add_argument("username"), m.add_argument("on_off", choices=["on", "off"])
    sub.add_parser("list", help="list accounts")
    args = ap.parse_args(argv)
    db.init()
    if args.cmd == "add":
        pw = temporary_password() if settings.auth_mode != "sso" else None
        u = create(args.username, args.display, args.email, is_admin=args.admin, password=pw)
        print(f"Created {u['username']}{' (admin)' if u['is_admin'] else ''}.")
        if pw:
            print(f"Temporary password: {pw}\nThey choose their own password the first time they sign in.")
    elif args.cmd == "reset":
        u = by_name(args.username) or ap.error(f"no account called {args.username}")
        pw = temporary_password()
        set_password(u["id"], pw, must_change=True)
        print(f"Temporary password for {u['username']}: {pw}")
    elif args.cmd == "admin":
        u = by_name(args.username) or ap.error(f"no account called {args.username}")
        update(u["id"], is_admin=int(args.on_off == "on"))
        print(f"{u['username']} is {'now' if args.on_off == 'on' else 'no longer'} an admin.")
    else:
        for u in all_users():
            print(f"{u['username']:30} {'admin ' if u['is_admin'] else '      '}{'blocked ' if u['blocked'] else ''}"
                  f"{u['docs_now']} document(s) now, {u['uploads_total']} uploaded in total")


if __name__ == "__main__":
    _cli()
