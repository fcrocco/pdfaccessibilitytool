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
import secrets
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import ai_settings, db, jobs, worker
from .config import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
HERE = os.path.dirname(os.path.abspath(__file__))
ALT_MAX = 120

MESSAGES = {
    "uploaded": "Your PDF was uploaded and is waiting in line to be remediated.",
    "saved": "Your review was saved.",
    "rebuilding": "Your review was saved. The document is being rebuilt with your changes; this page updates when it is done.",
    "retry": "The document was put back in line.",
    "deleted": "The document and all its files were deleted.",
    "ai_saved": "AI settings saved. New uploads will use them.",
    "folder_saved": "Folder saved.",
    "rebuilding_notice": "Saved. The document is being rebuilt with your change to the cover page; this page updates when it is done.",
    "confirmed": "Your confirmation was saved. It applies to this version of the files only.",
    "approved_all": "Approved {approved} image(s).{missing_note}",
}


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
templates.env.filters["lower_first"] = lambda t: t[:1].lower() + t[1:] if t else t
templates.env.filters["capitalize_first"] = lambda t: t[:1].upper() + t[1:] if t else t
templates.env.globals["STATUS_LABELS"] = db.STATUS_LABELS
templates.env.globals["settings"] = settings


# ---------------------------------------------------------------- security: sign-in and form tokens
@app.middleware("http")
async def security(request: Request, call_next):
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
    token = request.cookies.get("csrf") or secrets.token_urlsafe(24)
    request.state.csrf = token
    response = await call_next(request)
    if "csrf" not in request.cookies:
        response.set_cookie("csrf", token, httponly=True, samesite="strict")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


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
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def get_job(job_id):
    try:
        jobs.job_dir(job_id)
    except ValueError:
        raise HTTPException(404, "No such document.")
    job = db.get(job_id)
    if not job:
        raise HTTPException(404, "No such document. It may have been deleted.")
    return job


def ai_available() -> bool:
    return ai_settings.available()


# ---------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    describe_config = ai_settings.describe
    return page(request, "upload.html", title="Upload a PDF", ai_available=ai_available(),
                ai=describe_config(), recent=db.all_jobs(5), errors=[], folders=db.courses()[0])


@app.post("/upload")
async def upload(request: Request, file: UploadFile = File(None), ai_allowed: str = Form(""),
                 folder: str = Form(""), notice: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    errors = []
    data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1) if file and file.filename else b""
    if not data:
        errors.append(("file", "Choose a PDF file to upload."))
    elif len(data) > settings.max_upload_mb * 1024 * 1024:
        errors.append(("file", f"That file is larger than the {settings.max_upload_mb} MB limit."))
    elif not data[:1024].lstrip().startswith(b"%PDF"):
        errors.append(("file", "That file isn't a PDF. Choose a file that ends in .pdf."))
    if errors:
        describe_config = ai_settings.describe
        return page(request, "upload.html", status_code=400, title="Upload a PDF (error)",
                    ai_available=ai_available(), ai=describe_config(), recent=db.all_jobs(5), errors=errors, folders=db.courses()[0],
                    form={"folder": folder, "ai_allowed": ai_allowed, "notice": notice})
    job_id = uuid.uuid4().hex
    os.makedirs(jobs.job_dir(job_id))
    with open(jobs.source_path(job_id), "wb") as f:
        f.write(data)
    name = os.path.basename(file.filename)
    use_ai = bool(ai_allowed) and ai_available()
    db.create(job_id, name, jobs.short_name(name), use_ai, "", " ".join(folder.split())[:100])
    if notice:
        review = jobs.load_review(job_id)
        review["fair_use_notice"] = True
        jobs.save_review(job_id, review)
    jobs.log_change(job_id, "uploaded", file=name, ai_allowed=use_ai, cover_page=bool(notice))
    return RedirectResponse(f"/jobs/{job_id}?msg=uploaded", status_code=303)


