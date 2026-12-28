"""Several people on one server: sign-in, private documents, taking turns in the queue, and the admin page."""
import os
import re

import pytest

from .conftest import make_pdf

ENV_KEYS = ("DATA_DIR", "START_WORKERS", "ALT_PROVIDER", "PILOT_USERNAME", "PILOT_PASSWORD", "AUTH_MODE",
            "ADMIN_USERS", "SSO_PROXY_SECRET", "SSO_AUTO_CREATE", "MAX_QUEUED_PER_USER")


def _load(tmp_path_factory, **env):
    saved = {k: os.environ.get(k) for k in ENV_KEYS}
    os.environ.update({"DATA_DIR": str(tmp_path_factory.mktemp("data")), "START_WORKERS": "0", "ALT_PROVIDER": "none",
                       "PILOT_USERNAME": "", "PILOT_PASSWORD": "", "ADMIN_USERS": "", "SSO_PROXY_SECRET": "",
                       "SSO_AUTO_CREATE": "1", "MAX_QUEUED_PER_USER": "20", **env})
    from .conftest import reload_webapp
    reload_webapp()
    return saved


def _restore(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(scope="module")
def local_env(tmp_path_factory):
    saved = _load(tmp_path_factory, AUTH_MODE="local")
    import webapp
    from fastapi.testclient import TestClient
    with TestClient(webapp.main.app) as client:
        yield client, webapp, tmp_path_factory.mktemp("pdfs")
    _restore(saved)


def tok(client, path="/"):
    t = client.get(path).text
    m = re.search(r'name="csrf" value="([^"]+)"', t)
    assert m, t[-1500:]
    return m.group(1)


def login(client, name, pw, follow=False):
    return client.post("/login", data={"csrf": tok(client, "/login"), "username": name, "password": pw},
                       follow_redirects=follow)


def new_client(webapp):
    from fastapi.testclient import TestClient
    return TestClient(webapp.main.app)


def signed_in(webapp, name, admin=False):
    """A browser signed in as a fresh account that has already chosen its password."""
    webapp.users.create(name, name.title(), is_admin=admin, password="first-pass-123", must_change=False)
    c = new_client(webapp)
    assert login(c, name, "first-pass-123").status_code == 303
    return c


def upload(client, path, **extra):
    with open(path, "rb") as f:
        r = client.post("/upload", data={"csrf": tok(client), **extra},
                        files={"file": (os.path.basename(path), f, "application/pdf")}, follow_redirects=False)
    return r


def job_id_of(r):
    return r.headers["location"].split("/jobs/")[1].split("?")[0]


def test_sign_in_required_and_first_password(local_env):
    client, webapp, _ = local_env
    r = client.get("/jobs?folder=X", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/jobs%3Ffolder%3DX"
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    assert client.post("/upload", data={}).status_code == 401
    assert client.get("/healthz").status_code == 200
    page = client.get("/login").text
    assert 'autocomplete="username"' in page and "My documents" not in page     # no menu before signing in
    assert "Type the email address your account was set up with" in page
    assert 'autocapitalize="none" inputmode="email"' in page        # not escaped

    webapp.users.create("ana", "Ana Admin", is_admin=True, password="temp-pass-1")
    r = login(client, "ana", "wrong-password")
    assert r.status_code == 400 and "match. Check them" in r.text and 'href="#username"' in r.text
    r = login(client, "ANA ", "temp-pass-1")
    assert r.status_code == 303 and r.headers["location"] == "/account/password"
    # a temporary password must be replaced before anything else
    assert client.get("/jobs", follow_redirects=False).headers["location"] == "/account/password"
    t = tok(client, "/account/password")
    r = client.post("/account/password", data={"csrf": t, "current": "temp-pass-1", "new": "short", "confirm": "short"})
    assert r.status_code == 400 and "at least 15" in r.text
    r = client.post("/account/password", data={"csrf": t, "current": "temp-pass-1", "new": "blue kites over the river",
                                               "confirm": "blue kites over the river"}, follow_redirects=False)
    assert r.status_code == 303
    home = client.get("/").text
    assert "My documents" in home and 'href="/admin"' in home and "Sign out" in home
    # signing out ends the session
    client.post("/logout", data={"csrf": tok(client)})
    assert client.get("/", follow_redirects=False).status_code == 303
    assert login(client, "ana", "blue kites over the river").status_code == 303


def test_next_cannot_leave_the_app(local_env):
    _, webapp, _ = local_env
    c = new_client(webapp)
    webapp.users.create("nx", password="nx-password-1", must_change=False)
    for bad in ("//evil.example/x", "https://evil.example", "/\\evil.example"):
        r = c.post("/login", data={"csrf": tok(c, "/login"), "username": "nx", "password": "nx-password-1",
                                   "next": bad}, follow_redirects=False)
        assert r.headers["location"] == "/", bad
    r = c.post("/login", data={"csrf": tok(c, "/login"), "username": "nx", "password": "nx-password-1",
                               "next": "/jobs"}, follow_redirects=False)
    assert r.headers["location"] == "/jobs"


def test_too_many_wrong_passwords(local_env):
    _, webapp, _ = local_env
    c = new_client(webapp)
    webapp.users.create("tz", password="tz-password-1", must_change=False)
    for _ in range(webapp.users.FAIL_LIMIT):
        login(c, "tz", "nope-nope-nope")
    r = login(c, "tz", "tz-password-1")
    assert r.status_code == 400 and "Too many attempts" in r.text
    webapp.users._failures.clear()


def test_documents_are_private(local_env):
    _, webapp, pdfdir = local_env
    alice, bob = signed_in(webapp, "alice"), signed_in(webapp, "bob")
    pdf = make_pdf(str(pdfdir / "alice.pdf"))
    jid = job_id_of(upload(alice, pdf, folder="SECRET 101"))
    job = webapp.db.get(jid)
    assert job["owner_id"] == webapp.users.by_name("alice")["id"]
    assert webapp.db.claim_next() == jid
    webapp.worker.run_job(jid)
    assert alice.get(f"/jobs/{jid}").status_code == 200
    for path in ("", "/review", "/report", "/download", "/files/html", "/preview",
                 "/files/report", "/formula-image/r1.0.png", "/status.json", "/text", "/scanned", "/fields", "/formulas"):
        r = bob.get(f"/jobs/{jid}{path}")
        assert r.status_code == 403, path
        assert "SECRET 101" not in r.text and "alice.pdf" not in r.text, path
    r = bob.get(f"/jobs/{jid}/preview")
    assert "belongs to another account" in r.text and "download the HTML file" in r.text
    t = tok(bob)
    for path in ("/delete", "/retry", "/folder", "/notice", "/review",
                 "/text", "/scanned", "/fields", "/formulas"):
        assert bob.post(f"/jobs/{jid}{path}", data={"csrf": t}).status_code == 403, path
    assert webapp.db.get(jid)  # still there
    assert jid not in bob.get("/jobs").text and "SECRET 101" not in bob.get("/jobs").text
    assert "SECRET 101" not in bob.get("/").text
    assert jid in alice.get("/jobs").text
    # the server's own history names the person
    t = tok(alice)
    key = re.search(r'name="key_0" value="([^"]+)"', alice.get(f"/jobs/{jid}/review").text).group(1)
    alice.post(f"/jobs/{jid}/review", data={"csrf": t, "key_0": key, "alt_0": "A gray box"})
    assert [e["by"] for e in webapp.jobs.read_changes(jid) if e["event"] == "review"] == ["Alice"]
    u = webapp.users.by_name("alice")
    assert u["uploads_total"] == 1 and u["runs_total"] == 1
    # only admins see, open, or change the AI settings
    home = bob.get("/").text
    assert 'href="/settings"' not in home
    if "Not available yet" in home:
        assert "The tool’s administrators can set one up." in home
    assert bob.get("/settings").status_code == 403
    assert bob.post("/settings", data={"csrf": tok(bob), "provider": "none"}).status_code == 403
    assert bob.get("/admin").status_code == 404 and 'href="/admin"' not in bob.get("/").text


def test_a_reported_document_opens_only_for_an_administrator_with_the_link(local_env):
    _, webapp, pdfdir = local_env
    gina, hal, ida = signed_in(webapp, "gina"), signed_in(webapp, "hal"), signed_in(webapp, "ida", admin=True)
    jid = job_id_of(upload(gina, make_pdf(str(pdfdir / "gina.pdf"))))
    path = f"/reported/{jid}/{webapp.problems.code_for(jid)}"
    for part in ("", "/original"):
        assert ida.get(path + part).status_code == 200
        assert "gina.pdf" not in hal.get(path + part).text and hal.get(path + part).status_code == 404
        signed_out = new_client(webapp).get(path + part, follow_redirects=False)
        assert signed_out.status_code == 303 and "/login" in signed_out.headers["location"]
    assert hal.post(path + "/fixed", data={"csrf": tok(hal)}).status_code == 404
    assert ida.get(f"/jobs/{jid}").status_code == 403                     # the link opens nothing else
    webapp.jobs.remove(jid); webapp.db.delete(jid)


def test_people_take_turns_in_the_queue(local_env):
    _, webapp, pdfdir = local_env
    carl, dana = signed_in(webapp, "carl"), signed_in(webapp, "dana")
    pdf = make_pdf(str(pdfdir / "q.pdf"))
    with webapp.db.connect() as con:                       # start from an empty line
        con.execute("UPDATE jobs SET status='review' WHERE status IN ('queued','running')")
    c = [job_id_of(upload(carl, pdf)) for _ in range(3)]
    d = job_id_of(upload(dana, pdf))
    assert webapp.db.queue_position(d) == 2               # dana's first upload goes before carl's second
    assert [webapp.db.claim_next() for _ in range(4)] == [c[0], d, c[1], c[2]]
    # AI documents take turns on the model; others go ahead of them
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET status='review' WHERE status IN ('queued','running')")
    a1 = job_id_of(upload(carl, pdf)); a2 = job_id_of(upload(dana, pdf)); plain = job_id_of(upload(dana, pdf))
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET ai_allowed=1 WHERE id IN (?,?)", (a1, a2))
    assert webapp.db.claim_next(ai_limit=1) == a1
    assert webapp.db.claim_next(ai_limit=1) == plain       # a2 waits for the model
    assert webapp.db.claim_next(ai_limit=1) is None
    webapp.db.update(a1, status="review")
    assert webapp.db.claim_next(ai_limit=1) == a2
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET status='review' WHERE status IN ('queued','running')")


def test_rebuilds_go_before_new_uploads(local_env):
    """A reviewed document sent back for a rebuild (for example after approving an equation) runs before the same
    person's new uploads, and says it is rebuilding rather than just "Waiting in line"."""
    _, webapp, pdfdir = local_env
    carl, dana = signed_in(webapp, "rita"), signed_in(webapp, "sam")
    pdf = make_pdf(str(pdfdir / "r.pdf"))
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET status='review' WHERE status IN ('queued','running')")
    reviewed = job_id_of(upload(carl, pdf))
    new = [job_id_of(upload(carl, pdf)) for _ in range(2)]
    d = job_id_of(upload(dana, pdf))
    webapp.db.update(reviewed, status="queued", run_no=1)  # sent back after the uploads above
    assert webapp.db.queue_position(reviewed) == 1
    assert webapp.db.status_label(webapp.db.get(reviewed)) == "Rebuilding soon with your review"
    assert webapp.db.status_label(webapp.db.get(new[0])) == "Waiting in line"
    page = carl.get(f"/jobs/{reviewed}").text
    assert "Rebuilding soon with your review" in page and "Your review is saved" in page
    assert carl.get(f"/jobs/{reviewed}/status.json").json()["label"] == "Rebuilding soon with your review"
    assert "Rebuilding soon with your review" in carl.get("/jobs").text
    # people still take turns: dana's upload goes before carl's second document
    assert [webapp.db.claim_next() for _ in range(4)] == [reviewed, d, new[0], new[1]]
    assert webapp.db.status_label(webapp.db.get(reviewed)) == "Rebuilding with your review"
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET status='review' WHERE status IN ('queued','running')")


def test_upload_limit_per_person(local_env, monkeypatch):
    _, webapp, pdfdir = local_env
    erin = signed_in(webapp, "erin")
    monkeypatch.setattr(webapp.config.settings, "max_queued_per_user", 1)
    pdf = make_pdf(str(pdfdir / "lim.pdf"))
    assert upload(erin, pdf).status_code == 303
    r = upload(erin, pdf)
    assert r.status_code == 400 and "already have 1 documents waiting" in r.text


def test_admin_page(local_env):
    _, webapp, pdfdir = local_env
    boss = signed_in(webapp, "boss", admin=True)
    page = boss.get("/admin").text
    assert "Waiting in line" in page and "<h1>Admin Settings</h1>" in page and ">Admin settings</a>" in page
    assert re.findall(r"<h2[^>]*>([^<]+)</h2>", page) == ["Right Now", "Accounts", "Add an Account", "Contact Email", "Error Log"]
    assert 'href="/settings"' in page and boss.get("/settings").status_code == 200   # admins keep AI settings
    t = tok(boss, "/admin")
    assert "University emails are preferred, though personal emails can be used." in page
    r = boss.post("/admin/users", data={"csrf": t, "username": "bad name"})
    assert r.status_code == 400 and 'href="#username"' in r.text
    r = boss.post("/admin/users", data={"csrf": t, "username": "frank"})         # sign-in names are emails now
    assert r.status_code == 400 and "full email address" in r.text
    r = boss.post("/admin/users", data={"csrf": t, "username": "frank@example.edu"})
    assert r.status_code == 400 and 'href="#display_name"' in r.text                 # full name required
    r = boss.post("/admin/users", data={"csrf": t, "username": " Frank@Example.EDU ", "display_name": "Frank F"})
    pw = re.search(r'<p class="secret">([^<]+)</p>', r.text).group(1)
    assert webapp.users.by_name("frank@example.edu")["email"] == "frank@example.edu"
    r = boss.post("/admin/users", data={"csrf": t, "username": "FRANK@example.edu"})
    assert r.status_code == 400 and "already an account" in r.text                  # duplicate, any case
    frank = new_client(webapp)
    assert login(frank, "Frank@Example.edu", pw).headers["location"] == "/account/password"
    frank.post("/account/password", data={"csrf": tok(frank, "/account/password"), "current": pw,
                                          "new": "tall ships at dawn", "confirm": "tall ships at dawn"})
    jid = job_id_of(upload(frank, make_pdf(str(pdfdir / "frank.pdf"))))
    fid = webapp.users.by_name("frank@example.edu")["id"]
    # admins don't see other people's documents
    assert boss.get(f"/jobs/{jid}").status_code == 403
    # new temporary password
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "reset"})
    assert "New temporary password" in r.text and frank.get("/", follow_redirects=False).status_code == 303
    # turning off sign-in
    boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "block"})
    assert login(frank, "frank@example.edu", re.search(r'<p class="secret">([^<]+)</p>', r.text).group(1)).status_code == 400
    boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "unblock"})
    # changing the sign-in email keeps the account, its password, and its documents
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "details", "display_name": "Frank F", "new_username": "frank@gmail"})
    assert r.status_code == 400 and 'href="#new_username"' in r.text
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "details", "display_name": "Frank F", "new_username": "boss"})
    assert r.status_code == 400 and "full email address" in r.text
    webapp.users.create("ana@example.edu")
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "details", "display_name": "Frank F", "new_username": "Ana@example.edu"})
    assert r.status_code == 400 and "already an account" in r.text
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "details", "new_username": "frank@example.edu",
                                               "display_name": " "})
    assert r.status_code == 400 and 'href="#display_name"' in r.text
    boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "details", "new_username": "Frank.F@Gmail.com",
                                           "display_name": "Frank Fisher"})
    f = webapp.users.get(fid)
    assert f["username"] == "frank.f@gmail.com" and f["display_name"] == "Frank Fisher" and webapp.db.get(jid)
    # removing needs the confirmation box, then deletes the documents too
    r = boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "remove"})
    assert r.status_code == 400 and 'href="#confirm"' in r.text and webapp.users.get(fid)
    boss.post(f"/admin/users/{fid}", data={"csrf": t, "action": "remove", "confirm": "1"})
    assert webapp.users.get(fid) is None and webapp.db.get(jid) is None
    assert not os.path.exists(webapp.jobs.job_dir(jid))
    # you can't remove yourself
    me = webapp.users.by_name("boss")["id"]
    r = boss.post(f"/admin/users/{me}", data={"csrf": t, "action": "remove", "confirm": "1"})
    assert r.status_code == 400 and webapp.users.get(me)


