"""The pilot web app: upload -> queue -> review -> content check -> download.

Run:  uvicorn webapp.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations
import base64
import csv
import datetime
import functools
import glob
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
import uuid
from urllib.parse import quote, urlencode, urlsplit
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from pdfa11y import remembered
from . import ai_settings, contact, db, jobs, math_settings, problems, users, worker
from .wording import CHANGES, allowed_differences, lock_reason, lost_details, lost_images, lost_notices, title_case
from .config import settings
from pdfa11y.providers import _norm as _norm_provider, guess_where

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
HERE = os.path.dirname(os.path.abspath(__file__))
ALT_MAX = 120

MESSAGES = {
    "already_accessible": ("You already made this document accessible: the file you uploaded is this tool’s "
                           "accessible copy of it, so it wasn’t read again. To fix anything an accessibility "
                           "checker flagged, use this document’s review pages below; the tool rebuilds "
                           "the files from the original with your changes."),
    "printed_copy": ("The file you uploaded is a printed copy of this document’s accessible PDF (made with Print or "
                     "Save as PDF), so it wasn’t read again. Printing removes the accessibility work, such as headings, "
                     "picture descriptions, formulas, and form boxes. Share the accessible PDF from this document’s "
                     "Download page instead. To fix anything an accessibility checker flagged, use the review pages below."),
    "saved": "Your review was saved.",
    "report_reviewed": "The report is marked as reviewed.",
    "step_saved": "Your review was saved. The files are rebuilt with your changes after the last review step.",
    "rebuilding": "Your review was saved. The document is being rebuilt with your changes; this page updates when it is done.",
    "locked": "Finish the steps below before you download the files.",
    "retry": "The document was put back in line.",
    "deleted": "The document and all its files were deleted.",
    "ai_saved": "AI settings saved. New uploads will use them.",
    "math_saved": "Formula settings saved. They apply to new uploads and rebuilds whose AI switch is on.",
    "folder_saved": "Folder saved.",
    "folder_unnamed": "The folder wasn’t changed. Type a name for the new folder.",
    "rebuilding_notice": "Saved. The document is being rebuilt with your change to the cover page; this page updates when it is done.",
    "signed_out": "You are signed out.",
    "password_changed": "Your password was changed.",
    "prefs_saved": "Your preferences were saved.",
    "account_saved": "The account was updated.",
    "problem_fixed": "Marked as fixed. The link in the email no longer opens the document.",
    "contact_saved": "The contact email was saved.",
    "account_removed": "The account and all its documents were deleted.",
}

PRINTED_COPY = ("This file is a printed copy (made with Print or Save as PDF) of a PDF this tool made accessible. "
                "Printing removes the accessibility work, such as headings, picture descriptions, formulas, and form "
                "boxes. Upload the accessible PDF just as it was downloaded from the tool, or the original document.")


@asynccontextmanager
async def lifespan(app):
    db.init()
    if settings.start_workers:
        worker.start()
    yield
    worker.stop()


app = FastAPI(title=settings.site_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(HERE, "templates"))


def _fmt_time(ts):
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(ts).strftime("%b %d, %Y %I:%M %p").replace(" 0", " ")


templates.env.filters["when"] = _fmt_time
templates.env.filters["day"] = lambda ts: datetime.datetime.fromtimestamp(ts).strftime("%B %d, %Y").replace(" 0", " ") if ts else ""
templates.env.filters["titlecase"] = title_case
templates.env.filters["allowed_differences"] = allowed_differences
templates.env.filters.update(lock_reason=lock_reason, lost_details=lost_details, lost_images=lost_images,
                             lost_notices=lost_notices)
templates.env.filters["capitalize_first"] = lambda t: t[:1].upper() + t[1:] if t else t
templates.env.globals["STATUS_LABELS"] = db.STATUS_LABELS
templates.env.globals["status_label"] = db.status_label
templates.env.globals["settings"] = settings
templates.env.globals["contact_link"] = contact.link
templates.env.globals["step_names"] = jobs.REVIEW_STEPS
templates.env.globals["report_link"] = problems.report_link


def _static_version():
    """Short hash of the CSS and JS, added to their URLs so browsers fetch the new files after an update."""
    import hashlib
    h = hashlib.sha1()
    for name in ("style.css", "app.js"):
        with open(os.path.join(HERE, "static", name), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:10]


templates.env.globals["static_version"] = _static_version()


# ---------------------------------------------------------------- security: sign-in and form tokens
SESSION_COOKIE = "pdfa11y_session"
PUBLIC_PATHS = ("/healthz", "/login")


def _behind_local_proxy(request) -> bool:
    """The request came from a program on this computer (Tailscale Funnel, nginx) that passes on visitors' requests:
    only then can its X-Forwarded headers be believed, since no outside visitor connects from this computer."""
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost")


def _secure(request) -> bool:
    """Cookies are marked "send over HTTPS only" when the visitor's connection is HTTPS: directly, as the proxy on
    this computer reports it, or always with COOKIE_SECURE=1."""
    if settings.cookie_secure or request.url.scheme == "https":
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[-1].strip().lower()
    return proto == "https" and _behind_local_proxy(request)


def client_ip(request) -> str:
    """The visitor's address, for counting wrong passwords. Behind a proxy on this computer every request comes
    from this computer itself, so the address the proxy reports is used (the last one in X-Forwarded-For: the one
    it added itself); without one, "" (no address to count by, so one person's wrong passwords never lock out
    everyone else: each account still has its own count)."""
    host = request.client.host if request.client else ""
    if not _behind_local_proxy(request):
        return host
    return request.headers.get("x-forwarded-for", "").split(",")[-1].strip()[:64]


def _plain_error(request, status, detail, title="Sign-In Needed"):
    """An error page from the middleware, before any route runs."""
    request.state.user = None
    return templates.TemplateResponse(request, "error.html", {"title": title, "detail": detail, "code": status,
                                                              "csrf": request.state.csrf, "user": None},
                                      status_code=status)


def _resolve_user(request):
    """Who is making this request: (user, None), or (None, a response to send instead)."""
    path = request.url.path
    public = path in PUBLIC_PATHS or path.startswith("/static/")
    if settings.auth_mode == "none":
        return users.local_user(), None
    if settings.auth_mode == "sso":
        if path == "/healthz" or path.startswith("/static/"):
            return None, None
        if not settings.sso_proxy_secret:
            return None, _plain_error(request, 500, "Single sign-on is turned on but not finished: the server’s "
                                      "SSO_PROXY_SECRET setting is empty. Ask IT to complete the setup "
                                      "(docs/SETUP-IT.md, Sign-in).", "Sign-in isn’t set up yet")
        if not hmac.compare_digest(request.headers.get("x-proxy-secret", ""), settings.sso_proxy_secret):
            return None, _plain_error(request, 401, "Sign in through the university’s sign-on page to use this "
                                      "tool. If you reached this page from a bookmark, open the tool’s main address.")
        u, why = users.sso_user(request.headers.get(settings.sso_user_header, ""),
                                request.headers.get(settings.sso_name_header, "").strip(),
                                request.headers.get(settings.sso_email_header, "").strip())
        if not u:
            detail = {"blocked": "Your account on this tool has been turned off. Contact the tool’s administrator.",
                      "no_account": "You don’t have an account on this tool yet. Ask the tool’s administrator to "
                                    "add you."}.get(why, "The university’s sign-on didn’t say who you are. Close the "
                                                         "browser, open the tool again, and sign in.")
            return None, _plain_error(request, 403, detail, "Can’t sign you in")
        return u, None
    # local accounts
    u = users.session_user(request.cookies.get(SESSION_COOKIE))
    if u or public:
        return u, None
    if request.method == "GET" and not path.endswith(".json"):
        target = path + (("?" + request.url.query) if request.url.query else "")
        return None, RedirectResponse("/login" + ("" if path == "/" else "?next=" + quote(target)), status_code=303)
    return None, _plain_error(request, 401, "Your sign-in has ended. Sign in again, then repeat what you were doing.")


@app.middleware("http")
async def security(request: Request, call_next):
    token = request.cookies.get("csrf") or secrets.token_urlsafe(24)
    request.state.csrf = token
    if settings.username and request.url.path != "/healthz":
        ok = False
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                u, _, p = base64.b64decode(auth[6:]).decode().partition(":")
                ok = hmac.compare_digest(u, settings.username) and hmac.compare_digest(p, settings.password)
            except Exception:
                ok = False
        if not ok:
            return Response("Sign-in required.", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="PDF accessibility pilot"'})
    user, early = _resolve_user(request)
    request.state.user = user
    if early is None and user:
        users.touch(user)
        if user.get("must_change") and settings.auth_mode == "local" and request.url.path not in (
                "/account/password", "/logout") and not request.url.path.startswith("/static/"):
            early = RedirectResponse("/account/password", status_code=303)
    response = early or await call_next(request)
    if "csrf" not in request.cookies:
        response.set_cookie("csrf", token, httponly=True, samesite="strict", secure=_secure(request))
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    # shared computers: don't keep pages around. A page is never kept anywhere, so Back shows which steps are done now
    if settings.multi_user or response.headers.get("content-type", "").startswith("text/html"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def current_user(request) -> dict:
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(401, "Sign in to use this tool.")
    return u


def who(request) -> str:
    """The name the change log records for a person's change."""
    return current_user(request)["name"] if settings.multi_user else "reviewer"


def require_admin(request) -> dict:
    u = current_user(request)
    if not settings.multi_user or not u["is_admin"]:
        raise HTTPException(404, "Not Found")
    return u


def check_csrf(request: Request, token: str):
    if not token or not hmac.compare_digest(token, request.cookies.get("csrf", "")):
        raise HTTPException(400, "This form expired. Go back, reload the page, and try again.")


def page(request, name, status_code=200, **ctx):
    msg = MESSAGES.get(request.query_params.get("msg", ""))
    ctx.setdefault("message", msg)
    ctx["csrf"] = request.state.csrf
    ctx.setdefault("user", getattr(request.state, "user", None))
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def get_job(request, job_id):
    """The document, if it belongs to the person asking. Documents are private to the person who uploaded them
    (fair use: copies go to enrolled students through the LMS, not through links to this server). Someone who
    opens a colleague's link is told so plainly; only signed-in users get this far, and document IDs are random,
    so this doesn't help anyone find documents by guessing."""
    try:
        jobs.job_dir(job_id)
    except ValueError:
        raise HTTPException(404, "No such document.")
    job = db.get(job_id)
    if not job:
        raise HTTPException(404, "No such document. It may have been deleted.")
    if job.get("owner_id") != current_user(request)["id"]:
        raise HTTPException(403, NOT_YOURS)
    return job