@app.get("/jobs", response_class=HTMLResponse)
def job_list(request: Request, folder: str = "", course: str = ""):
    # "Folder" is stored in the jobs table's course column (the field's earlier name); ?course= still works
    folder_list, no_folder = db.courses()
    selected = (folder or course).strip()
    label = ("No folder" if selected == db.NO_COURSE else selected) if selected else ""
    return page(request, "jobs.html", title=f"All documents{': ' + label if label else ''}",
                jobs=db.all_jobs(course=selected or None), folders=folder_list, no_folder=no_folder,
                selected=selected, selected_label=label, NO_FOLDER=db.NO_COURSE)


@app.post("/jobs/{job_id}/folder")
def set_folder(request: Request, job_id: str, folder: str = Form(""), csrf: str = Form("")):
    check_csrf(request, csrf)
    get_job(job_id)
    db.update(job_id, course=" ".join(folder.split())[:100])
    return RedirectResponse(f"/jobs/{job_id}?msg=folder_saved", status_code=303)


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: str):
    job = get_job(job_id)
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    status = jobs.review_status(job, result, review) if result else None
    return page(request, "job.html", title=job["original_name"], job=job, result=result, status=status,
                folders=db.courses()[0], notice=bool(review.get("fair_use_notice")), delete_on=jobs.delete_on(job),
                position=db.queue_position(job_id) if job["status"] == "queued" else None,
                outputs=jobs.outputs(job))


@app.get("/jobs/{job_id}/status.json")
def job_status(job_id: str):
    job = get_job(job_id)
    return JSONResponse({"status": job["status"], "label": db.STATUS_LABELS.get(job["status"], job["status"]),
                         "position": db.queue_position(job_id) if job["status"] == "queued" else None,
                         "run_no": job["run_no"]})