def test_accounts_page_and_its_spreadsheet_are_for_administrators(local_env):
    import csv
    import io
    import time
    _, webapp, _ = local_env
    boss, member = signed_in(webapp, "head", admin=True), signed_in(webapp, "plain")
    for path in ("/admin/accounts", "/admin/accounts.csv", "/admin/accounts?q=a"):
        assert member.get(path).status_code == 404                                              # refused, not only unlisted
        assert new_client(webapp).get(path, follow_redirects=False).status_code in (303, 401)    # not signed in
    assert "/admin/accounts" not in member.get("/").text
    now, U = time.time(), webapp.users
    with webapp.db.connect() as con:                    # many accounts, without hashing a password for each
        con.executemany("INSERT INTO users(username, display_name, email, is_admin, created_at, last_seen, password_hash) VALUES (?,?,?,?,?,?,?)",
                        [(f"zz{i:03}@example.edu", f"Zed Person{i:03}", f"zz{i:03}@example.edu", int(i % 50 == 0), now,
                          None if i % 10 == 0 else now - i * 86400, "secret-hash") for i in range(1, 301)])
        con.execute("UPDATE users SET display_name='=HYPERLINK(\"http://x\")' WHERE username='zz001@example.edu'")
        con.execute("UPDATE users SET display_name='Élodie Zed' WHERE username='zz002@example.edu'")
    names = lambda t: re.findall(r'<th scope="row"><a href="/admin/users/\d+">([^<]+)</a>', t)
    page = boss.get("/admin/accounts?q=zz").text
    assert len(names(page)) == 25 and "1 to 25 of 300 accounts" in page and 'aria-sort="descending"' in page
    assert names(page)[1] == "Élodie Zed"                                                       # most recently active first
    assert "Next 25" in page and "Previous" not in page and "secret-hash" not in page
    last = boss.get("/admin/accounts?q=zz&start=9999").text
    assert "276 to 300 of 300" in last and "Next" not in last and "Never" in last
    assert names(boss.get("/admin/accounts?q=ZZ&sort=email&order=up").text)[2] == "Zed Person003"
    assert names(boss.get("/admin/accounts?q=person007 zed").text) == ["Zed Person007"]
    assert names(boss.get("/admin/accounts?q=ÉLODIE").text) == ["Élodie Zed"]
    assert len(names(boss.get("/admin/accounts?q=zz&show=admins").text)) == 6
    away = boss.get("/admin/accounts?q=zz&show=away").text
    assert "of 219 accounts" in away or "of 218 accounts" in away
    assert "No accounts match" in boss.get("/admin/accounts?q=nobody-here").text
    assert boss.get("/admin/accounts?sort=password_hash&order=x&show=y&start=-5").status_code == 200
    assert "account" in boss.get("/admin").text and names(boss.get("/admin").text) == []
    # the spreadsheet has what the list has, on all its pages, and nothing a spreadsheet would run
    r = boss.get("/admin/accounts.csv?q=zz&sort=email&order=up")
    assert r.headers["content-type"].startswith("text/csv") and r.headers["cache-control"] == "no-store"
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows[0] == ["Name", "Email", "Role", "Status", "Documents now", "Uploaded in total", "AI requests in total", "Created", "Last active"]
    assert len(rows) == 301 and rows[1][0].startswith("'=HYPERLINK") and rows[2][0] == "Élodie Zed"
    assert "secret-hash" not in r.text and rows[50][2] == "Administrator" and rows[10][8] == ""
    assert len(list(csv.reader(io.StringIO(boss.get("/admin/accounts.csv?q=zz&show=admins").text)))) == 7
    with webapp.db.connect() as con:
        con.execute("DELETE FROM users WHERE username LIKE 'zz%'")
    assert U.by_name("zz001@example.edu") is None


