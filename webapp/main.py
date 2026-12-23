"""The pilot web app: upload -> queue -> review -> content check -> download.

Run:  uvicorn webapp.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations
import base64
import datetime
import hmac
import json
import logging
import os
import re
import secrets
import time
import uuid
from urllib.parse import quote, urlsplit
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from pdfa11y import remembered
from . import ai_settings, contact, db, jobs, math_settings, problems, users, worker
from .wording import allowed_differences, lock_reason, lost_details, lost_images, lost_notices, title_case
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
    "rebuilding": "Your review was saved. The document is being rebuilt with your changes; this page updates when it is done.",
    "locked": "Finish the steps below before you download the files.",
    "retry": "The document was put back in line.",
    "deleted": "The document and all its files were deleted.",
    "ai_saved": "AI settings saved. New uploads will use them.",
    "math_saved": "Math equation settings saved. They apply to new uploads and rebuilds whose AI switch is on.",
    "folder_saved": "Folder saved.",
    "rebuilding_notice": "Saved. The document is being rebuilt with your change to the cover page; this page updates when it is done.",
    "approved_all": "Approved {approved} image(s).{missing_note}",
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


def _secure(request) -> bool:
    return settings.cookie_secure or request.url.scheme == "https"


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
    if settings.multi_user:
        response.headers.setdefault("Cache-Control", "no-store")     # shared computers: don't keep pages around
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
    if msg and "{approved}" in msg:
        def num(k):
            v = request.query_params.get(k, "0")
            return int(v) if v.isdigit() else 0
        m = num("missing")
        msg = msg.format(approved=num("approved"), missing_note=(
            f" {m} still need alt text: open the review to write it." if m else ""))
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
    """Can a document's AI switch be turned on: AI alt text is set up, or the admin turned on math reading."""
    return ai_settings.available() or math_settings.any_on()