@app.post("/jobs/{job_id}/notice")
def set_notice(request: Request, job_id: str, notice: str = Form(""), csrf: str = Form("")):
    """Add or remove the optional fair use cover page; the document is rebuilt with or without it."""
    check_csrf(request, csrf)
    job = get_job(job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then try again.")
    review = jobs.load_review(job_id)
    if bool(review.get("fair_use_notice")) == bool(notice):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review["fair_use_notice"] = bool(notice)
    jobs.save_review(job_id, review)
    jobs.log_change(job_id, "review", by="reviewer",
                    changes=["Fair use cover page added" if notice else "Fair use cover page removed"])
    if job["run_no"] and jobs.inputs_hash(review) != job["inputs_hash"]:
        db.update(job_id, status="queued")
    return RedirectResponse(f"/jobs/{job_id}?msg=rebuilding_notice", status_code=303)


@app.get("/jobs/{job_id}/changes", response_class=HTMLResponse)
def change_log(request: Request, job_id: str):
    job = get_job(job_id)
    return page(request, "changes.html", title=f"Change log: {job['original_name']}", job=job,
                entries=jobs.read_changes(job_id), delete_on=jobs.delete_on(job))


@app.post("/jobs/{job_id}/retry")
def retry(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(job_id)
    if job["status"] == "failed":
        db.update(job_id, status="queued", error="")
    return RedirectResponse(f"/jobs/{job_id}?msg=retry", status_code=303)


@app.post("/jobs/{job_id}/delete")
def delete(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(job_id)
    if job["status"] == "running":
        raise HTTPException(409, "This document is being processed right now. Try again when it finishes.")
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
        return "Review alt text and proofread the scanned text" if status["alts_total"] else "Proofread the scanned text"
    return "Review alt text"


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


@app.get("/jobs/{job_id}/review", response_class=HTMLResponse)
def review_page(request: Request, job_id: str):
    job = get_job(job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    status = jobs.review_status(job, result, review)
    return page(request, "review.html", title=f"{_review_label(status)}: {job['original_name']}", job=job,
                result=result, review=review, items=_review_items(job, result, review),
                suspects=result.get("ocr_suspects") or [], status=status,
                auto_fixes=_auto_corrections(result, review),
                errors=[], alt_max=ALT_MAX, busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/review")
async def review_save(request: Request, job_id: str):
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    job = get_job(job_id)
    if job["status"] in ("queued", "running"):
        raise HTTPException(409, "This document is being rebuilt. Wait until it finishes, then review it again.")
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    before = json.loads(json.dumps(review))
    errors = []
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
        approved = bool(form.get(f"approved_{i}"))
        if approved and not v["decorative"] and not v["alt"]:
            errors.append((f"alt_{i}", f"Image {i + 1}: write alt text or mark it decorative before approving it."))
            approved = False
        if approved and v.get("source") in ("ai-draft", "missing", ""):
            v["source"] = "reviewer"
        v["approved"] = approved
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
    # automatic look-alike corrections the reviewer undid ("keep as OCR read")
    keep = {}
    for j in range(int(form.get("auto_count", 0) or 0)):
        b, a = str(form.get(f"auto_before_{j}", "")), str(form.get(f"auto_after_{j}", ""))
        if b and form.get(f"auto_undo_{j}"):
            keep[b] = a
    review["keep_as_read"] = keep
    review["ocr_reviewed"] = bool(form.get("ocr_reviewed"))
    jobs.save_review(job_id, review)
    changed = jobs.review_changes(before, review)
    if changed:
        jobs.log_change(job_id, "review", by="reviewer", changes=changed)
    if errors:
        status = jobs.review_status(job, result, review)
        return page(request, "review.html", status_code=400,
                    title=f"{_review_label(status)} (errors): {job['original_name']}",
                    job=job, result=result, review=review, items=_review_items(job, result, review),
                    suspects=result.get("ocr_suspects") or [], status=status,
                auto_fixes=_auto_corrections(result, review),
                    errors=errors, alt_max=ALT_MAX, busy=False)
    approve_all = form.get("action") == "approve_all"
    if jobs.inputs_hash(review) != job["inputs_hash"]:
        db.update(job_id, status="queued")
        if approve_all:
            return RedirectResponse(f"/jobs/{job_id}/review/approve-all", status_code=303)
        return RedirectResponse(f"/jobs/{job_id}?msg=rebuilding", status_code=303)
    st = jobs.review_status(job, result, review)
    db.update(job_id, status="ready" if st["complete"] else "review")
    if approve_all:
        return RedirectResponse(f"/jobs/{job_id}/review/approve-all", status_code=303)
    return RedirectResponse(f"/jobs/{job_id}?msg=saved", status_code=303)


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


@app.get("/jobs/{job_id}/review/approve-all", response_class=HTMLResponse)
def approve_all_confirm(request: Request, job_id: str):
    job = get_job(job_id)
    if not jobs.load_result(job):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    will, skip = _approve_all_plan(review)
    return page(request, "approve_all.html", title=f"Approve all images? {job['original_name']}", job=job,
                will=will, skip=skip, n_ai=sum(1 for w in will if w["ai"]),
                total=len(review["alts"]), busy=job["status"] in ("queued", "running"))


@app.post("/jobs/{job_id}/review/approve-all")
def approve_all_do(request: Request, job_id: str, csrf: str = Form("")):
    check_csrf(request, csrf)
    job = get_job(job_id)
    result = jobs.load_result(job)
    review = jobs.load_review(job_id)
    will, skip = _approve_all_plan(review)
    for w in will:
        v = review["alts"][w["key"]]
        v["approved"] = True
        if v.get("source") in ("ai-draft", "missing", ""):
            v["source"] = "reviewer"
    jobs.save_review(job_id, review)
    if will:
        jobs.log_change(job_id, "review", by="reviewer",
                        changes=[f"Approve all: image {w['i'] + 1} approved" for w in will])
    if job["status"] not in ("queued", "running") and jobs.inputs_hash(review) != job["inputs_hash"]:
        # approving an AI-drafted equation changes the output (its MathML is shown only once approved)
        db.update(job_id, status="queued")
    elif job["status"] not in ("queued", "running"):     # a running rebuild sets the status when it finishes
        st = jobs.review_status(job, result, review)
        db.update(job_id, status="ready" if st["complete"] else "review")
    q = f"approved={len(will)}&missing={len(skip)}"
    return RedirectResponse(f"/jobs/{job_id}?msg=approved_all&{q}", status_code=303)


@app.get("/jobs/{job_id}/images/{fn}")
def image(job_id: str, fn: str):
    job = get_job(job_id)
    if fn not in set(_image_index(job).values()):
        raise HTTPException(404)
    return FileResponse(os.path.join(jobs.run_dir(job_id, job["run_no"]), "images", fn), media_type="image/png")


# ---------------------------------------------------------------- report, AI log, downloads
@app.get("/jobs/{job_id}/report", response_class=HTMLResponse)
def report_page(request: Request, job_id: str):
    job = get_job(job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    from pdfa11y.allowed_changes import itemized
    return page(request, "report.html", title=f"Check report: {job['original_name']}", job=job, result=result,
                allowed_list=itemized(),
                status=jobs.review_status(job, result, jobs.load_review(job_id)))


@app.post("/jobs/{job_id}/report/confirm")
def report_confirm(request: Request, job_id: str, csrf: str = Form(""), confirmed: str = Form("")):
    """A person compared each difference the content check found with the original and confirms the author's
    words are unchanged. Applies to this run only: a rebuild needs a new check."""
    check_csrf(request, csrf)
    job = get_job(job_id)
    result = jobs.load_result(job)
    if not result or job["status"] in ("queued", "running"):
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    review = jobs.load_review(job_id)
    if not jobs.review_status(job, result, review)["allowed_ok"]:
        raise HTTPException(409, "A change outside the list of allowed accessibility changes can't be confirmed.")
    review["differences_confirmed_run"] = job["run_no"] if confirmed else None
    jobs.save_review(job_id, review)
    jobs.log_change(job_id, "review", by="reviewer", changes=[
        f"Content check differences in run {job['run_no']} confirmed as not changing the author's words"
        if confirmed else f"Confirmation of the content check differences in run {job['run_no']} withdrawn"])
    st = jobs.review_status(job, result, review)
    db.update(job_id, status="ready" if st["complete"] else "review")
    return RedirectResponse(f"/jobs/{job_id}/report?msg=confirmed" if confirmed else f"/jobs/{job_id}/report",
                            status_code=303)


@app.get("/jobs/{job_id}/ai-log", response_class=HTMLResponse)
def ai_log_page(request: Request, job_id: str):
    job = get_job(job_id)
    runs = []
    for n in range(1, job["run_no"] + 1):
        p = os.path.join(jobs.run_dir(job_id, n), f"{job['short_name']}_ai_log.json")
        if os.path.exists(p):
            with open(p) as f:
                runs.append((n, json.load(f)))
    return page(request, "ai_log.html", title=f"AI use: {job['original_name']}", job=job, runs=runs)


@app.get("/jobs/{job_id}/download", response_class=HTMLResponse)
def download_page(request: Request, job_id: str):
    job = get_job(job_id)
    result = jobs.load_result(job)
    if not result:
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)
    return page(request, "download.html", title=f"Download: {job['original_name']}", job=job, result=result,
                delete_on=jobs.delete_on(job), notice=bool(jobs.load_review(job_id).get("fair_use_notice")),
                outputs=jobs.outputs(job), status=jobs.review_status(job, result, jobs.load_review(job_id)))


DOWNLOAD_NAMES = {"html": "{n} - accessible.html", "pdf": "{n} - accessible.pdf",
                  "parts_zip": "{n} - split for LMS.zip", "report": "{n} - content check report.html"}
MEDIA = {"html": "text/html", "pdf": "application/pdf", "parts_zip": "application/zip", "report": "text/html"}


@app.get("/jobs/{job_id}/files/{label}")
def download_file(job_id: str, label: str):
    job = get_job(job_id)
    out = jobs.outputs(job)
    if label not in out:
        raise HTTPException(404, "That file isn't available for this document.")
    base = os.path.splitext(job["original_name"])[0]
    return FileResponse(out[label], media_type=MEDIA[label], filename=DOWNLOAD_NAMES[label].format(n=base))


@app.get("/jobs/{job_id}/preview")
def preview(job_id: str):
    """The remediated HTML in the browser, sandboxed so its content can't run scripts in this app."""
    job = get_job(job_id)
    out = jobs.outputs(job)
    if "html" not in out:
        raise HTTPException(404)
    with open(out["html"], "rb") as f:
        body = f.read()
    return Response(body, media_type="text/html", headers={"Content-Security-Policy": "sandbox"})


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    return page(request, "about.html", title="About this tool", ai=ai_settings.describe(), ai_available=ai_available())


# ---------------------------------------------------------------- AI settings
def _settings_page(request, status_code=200, errors=None, form=None, test=None):
    cur = ai_settings.saved() or {}
    using_env = not ai_settings.saved()
    return page(request, "settings.html", status_code=status_code, title="AI settings", errors=errors or [],
                form=form or {"provider": (cur or ai_settings.effective()).get("provider", "none"),
                              "model": cur.get("model", ""), "base_url": cur.get("base_url", "")},
                key_hint=ai_settings.masked_key(cur), using_env=using_env, env_cfg=ai_settings.describe() if using_env else None,
                locked=ai_settings.locked(), allow_ai=settings.allow_ai, ai=ai_settings.describe(),
                ai_available=ai_available(), test=test)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return _settings_page(request)


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    if ai_settings.locked() or not settings.allow_ai:
        raise HTTPException(403, "AI settings are managed by your IT administrator on this server.")
    choice = str(form.get("provider", "none"))
    model = str(form.get("model", "")).strip()
    base_url = str(form.get("base_url", "")).strip().rstrip("/")
    new_key = str(form.get("api_key", "")).strip()
    old = ai_settings.saved() or {}
    keep_key = old.get("api_key", "") if old.get("provider") == choice else ""
    cfg = {"provider": choice if choice in ("none", "anthropic", "openai-compatible") else "none"}
    errors = []
    if cfg["provider"] == "anthropic":
        cfg.update(model=model or "claude-sonnet-5-5", api_key=new_key or keep_key)
        if not cfg["api_key"]:
            errors.append(("api_key", "Enter the API key for Claude. It starts with sk-ant-."))
    elif cfg["provider"] == "openai-compatible":
        cfg.update(model=model, base_url=base_url, api_key=new_key or keep_key)
        if not base_url.startswith(("http://", "https://")):
            errors.append(("base_url", "Enter the model server's address, starting with http:// or https://."))
        if not model:
            errors.append(("model", "Enter the model's name, as the model server lists it."))
    if errors:
        return _settings_page(request, 400, errors, {"provider": cfg["provider"], "model": model, "base_url": base_url})
    ai_settings.save(cfg)
    test = None
    if cfg["provider"] != "none" and form.get("action") == "test":
        test = providers_test()
    if test is None:
        return RedirectResponse("/settings?msg=ai_saved", status_code=303)
    return _settings_page(request, test=test)


def providers_test():
    from pdfa11y.providers import test_provider
    ok, msg = test_provider(ai_settings.provider())
    return {"ok": ok, "message": msg}


@app.get("/healthz")
def healthz():
    return {"ok": True, "time": time.time()}


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.endswith(".json"):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    if not hasattr(request.state, "csrf"):
        request.state.csrf = ""
    detail = "That page doesn't exist." if exc.status_code == 404 and exc.detail == "Not Found" else exc.detail
    return page(request, "error.html", status_code=exc.status_code, title="Something went wrong",
                detail=detail, code=exc.status_code)