def test_error_log_page(local_env):
    import time
    _, webapp, _ = local_env
    boss, member = signed_in(webapp, "logboss", admin=True), signed_in(webapp, "logplain")
    assert member.get("/admin/errors").status_code == 404
    webapp.problems.record(["Processing failed (ValueError, a.py line 3)"], "a" * 32)
    webapp.problems.record(["Processing failed (ValueError, a.py line 3)", "An image was lost or changed"], "b" * 32)
    webapp.problems.record([f"PDF audit: problem {i:02}" for i in range(30)], "c" * 32)
    webapp.problems.record(["A page of the tool failed (KeyError)"])
    with webapp.db.connect() as con:        # past its 90 days, though nothing has cleared it away yet
        con.execute("INSERT INTO problems VALUES ('2020-01-01', 'Too old', '', ?)", (time.time() - 91 * 86400,))
    rows = lambda t: re.findall(r'<th scope="row">([^<]+)</th>', t)
    assert len(rows(boss.get("/admin").text)) == 5 and 'href="/admin/errors"' in boss.get("/admin").text
    first = boss.get("/admin/errors").text
    assert len(rows(first)) == 25 and rows(first)[0].startswith("Processing failed") and "Next" in first
    assert "Too old" not in first + boss.get("/admin/errors?start=999").text
    assert rows(boss.get("/admin/errors?kind=content").text) == ["An image was lost or changed"]
    assert rows(boss.get("/admin/errors?kind=app").text) == ["A page of the tool failed (KeyError)"]
    assert len(rows(boss.get("/admin/errors?kind=accessibility&start=25").text)) == 5
    assert boss.get("/admin/errors?kind=x&start=-1").status_code == 200