NOT_YOURS = ("This document belongs to another account. Only the person who uploaded it can open it, including "
             "its preview and downloads. To see it, ask them to download the HTML file and send it to you.")


def ai_available() -> bool:
    """Can a document's AI switch be turned on: AI alt text is set up, or formulas are read (always, unless ALLOW_AI=0)."""
    return ai_settings.available() or math_settings.any_on()


def ai_context() -> dict:
    """What a document's AI switch does on this server, for the pages that describe it."""
    return {"ai_available": ai_available(), "alt_available": ai_settings.available(), "math_on": math_settings.any_on(),
            "ai": ai_settings.describe()}


# ---------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    u = current_user(request)
    prefs = u["prefs"]
    return page(request, "upload.html", title="Upload a PDF", **ai_context(), errors=[], folders=db.courses(u["id"])[0],
                form={"ai_allowed": "1" if prefs.get("ai_default") else "", "notice": "1" if prefs.get("notice_default") else ""})


NEW_FOLDER = "__new__"   # value of the "New folder" option in the upload page's folder menu
templates.env.globals["NEW_FOLDER"] = NEW_FOLDER


@app.post("/upload")
async def upload(request: Request, file: UploadFile = File(None), ai_allowed: str = Form(""),
                 folder: str = Form(""), folder_choice: str = Form(""), notice: str = Form(""),
                 csrf: str = Form("")):
    check_csrf(request, csrf)
    u = current_user(request)
    errors = []
    # The menu offers the user's existing folders; a typed new folder name wins over the menu.
    if folder_choice == NEW_FOLDER:
        folder_choice = ""
    chosen_folder = " ".join((folder.strip() or folder_choice).split())[:100]
    folders = db.courses(u["id"])[0]
    known = not folder.strip() and folder_choice in [""] + [name for name, _ in folders]
    # the page again after an error, with the choices kept (a folder that doesn't exist yet goes back in its box)
    form = {"folder": "" if known else chosen_folder, "folder_choice": folder_choice if known else NEW_FOLDER,
            "ai_allowed": ai_allowed, "notice": notice}
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1) if file and file.filename else b""
    if not data:
        errors.append(("file", "Choose a PDF file to upload."))
    elif len(data) > settings.max_upload_mb * 1024 * 1024:
        errors.append(("file", f"That file is larger than the {settings.max_upload_mb} MB limit."))
    elif not data[:1024].lstrip().startswith(b"%PDF"):
        errors.append(("file", "That file isn’t a PDF. Choose a file that ends in .pdf."))
    elif settings.max_queued_per_user and db.waiting_count(u["id"]) >= settings.max_queued_per_user:
        errors.append(("file", f"You already have {settings.max_queued_per_user} documents waiting or being "
                               "processed. Upload this one when some of them have finished."))
    if errors:
        return page(request, "upload.html", status_code=400, title="Upload a PDF (Error)",
                    **ai_context(), errors=errors,
                    folders=folders, form=form)
    # the tool's own accessible copy, uploaded again (for example after a checker such as Panorama or Ally flagged
    # something): reading it a second time would add a second cover page and lose what the first reading knew
    # (form boxes, picture descriptions, formulas). Its document is still here: fixes are made there and rebuilt
    # from the original.
    earlier = jobs.own_copy_of(u["id"], data)
    if earlier:
        return RedirectResponse(f"/jobs/{earlier['id']}?msg=already_accessible", status_code=303)
    # the same copy after Print or Save as PDF: the printing kept its words but dropped its tags, form boxes,
    # formulas, and the tool's own records, so a new reading would be worse than the copy the person already has
    earlier, printed = jobs.printed_copy_of(u["id"], data)
    if earlier:
        return RedirectResponse(f"/jobs/{earlier['id']}?msg=printed_copy", status_code=303)
    if printed:
        errors.append(("file", PRINTED_COPY))
        return page(request, "upload.html", status_code=400, title="Upload a PDF (Error)",
                    **ai_context(), errors=errors,
                    folders=folders, form=form)
    job_id = uuid.uuid4().hex
    os.makedirs(jobs.job_dir(job_id))
    with open(jobs.source_path(job_id), "wb") as f:
        f.write(data)
    name = os.path.basename(file.filename)
    use_ai = bool(ai_allowed) and ai_available()
    db.create(job_id, name, jobs.short_name(name), use_ai, "", chosen_folder, owner_id=u["id"])
    users.add_usage(u["id"], uploads=1)
    if notice:
        review = jobs.load_review(job_id)
        review["fair_use_notice"] = True
        jobs.save_review(job_id, review)
    jobs.log_change(job_id, "uploaded", file=name, ai_allowed=use_ai, cover_page=bool(notice), by=who(request))
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.get("/jobs", response_class=HTMLResponse)
def job_list(request: Request, folder: str = "", course: str = ""):
    # "Folder" is stored in the jobs table's course column (the field's earlier name); ?course= still works
    uid = current_user(request)["id"]
    folder_list, no_folder = db.courses(uid)
    selected = (folder or course).strip()
    label = ("No folder" if selected == db.NO_COURSE else selected) if selected else ""
    return page(request, "jobs.html", title=f"All Documents{': ' + label if label else ''}",
                jobs=db.all_jobs(uid, course=selected or None), folders=folder_list, no_folder=no_folder,
                selected=selected, selected_label=label, NO_FOLDER=db.NO_COURSE)


@app.post("/jobs/{job_id}/folder")
def set_folder(request: Request, job_id: str, folder: str = Form(""), folder_choice: str = Form(""), csrf: str = Form("")):
    """Moves a document to another folder. Nothing is rebuilt, and the review stays as it is."""
    check_csrf(request, csrf)
    get_job(request, job_id)
    name = " ".join(folder.split())[:100]                # a typed new folder name wins over the menu, as on Upload
    if not name and folder_choice == NEW_FOLDER:
        return RedirectResponse(f"/jobs/{job_id}?msg=folder_unnamed#folder-heading", status_code=303)
    db.update(job_id, course=name or folder_choice[:100])
    return RedirectResponse(f"/jobs/{job_id}?msg=folder_saved", status_code=303)


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: str):
    return _job_page(request, get_job(request, job_id))


def _processing_detail(job) -> str:
    """What is happening to a new upload right now, in a sentence."""
    if job["status"] != "queued":
        return "The tool is reading your PDF and fixing its accessibility problems."
    n = db.documents_ahead(job["id"])
    if not n:
        return "Your document is next in line."
    words = ("One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine")
    return f"{words[n - 1] if n <= len(words) else n} document{' is' if n == 1 else 's are'} ahead of yours."


def _job_page(request, job, errors=None, status_code=200):
    job_id = job["id"]
    if job["status"] in ("queued", "running") and not job["run_no"] and not errors:      # no result yet
        return page(request, "processing.html", title=f"Your Document Is Being Processed: {job['original_name']}",
                    job=job, detail=_processing_detail(job))
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    status = jobs.review_status(job, result, review) if result else None
    if status and job["status"] in ("review", "locked") and jobs.settled_status(status) != job["status"]:
        db.update(job_id, status=jobs.settled_status(status))          # what it waited for is no longer a step
        job = db.get(job_id)
    return page(request, "job.html", status_code=status_code, errors=errors or [], title=job["original_name"], job=job, result=result, status=status,
                folders=db.courses(job["owner_id"])[0], notice=bool(review.get("fair_use_notice")), delete_on=jobs.delete_on(job),
                position=db.queue_position(job_id) if job["status"] == "queued" else None,
                outputs=jobs.outputs(job), math=(jobs.load_math(job).get("counts") if result else None),
                seen=jobs.seen(job), locked=job["status"] != "ready")


@app.get("/jobs/{job_id}/status.json")
def job_status(request: Request, job_id: str):
    job = get_job(request, job_id)
    return JSONResponse({"status": job["status"], "label": db.status_label(job),
                         "position": db.queue_position(job_id) if job["status"] == "queued" else None,
                         "detail": _processing_detail(job), "run_no": job["run_no"]})


@app.post("/jobs/{job_id}/notice")
def set_notice(request: Request, job_id: str, notice: str = Form(""), csrf: str = Form("")):
    """Add or remove the optional fair use cover page; the document is rebuilt with or without it."""
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then try again.")
    review = jobs.load_review(job_id)
    if bool(review.get("fair_use_notice")) == bool(notice):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review["fair_use_notice"] = bool(notice)
    jobs.save_review(job_id, review)
    jobs.log_change(job_id, "review", by=who(request),
                    changes=["Fair use cover page added" if notice else "Fair use cover page removed"])
    if job["run_no"] and jobs.inputs_hash(review) != job["inputs_hash"]:
        db.update(job_id, status="queued")
    return RedirectResponse(f"/jobs/{job_id}?msg=rebuilding_notice", status_code=303)


def _change_rules() -> dict:
    """For the report's Changes Made: each allowed change -> the rule that calls for it."""
    from pdfa11y.allowed_changes import itemized
    return {k: f"WCAG {rule}" if source.startswith("WCAG") else f"{source}, {rule}" for k, _, source, rule in itemized()}