def ai_context() -> dict:
    """What a document's AI switch does on this server, for the pages that describe it."""
    return {"ai_available": ai_available(), "alt_available": ai_settings.available(), "math_on": math_settings.any_on(),
            "math_marker": math_settings.enabled(), "math_arxiv": math_settings.arxiv_on(),
            "math_free": math_settings.free_on() and not math_settings.enabled(),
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
def set_folder(request: Request, job_id: str, folder: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    get_job(request, job_id)
    db.update(job_id, course=" ".join(folder.split())[:100])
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
    extra = {}
    left = _review_left(status, review) if status else {}
    if left and request.query_params.get("msg") == "rebuilding":
        extra["message"] = f"{MESSAGES['rebuilding']} Then finish your review: {left['text'][0].lower()}{left['text'][1:]}"
    return page(request, "job.html", **extra, status_code=status_code, errors=errors or [], title=job["original_name"], job=job, result=result, status=status,
                folders=db.courses(job["owner_id"])[0], notice=bool(review.get("fair_use_notice")), delete_on=jobs.delete_on(job),
                position=db.queue_position(job_id) if job["status"] == "queued" else None,
                outputs=jobs.outputs(job), math=(jobs.load_math(job).get("counts") if result else None),
                seen=jobs.seen(job), locked=job["status"] != "ready",
                math_pending=bool(status) and status["unbuilt"] and not status["formulas_left"]
                and job["status"] not in ("queued", "running")
                and any(r["pending"] for rows in _formula_rows(jobs.load_math(job), review) for r in rows))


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
    """For the change log: each allowed change's description -> the rule that calls for it."""
    from pdfa11y.allowed_changes import itemized
    return {desc: f"{source}, {rule}" for _, desc, source, rule in itemized()}


@app.get("/jobs/{job_id}/changes", response_class=HTMLResponse)
def change_log(request: Request, job_id: str):
    job = get_job(request, job_id)
    return page(request, "changes.html", title=f"Change Log: {job['original_name']}", job=job,
                entries=jobs.read_changes(job_id), rules=_change_rules(), delete_on=jobs.delete_on(job))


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


def _review_label(status) -> str:
    """Name of the review step; matches review_title in _macros.html."""
    if status["scanned"]:
        return "Review Alt Text and Scanned Text" if status["alts_total"] else "Review Scanned Text"
    if status["text_total"]:
        return "Review Text and Alt Text" if status["alts_total"] else "Review Text"
    return "Review Alt Text"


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


def _review_left(status, review) -> dict:
    """What the review page still needs from a person, in words, with the place of the first item on that page:
    {"text": "2 images still need alt text.", "anchor": "image-0"}, or {} when nothing is left."""
    alts = list((review.get("alts") or {}).values())
    empty = [i for i, v in enumerate(alts) if not v.get("decorative") and not (v.get("alt") or "").strip()]
    waiting = [i for i, v in enumerate(alts) if not v.get("approved") and i not in empty]
    one = lambda n: "image still needs" if n == 1 else "images still need"
    n = status.get("text_pending", 0)
    parts = ([f"{n} place{' in the text still needs' if n == 1 else 's in the text still need'} your approval."] if n else []) \
        + ([f"{len(empty)} {one(len(empty))} alt text."] if empty else []) \
        + ([f"{len(waiting)} {one(len(waiting))} your approval."] if waiting else []) \
        + (["The scanned text still needs proofreading."] if status["ocr_pending"] else [])
    if not parts:
        return {}
    if n:
        return {"text": " ".join(parts), "anchor": "text-heading", "link": "Go to the text"}
    first = f"image-{min(empty + waiting)}" if empty or waiting else ""
    return {"text": " ".join(parts), "anchor": first or "ocr-heading",
            "link": ("Go to the first one" if len(empty + waiting) > 1 else "Go to the image") if first
            else "Go to the scanned text"}


@app.get("/jobs/{job_id}/review", response_class=HTMLResponse)
def review_page(request: Request, job_id: str, done: str = "", approved: int = 0):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    status = jobs.review_status(job, result, review)
    return page(request, "review.html", title=f"{title_case(_review_label(status))}: {job['original_name']}", job=job,
                result=result, review=review, items=_review_items(job, result, review),
                suspects=result.get("ocr_suspects") or [], status=status, pictures=_image_index(job),
                texts=jobs.text_items(result, review),
                auto_fixes=_auto_corrections(result, review),
                left=_review_left(status, review) if done else {},
                notice={"saved": "Saved.", "approved_all": _approved_all_notice("image", approved)}.get(done, ""),
                errors=[], alt_max=ALT_MAX, busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/review")
async def review_save(request: Request, job_id: str):
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then review it again.")
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    before = json.loads(json.dumps(review))
    errors = []
    # every button saves the whole page first; "approve:3" and "undo:3" are for one image, "approve:ocr" for the
    # scanned text, and "approve_all" asks on its own page
    action, _, item = str(form.get("action", "")).partition(":")
    keys = list(review["alts"].keys())
    for i, key in enumerate(keys):
        if form.get(f"key_{i}") != key:
            continue
        v = review["alts"][key]
        v["alt"] = " ".join(str(form.get(f"alt_{i}", "")).split())
        v["description"] = str(form.get(f"desc_{i}", "")).strip()
        v["decorative"] = bool(form.get(f"decorative_{i}"))
        if v.get("kind") == "equation":
            v["latex"] = str(form.get(f"latex_{i}", "")).strip()
        # Approve and Undo are buttons: the one pressed changes that image, and the others keep what they had
        approved = v.get("approved", False) if item != str(i) else action == "approve"
        if approved and not v["decorative"] and not v["alt"]:
            errors.append((f"alt_{i}", f"Image {i + 1}: write alt text or mark it decorative before approving it."))
            approved = False
        if approved and v.get("source") in ("ai-draft", "icon-text", "divider", "missing", "remembered", ""):
            v["source"] = "reviewer"
        v["approved"] = approved
    # text that differs from the original: the wording in each box is kept, and Approve All Text approves every one
    answers = dict(review.get("text_review") or {})
    for t in jobs.text_items(result, review):
        if t["how"] != "look" and f"text_{t['id']}" not in form:
            continue
        text = " ".join(str(form.get(f"text_{t['id']}", "")).split())
        approved = t["approved"] if item != t["id"] else action == "approve"
        if action == "approve_text":
            approved = True
        if approved and t["how"] == "edit" and not text:
            errors.append((f"text_{t['id']}", f"Page {t['page']}: the text can’t be empty."))
            text, approved = t["text"], False
        answers[t["id"]] = {"text": text, "approved": approved, "page": t["page"],
                            "changes": t["how"] != "look" and text != t["passage"]}
    if answers:
        review["text_review"] = answers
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
    # automatic look-alike corrections the reviewer undid ("keep as OCR read")
    keep = {}
    for j in range(int(form.get("auto_count", 0) or 0)):
        b, a = str(form.get(f"auto_before_{j}", "")), str(form.get(f"auto_after_{j}", ""))
        if b and form.get(f"auto_undo_{j}"):
            keep[b] = a
    review["keep_as_read"] = keep
    if item == "ocr" and action in ("approve", "undo"):
        review["ocr_reviewed"] = action == "approve"
    jobs.save_review(job_id, review)
    jobs.remember_alts(job, result, before, review)     # offered as suggestions for the same picture later
    changed = jobs.review_changes(before, review)
    if changed:
        jobs.log_change(job_id, "review", by=who(request), changes=changed)
    if errors:
        status = jobs.review_status(job, result, review)
        return page(request, "review.html", status_code=400,
                    title=f"{title_case(_review_label(status))} (Errors): {job['original_name']}",
                    job=job, result=result, review=review, items=_review_items(job, result, review),
                    suspects=result.get("ocr_suspects") or [], status=status, pictures=_image_index(job),
                texts=jobs.text_items(result, review),
                    auto_fixes=_auto_corrections(result, review),
                    errors=errors, alt_max=ALT_MAX, busy=False)
    left = _review_left(jobs.review_status(job, result, review), review)
    if left:
        _settle(job, result, review, left=True)
        if action == "approve_all":
            return RedirectResponse(f"/jobs/{job_id}/review/approve-all", status_code=303)
        if action == "approve_text" or action in ("approve", "undo") and item in answers:
            return RedirectResponse(f"/jobs/{job_id}/review#" + (f"text-{item}" if item else "text-heading"), status_code=303)
        if action in ("approve", "undo") and item.isdigit():
            return RedirectResponse(f"/jobs/{job_id}/review#image-{item}", status_code=303)
        return RedirectResponse(f"/jobs/{job_id}/review?done=saved", status_code=303)     # and say what is left
    return RedirectResponse(f"/jobs/{job_id}?msg={_settle(job, result, review)}", status_code=303)


def _settle(job, result, review, left=False) -> str:
    """After a review page is saved: sets the document's status, and returns the message for the document page.
    left: that page still needs something, so a change waits (one rebuild when the page is done, not one for each
    button). Otherwise a change to the files starts the rebuild. A document that was already finished stays
    finished unless something is now left to do on the page."""
    if not left and jobs.inputs_hash(review) != job["inputs_hash"]:
        db.update(job["id"], status="queued")
        return "rebuilding"
    if jobs.review_status(job, result, review)["complete"]:
        db.update(job["id"], status="ready")
    elif left or job["status"] != "ready":
        db.update(job["id"], status=jobs.settled_status(jobs.review_status(job, result, review)))
    return "saved"


def _approve_all_plan(review):
    """Which images "Approve all" would approve, and which it must leave (no alt text yet)."""
    will, skip = [], []
    for i, (key, v) in enumerate(review["alts"].items()):
        if v.get("approved"):
            continue
        has_text = v.get("decorative") or (v.get("alt") or "").strip()
        (will if has_text else skip).append({"i": i, "key": key, "ai": v.get("source") == "ai-draft",
                                             "kind": v.get("kind", "figure")})
    return will, skip


FORMULAS_PER_PAGE = 100
FORMULA_CHECK_WORDS = {"style": "The letter style (script, double-struck, bold, or fraktur) isn’t compared with the page.",
                       "layout": "Where its accents, fraction parts, or roots sit isn’t compared with the page.",
                       "scripts": "The page’s text doesn’t mark which characters are raised or lowered, so that isn’t compared.",
                       "scanned": "Read from a picture of a scanned page, which has no printed characters to compare it with."}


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
        # any use that needs a look puts the row under Worth a Look (the first use may not need one)
        more = [c for c in f.get("check") or [] if c not in (g.get("check") or [])]
        if more:
            g["check"] = [*(g.get("check") or []), *more]
    return list(groups.values())


FORMULA_NOTICES = {"right": "Approved.", "text": "Saved: this formula will stay as styled text.",
                   "use": "Saved: this formula will be read as math.",
                   "math": "Saved: this formula will be read as math again.", "edit": "Your LaTeX was saved.",
                   "undo": "Approval undone.", "same": "Nothing changed."}


def _formula_rows(math, review):
    """The Review Formulas rows, with the reviewer's choices that the built files may not have yet."""
    edits = review.get("math_edits") or {}
    keep = set(review.get("math_keep_text") or [])
    checked = set(review.get("math_checked") or [])
    jobs.use_remembered()
    groups = _formula_groups(math.get("formulas") or [], remembered.formula)
    for g in groups:
        ids = g["ids"]
        g["state"] = "text" if all(i in keep for i in ids) else "checked" if all(i in checked for i in ids) else ""
        g["edit_latex"] = edits.get(ids[0], g["latex"])
        g["approved"] = g["state"] == "checked"
        g["pending_edit"] = any(edits.get(i, g.get("read_latex", g["latex"])) != g["latex"] for i in ids)
        g["pending"] = g["state"] == "text" or g["pending_edit"]
        _suggest(g, g["state"] == "" and not g["pending_edit"] and not g.get("edited"))
    layout_ok = set(review.get("math_layout_ok") or [])
    unmatched = [dict(u) for u in math.get("unmatched") or []]
    text_ok = set(review.get("math_text_ok") or [])
    for u in unmatched:
        u["approved"] = u["id"] in text_ok
        u["edit_latex"] = edits.get(u["id"], u["latex"])
        u["pending_edit"] = not u.get("kept") and edits.get(u["id"], u.get("read_latex", u["latex"])) != u["latex"]
        u["back_to_math"] = bool(u.get("kept")) and u["id"] not in keep
        u["use_math"] = bool(u.get("layout")) and u["id"] in layout_ok
        u["pending"] = u["pending_edit"] or u["back_to_math"] or u["use_math"]
        _suggest(u, not u.get("kept") and not u["pending_edit"] and not u.get("edited") and not u["use_math"])
    # the formulas whose layout differs from the page come first: each has a reading a person can judge
    unmatched.sort(key=lambda u: not u.get("layout"))
    return groups, unmatched


def _flagged(groups):
    """The rows under "Worth a Look"."""
    return [f for f in groups if (f.get("check") or f.get("suggested")) and f["state"] != "checked"]


def _approved_all_notice(what: str, approved: int) -> str:
    return f"{approved} {what}{'' if approved == 1 else 's'} approved."


def _suggest(row, open_to_it: bool):
    """A reviewer's earlier fix for the same printed formula with the same nearby words (in any upload): shown
    as a suggestion in the Edit box; it is used only if this reviewer saves it."""
    s = (row["suggestion"] if "suggestion" in row else remembered.formula(row)) if open_to_it else None
    if s and "".join(s.split()) != "".join((row.get("latex") or "").split()):
        row["suggested"] = s
        row["edit_latex"] = s


@app.get("/jobs/{job_id}/formulas", response_class=HTMLResponse)
def formulas_page(request: Request, job_id: str, start: int = 0, done: str = ""):
    job = get_job(request, job_id)
    if not jobs.load_result(job):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    math = jobs.load_math(job)
    review = jobs.load_review(job_id)
    groups, unmatched = _formula_rows(math, review)
    flagged = _flagged(groups)
    seen = {id(f) for f in flagged}
    others = [f for f in groups if id(f) not in seen]
    start = max(0, min(start, max(0, len(others) - 1)))
    page_rows = others[start:start + FORMULAS_PER_PAGE]
    pending = sum(1 for r in groups + unmatched if r["pending"])
    return page(request, "formulas.html", title=f"Review Formulas: {job['original_name']}", job=job, math=math,
                flagged=flagged if start == 0 else [], page_rows=page_rows, unmatched=unmatched,
                total=len(others), start=start, per_page=FORMULAS_PER_PAGE, pending=pending,
                approvable=len(_to_approve(groups, unmatched)), left=jobs.formulas_status(math, review)["left"],
                notice=FORMULA_NOTICES.get(done), check_words=FORMULA_CHECK_WORDS,
                busy=job["status"] in ("queued", "running"))


@app.get("/jobs/{job_id}/source-page/{n}.png")
def source_page_image(request: Request, job_id: str, n: int):
    """A page of the uploaded PDF as a picture, to compare formulas with the print."""
    import pymupdf
    job = get_job(request, job_id)
    with pymupdf.open(jobs.source_path(job["id"])) as d:
        if not 1 <= n <= len(d):
            raise HTTPException(404)
        png = d[n - 1].get_pixmap(dpi=150).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/jobs/{job_id}/formulas")
async def formulas_save(request: Request, job_id: str):
    """One button at a time: Approve, Undo, Leave as Text, Use as Math Again, Save Edit, Approve All, or Rebuild the
    Document. LaTeX typed in other rows is saved with it. The document is rebuilt once the last formula is approved,
    or when asked, so several choices can be made first."""
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then check the formulas again.")
    math = jobs.load_math(job)
    read = {f["id"]: f.get("read_latex", f.get("latex", "")) for f in (math.get("formulas") or []) + (math.get("unmatched") or [])}
    records = {f["id"]: f for f in (math.get("formulas") or []) + (math.get("unmatched") or [])}
    jobs.use_remembered()
    review = jobs.load_review(job_id)
    before = json.loads(json.dumps(review))
    action, _, row = str(form.get("do", "")).partition(":")
    back = f"/jobs/{job_id}/formulas?start={int(form.get('start', 0) or 0)}"
    ids_of = lambda r: [i for i in str(form.get(f"fid_{r}", "")).split(",") if i in read]   # a repeated formula has several
    ids = ids_of(row)
    if action not in ("rebuild", "approve_all") and (action not in ("right", "undo", "text", "math", "edit", "use") or not ids):
        raise HTTPException(400, "Unknown choice. Go back to Review Formulas and try again.")
    edits = dict(review.get("math_edits") or {})
    keep = set(review.get("math_keep_text") or [])
    checked = set(review.get("math_checked") or [])
    layout_ok = set(review.get("math_layout_ok") or [])
    text_ok = set(review.get("math_text_ok") or [])      # left as printed, and approved that way
    as_printed = {u["id"] for u in math.get("unmatched") or []}
    off_place = {u["id"] for u in math.get("unmatched") or [] if u.get("layout")}
    was_left = jobs.formulas_status(math, review)["left"]
    tidy = lambda text: " ".join(str(text).split())

    def save_edit(fid, latex):
        if not latex or latex == tidy(read[fid]):
            if edits.pop(fid, None) is not None:         # back to what the model read
                remembered.remember_formula(records.get(fid) or {}, None)
        else:
            edits[fid] = latex
            remembered.remember_formula(records.get(fid) or {}, latex)   # suggested for look-alikes later
        checked.discard(fid)                             # a new reading is a new formula to look at
        text_ok.discard(fid)

    # LaTeX typed in any row (it differs from what the page showed) is kept, whichever button was pressed
    typed = [k[4:] for k in form if k.startswith("was_") and tidy(form.get(f"latex_{k[4:]}", "")) != tidy(form[k])]
    if action == "edit" and row not in typed:
        typed.append(row)
    for r in typed:
        for fid in ids_of(r):
            save_edit(fid, tidy(form.get(f"latex_{r}", "")))
    for fid in ids:
        if action == "right" and fid in as_printed:
            text_ok.add(fid)
        elif action == "right":
            checked.add(fid)
            keep.discard(fid)
        elif action == "undo":
            checked.discard(fid)
            text_ok.discard(fid)
        elif action == "use":
            if fid in off_place:                     # only a formula the layout check holds can be let through
                layout_ok.add(fid)
        elif action == "text" and fid in off_place:
            layout_ok.discard(fid)                   # it is as printed already: only the choice is taken back
        elif action == "text":
            keep.add(fid)
            checked.discard(fid)
        elif action == "math":
            keep.discard(fid)
    review["math_edits"] = edits
    review["math_keep_text"] = sorted(keep)
    review["math_checked"] = sorted(checked)
    if text_ok or review.get("math_text_ok"):
        review["math_text_ok"] = sorted(text_ok)
    if layout_ok or review.get("math_layout_ok"):
        review["math_layout_ok"] = sorted(layout_ok)
    jobs.save_review(job_id, review)
    changed = jobs.review_changes(before, review)
    if changed:
        jobs.log_change(job_id, "review", by=who(request), changes=changed)
    result = jobs.load_result(job)
    left = jobs.formulas_status(math, review)["left"]
    if action == "rebuild" or (action == "right" and was_left and not left):       # the step is done
        return RedirectResponse(f"/jobs/{job_id}?msg={_settle(job, result, review)}", status_code=303)
    _settle(job, result, review, left=bool(left) or jobs.inputs_hash(review) != job["inputs_hash"])
    if action == "approve_all":
        return RedirectResponse(f"/jobs/{job_id}/formulas/approve-all", status_code=303)
    anchor = "#worth" if action == "right" and ids[0] not in as_printed else f"#row-{row}"
    return RedirectResponse(f"{back}&done={action if changed else 'same'}{anchor}", status_code=303)


FIELD_KINDS = {"text": "Text box", "checkbox": "Tick box", "radio": "Option button", "select": "Drop-down list"}
FIELD_WHY = {"none": "No printed words were found next to this box.",
             "form": "No printed words were found next to this box, so the name comes from the form program.",
             "number": "The name is only a number or a code.",
             "same": "Another box on this page has the same name, so readers can’t tell them apart."}


def _field_rows(result, review):
    """The Review Form Boxes rows: doubtful boxes first, then the rest, with the reviewer's names and approvals."""
    named = review.get("field_labels") or {}
    checked = set(review.get("fields_checked") or [])
    rows = []
    for b in ((result or {}).get("form_fields") or {}).get("boxes") or []:
        r = dict(b, kind_words=FIELD_KINDS.get(b["kind"], "Box"), why=FIELD_WHY.get(b.get("flag") or "", ""))
        r["name"] = named.get(b["key"]) or b["label"]
        r["renamed"] = bool(named.get(b["key"]))
        r["approved"] = b["key"] in checked
        r["settled"] = not b.get("flag") or r["approved"]
        rows.append(r)
    doubtful = [r for r in rows if r.get("flag")]
    return doubtful, [r for r in rows if not r.get("flag")]


@app.get("/jobs/{job_id}/fields", response_class=HTMLResponse)
def fields_page(request: Request, job_id: str, done: str = "", approved: int = 0):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    doubtful, others = _field_rows(result, review)
    return page(request, "fields.html", title=f"Review Form Boxes: {job['original_name']}", job=job,
                doubtful=doubtful, others=others, left=sum(1 for r in doubtful if not r["settled"]),
                first_left=next((j for j, r in enumerate(doubtful) if not r["settled"]), None),
                approvable=len(_approve_fields_plan(result, review)[0]),
                notice={"approved_all": _approved_all_notice("name", approved), "saved": "Saved.",
                        "same": "Nothing changed."}.get(done),
                busy=job["status"] in ("queued", "running"))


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
        clip = pymupdf.Rect(r.x0 - 260, r.y0 - 30, r.x1 + 60, r.y1 + 16) & pg.rect
        pg.draw_rect(r + (-2, -2, 2, 2), color=(0.8, 0, 0), width=2)
        png = pg.get_pixmap(dpi=110, clip=clip, annots=False).tobytes("png")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=600"})


@app.post("/jobs/{job_id}/fields")
async def fields_save(request: Request, job_id: str):
    """Saves every box's name and approval at once; a changed name rebuilds the document."""
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then check the boxes again.")
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    before = json.loads(json.dumps(review))
    # every button saves the whole page first; "approve:3" and "undo:3" are for one box
    action, _, item = str(form.get("action", "")).partition(":")
    boxes = {b["key"]: b for b in ((result or {}).get("form_fields") or {}).get("boxes") or []}
    named = dict(review.get("field_labels") or {})
    checked = set(review.get("fields_checked") or [])
    for j in range(int(form.get("count", 0) or 0)):
        key = str(form.get(f"key_{j}", ""))
        if key not in boxes:
            continue
        name = " ".join(str(form.get(f"name_{j}", "")).split())[:120]
        built = boxes[key]["label"]
        if not name or name == built:
            # empty or unchanged: the box keeps the name it has in the built files (a reviewer's earlier name
            # stays, since the built name already is that name)
            if not name:
                named.pop(key, None)
        else:
            named[key] = name
        if (named.get(key) or built) != (before.get("field_labels") or {}).get(key, built):
            checked.add(key)                             # a name the reviewer types is one they approve
        if item == str(j):
            (checked.add if action == "approve" else checked.discard)(key)
    review["field_labels"] = named
    review["fields_checked"] = sorted(checked)
    jobs.save_review(job_id, review)
    changed = jobs.review_changes(before, review)
    if changed:
        jobs.log_change(job_id, "review", by=who(request), changes=changed)
    if jobs.fields_pending(result, review):
        _settle(job, result, review, left=True)
        if action == "approve_all":
            return RedirectResponse(f"/jobs/{job_id}/fields/approve-all", status_code=303)
        if item.isdigit():
            return RedirectResponse(f"/jobs/{job_id}/fields#box-{item}", status_code=303)
        return RedirectResponse(f"/jobs/{job_id}/fields?done={'saved' if changed else 'same'}", status_code=303)
    return RedirectResponse(f"/jobs/{job_id}?msg={_settle(job, result, review)}", status_code=303)


@app.get("/jobs/{job_id}/review/approve-all", response_class=HTMLResponse)
def approve_all_confirm(request: Request, job_id: str):
    job = get_job(request, job_id)
    if not jobs.load_result(job):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    will, skip = _approve_all_plan(review)
    kinds = {"icon": " (inline icon)", "equation": " (equation)"}
    for s in skip:
        s.update(anchor=f"image-{s['i']}", label=f"Image {s['i'] + 1}{kinds.get(s['kind'], '')}")
    n_ai = sum(1 for w in will if w["ai"])
    detail = f" of {len(review['alts'])} with the alt text {'it has' if len(will) == 1 else 'they have'} now"
    if n_ai:
        detail += f", including {n_ai} AI draft{'' if n_ai == 1 else 's'} no one has edited"
    return page(request, "approve_all.html", title=f"Approve All Images? {job['original_name']}", job=job,
                what="image", back="review", will=will, skip=skip, detail=detail,
                warnings=["AI can misread small text, numbers, and codes, so check images that contain them.",
                          "You’re responsible for the descriptions. You can change them later."],
                skip_why="These still need alt text. Write it, or mark them decorative.",
                busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/review/approve-all")
def approve_all_do(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    will, skip = _approve_all_plan(review)
    for w in will:
        v = review["alts"][w["key"]]
        v["approved"] = True
        if v.get("source") in ("ai-draft", "icon-text", "divider", "missing", "remembered", ""):
            v["source"] = "reviewer"
    jobs.save_review(job_id, review)
    if will:
        jobs.log_change(job_id, "review", by=who(request),
                        changes=[f"Approve all: image {w['i'] + 1} approved" for w in will])
    if job["status"] not in ("queued", "running"):        # a running rebuild sets the status when it finishes
        left = _review_left(jobs.review_status(job, result, review), review)
        _settle(job, result, review, left=bool(left))
        if left:
            return RedirectResponse(f"/jobs/{job_id}/review?done=approved_all&approved={len(will)}", status_code=303)
    q = f"approved={len(will)}&missing={len(skip)}"
    return RedirectResponse(f"/jobs/{job_id}?msg=approved_all&{q}", status_code=303)


def _approve_fields_plan(result, review):
    """Which doubtful form box names "Approve all" would approve: only names a person wrote for the form. A box
    with no printed words, a bare number, or the same name as another box needs a better name from the reviewer."""
    left = [r for r in _field_rows(result, review)[0] if not r["settled"]]
    ok = lambda r: r.get("flag") == "form" and (r["name"] or "").strip()
    return [r for r in left if ok(r)], [r for r in left if not ok(r)]


@app.get("/jobs/{job_id}/fields/approve-all", response_class=HTMLResponse)
def approve_fields_confirm(request: Request, job_id: str):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    will, skip = _approve_fields_plan(result, review)
    at = {r["key"]: j for j, r in enumerate(_field_rows(result, review)[0])}
    skip = [{"anchor": f"box-{at[r['key']]}", "label": f"{r['kind_words']} on page {r['page']}: “{r['name']}”"} for r in skip]
    return page(request, "approve_all.html", title=f"Approve All Form Box Names? {job['original_name']}", job=job,
                what="form box name", back="fields", will=will, skip=skip, detail="",
                warnings=["These names come from the form program, so check that each one says what goes in its box.",
                          "You can change them later."],
                skip_why="These need a better name. If a name is right as it is, approve it on its own.",
                busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/fields/approve-all")
def approve_fields_do(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    will, _ = _approve_fields_plan(result, review)
    review["fields_checked"] = sorted(set(review.get("fields_checked") or []) | {r["key"] for r in will})
    jobs.save_review(job_id, review)
    if will:
        jobs.log_change(job_id, "review", by=who(request),
                        changes=[f"Approve all: form box {r['key']} name approved" for r in will])
    if job["status"] not in ("queued", "running"):       # a running rebuild sets the status when it finishes
        left = bool(jobs.fields_pending(result, review))
        msg = _settle(job, result, review, left=left)
        if not left:
            return RedirectResponse(f"/jobs/{job_id}?msg={msg}", status_code=303)
    return RedirectResponse(f"/jobs/{job_id}/fields?done=approved_all&approved={len(will)}", status_code=303)


def _to_approve(groups, unmatched):
    """The Review Formulas rows with an Approve button: under Worth a Look, and those left as printed. One the
    reviewer already decided on (left as text, or waiting for a rebuild) needs no approval."""
    return [f for f in _flagged(groups) if f["state"] != "text"] + \
        [u for u in unmatched if not u["approved"] and not u.get("kept") and not u["pending"]]


@app.get("/jobs/{job_id}/formulas/approve-all", response_class=HTMLResponse)
def approve_formulas_confirm(request: Request, job_id: str):
    job = get_job(request, job_id)
    if not jobs.load_result(job):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    groups, unmatched = _formula_rows(jobs.load_math(job), jobs.load_review(job_id))
    will = _to_approve(groups, unmatched)
    printed = sum(1 for f in will if "ids" not in f)
    suggested = sum(1 for f in will if f.get("suggested"))
    warnings = ["The tool couldn’t fully compare these with the page, so check them first.", "You can change them later."]
    if suggested:
        warnings.insert(1, f"{suggested} {'has' if suggested == 1 else 'have'} a suggested fix. Approving keeps what the tool read.")
    return page(request, "approve_all.html", title=f"Approve All Formulas? {job['original_name']}", job=job,
                what="formula", back="formulas", will=will, skip=[], warnings=warnings,
                detail=f", including {printed} that stay{'s' if printed == 1 else ''} as printed" if printed else "",
                busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/formulas/approve-all")
def approve_formulas_do(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(request, job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then check the formulas again.")
    review = jobs.load_review(job_id)
    will = _to_approve(*_formula_rows(jobs.load_math(job), review))
    ids, printed = {i for f in will for i in f.get("ids", [])}, {f["id"] for f in will if "ids" not in f}
    review["math_checked"] = sorted(set(review.get("math_checked") or []) | ids)
    review["math_text_ok"] = sorted(set(review.get("math_text_ok") or []) | printed)
    jobs.save_review(job_id, review)
    if will:
        jobs.log_change(job_id, "review", by=who(request),
                        changes=[f"Approve all: formula {i} approved" for i in sorted(ids)]
                        + [f"Approve all: formula {i} approved as printed" for i in sorted(printed)])
    return RedirectResponse(f"/jobs/{job_id}?msg={_settle(job, jobs.load_result(job), review)}", status_code=303)


@app.get("/jobs/{job_id}/images/{fn}")
def image(request: Request, job_id: str, fn: str):
    job = get_job(request, job_id)
    if fn not in set(_image_index(job).values()):
        raise HTTPException(404)
    return FileResponse(os.path.join(jobs.run_dir(job_id, job["run_no"]), "images", fn), media_type="image/png")


# ---------------------------------------------------------------- report, AI log, downloads
def _report_context(job, result) -> dict:
    """What the accessibility report shows, on its page and in its downloadable copy."""
    return {"result": result, "status": jobs.review_status(job, result, jobs.load_review(job["id"])),
            "notes_with": lambda words: [n for n in result.get("notes") or [] if words in n]}


@app.get("/jobs/{job_id}/report", response_class=HTMLResponse)
def report_page(request: Request, job_id: str):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    jobs.mark_seen(job, "report")
    review = jobs.load_review(job_id)
    if job["status"] == "review" and jobs.review_status(job, result, review)["complete"]:
        db.update(job_id, status="ready")                 # reading the report was the last step
        job = db.get(job_id)
    return page(request, "report.html", title=f"Accessibility Report: {job['original_name']}", job=job,
                **_report_context(job, result))


def _ai_runs(job) -> list:
    """Each run's AI request log, as (run number, log)."""
    runs = []
    for n in range(1, job["run_no"] + 1):
        p = os.path.join(jobs.run_dir(job["id"], n), f"{job['short_name']}_ai_log.json")
        if os.path.exists(p):
            with open(p) as f:
                runs.append((n, json.load(f)))
    return runs


@app.get("/jobs/{job_id}/ai-log", response_class=HTMLResponse)
def ai_log_page(request: Request, job_id: str):
    job = get_job(request, job_id)
    runs = _ai_runs(job)
    return page(request, "ai_log.html", title=f"AI Use: {job['original_name']}", job=job, runs=runs)


@app.get("/jobs/{job_id}/download", response_class=HTMLResponse)
def download_page(request: Request, job_id: str):
    job = get_job(request, job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    return page(request, "download.html", title=f"Download: {job['original_name']}", job=job, result=result,
                delete_on=jobs.delete_on(job), locked=job["status"] != "ready", notice=bool(jobs.load_review(job_id).get("fair_use_notice")),
                outputs=jobs.outputs(job), status=jobs.review_status(job, result, jobs.load_review(job_id)))


DOWNLOAD_NAMES = {"html": "{n} - accessible.html", "pdf": "{n} - accessible.pdf"}
MEDIA = {"html": "text/html", "pdf": "application/pdf"}


def _record_file(template: str, filename: str, job: dict, **ctx) -> Response:
    """A record to keep with the downloads (change log, AI use log) as one self-contained, accessible HTML file.
    The server's copy is deleted with the document, so this is the faculty member's own copy."""
    body = templates.get_template(template).render(job=job, delete_on=jobs.delete_on(job), now=time.time(), **ctx)
    name = f"{os.path.splitext(job['original_name'])[0]} - {filename}.html"
    return Response(body, media_type="text/html", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/jobs/{job_id}/files/changelog")
def download_change_log(request: Request, job_id: str):
    job = get_job(request, job_id)
    return _record_file("changelog_file.html", "change log", job, heading="Change Log",
                        entries=jobs.read_changes(job_id), rules=_change_rules())


@app.get("/jobs/{job_id}/files/ai-log")
def download_ai_log(request: Request, job_id: str):
    job = get_job(request, job_id)
    return _record_file("ai_log_file.html", "AI use log", job, heading="AI Use Log", runs=_ai_runs(job))


@app.get("/jobs/{job_id}/files/{label}")
def download_file(request: Request, job_id: str, label: str):
    job = get_job(request, job_id)
    out = jobs.outputs(job)
    if label not in out:
        raise HTTPException(404, "That file isn’t available for this document.")
    if label in ("html", "pdf"):                          # the students' files are locked until every step is done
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
    return page(request, "about.html", title="About and Privacy", **ai_context())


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
                ai_available=ai_settings.available(), test=test,
                math={"on": math_settings.switched_on(), "installed": math_settings.installed(),
                      "arxiv": math_settings.arxiv_on(), "free": math_settings.free_on(),
                      "models": math_settings.models_installed(),
                      "program": math_settings.program()})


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
def math_settings_save(request: Request, csrf: str = Form(""), math_marker: str = Form(""),
                       math_arxiv: str = Form(""), math_free: str = Form("")):
    require_ai_admin(request)
    check_csrf(request, csrf)
    math_settings.save(math_marker == "on", math_arxiv == "on", math_free == "on")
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
        u, why = users.authenticate(username, password, request.client.host if request.client else "")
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
    return page(request, "admin.html", title="Admin: Accounts and Usage", accounts=users.all_users(), queue=q,
                errors=[], form={}, new_password=None, contact_email=contact.address(), problem_log=problems.logged())


@app.post("/admin/contact")
def admin_contact(request: Request, contact_email: str = Form(""), csrf: str = Form("")):
    """The address the "Email the Administrator" links write to; empty takes the links away."""
    check_csrf(request, csrf)
    require_admin(request)
    email = contact_email.strip()
    if email and not users.valid_email(email.lower()):
        return page(request, "admin.html", status_code=400, title="Admin (Errors): Accounts and Usage", accounts=users.all_users(),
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
    return page(request, "admin.html", status_code=status, title="Admin: Accounts and Usage" + (" (Error)" if errors else ""),
                accounts=users.all_users(), queue=db.queue_summary(), errors=errors,
                form={} if created else {"username": username, "display_name": display_name, "email": email,
                                         "is_admin": is_admin},
                created=created, new_password=pw, contact_email=contact.address(), problem_log=problems.logged())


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
        return RedirectResponse("/admin?msg=account_removed", status_code=303)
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