def test_last_admin_is_kept(local_env):
    _, webapp, _ = local_env
    with webapp.db.connect() as con:
        con.execute("UPDATE users SET is_admin=0")
    solo = signed_in(webapp, "solo", admin=True)
    sid = webapp.users.by_name("solo")["id"]
    r = solo.post(f"/admin/users/{sid}", data={"csrf": tok(solo, "/admin"), "action": "revoke_admin"})
    assert r.status_code == 400 and "only admin" in r.text and webapp.users.get(sid)["is_admin"]


def test_preferences_preset_the_upload_form(local_env):
    _, webapp, _ = local_env
    gil = signed_in(webapp, "gil")
    gil.post("/account/preferences", data={"csrf": tok(gil, "/account"), "notice_default": "1"})
    assert 'id="notice" name="notice" value="1" aria-describedby="notice-hint" checked' in gil.get("/").text


def test_password_rules_follow_nist(local_env):
    """NIST SP 800-63B-4: 15+ characters, no mix-of-characters rules, blocklist of common and
    context-specific passwords, Unicode allowed and normalized, long passwords allowed."""
    users = local_env[1].users
    p = users.password_problem
    assert "at least 15" in p("short pass 123")                                   # 14 characters
    assert p("my cat likes jazz", "my cat likes jazz") is None                     # spaces, all lower case: fine
    assert p("the quick brown fox " * 3 + "jumps") is None and p("y" * 300) and "no more than" in p("y" * 300)
    assert "don’t match" in p("my cat likes jazz", "my cat likes jaz")
    assert "common or leaked" in p("123456789012345")                              # run of digits
    assert "common or leaked" in p("aaaaaaaaaaaaaaaa")                             # one character repeated
    assert "common or leaked" in p("passwordpassword")                             # on the leaked list
    assert "mostly your email" in p("jsmith2024password!", username="jsmith@university.edu")
    assert "mostly your email" in p("PDF Accessibility Tool 1")
    assert p("jsmith grows tomatoes", username="jsmith@university.edu") is None
    assert p("café au lait every day") is None
    # the same Unicode password typed in a different form still matches
    stored = users.hash_password("café au lait every day")
    assert users.check_password("café au lait every day", stored)
    t = users.temporary_password()
    assert len(t) >= 15 and p(t) is None