@app.post("/jobs/{job_id}/retry")
def retry(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    if job["status"] == "failed":
        db.update(job_id, status="queued", error="")
    return RedirectResponse(f"/jobs/{job_id}?msg=retry", status_code=303)


@app.post("/jobs/{job_id}/delete")
def delete(request: Request, job_id: str, csrf: str = Form(""), confirm: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    if job["status"] == "running":
        raise HTTPException(409, "This document is being processed right now. Try again when it finishes.")
    if not confirm:  # WCAG 3.3.4: deleting data needs a confirmation step
        return _job_page(request, job, errors=[("confirm", "Tick the box to confirm that you want to delete this document.")],
                         status_code=400)
    jobs.remove(job_id)
    db.delete(job_id)
    return RedirectResponse("/jobs?msg=deleted", status_code=303)


# ---------------------------------------------------------------- review
def _image_index(job):
    p = os.path.join(jobs.run_dir(job["id"], job["run_no"]), "images", "index.json")
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return {}


def _review_items(job, result, review):
    idx = _image_index(job)
    contexts = result.get("contexts") or {}
    items = []
    for i, (key, v) in enumerate(review["alts"].items()):
        items.append({"i": i, "key": key, **v, "image": idx.get(key), "context": contexts.get(key, "")})
    return items


LOOKALIKE = "OCR correction (look-alike characters)"


def _auto_corrections(result, review):
    """The tool's automatic OCR word corrections, one row per distinct change, for the reviewer to confirm or
    undo. Undone ones are no longer in the result, so they come from the review."""
    rows, seen = [], {}
    for c in (result or {}).get("corrections") or []:
        if c.get("category") != LOOKALIKE or not c.get("before") or not c.get("after"):
            continue
        k = (c["before"], c["after"])
        if k in seen:
            seen[k]["count"] += 1
        else:
            seen[k] = {"before": c["before"], "after": c["after"], "count": 1, "undone": False}
            rows.append(seen[k])
    for before, after in (review.get("keep_as_read") or {}).items():
        if not any(r["before"] == before for r in rows):
            rows.append({"before": before, "after": after, "count": 0, "undone": True})
    return rows


def _left(step, status, review, result=None, job=None) -> dict:
    """What one review step still needs from a person, in words, with the place of the first item on its page:
    {"text": "2 images still need alt text.", "anchor": "image-0", "link": "Go to the first one"}, or {}."""
    link = lambda n: "Go to it" if n == 1 else "Go to the first one"
    if step == "text":
        waiting = [t["id"] for t in jobs.text_items(result, review) if not t["approved"]]
        n = len(waiting)
        return {"text": f"{n} place{' still needs' if n == 1 else 's still need'} your approval.",
                "anchor": f"text-{waiting[0]}", "link": link(n)} if n else {}
    if step == "review":
        alts = list((review.get("alts") or {}).values())
        empty = [i for i, v in enumerate(alts) if not v.get("decorative") and not (v.get("alt") or "").strip()]
        waiting = [i for i, v in enumerate(alts) if not v.get("approved") and i not in empty]
        one = lambda n: "image still needs" if n == 1 else "images still need"
        # an image with no alt text comes first: Approve All can't settle it
        parts = ([f"{len(empty)} {one(len(empty))} alt text."] if empty else []) \
            + ([f"{len(waiting)} {one(len(waiting))} your approval."] if waiting else [])
        first = empty or waiting
        return {"text": " ".join(parts), "anchor": f"image-{first[0]}", "link": link(len(first))} if parts else {}
    if step == "scanned":
        return {"text": "The scanned text still needs your approval.", "anchor": "main", "link": "Go to the text"} \
            if status["ocr_pending"] else {}
    if step == "fields":
        waiting = [j for j, r in enumerate(_field_rows(result, review)) if not r["approved"]]
        n = len(waiting)
        return {"text": f"{n} name{' still needs' if n == 1 else 's still need'} your review.",
                "anchor": f"box-{waiting[0]}", "link": link(n)} if n else {}
    n = status["formulas_left"]
    if not n:
        return {}
    first = next((i for i, r in enumerate(_formula_rows(jobs.load_math(job), review)) if r["state"] in ("missing", "open")), 0)
    return {"text": f"{n} formula{' needs' if n == 1 else 's need'} your review.",
            "anchor": f"row-{first}", "link": link(n), "page": f"?start={first}"}


def _review_step(request, job, step, template, done="", errors=(), status_code=200, **ctx):
    """One review step's page. Every step ends with the same bar: Approve All, and Save Review, which stays gray until
    nothing on the step is left to approve."""
    result, review = jobs.load_result(job), jobs.load_review(job["id"])
    if not result:
        return RedirectResponse(f"/jobs/{job['id']}", status_code=303)
    status = jobs.review_status(job, result, review)
    name = jobs.REVIEW_STEPS[step]
    left = _left(step, status, review, result, job)
    notice = {"approved_all": "Approved." if left else "Everything is approved.", "saved": "Saved.",
              "approved": "Approved.",
              "undone": "Undone.", "same": "Nothing changed."}.get(done, "")
    return page(request, template, status_code=status_code, job=job, result=result, review=review, status=status,
                title=f"{name}{' (Errors)' if errors else ''}: {job['original_name']}", step=step, step_name=name,
                left=left, notice=notice, errors=list(errors), waiting=step in status["unsaved"],
                busy=job["status"] in ("queued", "running"), **ctx)


async def _review_form(request, job_id, what):
    """The posted form of a review step, once it's sure that the review can be changed now."""
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, f"This document is being rebuilt. Wait until it finishes, then {what} again.")
    return form, job, jobs.load_result(job), jobs.load_review(job_id)


def _save_step(request, job, result, before, review, step, finish=False) -> bool:
    """Saves what a button on a review step changed. finish: Save Review was pressed; it ends the step only when
    nothing on it is left to approve. Returns True when the step is finished. Until then the step counts as open
    (review["unsaved"]), and no rebuild starts."""
    changed = jobs.review_changes(before, review)
    unsaved = set(before.get("unsaved") or [])
    if changed:
        unsaved.add(step)
        jobs.log_change(job["id"], "review", by=who(request), changes=changed)
    done = finish and not _left(step, jobs.review_status(job, result, review), review, result, job)
    if done:
        unsaved.discard(step)
    review["unsaved"] = sorted(unsaved)
    jobs.save_review(job["id"], review)
    return done


def _after_step(job, result, review, step, action, done, anchor=""):
    """Where a review step's button leads: Save Review back to the document's steps, any other button to the same page."""
    msg = _settle(job, result, review, save=done)
    if done:
        return RedirectResponse(f"/jobs/{job['id']}?msg={msg}", status_code=303)
    if anchor:
        return RedirectResponse(f"/jobs/{job['id']}/{step}?done={'undone' if action == 'undo' else 'approved'}#{anchor}",
                                status_code=303)
    return RedirectResponse(f"/jobs/{job['id']}/{step}?done={'approved_all' if action == 'approve_all' else 'saved'}",
                            status_code=303)


@app.get("/jobs/{job_id}/text", response_class=HTMLResponse)
def text_page(request: Request, job_id: str, done: str = ""):
    return _text_page(request, get_job(request, job_id), done=done)


def _text_page(request, job, **kw):
    return _review_step(request, job, "text", "review_text.html", what="places", pictures=_image_index(job),
                        texts=jobs.text_items(jobs.load_result(job), jobs.load_review(job["id"])), **kw)


@app.post("/jobs/{job_id}/text")
async def text_save(request: Request, job_id: str):
    """Text that may differ from the original. Every button saves every box first; "approve:t1" and "undo:t1" are for
    one place."""
    form, job, result, review = await _review_form(request, job_id, "review it")
    before, errors = json.loads(json.dumps(review)), []
    action, _, item = str(form.get("action", "")).partition(":")
    answers = dict(review.get("text_review") or {})
    for t in jobs.text_items(result, review):
        if t["how"] != "look" and f"text_{t['id']}" not in form:
            continue
        text = " ".join(str(form.get(f"text_{t['id']}", "")).split())
        approved = action == "approve_all" or (t["approved"] if item != t["id"] else action == "approve")
        if approved and t["how"] == "edit" and not text:
            errors.append((f"text_{t['id']}", f"Page {t['page']}: the text can’t be empty."))
            text, approved = t["text"], False
        answers[t["id"]] = {"text": text, "approved": approved, "page": t["page"],
                            "changes": t["how"] != "look" and text != t["passage"]}
    review["text_review"] = answers
    done = _save_step(request, job, result, before, review, "text", finish=action == "save")
    if errors:
        _settle(job, result, review)
        return _text_page(request, job, errors=errors, status_code=400)
    return _after_step(job, result, review, "text", action, done, f"text-{item}" if item in answers else "")


@app.get("/jobs/{job_id}/review", response_class=HTMLResponse)
def review_page(request: Request, job_id: str, done: str = ""):
    return _alt_page(request, get_job(request, job_id), done=done)


def _alt_page(request, job, **kw):
    result, review = jobs.load_result(job), jobs.load_review(job["id"])
    return _review_step(request, job, "review", "review.html", what="images", alt_max=ALT_MAX,
                        items=_review_items(job, result, review) if result else [], **kw)


@app.post("/jobs/{job_id}/review")
async def review_save(request: Request, job_id: str):
    """Alt text. Every button saves the whole page first; "approve:3" and "undo:3" are for one image. Approve All
    works once every image has alt text or is marked decorative."""
    form, job, result, review = await _review_form(request, job_id, "review it")
    before, errors = json.loads(json.dumps(review)), []
    action, _, item = str(form.get("action", "")).partition(":")
    answered = lambda i: form.get(f"decorative_{i}") or str(form.get(f"alt_{i}", "")).strip()
    all_answered = all(answered(i) for i, key in enumerate(review["alts"]) if form.get(f"key_{i}") == key)
    for i, (key, v) in enumerate(review["alts"].items()):
        if form.get(f"key_{i}") != key:
            continue
        v["alt"] = " ".join(str(form.get(f"alt_{i}", "")).split())
        v["description"] = str(form.get(f"desc_{i}", "")).strip()
        v["decorative"] = bool(form.get(f"decorative_{i}"))
        if v.get("kind") == "equation":
            v["latex"] = str(form.get(f"latex_{i}", "")).strip()
        has_text = bool(v["decorative"] or v["alt"])
        # Approve and Undo are buttons: the one pressed changes that image, and the others keep what they had
        approved = v.get("approved", False) if item != str(i) else action == "approve"
        if action == "approve_all":
            approved = all_answered or v.get("approved", False) or not has_text      # the last: only for its message
        if approved and not has_text:
            errors.append((f"alt_{i}", f"Image {i + 1}: write alt text or mark it decorative before approving it."))
            approved = False
        if approved and v.get("source") in ("ai-draft", "icon-text", "divider", "missing", "remembered", ""):
            v["source"] = "reviewer"
        v["approved"] = approved
    done = _save_step(request, job, result, before, review, "review", finish=action == "save")
    jobs.remember_alts(job, result, before, review)     # offered as suggestions for the same picture later
    if errors:
        _settle(job, result, review)
        return _alt_page(request, job, errors=errors, status_code=400)
    return _after_step(job, result, review, "review", action, done, f"image-{item}" if item.isdigit() else "")


@app.get("/jobs/{job_id}/scanned", response_class=HTMLResponse)
def scanned_page(request: Request, job_id: str, done: str = ""):
    return _scanned_page(request, get_job(request, job_id), done=done)


def _scanned_page(request, job, **kw):
    result = jobs.load_result(job)
    return _review_step(request, job, "scanned", "review_scanned.html", what="scanned text",
                        suspects=(result or {}).get("ocr_suspects") or [], alt_max=ALT_MAX, pictures=_image_index(job),
                        auto_fixes=_auto_corrections(result, jobs.load_review(job["id"])), **kw)


@app.post("/jobs/{job_id}/scanned")
async def scanned_save(request: Request, job_id: str):
    """The words of scanned pages: corrections, table numbers, and the tool's own corrections, approved together."""
    form, job, result, review = await _review_form(request, job_id, "review it")
    before, errors = json.loads(json.dumps(review)), []
    action = str(form.get("action", ""))
    # pages that couldn't be read: their description (an emptied box takes back the one the tool filled in)
    for j in range(int(form.get("unread_count", 0) or 0)):
        page = (review.get("unread_pages") or {}).get(str(form.get(f"unread_key_{j}", "")))
        if page:
            page["alt"] = " ".join(str(form.get(f"unread_alt_{j}", "")).split()) or page["filled_in"]
            if len(page["alt"]) > ALT_MAX:
                errors.append((f"unread_alt_{j}", f"The description of page {page['page']} is too long. Use {ALT_MAX} characters or fewer."))
    # OCR corrections: suspects list + free-form rows
    fixes = {}
    for j in range(int(form.get("suspect_count", 0) or 0)):
        w, fix = str(form.get(f"suspect_word_{j}", "")), str(form.get(f"suspect_fix_{j}", "")).strip()
        if w and fix and fix != w:
            fixes[w] = fix
    for j in range(int(form.get("extra_count", 0) or 0)):
        a, b = str(form.get(f"extra_from_{j}", "")).strip(), str(form.get(f"extra_to_{j}", "")).strip()
        if a and b and a != b:
            fixes[a] = b
        elif a and not b:
            errors.append((f"extra_to_{j}", f"Correction row {j + 1}: type what “{a}” should be, or clear the row."))
    review["fixes"] = fixes
    # numbers in scanned tables: what is printed, for each one the reviewer found misread
    table_fixes = {}
    for j in range(int(form.get("table_count", 0) or 0)):
        k, v = str(form.get(f"table_key_{j}", "")), " ".join(str(form.get(f"table_fix_{j}", "")).split())
        if k and v:
            table_fixes[k] = v
    review["table_fixes"] = table_fixes
    jobs.note_table_reads(review, result)
    # automatic look-alike corrections the reviewer undid ("keep as OCR read")
    keep = {}
    for j in range(int(form.get("auto_count", 0) or 0)):
        b, a = str(form.get(f"auto_before_{j}", "")), str(form.get(f"auto_after_{j}", ""))
        if b and form.get(f"auto_undo_{j}"):
            keep[b] = a
    review["keep_as_read"] = keep
    if action == "approve_all" and not errors:
        review["ocr_reviewed"] = True
    done = _save_step(request, job, result, before, review, "scanned", finish=action == "save" and not errors)
    if errors:
        _settle(job, result, review)
        return _scanned_page(request, job, errors=errors, status_code=400)
    return _after_step(job, result, review, "scanned", action, done)


def _settle(job, result, review, save=False) -> str:
    """After a review page is saved: sets the document's status, and returns the message for the document page.
    save: Save Review finished the step. When it was the last one, a change to the files starts the rebuild (one for
    the whole review, not one for each step). A document that was already finished stays finished unless something is
    now left to do."""
    status = jobs.review_status(job, result, review)
    if save and status["unbuilt"] and not status["review_left"]:
        db.update(job["id"], status="queued")
        return "rebuilding"
    if status["complete"]:
        db.update(job["id"], status="ready")
    elif status["review_left"] or job["status"] != "ready":
        db.update(job["id"], status=jobs.settled_status(status))
    return "step_saved" if status["unbuilt"] else "saved"


FORMULAS_PER_PAGE = 100
def _formula_groups(formulas, suggestion=None):
    """The same formula, read the same way, is checked once: [{..first formula.., "ids": [...], "pages": [...]}].
    suggestion(f): a remembered fix for that one formula (by its own nearby words), which splits a group."""
    groups = {}
    for f in formulas:
        s = suggestion(f) if suggestion else None
        g = groups.setdefault((f["latex"], f["orig_text"], s), dict(f, ids=[], pages=[], suggestion=s))
        g["ids"].append(f["id"])
        if f["page"] not in g["pages"]:
            g["pages"].append(f["page"])
        g["edited"] = g.get("edited") or f.get("edited")
    return list(groups.values())


FORMULA_NOTICES = {"right": "Approved.", "text": "Left as text.",
                   "use": "The tool’s reading is in the LaTeX box. Check it, then choose Approve.", "undo": "Undone.",
                   "keep": "Saved.", "same": "Nothing changed.", "approve_all": "Everything is approved.", "save": "Saved."}


def _formula_rows(math, review, every=False):
    """The Review Formulas list: every formula a person is asked about once, those the tool couldn't read first, then in
    page order. every: also those that match the page and need no approval, for someone who wants to change one. Each row
    has the LaTeX its box shows ("box", empty when only a person can say what it is) and its state."""
    edits, typed = review.get("math_edits") or {}, review.get("math_typed") or {}
    review = jobs.with_sets(review)
    jobs.use_remembered()
    read = [f for f in math.get("formulas") or [] if every or jobs.formula_state(f, review) != "confirmed"]
    rows = _formula_groups(read, remembered.formula) + \
        [dict(u, ids=[u["id"]], suggestion=None if u.get("kept") else remembered.formula(u)) for u in jobs.formulas_asked(math)]
    for r in rows:
        states = [jobs.formula_state(dict(r, id=i), review) for i in r["ids"]]
        r["state"] = next((x for x in ("missing", "open") if x in states), states[0])
        r["unread"] = jobs.formula_unread(r)
        if "<merror" in (r.get("mathml") or ""):         # LaTeX that can't be shown is no guess to offer
            r.update(mathml="", speech="")
        edit = next((edits[i] for i in r["ids"] if i in edits), None)
        r["box"] = edit if edit is not None else "" if r["unread"] else r["latex"]
        # what the formula in the box looks and sounds like
        if edit is not None and edit != r["latex"]:
            r.update({"mathml": "", "speech": ""} | typed.get(edit, {}))
        same = lambda a, b: "".join(a.split()) == "".join(b.split())
        s = r["suggestion"]
        r["suggested"] = s if s and r["state"] in ("missing", "open", "confirmed") and not same(s, r["box"]) else None
    return sorted(rows, key=lambda r: (not r["unread"], r["page"]))


def _formula_picture(job, index, r):
    """The address of the picture of one printed formula."""
    fn = index.get(f"formula:{r['id']}")
    return f"/jobs/{job['id']}/images/{fn}" if fn else f"/jobs/{job['id']}/formula-image/{r['id']}.png"


@app.get("/jobs/{job_id}/formulas", response_class=HTMLResponse)
def formulas_page(request: Request, job_id: str, start: int = 0, done: str = "", every: int = 0):
    return _formulas_page(request, get_job(request, job_id), start, done, every=bool(every))


def _formulas_page(request, job, start=0, done="", typed=None, every=False, **kw):
    """typed: {row number: LaTeX} that the tool couldn't read, shown again as the person typed it."""
    math = jobs.load_math(job)
    rows = _formula_rows(math, jobs.load_review(job["id"]), every)
    start = max(0, min(start, max(0, len(rows) - 1)) // FORMULAS_PER_PAGE * FORMULAS_PER_PAGE)
    index = _image_index(job)
    shown = [dict(r, n=n, picture=_formula_picture(job, index, r), **({"box": typed[n]} if n in (typed or {}) else {}))
             for n, r in enumerate(rows[start:start + FORMULAS_PER_PAGE], start)]
    return _review_step(request, job, "formulas", "formulas.html", math=math, rows=shown, total=len(rows), start=start,
                        per_page=FORMULAS_PER_PAGE, every=every, matched=any(jobs.formula_confirmed(f) for f in math.get("formulas") or []),
                        unsure=sum(r["state"] == "missing" for r in rows), formula_notice=FORMULA_NOTICES.get(done), **kw)


@functools.lru_cache(maxsize=64)
def _sideways(path):
    """The pages the tool read turned upright: {page index: rotation}."""
    import pymupdf
    from pdfa11y.extract_digital import _sideways_pages
    with pymupdf.open(path) as d:
        return _sideways_pages(d)


def _beside(pdf, f):
    """[page, x0, y0, x1, y1] of the lines that hold the words just before and after a formula ("near"), for one whose
    own place isn't known; or None."""
    plain = lambda t: re.sub(r"\W+", "", t).lower()
    sides = [[w for w in map(plain, side.split()) if w] for side in (f.get("near") or "").split("|")]
    # the two words closest to it, for when a third is broken across lines or another formula stands among them
    sides += [side[-2:] if k == 0 else side[:2] for k, side in enumerate(sides) if len(side) > 2]
    for pno in (f["page"] - 1, f["page"], f["page"] - 2):
        if not 0 <= pno < len(pdf):
            continue
        words = [(plain(w[4]), w[:4]) for w in pdf[pno].get_text("words") if plain(w[4])]
        for side in sides:
            hits = [k for k in range(len(words)) if len(side) > 1 and [w for w, _ in words[k:k + len(side)]] == side]
            if len(hits) == 1:
                at = [box for _, box in words[hits[0]:hits[0] + len(side)]]
                return [pno + 1, min(b[0] for b in at), min(b[1] for b in at), max(b[2] for b in at), max(b[3] for b in at)]
    return None


@app.get("/jobs/{job_id}/formula-image/{fid}.png")
def formula_image(request: Request, job_id: str, fid: str):
    """One printed formula with the words around it, outlined, so nobody has to open the original. When only the words
    beside it can be found, those lines without an outline; when nothing can, the whole page."""
    import pymupdf
    job = get_job(request, job_id)
    math = jobs.load_math(job)
    f = next((f for f in (math.get("formulas") or []) + (math.get("unmatched") or []) if f["id"] == fid), None)
    if f is None:
        raise HTTPException(404)
    path = jobs.source_path(job["id"])
    with pymupdf.open(path) as d, pymupdf.open() as one:
        rect = f.get("rect") or _beside(d, f)
        pno = (rect[0] if rect else f["page"] or 1) - 1
        if not 0 <= pno < len(d):
            raise HTTPException(404)
        pg, turn = d[pno], _sideways(path).get(pno)
        if turn:                                     # its place was measured on the page turned upright
            pg = one.new_page(width=d[pno].rect.height, height=d[pno].rect.width)
            pg.show_pdf_page(pg.rect, d, pno, rotate=turn)
        clip = pg.rect
        if rect:
            r = pymupdf.Rect(rect[1:])
            clip = pymupdf.Rect(r.x0 - 90, r.y0 - 14, r.x1 + 90, r.y1 + 14) & pg.rect
            if f.get("rect"):
                pg.draw_rect(r + (-3, -3, 3, 3), color=(0.8, 0, 0), width=1)
            else:
                clip = pymupdf.Rect(r.x0 - 200, r.y0 - 14, r.x1 + 200, r.y1 + 14) & pg.rect
        png = pg.get_pixmap(dpi=170 if rect else 110, clip=clip, annots=False).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


def _read_latex(typed: list) -> dict:
    """{LaTeX: {"mathml", "speech"}}, or {} for LaTeX that can't be read. When the program that reads LaTeX isn't there,
    {LaTeX: None}: the LaTeX is accepted, and the rebuild reads it."""
    from pdfa11y import math_reader
    try:
        return {t: {"mathml": math_reader._compact(c["mathml"]), "speech": c["speech"]} if c.get("mathml") and c.get("speech") else {}
                for t, c in zip(typed, math_reader.convert(typed))}
    except Exception:                                # noqa: BLE001
        return dict.fromkeys(typed)


@app.post("/jobs/{job_id}/formulas")
async def formulas_save(request: Request, job_id: str):
    """Every button saves the LaTeX typed on the page first. For one formula: right (Approve), text (Leave as Text),
    use (Use This Reading), and undo. For all of them: approve_all and save, as on every step.
    Nobody has to look at a formula: approving one the tool wasn't sure of, with no LaTeX, keeps it as printed."""
    form, job, result, review = await _review_form(request, job_id, "check the formulas")
    math = jobs.load_math(job)
    records = {f["id"]: f for f in (math.get("formulas") or []) + (math.get("unmatched") or [])}
    before, errors = json.loads(json.dumps(review)), []
    action, _, row = str(form.get("do", "")).partition(":")
    start, every = int(form.get("start", 0) or 0), form.get("every") == "1"
    # the formulas of a row, from the row's own hidden field (a repeated formula has several)
    ids_of = lambda r: [i for i in str(form.get(f"fid_{r}", "")).split(",") if i in records]
    ids = ids_of(row)
    if action not in ("save", "approve_all", "keep") and (action not in ("right", "undo", "text", "use") or not ids):
        raise HTTPException(400, "Unknown choice. Go back to Review Formulas and try again.")
    rows = _formula_rows(math, review, every)
    of_id = {i: r for r in rows for i in r["ids"]}
    edits, seen_as = dict(review.get("math_edits") or {}), dict(review.get("math_typed") or {})
    checked, keep, layout_ok, text_ok = (set(review.get(k) or []) for k in (
        "math_checked", "math_keep_text", "math_layout_ok", "math_text_ok"))      # text_ok: left as printed, approved that way
    printed = {u["id"] for u in math.get("unmatched") or [] if not u.get("kept")}
    tidy = lambda text: " ".join(str(text).split())

    def answer(fid, latex):
        """The LaTeX in a formula's box, once it changed. An emptied box is an answer taken back; where the tool has a
        reading of its own, that one stays."""
        f = records[fid]
        unread = jobs.formula_unread(f)
        if not latex and not unread:
            return
        # typed for one the tool couldn't read, it is an edit even when it equals the reading that wasn't certain
        own = None if unread or f.get("edited") else tidy(f.get("read_latex") or f["latex"])
        if latex and latex != own:
            edits[fid] = latex
        else:
            edits.pop(fid, None)
        remembered.remember_formula(f, edits.get(fid))               # suggested for look-alikes later
        reopen(fid)                                                  # a new reading is a new formula to approve

    def reopen(fid):
        for s in (checked, keep, text_ok):
            s.discard(fid)
        if "why" in records[fid]:                                    # one that is math already was let through before
            layout_ok.discard(fid)

    def settle(fid, as_text=False):
        reopen(fid)
        if as_text:
            # one that is text already needs no rebuild
            (text_ok if fid in printed else keep).add(fid)
        else:
            checked.add(fid)
            if "why" in records[fid] and fid not in edits:
                layout_ok.add(fid)                                   # the tool's reading, let through by a person

    jobs.use_remembered()
    typed = {}
    for k in form:
        r = k[6:]
        if k.startswith("latex_") and r.isdigit() and ids_of(r):
            text = tidy(form[k])
            if text != tidy(of_id[ids_of(r)[0]]["box"] if ids_of(r)[0] in of_id else ""):
                typed[r] = text
    if action == "use":
        r = of_id.get(ids[0]) or {}
        typed[row] = tidy(r.get("suggested") or r.get("latex") or "")
    read = _read_latex(sorted({t for t in typed.values() if t})) if any(typed.values()) else {}
    wrong = {r: t for r, t in typed.items() if t and read[t] == {}}
    for r, text in typed.items():
        if r in wrong:
            errors.append((f"latex_{r}", f"Page {records[ids_of(r)[0]]['page']}: the tool couldn’t read this LaTeX. Check it, and try again."))
            continue
        for fid in ids_of(r):
            answer(fid, text)
        if read.get(text):
            seen_as[text] = read[text]
    review["math_edits"] = edits
    if seen_as:
        review["math_typed"] = {t: v for t, v in seen_as.items() if t in edits.values()}

    def store():
        review.update(math_checked=sorted(checked), math_keep_text=sorted(keep))
        for key, value in (("math_text_ok", text_ok), ("math_layout_ok", layout_ok)):
            if value or review.get(key):
                review[key] = sorted(value)
    store()
    if action == "right" and row not in wrong:
        for fid in ids:
            settle(fid, as_text=jobs.formula_state(records[fid], review) == "missing")
    elif action == "text":
        for fid in ids:
            settle(fid, as_text=True)
    elif action == "undo":
        for fid in ids:
            reopen(fid)
    elif action == "approve_all" and not wrong:
        for r in _formula_rows(math, review):
            for fid in r["ids"] if r["state"] in ("missing", "open") else ():
                settle(fid, as_text=jobs.formula_state(records[fid], review) == "missing")
    store()
    done = _save_step(request, job, result, before, review, "formulas", finish=action == "save" and not wrong)
    if done:
        return _after_step(job, result, review, "formulas", action, done)
    _settle(job, result, review)
    if errors:
        return _formulas_page(request, job, start, errors=errors, status_code=400, every=every,
                              typed={int(r): t for r, t in wrong.items()})
    same = action != "use" and not jobs.review_changes(before, review)
    return RedirectResponse(f"/jobs/{job_id}/formulas?start={start}{'&every=1' if every else ''}&done={'same' if same else action}{f'#row-{row}' if ids else ''}",
                            status_code=303)


FIELD_KINDS = {"text": "Text box", "checkbox": "Tick box", "radio": "Option button", "select": "Drop-down list"}
FIELD_WHY = {"none": "No printed words were found next to this box.",
             "form": "No printed words were found next to this box, so the name comes from the form program.",
             "number": "The name is only a number or a code.",
             "same": "Another box on this page has the same name, so readers can’t tell them apart."}


def _field_rows(result, review):
    """The fill-in boxes, those that need a name from the person first, then in the form's order."""
    named, checked = review.get("field_labels") or {}, set(review.get("fields_checked") or [])
    rows = [dict(b, kind_words=FIELD_KINDS.get(b["kind"], "Box"), why=FIELD_WHY.get(b.get("flag") or "", ""),
                 name=jobs.field_answer(b, review), renamed=bool(named.get(b["key"])), approved=b["key"] in checked)
            for b in ((result or {}).get("form_fields") or {}).get("boxes") or []]
    return sorted(rows, key=lambda r: r.get("flag") not in ("none", "number"))


@app.get("/jobs/{job_id}/fields", response_class=HTMLResponse)
def fields_page(request: Request, job_id: str, done: str = ""):
    return _fields_page(request, get_job(request, job_id), done=done)


def _fields_page(request, job, **kw):
    return _review_step(request, job, "fields", "fields.html",
                        rows=_field_rows(jobs.load_result(job), jobs.load_review(job["id"])), **kw)


def _with_words(pg, r, clip):
    """clip, grown until it holds printed words that show where the box r sits: a box in an empty part of the page would
    look blank. Lines it would cut through are taken in whole. On a page without readable text, a third of the page."""
    import pymupdf
    lines = {}
    for w in pg.get_text("words"):
        if w[4].strip(" ._-") and not pymupdf.Rect(w[:4]) in r:
            lines.setdefault(w[5:7], []).append(w)
    lines = [(pymupdf.Rect(min(w[0] for w in ws), min(w[1] for w in ws), max(w[2] for w in ws), max(w[3] for w in ws)), len(ws))
             for ws in lines.values()]
    away = lambda b: max(b.y0 - r.y1, r.y0 - b.y1, 0) + max(b.x0 - r.x1, r.x0 - b.x1, 0) / 4      # beside comes before above
    if not lines:
        return pymupdf.Rect(pg.rect.x0, r.y0 - pg.rect.height / 6, pg.rect.x1, r.y1 + pg.rect.height / 6) & pg.rect
    lines.sort(key=lambda b: away(b[0]))
    if sum(n for b, n in lines if b in clip) < 3:
        n = 0
        for b, count in lines:
            clip, n = clip | (b + (-8, -8, 8, 8)), n + count
            if n >= 3:
                break
    cut = [b for b, _ in lines if b.height < 30 and b.x1 > clip.x0 and b.x0 < clip.x1 and b.y1 > clip.y0 and b.y0 < clip.y1]
    if cut:
        clip = pymupdf.Rect(clip.x0, min(clip.y0, min(b.y0 for b in cut) - 3), clip.x1, max(clip.y1, max(b.y1 for b in cut) + 3))
    return clip & pg.rect


@app.get("/jobs/{job_id}/field-image/{key}.png")
def field_image(request: Request, job_id: str, key: str):
    """The printed form around one fill-in box, with the box outlined, so the reviewer sees what it answers."""
    import pymupdf
    job = get_job(request, job_id)
    box = next((b for b in ((jobs.load_result(job) or {}).get("form_fields") or {}).get("boxes") or []
                if b["key"] == key), None)
    if box is None:
        raise HTTPException(404)
    with pymupdf.open(jobs.source_path(job["id"])) as d:
        pg = d[box["page"] - 1]
        r = pymupdf.Rect(box["rect"])
        clip = _with_words(pg, r, pymupdf.Rect(r.x0 - 260, r.y0 - 30, r.x1 + 60, r.y1 + 16) & pg.rect)
        pg.draw_rect(r + (-2, -2, 2, 2), color=(0.8, 0, 0), width=2)
        png = pg.get_pixmap(dpi=110, clip=clip, annots=False).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=600"})


@app.post("/jobs/{job_id}/fields")
async def fields_save(request: Request, job_id: str):
    """Every button saves every name first. A box can be approved once it has a name."""
    form, job, result, review = await _review_form(request, job_id, "check the boxes")
    before, errors = json.loads(json.dumps(review)), []
    # "approve:3" and "undo:3" are for one box
    action, _, item = str(form.get("action", "")).partition(":")
    boxes = {b["key"]: b for b in ((result or {}).get("form_fields") or {}).get("boxes") or []}
    named = dict(review.get("field_labels") or {})
    checked = set(review.get("fields_checked") or [])
    for j in range(int(form.get("count", 0) or 0)):
        key = str(form.get(f"key_{j}", ""))
        if key not in boxes:
            continue
        name, shown = " ".join(str(form.get(f"name_{j}", "")).split())[:120], jobs.field_answer(boxes[key], review)
        if name != shown:
            checked.discard(key)                         # a new name is approved like any other
            if name and (name != boxes[key]["label"] or boxes[key].get("flag") in ("none", "number")):
                named[key] = name
            else:
                named.pop(key, None)                     # an emptied box goes back to the tool's name, if it has one
        if item == str(j):
            (checked.add if action == "approve" else checked.discard)(key)
    review["field_labels"] = named
    rows = _field_rows(result, review)
    empty = [j for j, r in enumerate(rows) if not r["name"].strip()]
    if action == "approve_all" and not empty:
        checked |= set(boxes)
    if action == "approve_all" or action == "approve" and item in map(str, empty):
        errors = [(f"name_{j}", f"Page {rows[j]['page']}: type a name for this box.") for j in empty
                  if action == "approve_all" or item == str(j)]
    review["fields_checked"] = sorted(checked - {rows[j]["key"] for j in empty})
    done = _save_step(request, job, result, before, review, "fields", finish=action == "save")
    if errors:
        _settle(job, result, review)
        return _fields_page(request, job, errors=errors, status_code=400)
    return _after_step(job, result, review, "fields", action, done, f"box-{item}" if item.isdigit() else "")


@app.get("/jobs/{job_id}/images/{fn}")
def image(request: Request, job_id: str, fn: str):
    job = get_job(request, job_id)
    if fn not in set(_image_index(job).values()):
        raise HTTPException(404)
    return FileResponse(os.path.join(jobs.run_dir(job_id, job["run_no"]), "images", fn), media_type="image/png")


# ---------------------------------------------------------------- report, AI log, downloads
def _ai_did(job) -> list:
    """What AI suggested for this document, in any of its runs: ["alt text", "formulas"], or fewer. Formulas read from
    arXiv or by the tool's own rules aren't AI's; the picture of an equation is a formula."""
    did = set()
    for p in glob.glob(os.path.join(jobs.job_dir(job["id"]), "runs", "*", "*_ai_log.json")):
        with open(p) as f:
            log = json.load(f)
        for q in log.get("requests") or []:
            if q.get("provider") != "none" and (q.get("image_bytes") or q.get("reused")) and not q.get("error"):
                did.add("formulas" if q.get("kind") == "equation" else "alt text")
        read = ((log.get("math_reading") or {}).get("counts") or {}).get("by_reading") or {}
        if any(v.get("inline_used") or v.get("display_used") for k, v in read.items() if k not in ("arxiv", "rules", "carried")):
            did.add("formulas")
    return sorted(did)


def _changes_made(job, result, review) -> dict:
    """Every change to the document so far, for the end of the accessibility report: the tool's by kind, then lists of
    the exact ones. Those a person made come from the review as it stands, without who or when."""
    from pdfa11y.allowed_changes import ALLOWED
    rules, page_of = _change_rules(), lambda x: f"Page {x['page']}: " if x.get("page") else ""
    counts = (result.get("allowed_changes_check") or {}).get("counts") or {}
    kinds = [(CHANGES.get(k, ALLOWED[k][0]), rules.get(k, ""), n) for k, n in counts.items() if k in ALLOWED and n]
    swap = lambda a, b: f"“{a}” changed to “{b}”"
    alt = []
    for i, v in enumerate((review.get("alts") or {}).values(), 1):
        if v.get("approved"):
            alt.append(f"Image {i}: " + ("decorative, so screen readers skip it" if v.get("decorative") else f"“{v.get('alt') or ''}”"
                       + (f" Longer description: “{v['description']}”" if v.get("description") else "")))
    formulas, records = [], {f["id"]: f for f in jobs.load_math(job).get("formulas") or []}
    records |= {f["id"]: f for f in jobs.load_math(job).get("unmatched") or []}
    settled, built = set(review.get("math_checked") or []), jobs.inputs_hash(review) == job["inputs_hash"]
    for fid, f in sorted(records.items(), key=lambda kv: kv[1].get("page") or 0):
        edit = (review.get("math_edits") or {}).get(fid)
        if fid in (review.get("math_keep_text") or []):
            formulas.append(f"{page_of(f)}{f.get('orig_text') or f.get('latex')}, left as text")
        elif edit and fid in settled and not ("why" in f and built):       # built, and still as printed: it has no place
            read = f.get("read_latex") or ""
            formulas.append(page_of(f) + (f"LaTeX {swap(read, edit)}" if read != edit and not jobs.formula_unread(f) else f"LaTeX “{edit}”"))
    boxes = {b["key"]: b for b in (result.get("form_fields") or {}).get("boxes") or []}
    lists = [
        ("Alt Text", alt),
        ("Text Corrected in the Review", [f"{page_of(t)}“{t['text']}”" for t in (review.get("text_review") or {}).values()
                                          if t.get("changes") and t.get("approved")]),
        ("Scanned Pages Kept as Pictures", [f"{page_of(p)}“{p['alt']}”" for p in (review.get("unread_pages") or {}).values()]),
        ("Scanned Text Corrected", [swap(c.get("before"), c.get("after")) for c in result.get("corrections") or []]),
        ("Numbers Corrected in Scanned Tables", [f"“{v}”" for v in (review.get("table_fixes") or {}).values()]),
        ("Formulas", formulas),
        ("Form Boxes Named in the Review", [f"{page_of(boxes[k])}“{v}”" for k, v in (review.get("field_labels") or {}).items() if k in boxes]),
        ("Left Out as Page Layout", [f"{page_of(d)}{templates.env.filters['capitalize_first'](d.get('category') or '')}: “{d.get('text')}”"
                                     for d in result.get("dispositions") or []])]
    return {"kinds": kinds, "lists": [(name, rows) for name, rows in lists if rows]}


def _report_context(job, result) -> dict:
    """What the accessibility report shows, on its page and in its downloadable copy."""
    review = jobs.load_review(job["id"])
    return {"result": result, "status": jobs.review_status(job, result, review), "made": _changes_made(job, result, review), "ai_did": _ai_did(job),
            "notes_with": lambda words: [n for n in result.get("notes") or [] if words in n]}


@app.get("/jobs/{job_id}/report", response_class=HTMLResponse)
def report_page(request: Request, job_id: str):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    return page(request, "report.html", title=f"Accessibility Report: {job['original_name']}", job=job,
                **_report_context(job, result))


@app.post("/jobs/{job_id}/report")
def report_reviewed(request: Request, job_id: str, csrf: str = Form("")):
    """Report Reviewed: ends the step, like Save Review on the others. Opening the page doesn't."""
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    jobs.mark_seen(job, "report")
    if job["status"] == "review" and jobs.review_status(job, result, jobs.load_review(job_id))["complete"]:
        db.update(job_id, status="ready")                 # it was the last step
    return RedirectResponse(f"/jobs/{job_id}?msg=report_reviewed", status_code=303)


@app.get("/jobs/{job_id}/download", response_class=HTMLResponse)
def download_page(request: Request, job_id: str):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    return page(request, "download.html", title=f"Download: {job['original_name']}", job=job, result=result,
                delete_on=jobs.delete_on(job), locked=job["status"] != "ready",
                outputs=jobs.outputs(job), status=jobs.review_status(job, result, jobs.load_review(job_id)))


DOWNLOAD_NAMES = {"html": "{n} - accessible.html", "pdf": "{n} - accessible.pdf"}
MEDIA = {"html": "text/html", "pdf": "application/pdf"}


def _record_file(template: str, filename: str, job: dict, **ctx) -> Response:
    """A record to keep with the downloads (the accessibility report) as one self-contained, accessible HTML file.
    The server's copy is deleted with the document, so this is the faculty member's own copy."""
    body = templates.get_template(template).render(job=job, delete_on=jobs.delete_on(job), now=time.time(), **ctx)
    name = f"{os.path.splitext(job['original_name'])[0]} - {filename}.html"
    return Response(body, media_type="text/html", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/jobs/{job_id}/files/{label}")
def download_file(request: Request, job_id: str, label: str):
    job = get_job(request, job_id)
    out = jobs.outputs(job)
    if label not in out:
        raise HTTPException(404, "That file isn’t available for this document.")
    if label in ("html", "pdf"):                          # the accessible files are locked until every step is done
        if job["status"] != "ready":
            return RedirectResponse(f"/jobs/{job_id}?msg=locked", status_code=303)
        jobs.mark_seen(job, "download")
    base = os.path.splitext(job["original_name"])[0]
    if label == "report":
        return _record_file("report_file.html", "accessibility report", job, heading="Accessibility Report",
                            **_report_context(job, jobs.load_result(job)))
    if label == "html":
        # the stored copy names its pictures; the download is the whole self-contained page
        name = DOWNLOAD_NAMES[label].format(n=base)
        disp = f"attachment; filename*=utf-8''{quote(name)}" if quote(name) != name else f'attachment; filename="{name}"'
        return Response(jobs.html_bytes(job), media_type=MEDIA[label], headers={"Content-Disposition": disp})
    return FileResponse(out[label], media_type=MEDIA[label], filename=DOWNLOAD_NAMES[label].format(n=base))


DRAFT_BANNER = ('<aside aria-label="Draft notice" style="margin:0 0 1.5rem;padding:.9rem 1rem;background:#7a1f00;color:#fff;'
                'font:700 1.25rem/1.3 system-ui,sans-serif;text-align:center">Draft: Not Yet Reviewed</aside>')


@app.get("/jobs/{job_id}/preview")
def preview(request: Request, job_id: str):
    """The remediated HTML in the browser, sandboxed so its content can't run scripts in this app."""
    job = get_job(request, job_id)
    out = jobs.outputs(job)
    if "html" not in out:
        raise HTTPException(404)
    html = jobs.html_bytes(job)
    if job["status"] != "ready":              # only the preview says so: the files themselves never hold this banner
        html = re.sub(rb"<body[^>]*>", lambda m: m[0] + DRAFT_BANNER.encode(), html, count=1)
    return Response(html, media_type="text/html", headers={"Content-Security-Policy": "sandbox"})


def _reported(request, job_id, code):
    """A document someone reported a problem with, for an administrator who has the link from their email."""
    if settings.multi_user:
        require_admin(request)
    try:
        job = db.get(job_id) if problems.opens(job_id, code) else None
    except ValueError:
        job = None
    if not job:
        raise HTTPException(404, "This link no longer works. The problem was marked fixed, or the document was deleted.")
    return job


@app.get("/reported/{job_id}/{code}", response_class=HTMLResponse)
def reported_page(request: Request, job_id: str, code: str):
    job = _reported(request, job_id, code)
    result = jobs.load_result(job)
    what = problems.in_result(result) if result and job["status"] != "failed" else [problems.of_failure(job["error"] or "")]
    return page(request, "reported.html", title="Reported Problem", job=job, code=code, what=what, files=jobs.outputs(job))


@app.get("/reported/{job_id}/{code}/{label}")
def reported_file(request: Request, job_id: str, code: str, label: str):
    job = _reported(request, job_id, code)
    base = os.path.splitext(job["original_name"])[0]
    if label == "original":
        return FileResponse(jobs.source_path(job_id), media_type="application/pdf", filename=job["original_name"])
    result = jobs.load_result(job)
    if label == "report" and result:
        return _record_file("report_file.html", "accessibility report", job, heading="Accessibility Report",
                            **_report_context(job, result))
    out = jobs.outputs(job)
    if label == "html" and "html" in out:
        return Response(jobs.html_bytes(job), media_type="text/html", headers={"Content-Security-Policy": "sandbox"})
    if label == "pdf" and "pdf" in out:
        return FileResponse(out["pdf"], media_type=MEDIA["pdf"], filename=DOWNLOAD_NAMES["pdf"].format(n=base))
    raise HTTPException(404, "That file isn’t available for this document.")


@app.post("/reported/{job_id}/{code}/fixed")
def reported_fixed(request: Request, job_id: str, code: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    _reported(request, job_id, code)
    problems.close(job_id)
    return RedirectResponse(("/admin" if settings.multi_user else "/jobs") + "?msg=problem_fixed", status_code=303)


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    from pdfa11y import layout_model
    scan_models = os.path.exists(os.path.join(layout_model.model_dir(), "model.safetensors"))
    return page(request, "about.html", title="About and Privacy", scan_models=scan_models, **ai_context())


# ---------------------------------------------------------------- AI settings
# The page offers three choices. "online" and "openai-compatible" (a model on this computer or your own server)
# both use the OpenAI-style chat API, which almost every AI provider accepts; they differ only in how the
# service is described to staff and whether an API key is required. "anthropic" (Claude's own API) is still
# accepted from .env and from settings saved before this change, and shows as an online service.
ANTHROPIC_OPENAI_URL = "https://api.anthropic.com/v1"


def _page_choice(cfg: dict) -> str:
    """Which radio button a saved configuration belongs to."""
    p = _norm_provider(cfg.get("provider", "none"))
    if p == "anthropic":
        return "online"
    if p == "openai-compatible":
        where = (cfg.get("where") or "").lower()
        return "online" if (where or guess_where(cfg.get("base_url", ""))) == "online" else "openai-compatible"
    return "none"


def _settings_page(request, status_code=200, errors=None, form=None, test=None):
    cur = ai_settings.saved() or {}
    using_env = not ai_settings.saved()
    shown = cur or ai_settings.effective()
    legacy = _norm_provider(shown.get("provider", "")) == "anthropic"
    return page(request, "settings.html", status_code=status_code, title="AI Settings", errors=errors or [],
                form=form or {"provider": _page_choice(shown), "model": cur.get("model", ""),
                              "base_url": ANTHROPIC_OPENAI_URL if legacy and cur else cur.get("base_url", "")},
                key_hint=ai_settings.masked_key(cur), using_env=using_env, env_cfg=ai_settings.describe() if using_env else None,
                locked=ai_settings.locked(), allow_ai=settings.allow_ai, ai=ai_settings.describe(),
                ai_available=ai_settings.available(), test=test, models=ai_settings.models_used(),
                online=ai_settings.available() and ai_settings.describe().get("where") == "online",
                math={"arxiv": math_settings.arxiv_on()})


def require_ai_admin(request):
    """AI settings apply to everyone, so in multi-user mode only administrators can open or change them."""
    if settings.multi_user and not current_user(request)["is_admin"]:
        raise HTTPException(403, "AI settings are managed by the tool’s administrators.")


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    require_ai_admin(request)
    return _settings_page(request)


@app.post("/settings")
async def settings_save(request: Request):
    require_ai_admin(request)
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    if ai_settings.locked() or not settings.allow_ai:
        raise HTTPException(403, "AI settings are managed by your IT administrator on this server.")
    choice = str(form.get("provider", "none"))
    model = str(form.get("model", "")).strip()
    base_url = str(form.get("base_url", "")).strip().rstrip("/")
    new_key = str(form.get("api_key", "")).strip()
    old = ai_settings.saved() or {}
    if choice == "anthropic":          # an older form, or a bookmark: Claude's API is now one online service
        choice = "online"
    choice = choice if choice in ("none", "online", "openai-compatible") else "none"
    keep_key = old.get("api_key", "") if old and _page_choice(old) == choice else ""
    errors = []
    if choice == "none":
        cfg = {"provider": "none"}
    else:
        online = choice == "online"
        cfg = {"provider": "openai-compatible", "where": "online" if online else "local",
               "base_url": base_url, "model": model, "api_key": new_key or keep_key}
        if not base_url.startswith(("http://", "https://")):
            errors.append(("base_url", "Enter the service’s API address, starting with https://."
                           if online else "Enter the model server’s address, starting with http:// or https://."))
        if not model:
            errors.append(("model", "Enter the model’s name, exactly as the service lists it."))
        if online and not cfg["api_key"]:
            errors.append(("api_key", "Enter the API key from your AI service’s account."))
    if errors:
        return _settings_page(request, 400, errors, {"provider": choice, "model": model, "base_url": base_url})
    ai_settings.save(cfg)
    test = None
    if cfg["provider"] != "none" and form.get("action") == "test":
        test = providers_test()
    if test is None:
        return RedirectResponse("/settings?msg=ai_saved", status_code=303)
    return _settings_page(request, test=test)


@app.post("/settings/math")
def math_settings_save(request: Request, csrf: str = Form(""), math_arxiv: str = Form("")):
    require_ai_admin(request)
    check_csrf(request, csrf)
    math_settings.save(math_arxiv == "on")
    return RedirectResponse("/settings?msg=math_saved", status_code=303)


def providers_test():
    from pdfa11y.providers import test_provider
    ok, msg = test_provider(ai_settings.provider())
    return {"ok": ok, "message": msg}


# ---------------------------------------------------------------- sign-in and your account
def _safe_next(target: str) -> str:
    """Only go back to a page of this app after signing in."""
    parts = urlsplit(target or "")
    if not target.startswith("/") or target.startswith("//") or parts.scheme or parts.netloc or "\\" in target:
        return "/"
    return target


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/"):
    if settings.auth_mode != "local":
        return RedirectResponse("/", status_code=303)
    if getattr(request.state, "user", None):
        return RedirectResponse(_safe_next(next), status_code=303)
    return page(request, "login.html", title="Sign In", errors=[], form={"next": _safe_next(next)})


@app.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/"),
          csrf: str = Form("")):
    if settings.auth_mode != "local":
        return RedirectResponse("/", status_code=303)
    check_csrf(request, csrf)
    errors = []
    if not username.strip():
        errors.append(("username", "Enter your email."))
    if not password:
        errors.append(("password", "Enter your password."))
    if not errors:
        u, why = users.authenticate(username, password, client_ip(request))
        if not u:
            errors.append(("username", {
                "throttled": "Too many attempts. Wait 15 minutes, then try again, or ask the administrator to "
                             "reset your password.",
                "blocked": "Your account has been turned off. Contact the tool’s administrator."}.get(
                why, "That email and password don’t match. Check them and try again.")))
    if errors:
        return page(request, "login.html", status_code=400, title="Sign In (Error)", errors=errors,
                    form={"username": username, "next": _safe_next(next)})
    old = request.cookies.get(SESSION_COOKIE)
    users.end_session(old)
    token = users.start_session(u["id"])
    users.update(u["id"], last_seen=time.time())
    r = RedirectResponse("/account/password" if u["must_change"] else _safe_next(next), status_code=303)
    r.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=_secure(request),
                 max_age=settings.session_hours * 3600)
    return r


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    check_csrf(request, csrf)
    if settings.auth_mode == "sso":
        return RedirectResponse(settings.sso_logout_url or "/", status_code=303)
    users.end_session(request.cookies.get(SESSION_COOKIE))
    r = RedirectResponse("/login?msg=signed_out" if settings.auth_mode == "local" else "/", status_code=303)
    r.delete_cookie(SESSION_COOKIE)
    return r


@app.get("/account", response_class=HTMLResponse)
def account_page(request: Request):
    u = current_user(request)
    return page(request, "account.html", title="Your Account", account=u, waiting=db.waiting_count(u["id"]),
                docs=len(db.all_jobs(u["id"], limit=100000)))


@app.post("/account/preferences")
def account_prefs(request: Request, ai_default: str = Form(""), notice_default: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    u = current_user(request)
    users.update(u["id"], prefs={**u["prefs"], "ai_default": bool(ai_default), "notice_default": bool(notice_default)})
    return RedirectResponse("/account?msg=prefs_saved", status_code=303)


@app.get("/account/password", response_class=HTMLResponse)
def password_page(request: Request):
    if settings.auth_mode != "local":
        return RedirectResponse("/account", status_code=303)
    return page(request, "password.html", title="Change Your Password", errors=[], account=current_user(request))


@app.post("/account/password")
def password_change(request: Request, current: str = Form(""), new: str = Form(""), confirm: str = Form(""),
                    csrf: str = Form("")):
    check_csrf(request, csrf)
    if settings.auth_mode != "local":
        return RedirectResponse("/account", status_code=303)
    u = current_user(request)
    errors = []
    key = f"u:{u['username']}"
    if users.throttled(key):
        errors.append(("current", "Too many wrong passwords. Wait 15 minutes, then try again."))
    elif not users.check_password(current, u["password_hash"]):
        users.record_failure(key)
        errors.append(("current", "Your current password isn’t right. " + (
            "Use the temporary password you were given." if u["must_change"] else "Type it again.")))
    problem = users.password_problem(new, confirm, username=u["username"])
    if problem:
        errors.append(("new", problem))
    elif new == current:
        errors.append(("new", "Choose a new password that is different from the current one."))
    if errors:
        return page(request, "password.html", status_code=400, title="Change Your Password (Error)",
                    errors=errors, account=u)
    users.set_password(u["id"], new)           # also signs out every other browser
    token = users.start_session(u["id"])
    r = RedirectResponse("/account?msg=password_changed", status_code=303)
    r.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=_secure(request),
                 max_age=settings.session_hours * 3600)
    return r


# ---------------------------------------------------------------- admin
@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    require_admin(request)
    q = db.queue_summary()
    return page(request, "admin.html", title="Admin Settings", accounts=users.counts(), queue=q,
                errors=[], form={}, new_password=None, contact_email=contact.address(), problem_log=problems.logged())


@app.post("/admin/contact")
def admin_contact(request: Request, contact_email: str = Form(""), csrf: str = Form("")):
    """The address the "Email the Administrator" links write to; empty takes the links away."""
    check_csrf(request, csrf)
    require_admin(request)
    email = contact_email.strip()
    if email and not users.valid_email(email.lower()):
        return page(request, "admin.html", status_code=400, title="Admin Settings (Error)", accounts=users.counts(),
                    queue=db.queue_summary(), form={}, new_password=None, contact_email=email, problem_log=problems.logged(),
                    errors=[("contact_email", "Enter a full email address, such as jsmith@university.edu, with no spaces.")])
    contact.save(email)
    return RedirectResponse("/admin?msg=contact_saved", status_code=303)


@app.post("/admin/users")
def admin_add_user(request: Request, username: str = Form(""), display_name: str = Form(""), email: str = Form(""),
                   is_admin: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    require_admin(request)
    errors, created, pw = [], None, None
    name = users.normalize(username)
    if settings.auth_mode == "local":
        # with passwords, the sign-in name is the person's email (university preferred, personal allowed)
        problem = users.email_problem(name)
        if problem:
            errors.append(("username", problem))
        email = name
    elif not name:
        errors.append(("username", "Enter a sign-in name, such as the person’s university user name."))
    elif not users.valid_username(name):
        errors.append(("username", "A sign-in name can use letters, numbers, and . _ @ + - only, with no spaces."))
    elif users.by_name(name):
        errors.append(("username", f"There is already an account called {name}."))
    if not display_name.strip():
        errors.append(("display_name", "Enter their full name."))
    if not errors:
        pw = users.temporary_password() if settings.auth_mode == "local" else None
        created = users.create(name, display_name, email, is_admin=bool(is_admin), password=pw)
    status = 400 if errors else 200
    return page(request, "admin.html", status_code=status, title="Admin Settings" + (" (Error)" if errors else ""),
                accounts=users.counts(), queue=db.queue_summary(), errors=errors,
                form={} if created else {"username": username, "display_name": display_name, "email": email,
                                         "is_admin": is_admin},
                created=created, new_password=pw, contact_email=contact.address(), problem_log=problems.logged())


ROWS_PER_PAGE = 25                  # on the Accounts and Error Log pages


def _first_row(start: int, total: int) -> int:
    return max(0, min(start, total - 1)) // ROWS_PER_PAGE * ROWS_PER_PAGE


def _accounts_asked(q: str, show: str, sort: str, order: str) -> tuple:
    """(what the Accounts page was asked for, the accounts found); anything unknown falls back to the usual list."""
    show = show if show in ("admins", "away") else ""
    sort = sort if sort in users.SORTS else "active"
    order = order if order in ("up", "down") else "down" if users.SORTS[sort][1] else "up"
    q = " ".join(q.split())[:100]
    return {"q": q, "show": show, "sort": sort, "order": order}, users.find(q, show, sort, order == "down")


@app.get("/admin/accounts", response_class=HTMLResponse)
def accounts_page(request: Request, q: str = "", show: str = "", sort: str = "", order: str = "", start: int = 0):
    require_admin(request)
    asked, found = _accounts_asked(q, show, sort, order)
    start = _first_row(start, len(found))

    def link(**other):                                   # the same list with something changed, from its first page
        return "/admin/accounts?" + urlencode({k: v for k, v in {**asked, **other}.items() if v})

    def sort_link(by):                                   # the column it is sorted by turns around
        first_down = users.SORTS[by][1]
        down = asked["order"] != "down" if by == asked["sort"] else first_down
        return link(sort=by, order="down" if down else "up")

    return page(request, "accounts.html", title="Accounts", accounts=found[start:start + ROWS_PER_PAGE], total=len(found),
                start=start, per_page=ROWS_PER_PAGE, asked=asked, link=link, sort_link=sort_link, away_days=users.AWAY_DAYS,
                csv_link=link().replace("/admin/accounts?", "/admin/accounts.csv?"))


@app.get("/admin/errors", response_class=HTMLResponse)
def error_log_page(request: Request, kind: str = "", start: int = 0):
    require_admin(request)
    kind = kind if kind in problems.KINDS else ""
    found = problems.logged(kind)
    start = _first_row(start, len(found))
    return page(request, "error_log.html", title="Error Log", problem_log=found[start:start + ROWS_PER_PAGE], total=len(found),
                start=start, per_page=ROWS_PER_PAGE, kind=kind, kinds=problems.KINDS, keep_days=problems.KEEP_DAYS,
                link=lambda start: "/admin/errors?" + urlencode({k: v for k, v in (("kind", kind), ("start", start)) if v}))


def _csv_text(value) -> str:
    """A spreadsheet runs a cell that starts with one of these as a formula, so such text gets an apostrophe in front."""
    text = str(value or "")
    return "'" + text if text.lstrip()[:1] in ("=", "+", "-", "@") or text[:1] in ("\t", "\r", "\n") else text


@app.get("/admin/accounts.csv")
def accounts_csv(request: Request, q: str = "", show: str = "", sort: str = "", order: str = ""):
    """The accounts the page lists (all its pages, same search, filter, and order). Never passwords or document names."""
    require_admin(request)
    _, found = _accounts_asked(q, show, sort, order)
    day = lambda ts: datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""
    out = io.StringIO(newline="")
    rows = csv.writer(out)
    rows.writerow(["Name", "Email" if settings.auth_mode == "local" else "Sign-in name", "Role", "Status", "Documents now",
                   "Uploaded in total", "AI requests in total", "Created", "Last active"])
    for u in found:
        rows.writerow([_csv_text(u["display_name"]), _csv_text(u["username"]), "Administrator" if u["is_admin"] else "Member",
                       "Turned off" if u["blocked"] else "Active", u["docs_now"], u["uploads_total"], u["ai_requests_total"],
                       day(u["created_at"]), day(u["last_seen"])])
    # the mark at the start tells Excel the file is UTF-8, so accented names come out right
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="accounts {datetime.date.today().isoformat()}.csv"'})


def _target(request, user_id: int):
    me = require_admin(request)
    u = users.get(user_id)
    if not u:
        raise HTTPException(404, "No such account.")
    return me, u


@app.get("/admin/users/{user_id}", response_class=HTMLResponse)
def admin_user_page(request: Request, user_id: int):
    me, u = _target(request, user_id)
    acct = next((a for a in users.all_users() if a["id"] == u["id"]), u)
    return page(request, "admin_user.html", title=f"Manage Account: {u['name']}", account=acct, me=me, errors=[],
                new_password=None, last_admin=u["is_admin"] and users.admin_count() <= 1)


@app.post("/admin/users/{user_id}")
def admin_user_action(request: Request, user_id: int, action: str = Form(""), confirm: str = Form(""),
                      new_username: str = Form(""), display_name: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    me, u = _target(request, user_id)
    last_admin = u["is_admin"] and not u["blocked"] and users.admin_count() <= 1
    errors, new_password = [], None
    if action in ("remove", "block", "revoke_admin") and last_admin:
        errors.append(("action", "This is the only admin account. Make someone else an admin first."))
    elif action in ("remove", "block") and u["id"] == me["id"]:
        errors.append(("action", "You can’t remove or turn off your own account. Ask another admin."))
    elif action == "remove" and not confirm:
        errors.append(("confirm", "Tick the box to confirm that the account and its documents should be deleted."))
    elif action == "remove":
        users.remove(u["id"])
        return RedirectResponse("/admin/accounts?msg=account_removed", status_code=303)
    elif action in ("make_admin", "revoke_admin"):
        users.update(u["id"], is_admin=int(action == "make_admin"))
    elif action in ("block", "unblock"):
        users.update(u["id"], blocked=int(action == "block"))
        if action == "block":
            users.end_sessions(u["id"])
    elif action == "details" and u["username"] != users.LOCAL_USER:
        local = settings.auth_mode == "local"
        new_name = users.normalize(new_username) if local else u["username"]
        # an older account's plain sign-in name may stay as it is; a new one must be an email
        problem = users.email_problem(new_name, user_id=u["id"]) if local and new_name != u["username"] else None
        if problem:
            errors.append(("new_username", problem))
        if not display_name.strip():
            errors.append(("display_name", "Enter their full name."))
        if not errors:
            users.update(u["id"], display_name=display_name.strip()[:100])
            if new_name != u["username"]:
                users.change_username(u["id"], new_name)
    elif action == "reset" and settings.auth_mode == "local":
        new_password = users.temporary_password()
        users.set_password(u["id"], new_password, must_change=True)
    else:
        raise HTTPException(400, "Unknown action.")
    if errors or new_password:
        acct = next((a for a in users.all_users() if a["id"] == u["id"]), u)
        return page(request, "admin_user.html", status_code=400 if errors else 200,
                    title=f"Manage Account{' (Error)' if errors else ''}: {u['name']}", account=acct, me=me,
                    errors=errors, new_password=new_password, last_admin=last_admin,
                    form={"new_username": new_username, "display_name": display_name} if action == "details" else None)
    return RedirectResponse(f"/admin/users/{u['id']}?msg=account_saved", status_code=303)


@app.get("/healthz")
def healthz():
    return {"ok": True, "time": time.time()}


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    """A fault in the app itself: noted in the Error Log by its kind and place, never its message."""
    import traceback
    last = traceback.extract_tb(exc.__traceback__)[-1:]
    try:
        problems.record([f"A page of the tool failed ({type(exc).__name__}"
                         + (f", {os.path.basename(last[0].filename)} line {last[0].lineno}" if last else "") + ")"])
    except Exception:
        pass
    return HTMLResponse("<!DOCTYPE html><html lang=\"en\"><title>Something Went Wrong</title><h1>Something Went Wrong</h1>"
                        "<p>The page couldn’t be shown. Go back and try again.</p></html>", status_code=500)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.endswith(".json"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if not hasattr(request.state, "csrf"):
        request.state.csrf = ""
    detail = "That page doesn’t exist." if exc.status_code == 404 and exc.detail == "Not Found" else exc.detail
    return page(request, "error.html", status_code=exc.status_code, title="Something Went Wrong",
                detail=detail, code=exc.status_code)