def test_password_page_hint_and_show_box(local_env):
    _, webapp, _ = local_env
    c = signed_in(webapp, "nist")
    page = c.get("/account/password").text
    assert "Minimum 15 characters. Spaces are allowed." in page and 'data-show-passwords' in page
    r = c.post("/account/password", data={"csrf": tok(c, "/account/password"), "current": "first-pass-123",
                                          "new": "passwordpassword", "confirm": "passwordpassword"})
    assert r.status_code == 400 and "common or leaked" in r.text



def test_existing_documents_move_to_the_built_in_account(tmp_path_factory):
    """Documents uploaded before accounts existed stay with the built-in local account."""
    import sqlite3
    data = tmp_path_factory.mktemp("legacy")
    con = sqlite3.connect(os.path.join(data, "jobs.sqlite3"))
    con.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, original_name TEXT NOT NULL, short_name TEXT NOT NULL, "
                "status TEXT NOT NULL, ai_allowed INTEGER NOT NULL DEFAULT 0, submitter TEXT DEFAULT '', "
                "course TEXT DEFAULT '', run_no INTEGER NOT NULL DEFAULT 0, inputs_hash TEXT DEFAULT '', "
                "error TEXT DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, started_at REAL, "
                "finished_at REAL)")
    con.execute("INSERT INTO jobs(id, original_name, short_name, status, created_at, updated_at) "
                "VALUES ('a'||hex(randomblob(15)), 'old.pdf', 'old', 'review', 1, 1)")
    con.commit(); con.close()
    saved = _load(tmp_path_factory, AUTH_MODE="none", DATA_DIR=str(data))
    try:
        import webapp
        webapp.db.init()
        local = webapp.users.by_name("local")
        assert local and local["is_admin"]
        assert [j["original_name"] for j in webapp.db.all_jobs(local["id"])] == ["old.pdf"]
    finally:
        _restore(saved)


@pytest.fixture()
def sso_env(tmp_path_factory):
    saved = _load(tmp_path_factory, AUTH_MODE="sso", ADMIN_USERS="boss", SSO_PROXY_SECRET="s3cret-from-proxy")
    import webapp
    from fastapi.testclient import TestClient
    with TestClient(webapp.main.app) as client:
        yield client, webapp
    _restore(saved)


def test_single_sign_on_header(sso_env, monkeypatch):
    client, webapp = sso_env
    ok = {"X-Proxy-Secret": "s3cret-from-proxy"}
    # the user header alone is not trusted: only the proxy knows the secret
    assert client.get("/", headers={"X-Remote-User": "boss"}).status_code == 401
    assert client.get("/", headers={**ok}).status_code == 403
    r = client.get("/", headers={**ok, "X-Remote-User": "Boss", "X-Remote-Name": "The Boss"})
    assert r.status_code == 200 and 'href="/admin"' in r.text and "Sign out" in r.text
    u = webapp.users.by_name("boss")
    assert u["is_admin"] and u["display_name"] == "The Boss" and not u["password_hash"]
    r = client.get("/", headers={**ok, "X-Remote-User": "prof1"})
    assert r.status_code == 200 and 'href="/admin"' not in r.text
    webapp.users.update(webapp.users.by_name("prof1")["id"], blocked=1)
    assert client.get("/", headers={**ok, "X-Remote-User": "prof1"}).status_code == 403
    monkeypatch.setattr(webapp.config.settings, "sso_auto_create", False)
    r = client.get("/", headers={**ok, "X-Remote-User": "stranger"})
    assert r.status_code == 403 and "have an account on this tool yet" in r.text
    monkeypatch.setattr(webapp.config.settings, "sso_proxy_secret", "")
    assert client.get("/", headers={**ok, "X-Remote-User": "boss"}).status_code == 500
    assert client.get("/healthz").status_code == 200


def _request(host, scheme="http", **headers):
    from types import SimpleNamespace
    return SimpleNamespace(client=SimpleNamespace(host=host), url=SimpleNamespace(scheme=scheme),
                           headers={k.replace("_", "-"): v for k, v in headers.items()})


def test_behind_the_proxy_on_this_computer_cookies_and_wrong_password_counts(local_env):
    _, webapp, _ = local_env
    m = webapp.main
    # the proxy on this computer says the visitor came over HTTPS: the cookies are HTTPS-only
    assert m._secure(_request("127.0.0.1", x_forwarded_proto="https"))
    assert not m._secure(_request("127.0.0.1")) and m._secure(_request("203.0.113.9", scheme="https"))
    # a visitor who connects directly can't claim it with a header of their own
    assert not m._secure(_request("203.0.113.9", x_forwarded_proto="https"))
    # wrong passwords are counted by the visitor's address, never by this computer's own
    assert m.client_ip(_request("203.0.113.9", x_forwarded_for="10.0.0.1")) == "203.0.113.9"
    assert m.client_ip(_request("127.0.0.1", x_forwarded_for="198.51.100.4, 203.0.113.9")) == "203.0.113.9"
    assert m.client_ip(_request("127.0.0.1")) == ""
    # with no address to count by, one person's wrong passwords don't lock out everyone else
    webapp.users.create("proxy-a@example.edu", "A", password="right-pass-123", must_change=False)
    webapp.users.create("proxy-b@example.edu", "B", password="right-pass-123", must_change=False)
    for _ in range(webapp.users.FAIL_LIMIT + 1):
        webapp.users.authenticate("proxy-a@example.edu", "wrong", "")
    assert webapp.users.authenticate("proxy-a@example.edu", "right-pass-123", "")[1] == "throttled"
    assert webapp.users.authenticate("proxy-b@example.edu", "right-pass-123", "")[0] is not None
