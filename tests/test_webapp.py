"""End-to-end test of the web app with a generated PDF (no copyrighted samples needed)."""
import base64
import importlib
import json
import os
import re
import time
from pathlib import Path

import pytest

from .conftest import make_pdf


@pytest.fixture(scope="module")
def app_env(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    os.environ.update({"DATA_DIR": str(data), "START_WORKERS": "0", "ALT_PROVIDER": "none",
                       "PILOT_USERNAME": "", "PILOT_PASSWORD": "", "AUTH_MODE": "none"})
    import webapp.config
    importlib.reload(webapp.config)
    import webapp.users, webapp.db, webapp.jobs, webapp.worker, webapp.main
    for m in (webapp.users, webapp.db, webapp.jobs, webapp.worker, webapp.main):
        importlib.reload(m)
    from fastapi.testclient import TestClient
    with TestClient(webapp.main.app) as client:
        yield client, webapp, tmp_path_factory.mktemp("pdfs")


def csrf(client):
    r = client.get("/")
    return re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)


def upload(client, path, **extra):
    tok = csrf(client)
    with open(path, "rb") as f:
        return client.post("/upload", data={"csrf": tok, **extra},
                           files={"file": (os.path.basename(path), f, "application/pdf")}, follow_redirects=False)


def test_upload_rejects_non_pdf_and_missing_token(app_env, tmp_path):
    client, *_ = app_env
    bad = tmp_path / "notes.pdf"
    bad.write_text("not a pdf")
    r = upload(client, str(bad))
    assert r.status_code == 400 and "a PDF. Choose a file" in r.text
    r = client.post("/upload", data={"csrf": "wrong"}, files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 400 and "expired" in r.text


def test_full_flow_upload_review_rebuild_download(app_env, tmp_path):
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "handout.pdf"))
    r = upload(client, pdf, folder="TEST 101")
    assert r.status_code == 303
    job_id = r.headers["location"].split("/jobs/")[1].split("?")[0]
    # until the first result, a simple page: what's happening, how they'll know, and where to go next
    s = client.get(f"/jobs/{job_id}/status.json").json()
    waiting = client.get(f"/jobs/{job_id}").text
    assert s["status"] == "queued" and s["detail"] in waiting
    assert "<h1>Your Document Is Being Processed</h1>" in waiting and "handout.pdf" in waiting
    assert 'href="/jobs">Go to' in waiting and "Upload another PDF" in waiting and "Delete" not in waiting
    other = upload(client, make_pdf(str(pdfdir / "second.pdf"))).headers["location"].split("/jobs/")[1]
    n = webapp.db.documents_ahead(job_id)
    assert webapp.db.documents_ahead(other) == n + 1 and "ahead of yours." in client.get(f"/jobs/{other}").text
    webapp.jobs.remove(other); webapp.db.delete(other)

    # run the queued job synchronously (the server does this in a background thread)
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    assert job["status"] == "review", job["error"]
    done = client.get(f"/jobs/{job_id}").text
    assert "Steps to Finish Your Document" in done and "1 image to approve" in done and "Some tests need your review" in done and "Is Being Processed" not in done
    assert "Off for this document" in done and "Accessibility Problems Found and Fixed" not in done      # details: accessibility report
    report = client.get(f"/jobs/{job_id}/report").text
    assert "Accessibility Problems Found and Fixed" in report
    for text in (report, client.get(f"/jobs/{job_id}/files/report").text):
        # four main headings, and every test says how it went in the same words
        assert [re.sub(r"<[^>]+>", "", h) for h in re.findall(r"<h2[ >].*?</h2>", text)] == [
            "Document Integrity Check", "Accessibility Problems Found and Fixed", "Accessibility Test Results",
            "Changes Made"]
        # the check tables share one shape: the item first, its result last
        assert [re.findall(r'<th scope="col">([^<]+)', h) for h in re.findall(r"<thead>.*?</thead>", text)] == [
            ["Check", "Allowed differences", "Result"], ["Problem", "Criterion", "Result"], ["Test", "Criterion", "Result"],
            ["Change", "Criterion", "Number"]]
        assert "<td>WCAG 1.3.1 Info and Relationships (A)</td>" in text
        assert "The tool only made changes that accessibility or copyright rules allow." in text
        assert "To respect copyright, the tool checks that" in text and ">Allowed differences</th>" in text and "<details" not in text.split('id="found-and-fixed"')[0].split('id="content-check"')[1]
        results = re.findall(r"<td>([^<]*(?:<strong>[^<]*</strong>[^<]*)?)</td></tr>", text[text.index("Accessibility Test Results"):text.index('id="changes-made"')])
        assert len(results) > 15 and all(re.match(r"\s*(<strong>Failed:</strong> .|Passed|Not applicable)", r)
                                         for r in results), results
        assert "emediat" not in text and "AI suggested" not in text
    # every change at the end, with the rule behind it; nothing is folded away, and there is no other log
    for text in (report, client.get(f"/jobs/{job_id}/files/report").text):
        made = text.split('id="changes-made"')[1]
        assert "1.3.1 Info and Relationships" in made and "<details" not in text
    for gone in ("changes", "ai-log", "files/changelog", "files/ai-log"):
        assert client.get(f"/jobs/{job_id}/{gone}").status_code == 404
    # the report asks for nothing that isn't a step on the list
    for text in (report, client.get(f"/jobs/{job_id}/files/report").text):
        assert "A manual review of the accessible document is always recommended." in text and "Manual Review" not in text and "Found in This Document" not in text and "spot-check" not in text

    result = webapp.jobs.load_result(job)
    assert result["content_check"]["identical"]
    assert result["ai"]["requests"] == 0 and result["ai"]["provider"] == "none"
    assert not result["axe"].get("violations"), result["axe"]

    page = client.get(f"/jobs/{job_id}/review")
    assert page.status_code == 200 and "Image 1 of 1" in page.text
    key = re.search(r'name="key_0" value="([^"]+)"', page.text).group(1)
    img = re.search(rf'/jobs/{job_id}/images/([0-9a-f]+\.png)', page.text).group(1)
    assert client.get(f"/jobs/{job_id}/images/{img}").headers["content-type"] == "image/png"
    assert client.get(f"/jobs/{job_id}/images/..%2Fsource.pdf").status_code == 404

    # approving with empty alt text is refused, with an error linked to the field
    tok = csrf(client)
    client.post(f"/jobs/{job_id}/report", data={"csrf": tok})
    r = client.post(f"/jobs/{job_id}/review", data={"csrf": tok, "key_0": key, "action": "approve:0"})
    assert r.status_code == 400 and 'href="#alt_0"' in r.text

    # the students' files are locked until every step is done; the preview says it is a draft
    dl = client.get(f"/jobs/{job_id}/download").text
    assert "Not Ready Yet" in dl and "/files/html" not in dl and "/files/pdf" not in dl and "/files/report" in dl
    for label in ("html", "pdf"):
        r = client.get(f"/jobs/{job_id}/files/{label}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/jobs/{job_id}?msg=locked"
    assert "Draft: Not Yet Reviewed" in client.get(f"/jobs/{job_id}/preview").text

    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False,
                    data={"csrf": tok, "key_0": key, "alt_0": "Gray placeholder box", "action": "approve:0"})
    assert r.status_code == 303 and r.headers["location"].endswith("/review?done=approved#image-0")
    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False,
                    data={"csrf": tok, "key_0": key, "alt_0": "Gray placeholder box", "action": "save"})
    assert "rebuilding" in r.headers["location"]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    assert job["status"] == "ready" and job["run_no"] == 2      # the report was read before the review, and found nothing
    todo = client.get(f"/jobs/{job_id}").text
    assert "2 of 3 done" in todo and "Download the web page, the PDF, or both" in todo and webapp.db.get(job_id)["status"] == "ready"
    client.get(f"/jobs/{job_id}/files/pdf")
    todo = client.get(f"/jobs/{job_id}").text
    assert "All done" in todo and "The files changed" not in todo
    seen_file = os.path.join(webapp.jobs.job_dir(job_id), "seen.json")      # as when the download was before this build
    with open(seen_file, "w") as f:
        json.dump({"report": 1, "download": 1}, f)
    todo = client.get(f"/jobs/{job_id}").text
    assert "2 of 3 done" in todo and "The files changed, so download them again" in todo and "the PDF, or both" not in todo
    client.get(f"/jobs/{job_id}/files/html")
    assert "All done" in client.get(f"/jobs/{job_id}").text
    # a rebuild makes new files to download; the report, once read, stays read
    later, result, review = {**job, "run_no": 3}, webapp.jobs.load_result(job), webapp.jobs.load_review(job_id)
    assert webapp.jobs.seen(later) == {"report": False, "download": False, "report_before": True, "download_before": True}
    assert webapp.jobs.review_status(later, result, review)["report_read"]
    result["axe"]["violations"] = [{"help": "x", "impact": "minor", "nodes": 1}]
    assert webapp.jobs.review_status(later, result, review)["report_read"]
    html = open(webapp.jobs.outputs(job)["html"]).read()
    assert 'alt="Gray placeholder box"' in html

    # storage: the stored web copy names its picture once (the review folder's), the earlier run keeps only its
    # AI use record, and the unused screenshot is gone; downloads and preview are the whole page again
    assert "pdfa11y-picture:image/png:" in html and "data:image/png;base64," not in html
    run1 = webapp.jobs.run_dir(job_id, 1)
    assert [os.path.relpath(os.path.join(r, f), run1) for r, _, fs in os.walk(run1) for f in fs] == \
        ["handout_ai_log.json"]
    assert not os.path.exists(os.path.join(webapp.jobs.run_dir(job_id, 2), "handout_html_view.png"))
    full = client.get(f"/jobs/{job_id}/files/html")
    assert "data:image/png;base64," in full.text and "pdfa11y-picture:" not in full.text
    assert full.headers["content-disposition"] == "attachment; filename*=utf-8''handout%20-%20accessible.html"
    assert client.get(f"/jobs/{job_id}/preview").content == full.content

    # approvals alone don't rebuild
    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False,
                    data={"csrf": tok, "key_0": key, "alt_0": "Gray placeholder box", "action": "save"})
    assert "msg=saved" in r.headers["location"] and webapp.db.get(job_id)["run_no"] == 2

    for label, ctype in (("html", "text/html"), ("pdf", "application/pdf"), ("report", "text/html")):
        r = client.get(f"/jobs/{job_id}/files/{label}")
        assert r.status_code == 200 and r.headers["content-type"].startswith(ctype)
    dl = client.get(f"/jobs/{job_id}/download").text
    assert "These files will be deleted on " in dl and "final files" not in dl and "cover page" not in dl and "Accessibility Report" in dl and dl.count(" download>") == 3 and "in the browser" not in dl
    # the report downloads as its own accessible HTML file, with the review's alt text in its list of changes
    r = client.get(f"/jobs/{job_id}/files/report")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["content-disposition"] == "attachment; filename*=UTF-8''handout%20-%20accessibility%20report.html"
    assert '<html lang="en">' in r.text and "Image 1: “Gray placeholder box”" in r.text and "your review" not in r.text
    assert client.get(f"/jobs/{job_id}/preview").headers["content-security-policy"] == "sandbox"
    assert "The tool only made changes that accessibility" in client.get(f"/jobs/{job_id}/report").text

    # the tool's own accessible copy uploaded again is sent back to its document, not read a second time
    out_pdf = webapp.jobs.outputs(job)["pdf"]
    from pdfa11y.render import stamped_source
    from pdfa11y.scan_cache import fingerprint
    assert stamped_source(open(out_pdf, "rb").read()) == (fingerprint(webapp.jobs.source_path(job_id)), True)
    n_jobs = len(webapp.db.all_jobs(job["owner_id"]))
    r = upload(client, out_pdf)
    assert r.headers["location"] == f"/jobs/{job_id}?msg=already_accessible"
    assert "You already made this document accessible" in client.get(r.headers["location"]).text
    # a copy made before the stamp: recognized by its bytes
    import pikepdf
    with pikepdf.open(out_pdf, allow_overwriting_input=True) as p:
        del p.docinfo["/PDFA11ySource"]
        p.save(out_pdf)
    assert stamped_source(open(out_pdf, "rb").read()) == ("", True)
    assert upload(client, out_pdf).headers["location"] == f"/jobs/{job_id}?msg=already_accessible"
    assert len(webapp.db.all_jobs(job["owner_id"])) == n_jobs
    assert webapp.jobs.own_copy_of(job["owner_id"], open(pdf, "rb").read()) is None   # the original is read

    # the same copy after Print or Save as PDF (another PDF maker, no stamp or tags): sent back to its document
    import pymupdf
    printed = str(tmp_path / "printed.pdf")
    with pymupdf.open(out_pdf) as src, pymupdf.open() as out:
        for i in range(len(src)):
            pg = out.new_page(width=src[i].rect.width, height=src[i].rect.height)
            pg.show_pdf_page(pg.rect, src, i)
        out.set_metadata({"producer": "macOS Version 15.2 (Build 24C101) Quartz PDFContext"})
        out.save(printed)
    assert stamped_source(open(printed, "rb").read())[1] is False
    r = upload(client, printed)
    assert r.headers["location"] == f"/jobs/{job_id}?msg=printed_copy"
    assert "is a printed copy of this document’s accessible PDF" in client.get(r.headers["location"]).text
    assert webapp.jobs.printed_copy_of(job["owner_id"], open(pdf, "rb").read()) == (None, False)
    # a printed copy that isn't one of this account's (a colleague's): known by the tool's cover page, not read
    from pdfa11y.allowed_changes import NOTICE_HEADING, fair_use_notice
    cover = str(tmp_path / "cover.pdf")
    with pymupdf.open() as out:
        pg = out.new_page()
        pg.insert_textbox(pymupdf.Rect(72, 72, 540, 700), NOTICE_HEADING + "\n\n" + "\n\n".join(fair_use_notice()),
                          fontsize=10)
        out.new_page().insert_text((72, 100), "Chapter One", fontsize=12)
        out.set_metadata({"producer": "macOS Version 15.2 (Build 24C101) Quartz PDFContext"})
        out.save(cover)
    r = upload(client, cover)
    assert r.status_code == 400 and "is a printed copy (made with Print or Save as PDF)" in r.text
    assert len(webapp.db.all_jobs(job["owner_id"])) == n_jobs

    # delete needs the confirmation box (WCAG 3.3.4), then removes files and record
    r = client.post(f"/jobs/{job_id}/delete", data={"csrf": tok}, follow_redirects=False)
    assert r.status_code == 400 and 'href="#confirm"' in r.text and os.path.exists(webapp.jobs.job_dir(job_id))
    r = client.post(f"/jobs/{job_id}/delete", data={"csrf": tok, "confirm": "1"}, follow_redirects=False)
    assert r.status_code == 303 and not os.path.exists(webapp.jobs.job_dir(job_id))
    assert client.get(f"/jobs/{job_id}").status_code == 404


def test_bad_job_ids_are_404(app_env):
    client, *_ = app_env
    assert client.get("/jobs/../../etc/passwd").status_code == 404
    assert client.get("/jobs/notanid/review").status_code == 404


def test_basic_auth_when_configured(app_env, monkeypatch):
    client, webapp, _ = app_env
    monkeypatch.setattr(webapp.config.settings, "username", "team")
    monkeypatch.setattr(webapp.config.settings, "password", "s3cret")
    assert client.get("/").status_code == 401
    assert client.get("/healthz").status_code == 200
    ok = base64.b64encode(b"team:s3cret").decode()
    assert client.get("/", headers={"Authorization": f"Basic {ok}"}).status_code == 200


def test_retention_cleanup(app_env):
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "old.pdf"))
    job_id = upload(client, pdf).headers["location"].split("/jobs/")[1].split("?")[0]
    webapp.db.update(job_id, status="review")
    with webapp.db.connect() as con:
        con.execute("UPDATE jobs SET created_at=0 WHERE id=?", (job_id,))
    assert webapp.worker.cleanup_old() >= 1
    assert webapp.db.get(job_id) is None and not os.path.exists(webapp.jobs.job_dir(job_id))


def test_ai_toggle_and_settings_page(app_env, monkeypatch, tmp_path):
    client, webapp, pdfdir = app_env
    import webapp.ai_settings as ais
    # AI turned off by IT: the switch is shown but disabled, with a link to AI settings
    monkeypatch.setattr(webapp.main.settings, "allow_ai", False)
    home = client.get("/").text
    assert 'role="switch"' in home and "disabled" in home.split('id="ai_allowed"')[1].split(">")[0]
    assert 'href="/settings"' in home and "Your name" not in home
    monkeypatch.setattr(webapp.main.settings, "allow_ai", True)
    tok = csrf(client)
    # validation errors
    r = client.post("/settings", data={"csrf": tok, "provider": "openai-compatible", "base_url": "nope"})
    assert r.status_code == 400 and 'href="#base_url"' in r.text and 'href="#model"' in r.text
    r = client.post("/settings", data={"csrf": tok, "provider": "online"})
    assert r.status_code == 400 and all(f'href="#{f}"' in r.text for f in ("base_url", "model", "api_key"))
    r = client.post("/settings", data={"csrf": tok, "provider": "anthropic"})     # old form value: now "online"
    assert r.status_code == 400 and 'href="#api_key"' in r.text
    # any online API that accepts OpenAI-style requests, not only Claude
    r = client.post("/settings", follow_redirects=False, data={"csrf": tok, "provider": "online",
                    "base_url": "https://openrouter.ai/api/v1/", "model": "some/vision-model", "api_key": "or-key-5678"})
    assert r.status_code == 303
    assert ais.saved() == {"provider": "openai-compatible", "where": "online", "base_url": "https://openrouter.ai/api/v1",
                           "model": "some/vision-model", "api_key": "or-key-5678"}
    assert ais.describe()["label"] == "an online AI service (openrouter.ai)"
    assert ais.env_for_jobs()["ALT_WHERE"] == "online"
    page = client.get("/settings").text
    assert 'id="p-online" name="provider" value="online" checked' in page
    assert "Claude" not in page
    home = client.get("/").text                 # an outside service: the page says so, and makes no privacy promise
    assert "sent to an outside company: an online AI service (openrouter.ai)" in home and "our own system" not in home
    # save a self-hosted provider
    r = client.post("/settings", follow_redirects=False, data={"csrf": tok, "provider": "openai-compatible",
                    "base_url": "http://127.0.0.1:9/v1", "model": "vision-test", "api_key": "secret-key-1234"})
    assert r.status_code == 303
    assert oct(os.stat(ais._path()).st_mode & 0o777) == "0o600"
    page = client.get("/settings").text
    assert "secret-key-1234" not in page and "•••• 1234" in page
    home = client.get("/").text
    assert "disabled" not in home.split('id="ai_allowed"')[1].split(">")[0]
    assert "AI suggests picture descriptions and helps read formulas. It doesn’t change your words. It runs on our own system" in home
    assert "Your files are deleted after 30 days, so download your finished copies before then." in home
    models = tmp_path / "layout"                # scanned files are mentioned only where the models for them are installed
    models.mkdir()
    monkeypatch.setenv("LAYOUT_MODEL_DIR", str(models))
    assert "For scanned files" not in client.get("/about").text
    (models / "model.safetensors").touch()
    about = client.get("/about").text           # says what AI does, without the server address
    assert "For scanned files, the tool uses text recognition and small AI models on our own system" in about
    assert "suggests picture descriptions" in about and "It runs on our own system." in about and "127.0.0.1" not in about
    env = ais.env_for_jobs()
    assert env["ALT_PROVIDER"] == "openai-compatible" and env["ALT_API_KEY"] == "secret-key-1234"
    assert ais.saved()["where"] == "local" and 'value="openai-compatible" checked' in page
    assert ais.describe()["label"] == "a self-hosted model"
    # an empty key keeps the saved one
    client.post("/settings", data={"csrf": tok, "provider": "openai-compatible",
                                   "base_url": "http://127.0.0.1:9/v1", "model": "vision-test"})
    assert ais.saved()["api_key"] == "secret-key-1234"
    # test the connection: nothing listens on port 9, so it fails with a readable message
    r = client.post("/settings", data={"csrf": tok, "provider": "openai-compatible", "action": "test",
                                       "base_url": "http://127.0.0.1:9/v1", "model": "vision-test"})
    assert "Test failed." in r.text
    # an upload with the switch on is recorded as AI-allowed
    pdf = make_pdf(str(pdfdir / "ai.pdf"))
    job_id = upload(client, pdf, ai_allowed="1").headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.get(job_id)["ai_allowed"] == 1
    # locked by IT: page refuses changes
    monkeypatch.setenv("AI_SETTINGS_LOCKED", "1")
    assert client.post("/settings", data={"csrf": tok, "provider": "none"}).status_code == 403
    monkeypatch.delenv("AI_SETTINGS_LOCKED")
    # back to no AI
    client.post("/settings", data={"csrf": tok, "provider": "none"})
    assert not ais.available()
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_approve_all_then_save_review(app_env):
    """Approve All saves what was typed and approves it; Save Review, gray until then, ends the step and rebuilds."""
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "approve.pdf"))
    job_id = upload(client, pdf).headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    tok = csrf(client)
    page = client.get(f"/jobs/{job_id}/review").text
    bar = lambda text: text.split('<div class="actions">')[1].split("</form>")[0]
    assert ">Approve All<" in bar(page) and 'data-wait="Approve each item, or choose Approve All, before you save."' in bar(page)
    key = re.search(r'name="key_0" value="([^"]+)"', page).group(1)

    # an image with no alt text is never approved by Approve All
    def post(action, alt=""):
        return client.post(f"/jobs/{job_id}/review", data={"csrf": tok, "key_0": key, "alt_0": alt, "action": action}, follow_redirects=False)
    r = post("approve_all")
    page = r.text
    assert r.status_code == 400 and "write alt text or mark it decorative" in page and "data-elsewhere" in bar(page) and "data-wait" in bar(page)
    v = lambda: webapp.jobs.load_review(job_id)["alts"][key]
    assert v()["approved"] is False
    # Save Review before that (no JavaScript, so the button isn't stopped): keeps what was typed, and stays here
    r = post("save", "Gray box")
    assert r.headers["location"] == f"/jobs/{job_id}/review?done=saved" and v()["alt"] == "Gray box" and not v()["approved"]
    assert "Saved. 1 image still needs your approval." in client.get(r.headers["location"]).text

    r = post("approve_all", "Gray placeholder box")
    assert v()["approved"] and v()["source"] == "reviewer" and v()["alt"] == "Gray placeholder box"
    page = client.get(r.headers["location"]).text
    assert "All approved" in bar(page) and "data-wait" not in page and "to finish this step" in page
    # approved, but not saved: the step isn't done, and nothing is rebuilt. Enter in a text box doesn't finish it either
    assert "Open this step and choose Save Review" in client.get(f"/jobs/{job_id}").text
    assert post("keep", "Gray placeholder box").headers["location"].endswith("/review?done=saved")
    assert webapp.db.get(job_id)["status"] == "review"
    assert post("save", "Gray placeholder box").headers["location"] == f"/jobs/{job_id}?msg=rebuilding"
    # the edit queued a rebuild; when it finishes, the report is the last step
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    assert webapp.db.get(job_id)["status"] == "review"
    page = client.get(f"/jobs/{job_id}/report").text                 # opening it isn't enough: its button ends the step
    assert "Report Reviewed</button>" in page and "Download this report" not in page and webapp.db.get(job_id)["status"] == "review"
    assert client.post(f"/jobs/{job_id}/report", data={"csrf": "x"}).status_code in (400, 403)
    r = client.post(f"/jobs/{job_id}/report", data={"csrf": csrf(client)}, follow_redirects=False)
    assert r.headers["location"] == f"/jobs/{job_id}?msg=report_reviewed" and webapp.db.get(job_id)["status"] == "ready"
    page = client.get(f"/jobs/{job_id}/report").text
    assert "Report Reviewed" not in page and ">Back to the Document</a>" in page
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_folder_filter_and_editing(app_env):
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "course.pdf"))
    ids = []
    for course in ("COM 110", "com  110", "BIO 201", ""):
        ids.append(upload(client, pdf, folder=course).headers["location"].split("/jobs/")[1].split("?")[0])
    names = lambda html: set(re.findall(r'href="/jobs/([0-9a-f]{32})"', html))

    page = client.get("/jobs").text
    assert 'id="folder-filter"' in page and "All folders" in page and "COM 110 (2)" in page and "No folder (" in page
    assert ids[0] in names(page) and ids[3] in names(page)            # all shown by default
    assert names(client.get("/jobs", params={"folder": "com 110"}).text) & set(ids) == {ids[0], ids[1]}
    assert names(client.get("/jobs", params={"folder": "BIO 201"}).text) & set(ids) == {ids[2]}
    assert ids[3] in names(client.get("/jobs", params={"folder": webapp.db.NO_COURSE}).text)
    assert "No documents match" in client.get("/jobs", params={"folder": "ART 999"}).text

    # set the course of a document that had none
    tok = csrf(client)
    r = client.post(f"/jobs/{ids[3]}/folder", data={"csrf": tok, "folder": "  BIO   201 "}, follow_redirects=False)
    assert r.status_code == 303 and webapp.db.get(ids[3])["course"] == "BIO 201"
    assert names(client.get("/jobs", params={"folder": "BIO 201"}).text) & set(ids) == {ids[2], ids[3]}
    # the document's page has the same menu: another folder, no folder, or a new one, which needs a name
    row = webapp.db.get(ids[3])
    for choice, typed, expect, said in (("COM 110", "", "COM 110", "folder_saved"), ("", "", "", "folder_saved"),
                                        (webapp.main.NEW_FOLDER, " BIO  201", "BIO 201", "folder_saved"),
                                        (webapp.main.NEW_FOLDER, " ", "BIO 201", "folder_unnamed")):
        r = client.post(f"/jobs/{ids[3]}/folder", data={"csrf": tok, "folder_choice": choice, "folder": typed}, follow_redirects=False)
        assert webapp.db.get(ids[3])["course"] == expect and f"msg={said}" in r.headers["location"]
    now = webapp.db.get(ids[3])
    assert (now["status"], now["run_no"], now["inputs_hash"]) == (row["status"], row["run_no"], row["inputs_hash"])
    home = client.get("/").text
    assert 'id="folder_choice"' in home and '<option value="BIO 201">' in home and 'name="folder"' in home
    assert "Course" not in home
    # upload into an existing folder from the menu; a typed new name wins; "New folder" with no name = none
    for choice, typed, expect in (("BIO 201", "", "BIO 201"), ("BIO 201", " ART  300 ", "ART 300"),
                                  (webapp.main.NEW_FOLDER, "", "")):
        jid = upload(client, pdf, folder_choice=choice, folder=typed).headers["location"].split("/jobs/")[1].split("?")[0]
        assert webapp.db.get(jid)["course"] == expect
    # Enter in a box can't start the upload: the form's first submit button is a disabled one
    form = home[home.index("data-upload-form"):]
    assert re.search(r"<button[^>]*>", form).group(0) == '<button type="submit" disabled hidden>'
    # after an error, a new folder picked in the menu (Enter finished its name) is still there
    page = client.post("/upload", data={"csrf": tok, "folder_choice": "ART 400", "notice": "1"}).text
    assert 'value="ART 400"' in page and f'<option value="{webapp.main.NEW_FOLDER}" selected>' in page
    # the old link form still filters
    assert names(client.get("/jobs", params={"course": "BIO 201"}).text) & set(ids) == {ids[2], ids[3]}
    for j in ids:
        webapp.jobs.remove(j); webapp.db.delete(j)


def test_each_kind_of_review_is_its_own_step(app_env):
    """A scan with an image: alt text and scanned text are separate steps, each saving only its own answers, and the
    document is rebuilt once, after the last one."""
    client, webapp, pdfdir = app_env
    job_id = upload(client, make_pdf(str(pdfdir / "steps.pdf"))).headers["location"].split("/jobs/")[1].split("?")[0]
    while (j := webapp.db.claim_next()) not in (job_id, None):      # set aside jobs other tests left waiting
        webapp.db.update(j, status="failed")
    webapp.worker.run_job(job_id)
    steps = lambda: re.findall(r'class="todo-name"[^>]*>([^<]+)', client.get(f"/jobs/{job_id}").text)
    assert steps() == ["Review the Accessibility Report", "Review Alt Text", "Download the Accessible Files"]
    job = webapp.db.get(job_id)
    p = Path(webapp.jobs.run_dir(job_id, 1)) / f"{job['short_name']}_result.json"
    p.write_text(json.dumps(json.loads(p.read_text()) | {"kind": "scanned"}))
    assert steps() == ["Review the Accessibility Report", "Review Alt Text", "Review Scanned Text", "Download the Accessible Files"]
    alt, scan = client.get(f"/jobs/{job_id}/review").text, client.get(f"/jobs/{job_id}/scanned").text
    assert "extra_from_0" not in alt and "alt_0" not in scan and "<h1>Review Scanned Text: steps.pdf</h1>" in scan
    assert "Approve All<" in scan and "data-wait" in scan
    tok = csrf(client)
    post = lambda step, action, **form: client.post(f"/jobs/{job_id}/{step}", follow_redirects=False,
                                                    data={"csrf": tok, "action": action, **form}).headers["location"]
    words = {"extra_count": "1", "extra_from_0": "tbe", "extra_to_0": "the"}
    assert post("scanned", "approve_all", **words).endswith("/scanned?done=approved_all")
    assert post("scanned", "save", **words) == f"/jobs/{job_id}?msg=step_saved"      # one more step: no rebuild yet
    assert webapp.db.get(job_id)["status"] == "review" and "1 image to approve" in client.get(f"/jobs/{job_id}").text
    alts = {"key_0": re.search(r'name="key_0" value="([^"]+)"', alt).group(1), "alt_0": "Gray box"}
    assert post("review", "approve:0", **alts).endswith("/review?done=approved#image-0")
    assert webapp.jobs.load_review(job_id)["fixes"] == {"tbe": "the"}          # the other step's answers are kept
    assert post("review", "save", **alts) == f"/jobs/{job_id}?msg=rebuilding" and webapp.db.get(job_id)["status"] == "queued"
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_math_reading_switch_and_formula_page(app_env, monkeypatch, tmp_path):
    from .test_math_reader import READING, make_math_pdf, needs_node
    if needs_node.args[0]:
        pytest.skip("cd tools && npm install")
    client, webapp, pdfdir = app_env
    import webapp.math_settings as ms
    import json as _json
    tok = csrf(client)
    page = client.get("/settings").text
    # formulas are always read when AI is allowed for a document; only the arXiv lookup has a switch, off at first
    assert not ms.arxiv_on() and ms.any_on() and 'id="math_arxiv"' in page and "math_free" not in page
    assert ms.env_for_jobs() == {"MATH_READER": "free", "MATH_ARXIV": "0"}
    r = client.post("/settings/math", data={"csrf": tok, "math_arxiv": "on"}, follow_redirects=False)
    assert r.status_code == 303 and ms.arxiv_on() and ms.env_for_jobs() == {"MATH_READER": "free", "MATH_ARXIV": "1"}
    assert re.search(r'id="math_arxiv"[^>]* checked', client.get("/settings").text)

    # math reading is AI: with only math reading on, the document's AI switch can be turned on, and it says so
    home = client.get("/").text
    assert "disabled" not in home.split('id="ai_allowed"')[1].split(">")[0] and "AI helps read formulas." in home

    points = make_math_pdf(str(pdfdir / "points.pdf"))     # one file, uploaded several times
    # its reading is saved already (as after an arXiv lookup), so nothing goes to the network: the engine runs in its
    # own process, and finds the reading by the PDF's fingerprint
    from pdfa11y import math_reader
    monkeypatch.setenv("MATH_READER_PAGES", "all")
    monkeypatch.setenv("MATH_CACHE_DIR", webapp.jobs.math_cache_dir())
    math_reader.cache_update(math_reader.fingerprint(points, [1]), arxiv={"id": "1234.5678", "pages": READING})

    def run(**extra):
        jid = upload(client, points, **extra).headers["location"].split("/jobs/")[1].split("?")[0]
        while (j := webapp.db.claim_next()) not in (jid, None):      # set aside jobs other tests left waiting
            webapp.db.update(j, status="failed")
        assert j == jid
        webapp.worker.run_job(jid)
        return jid
    # AI switch off for the document: no math reading
    off = run()
    assert not webapp.jobs.load_math(webapp.db.get(off)) and "Review Formulas" not in client.get(f"/jobs/{off}").text
    job_id = run(ai_allowed="1")
    assert "Review Formulas" in client.get(f"/jobs/{job_id}").text
    def by_a_model():
        """The authors' own LaTeX isn't AI's: the run's record is changed as if a model had read the formulas."""
        job = webapp.db.get(job_id)
        path = next(Path(webapp.jobs.run_dir(job_id, job["run_no"])).glob("*_ai_log.json"))
        log = _json.loads(path.read_text())
        log["math_reading"]["counts"]["by_reading"]["granite"] = {"inline_used": 1, "display_used": 0}
        path.write_text(_json.dumps(log))
    assert "AI suggested" not in client.get(f"/jobs/{job_id}/report").text
    by_a_model()
    # the report says what AI suggested, and that a person approved it only once that's true
    said = lambda: re.search(r"AI suggested[^<]*", client.get(f"/jobs/{job_id}/report").text).group(0)
    assert said() == "AI suggested formulas for this document."
    # only the one that needs a person; the one that matches the page is a link away
    fp = client.get(f"/jobs/{job_id}/formulas").text
    assert fp.count('class="review-item formula-item"') == 1 and "wasn’t sure how to read this formula" in fp and "formulas?every=1" in fp
    fp = client.get(f"/jobs/{job_id}/formulas?every=1").text
    assert "Matches the page" in fp and 'name="every" value="1"' in fp
    # one list, the formula the tool couldn't read first, each with its picture and an open LaTeX box
    assert fp.count('class="review-item formula-item"') == fp.count("<textarea") == fp.count("/formula-image/") == 2
    assert "(optional)" in fp.split('id="row-1"')[0] and "(optional)" not in fp.split('id="row-1"')[1]
    assert "<summary" not in fp and "Worth a Look" not in fp and "Needs LaTeX" not in fp
    # nothing has to be answered first: Approve and Approve All are never gray
    assert 'value="approve_all">Approve All' in fp and "data-need" not in fp and "data-answer" not in fp
    rows = lambda page: dict(re.findall(r'name="fid_(\w+)" value="([^"]+)"', page))
    row_of = lambda page, fid: next(k for k, v in rows(page).items() if v == fid)
    def do(action, row, page="", **extra):          # the whole form is sent, as a browser does
        data = {"csrf": tok, "do": f"{action}:{row}" if row else action, "every": "1", **extra}
        data.update({f"fid_{k}": v for k, v in rows(page).items()})
        return client.post(f"/jobs/{job_id}/formulas", follow_redirects=False, data=data)
    i = row_of(fp, "a1.0")
    # approved with no LaTeX, it stays as printed, and Undo takes that back
    assert i == "0" and do("right", i, fp).status_code == 303
    assert webapp.jobs.load_review(job_id)["math_text_ok"] == ["a1.0"] and "Stays as printed" in client.get(f"/jobs/{job_id}/formulas").text
    assert do("undo", i, fp).status_code == 303 and not webapp.jobs.load_review(job_id)["math_text_ok"]
    r = do("right", i, fp, latex_0="\\frac{1")
    assert r.status_code == 400 and "couldn’t read this LaTeX" in r.text and "\\frac{1</textarea>" in r.text
    # Use This Reading fills in the tool's guess, which still needs an approval
    r = do("use", i, fp)
    review = webapp.jobs.load_review(job_id)
    assert r.status_code == 303 and "a1.0" in review["math_edits"] and not review.get("math_checked")
    # the right LaTeX, and the other formula left as text: saved at once, and rebuilt only when the step is finished
    r = do("right", i, fp, latex_0="x_1")
    assert r.status_code == 303 and r.headers["location"].endswith("done=right#row-0")
    review = webapp.jobs.load_review(job_id)
    assert review["math_edits"] == {"a1.0": "x_1"} and review["math_checked"] == ["a1.0"] and webapp.db.get(job_id)["status"] != "queued"
    fp = client.get(r.headers["location"]).text
    assert "Approved. Choose <strong>Save Review</strong>" in fp and "x sub 1" in fp       # the other one matches the page
    used = next(f["id"] for f in webapp.jobs.load_math(webapp.db.get(job_id))["formulas"])
    r = do("text", row_of(fp, used), fp, latex_0="x_1")
    fp = client.get(r.headers["location"]).text
    assert "Choose <strong>Save Review" in fp and "</span> Left as text</span>" in fp and "data-wait" not in fp
    r = do("save", "")
    assert r.status_code == 303 and webapp.db.get(job_id)["status"] == "queued"
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    m = webapp.jobs.load_math(webapp.db.get(job_id))
    assert m["counts"]["used"] == 1 and m["counts"]["kept_as_text"] == 1 and not m.get("error")
    assert [f["id"] for f in m["formulas"]] == ["a1.0"] and any(u.get("kept") and u["id"] == used for u in m["unmatched"])
    changes = [c for e in webapp.jobs.read_changes(job_id) for c in e.get("changes") or []]
    assert any("Formula a1.0: LaTeX changed" in c for c in changes) and f"Formula {used}: left as styled text" in changes
    by_a_model()
    # the approval counts after the rebuild too, and the report has the change
    assert webapp.jobs.formulas_status(m, webapp.jobs.load_review(job_id)) == {"total": 2, "left": 0, "missing": 0}
    assert said() == "AI suggested formulas for this document, and a person approved them."
    made = client.get(f"/jobs/{job_id}/files/report").text.split('id="changes-made"')[1]
    assert "changed to “x_1”" in made and ", left as text</li>" in made
    # an approval can be taken back; other LaTeX is a new answer to approve
    fp = client.get(f"/jobs/{job_id}/formulas?every=1").text
    i = row_of(fp, "a1.0")
    r = do("undo", i, fp, **{f"latex_{i}": "x_1"})
    assert "1 formula needs your review." in client.get(r.headers["location"]).text
    fp = client.get(f"/jobs/{job_id}/formulas?every=1").text
    r = do("approve_all", "", fp, **{f"latex_{i}": "x_{1}"})
    assert r.headers["location"].endswith("&done=approve_all") and webapp.db.get(job_id)["status"] != "queued"
    fp = client.get(r.headers["location"]).text
    assert "Everything is approved. Choose <strong>Save Review</strong>" in fp and "data-wait" not in fp
    assert "/formulas" not in do("save", "", fp).headers["location"]                # as on every step, this finishes it
    review = webapp.jobs.load_review(job_id)
    assert webapp.db.get(job_id)["status"] == "queued" and "formulas" not in (review.get("unsaved") or [])
    webapp.db.update(job_id, status="review")
    assert review["math_edits"] == {"a1.0": "x_{1}"} and review["math_checked"] == ["a1.0"]
    review.update(math_edits={"a1.0": "x_1"}, math_checked=["a1.0"])
    webapp.jobs.save_review(job_id, review)
    # the reading was saved under the PDF's fingerprint: a second upload of the same PDF reuses it,
    # and deleting both documents deletes the saved reading
    cache = list(Path(webapp.jobs.math_cache_dir()).glob("*.json"))
    assert len(cache) == 1
    again = run(ai_allowed="1")
    m2 = webapp.jobs.load_math(webapp.db.get(again))
    assert not m2.get("error") and m2["counts"]["read"] == m["counts"]["read"]
    # a formula the layout check holds (its characters match, its parts sit elsewhere) stays as printed: Approve All
    # never lets the doubtful reading in. A person who compared it can take it, and that reaches the next build
    import json as _j
    job = webapp.db.get(again)
    mpath = next(Path(webapp.jobs.run_dir(job["id"], job["run_no"])).glob("*_math.json"))
    held = {"id": "r1.7", "page": 1, "latex": "x_{t0}", "read_latex": "x_{t0}", "held": True, "layout": True,
            "why": "where its parts sit differs from the page: a raised or lowered part is printed somewhere else",
            "orig_text": "xt0", "speech": "x sub t 0",
            "mathml": '<math xmlns="http://www.w3.org/1998/Math/MathML"><msub><mi>x</mi><mrow><mi>t</mi><mn>0</mn></mrow></msub></math>'}
    mfile = _j.load(open(mpath))
    mfile["unmatched"] = (mfile.get("unmatched") or []) + [held]
    _j.dump(mfile, open(mpath, "w"))
    fp = client.get(f"/jobs/{again}/formulas").text
    row = next(k for k, v in re.findall(r'name="fid_(\w+)" value="([^"]+)"', fp) if v == "r1.7")
    post = lambda action: client.post(f"/jobs/{again}/formulas", follow_redirects=False, data={
        "csrf": tok, "do": f"{action}:{row}", **{f"fid_{k}": v for k, v in re.findall(r'name="fid_(\w+)" value="([^"]+)"', fp)}})
    assert "may be wrong" in fp and ">x_{t0}</textarea>" not in fp
    post("approve_all")
    assert "r1.7" in webapp.jobs.load_review(again)["math_text_ok"] and not webapp.jobs.load_review(again).get("math_edits")
    post("undo"); post("use")
    r = post("right")
    review = webapp.jobs.load_review(again)
    assert "done=right" in r.headers["location"] and review["math_edits"] == {"r1.7": "x_{t0}"} and "r1.7" in review["math_checked"]
    assert webapp.jobs.inputs_hash(webapp.jobs.load_review(again)) != job["inputs_hash"]
    side = webapp.jobs.write_math_sidecar(again, job, webapp.jobs.load_review(again), str(tmp_path))
    assert _j.load(open(side))["edits"] == {"r1.7": "x_{t0}"}
    # the tool's own readers keep no pages: the reviewer's choices still reach a rebuild
    mfile["pages"] = {}
    _j.dump(mfile, open(mpath, "w"))
    assert webapp.jobs.write_math_sidecar(again, job, webapp.jobs.load_review(again), str(tmp_path))
    for jid in (job_id, again):
        assert client.post(f"/jobs/{jid}/delete", data={"csrf": tok, "confirm": "1"}).status_code == 200
        assert cache[0].exists() == (jid == job_id)          # kept while the other copy still uses it
    client.post("/settings/math", data={"csrf": tok})
    assert not ms.arxiv_on() and ms.any_on()


def test_models_used_and_formula_reading(app_env, monkeypatch):
    """AI Settings lists the models set up on this server; formulas are read unless IT turned AI off."""
    client, webapp, pdfdir = app_env
    import webapp.ai_settings as ais
    import webapp.math_settings as ms
    monkeypatch.delenv("MATH_MODEL_GRANITE", raising=False)
    assert "Granite Docling" not in client.get("/settings").text
    monkeypatch.setenv("MATH_MODEL_GRANITE", "/models/granite-docling-258M-mlx")
    ais.save({"provider": "openai-compatible", "where": "local", "base_url": "http://127.0.0.1:9/v1", "model": "gemma4:26b"})
    page = client.get("/settings").text
    assert '<th scope="row">gemma4:26b</th><td>Google</td><td>Writes alt text</td>' in page
    assert '<th scope="row">Granite Docling</th><td>IBM</td>' in page and "All of them run on our own system." in page
    ais.save({"provider": "openai-compatible", "where": "online", "base_url": "https://x.org/v1", "model": "a/gemma-4", "api_key": "k"})
    assert "a/gemma-4 runs at an online AI service." in client.get("/settings").text
    ais.save({"provider": "none"})
    # a server where formula reading was unticked before the switch went away reads them too
    with open(ms._path(), "w") as f:
        f.write('{"arxiv": true, "free": false}')
    assert ms.env_for_jobs() == {"MATH_READER": "free", "MATH_ARXIV": "1"}
    monkeypatch.setattr(ms.settings, "allow_ai", False)
    assert ms.env_for_jobs() == {"MATH_READER": "none", "MATH_ARXIV": "0"} and not webapp.main.ai_available()
    ms.save(False)


def test_check_form_boxes_page(app_env):
    """A form with a box the tool can't name: the files stay drafts until it is named; the name reaches both files."""
    import pymupdf
    import pikepdf
    client, webapp, pdfdir = app_env
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Sign-Up Sheet", fontsize=18)
    p.insert_text((72, 132), "Name:", fontsize=11)
    for i, y in enumerate((120, 300)):
        p.draw_rect(pymupdf.Rect(150, y, 450, y + 16), width=0.6)
        w = pymupdf.Widget()
        w.field_type, w.field_name, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, f"Text{i + 1}", pymupdf.Rect(150, y, 450, y + 16)
        p.add_widget(w)
    path = str(pdfdir / "signup.pdf")
    d.save(path)
    r = upload(client, path)
    job_id = r.headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    assert job["status"] == "review", job["error"]
    jp = client.get(f"/jobs/{job_id}").text
    assert "Review Form Boxes" in jp and "2 names to review" in jp
    assert "Not Ready Yet" in client.get(f"/jobs/{job_id}/download").text
    rep = client.get(f"/jobs/{job_id}/report").text
    client.post(f"/jobs/{job_id}/report", data={"csrf": csrf(client)})
    assert "Fill-in boxes have spoken names" in rep and "<strong>Failed:</strong> 2 form box names need your review in Review Form Boxes." in rep
    assert "The Tab key moves through the fill-in boxes in reading order" in rep

    fp = client.get(f"/jobs/{job_id}/fields").text
    # one list; the box with no printed words comes first, empty, and can't be approved until it has a name
    assert "No printed words were found" in fp.split('id="box-1"')[0] and "Needs a name" in fp and 'name="name_0" value=""' in fp
    assert re.search(r'value="approve:0" data-need="[^"]+" data-wait=', fp) and 'value="approve:1" data-need="Type a name first.">' in fp
    rows = dict(re.findall(r'name="key_(\d+)" value="([^"]+)"', fp))
    doubtful, other = "0", "1"
    img = client.get(f"/jobs/{job_id}/field-image/{rows[doubtful]}.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get(f"/jobs/{job_id}/field-image/nope.png").status_code == 404

    tok = csrf(client)
    post = lambda action, first: client.post(f"/jobs/{job_id}/fields", follow_redirects=False, data={
        "csrf": tok, "count": "2", "key_0": rows["0"], "name_0": first, "key_1": rows["1"], "name_1": "Name", "action": action})
    r = post("approve_all", "")
    assert r.status_code == 400 and "type a name for this box" in r.text and not webapp.jobs.load_review(job_id)["fields_checked"]
    assert post("approve:0", "").status_code == 400
    assert post("save", "Comments").headers["location"].endswith("done=saved")      # typing a name isn't approving it
    assert webapp.jobs.load_review(job_id)["fields_checked"] == []
    assert "approved_all" in post("approve_all", "Comments").headers["location"]
    r = post("save", "Comments")
    assert r.status_code == 303 and "rebuilding" in r.headers["location"]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    assert job["status"] == "ready", job["error"]
    out = webapp.jobs.outputs(job)
    assert 'aria-label="Comments"' in open(out["html"]).read()
    with pikepdf.open(out["pdf"]) as pdf:
        names = sorted(str(a.get("/TU")) for a in pdf.pages[0].Annots if a.get("/Subtype") == "/Widget")
    assert names == ["Comments", "Name"]
    fp = client.get(f"/jobs/{job_id}/fields").text
    assert 'value="Comments"' in fp and "Needs a name" not in fp and fp.count("</span> Approved</span>") == 2
    assert "Page 1: “Comments”" in client.get(f"/jobs/{job_id}/report").text.split("Form Boxes Named in the Review")[1]


def test_form_box_answers(app_env):
    """Which boxes have a name a person can approve: the tool's, unless it found no words or only a number."""
    _, webapp, _ = app_env
    box = lambda key, label, flag: {"key": key, "label": label, "flag": flag, "kind": "text", "page": 1}
    result = {"form_fields": {"boxes": [box("a", "Full name", ""), box("b", "Home phone", "form"), box("c", "4", "number"),
                                        box("d", "Date", "same"), box("e", "Answer box", "none")]}}
    rows = webapp.main._field_rows(result, {"field_labels": {"e": "Notes"}, "fields_checked": ["b"]})
    assert [(r["key"], r["name"], r["approved"]) for r in rows] == [
        ("c", "", False), ("e", "Notes", False), ("a", "Full name", False), ("b", "Home phone", True), ("d", "Date", False)]
    assert len(webapp.jobs.fields_pending(result, {"fields_checked": ["b"]})) == 4


def test_formulas_status(app_env):
    """What the required formula step still needs, and that every state has a way to be done."""
    _, webapp, _ = app_env
    f = lambda i, latex, **k: {"id": i, "latex": latex, "orig_text": latex, "page": 1, **k}
    math = {"formulas": [f("1", "x"), f("2", "y"), f("3", "y")],
            "unmatched": [f("5", "a+b", why="?"), f("6", "b^2", why="?", layout=True), f("7", "c", why="?"),
                          f("8", "*_{Corresponding}", why="?") | {"orig_text": "*Corresponding authors"}]}
    status = lambda **review: webapp.jobs.formulas_status(math, review)
    assert webapp.jobs.formulas_status({}, {}) == {"total": 0, "left": 0, "missing": 0}
    # x and y match the page: nobody is asked about them, or about a lone letter or plain words
    assert status() == {"total": 2, "left": 2, "missing": 2}
    assert status(math_edits={"5": "a-b"}) == {"total": 2, "left": 2, "missing": 1}       # typed, and still to approve
    assert status(math_text_ok=["5"], math_layout_ok=["6"])["left"] == 0 and status(math_checked=["5", "6"])["left"] == 0
    # a person's own LaTeX for one that matched is theirs to approve
    assert status(math_text_ok=["5", "6"], math_edits={"1": "z"}) == {"total": 3, "left": 1, "missing": 0}
    assert status(math_text_ok=["5", "6"], math_edits={"1": "z"}, math_checked=["1"])["left"] == 0
    rows = lambda **k: [(r["ids"], r["box"], r["state"]) for r in webapp.main._formula_rows(math, {}, **k)]
    assert rows() == [(["5"], "", "missing"), (["6"], "", "missing")]
    assert rows(every=True) == [(["5"], "", "missing"), (["6"], "", "missing"), (["1"], "x", "confirmed"), (["2", "3"], "y", "confirmed")]
    # a scan has no characters to compare with, so its formulas still need a person
    math["formulas"] = [f("s1", "x", check=["scanned"])]
    assert status()["left"] == 3


def test_formula_answers_stay_with_their_formula(app_env):
    """A rebuild can number the formulas differently. An answer moves with its formula, or goes; it never lands on another."""
    _, webapp, _ = app_env
    f = lambda i, latex, page=1, **k: {"id": i, "page": page, "latex": latex, "read_latex": latex, "orig_text": latex, **k}
    before = {"formulas": [f("r1.0", "a"), f("r1.1", "b"), f("r1.2", "c")], "unmatched": [f("r2.0", "d", 2, why="?")]}
    review = {"math_edits": {"r2.0": "D"}, "math_checked": ["r1.0", "r1.1", "r1.2", "r2.0", "r9.9"], "math_text_ok": []}
    same = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in review.items() if k != "math_text_ok"}
    same["math_checked"].remove("r9.9")
    kept = dict(same)
    assert not webapp.jobs.carry_formula_answers(kept, before, before) and kept == same
    # another reading (arXiv, "a") took most of them, and what is left is counted again
    after = {"formulas": [f("a1.0", "b"), f("a1.1", "a"), f("r1.0", "c")], "unmatched": [f("r2.0", "e", 2, why="?")]}
    webapp.jobs.carry_formula_answers(review, before, after)
    assert review["math_edits"] == {} and review["math_checked"] == ["a1.0", "a1.1", "r1.0"]
    # an answer for a formula that isn't in the reading is never handed to a rebuild
    from pdfa11y.pipeline import carry_answers
    info = {"edits": {"r1.1": "B", "r2.0": "D"}, "keep_text": ["r1.2"], "layout_ok": ["r1.3"], "answered": {
        "r1.1": {"page": 1, "latex": "b"}, "r2.0": {"page": 2, "latex": "d"}, "r1.2": {"page": 1, "latex": "c"},
        "r1.3": {"page": 1, "latex": "x"}}}
    carry_answers(info, "a", {1: "$b$"})
    assert "moved" not in info                                  # none of them are that reading's
    carry_answers(info, "r", {1: "$b$ $c$ $x$ $x$", 2: "$e$"})
    assert info["edits"] == {"r1.0": "B"} and info["keep_text"] == ["r1.1"] and info["layout_ok"] == ["r1.3"]
    assert info["moved"] == {"r1.1": "r1.0", "r1.2": "r1.1", "r2.0": None}


def test_approve_all_and_save_finish_the_formulas(app_env):
    """However many the tool wasn't sure of: they stay as printed, and nobody has to look at one."""
    client, webapp, pdfdir = app_env
    path = make_pdf(str(pdfdir / "many.pdf"))
    job_id = upload(client, path).headers["location"].split("/jobs/")[1].split("?")[0]
    while (j := webapp.db.claim_next()) not in (job_id, None):
        webapp.db.update(j, status="failed")
    webapp.worker.run_job(job_id)
    job, tok = webapp.db.get(job_id), csrf(client)
    import json as _j
    p = os.path.join(webapp.jobs.run_dir(job_id, job["run_no"]), f"{job['short_name']}_math.json")
    def page(n):
        unread = [{"id": f"r1.{i}", "page": 1, "latex": f"x_{i}", "orig_text": f"x{i}", "why": "?"} for i in range(n)]
        _j.dump({"formulas": [{"id": "r1.999", "page": 1, "latex": "y^2", "orig_text": "y2"}], "unmatched": unread}, open(p, "w"))
        return client.get(f"/jobs/{job_id}/formulas").text
    assert "these 150 formulas" in page(150)
    fields = {f"fid_{i}": f"r1.{i}" for i in range(100)}              # the form holds only the page of the list in view
    r = client.post(f"/jobs/{job_id}/formulas", data={"csrf": tok, "do": "approve_all", **fields}, follow_redirects=False)
    review = webapp.jobs.load_review(job_id)
    assert r.headers["location"].endswith("done=approve_all") and review["unsaved"] == ["formulas"]
    assert "Everything is approved. Open this step and choose Save Review" in client.get(f"/jobs/{job_id}").text
    assert "Everything is approved. Choose <strong>Save Review</strong>" in client.get(r.headers["location"]).text
    r = client.post(f"/jobs/{job_id}/formulas", data={"csrf": tok, "do": "save", **fields}, follow_redirects=False)
    review = webapp.jobs.load_review(job_id)
    assert r.status_code == 303 and "/formulas" not in r.headers["location"] and not review["unsaved"]
    assert len(review["math_text_ok"]) == 150 and not review.get("math_edits") and webapp.jobs.inputs_hash(review) == job["inputs_hash"]
    assert webapp.jobs.formulas_status(webapp.jobs.load_math(job), webapp.jobs.load_review(job_id)) == {"total": 150, "left": 0, "missing": 0}
    assert client.get(f"/jobs/{job_id}/formula-image/r1.3.png").status_code == 200       # no known place: the page
    assert client.get(f"/jobs/{job_id}/formula-image/nope.png").status_code == 404
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_what_a_step_still_needs(app_env):
    _, webapp, _ = app_env
    left = lambda review: webapp.main._left("review", {}, review)
    img = lambda alt, approved=False, **k: {"alt": alt, "approved": approved, **k}
    got = left({"alts": {"a": img("A map", True), "c": img("A chart"), "b": img(""), "d": img("")}})
    assert got["text"] == "2 images still need alt text. 1 image still needs your approval." and got["anchor"] == "image-2"
    assert left({"alts": {"a": img("A map", True), "b": img("", True, decorative=True)}}) == {}
    assert webapp.main._left("scanned", {"ocr_pending": True}, {})["text"] == "The scanned text still needs your approval."


def test_approve_all_form_box_names(app_env):
    """Approve All approves nothing while a box has no name, and says which."""
    import pymupdf
    client, webapp, pdfdir = app_env
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Sign-Up Sheet", fontsize=18)
    p.insert_text((72, 132), "Please fill in this sheet before the trip.", fontsize=11)
    for i, y in enumerate((220, 400)):
        p.draw_rect(pymupdf.Rect(150, y, 450, y + 16), width=0.6)
        w = pymupdf.Widget()
        w.field_type, w.field_name, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, f"Text{i + 1}", pymupdf.Rect(150, y, 450, y + 16)
        if i == 0:
            w.field_label = "Home phone"
        p.add_widget(w)
    path = str(pdfdir / "phone.pdf")
    d.save(path)
    job_id = upload(client, path).headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    flags = {b["label"]: b["flag"] for b in webapp.jobs.load_result(webapp.db.get(job_id))["form_fields"]["boxes"]}
    assert flags.get("Home phone") == "form" and "none" in flags.values(), flags
    tok = csrf(client)
    r = client.post(f"/jobs/{job_id}/fields", data={"csrf": tok, "count": "0", "action": "approve_all"}, follow_redirects=False)
    assert r.status_code == 400 and r.text.count("type a name for this box") == 2 and "data-wait" in r.text      # the list and the box
    assert "2 names to review" in client.get(f"/jobs/{job_id}").text
    assert webapp.db.get(job_id)["status"] == "review"       # the box with no name still keeps the files drafts


def test_dynamic_xfa_form_warning(app_env):
    import pikepdf
    import pymupdf
    client, webapp, pdfdir = app_env
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Please wait...", fontsize=14)
    p.insert_text((72, 120), "If this message is not eventually replaced by the proper contents of the document,", fontsize=10)
    plain = str(pdfdir / "plainwait.pdf")
    d.save(plain)
    path = str(pdfdir / "dynamic form.pdf")
    with pikepdf.open(plain) as pdf:
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array(), XFA=pdf.make_stream(b"<xdp/>"))
        pdf.Root.NeedsRendering = True
        pdf.save(path)
    r = upload(client, path)
    job_id = r.headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    assert "dynamic Adobe form" in client.get(f"/jobs/{job_id}").text
    assert "Found in This Document" in (page := client.get(f"/jobs/{job_id}/report").text) and "dynamic Adobe form" in page


def test_scan_results_saved_by_pdf_and_deleted_with_the_last_copy(app_env, monkeypatch, tmp_path):
    client, webapp, pdfdir = app_env
    import hashlib
    from PIL import Image
    from pdfa11y import scan_cache
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4 a scan")
    monkeypatch.setenv("SCAN_CACHE_DIR", webapp.jobs.scan_cache_dir())
    key = scan_cache.start(str(pdf))
    assert key == hashlib.sha256(pdf.read_bytes()).hexdigest()
    img, calls = Image.new("L", (20, 10), 255), []
    def ocr():
        calls.append(1)
        return {"text": ["Hello"]}
    # the slow step runs once for a picture; the same picture and settings get the saved result back, a different
    # picture or setting runs it again
    assert scan_cache.memo("ocr", img, ["eng"], ocr) == {"text": ["Hello"]}
    assert scan_cache.memo("ocr", img, ["eng"], ocr) == {"text": ["Hello"]} and len(calls) == 1
    scan_cache.memo("ocr", img, ["fra"], ocr)
    scan_cache.memo("ocr", Image.new("L", (20, 10), 0), ["eng"], ocr)
    assert len(calls) == 3
    folder = os.path.join(webapp.jobs.scan_cache_dir(), key)
    assert len(os.listdir(folder)) == 3
    # nothing is saved without the folder setting
    monkeypatch.delenv("SCAN_CACHE_DIR")
    assert scan_cache.start(str(pdf)) == "" and scan_cache.memo("ocr", img, ["eng"], ocr) and len(calls) == 4
    # two documents are this PDF: deleting one keeps the saved results, deleting the other deletes them
    ids = []
    for n in range(2):
        jid = f"{n:032x}"
        os.makedirs(webapp.jobs.job_dir(jid), exist_ok=True)
        (Path(webapp.jobs.job_dir(jid)) / "source.pdf").write_bytes(pdf.read_bytes())
        ids.append(jid)
    webapp.jobs.remove(ids[0])
    assert os.path.isdir(folder)
    webapp.jobs.remove(ids[1])
    assert not os.path.exists(folder)
    # results not used within the retention period are deleted too
    os.makedirs(folder)
    webapp.jobs.prune_math_cache(time.time() - 60)
    assert os.path.isdir(folder)
    os.utime(folder, (time.time() - 3600, time.time() - 3600))
    webapp.jobs.prune_math_cache(time.time() - 60)
    assert not os.path.exists(folder)


def test_remembered_picture_fix_is_suggested_on_a_later_upload(app_env):
    client, webapp, pdfdir = app_env
    def run(name):
        jid = upload(client, make_pdf(str(pdfdir / name))).headers["location"].split("/jobs/")[1].split("?")[0]
        while (j := webapp.db.claim_next()) not in (jid, None):
            webapp.db.update(j, status="failed")
        webapp.worker.run_job(jid)
        return jid
    first = run("remember1.pdf")
    tok = csrf(client)
    key = re.search(r'name="key_0" value="([^"]+)"', client.get(f"/jobs/{first}/review").text).group(1)
    # a person's own wording, approved, is remembered
    client.post(f"/jobs/{first}/review", data={"csrf": tok, "key_0": key, "alt_0": "Gray box marking the logo",
                                                "action": "approve:0"})
    saved = json.loads(Path(webapp.jobs.remembered_path()).read_text())
    assert [v["alt"] for v in saved["pictures"].values()] == ["Gray box marking the logo"]
    assert "Francesco" not in json.dumps(saved) and "remember1" not in json.dumps(saved)   # no names kept
    # another upload with the same picture (anyone's) gets it as a suggestion: not approved, marked as such
    again = run("remember2.pdf")
    v = webapp.jobs.load_review(again)["alts"][key]
    assert v["alt"] == "Gray box marking the logo" and v["source"] == "remembered" and not v["approved"]
    page = client.get(f"/jobs/{again}/review").text
    assert ">Suggested<" in page and "Suggested from an earlier review" in page
    assert webapp.db.get(again)["status"] == "review"
    for jid in (first, again):
        webapp.jobs.remove(jid); webapp.db.delete(jid)
    os.remove(webapp.jobs.remembered_path())


def test_remembered_formula_fix_needs_the_same_nearby_words(app_env, monkeypatch):
    client, webapp, pdfdir = app_env
    from pdfa11y import remembered
    webapp.jobs.use_remembered()
    rec = {"orig_text": "S", "near": "let | be the", "latex": "S"}
    remembered.remember_formula(rec, "\\mathcal{S}")
    remembered.remember_formula({"orig_text": "S", "near": " | "}, "\\mathcal{S}")      # no words: not kept
    remembered.remember_formula({"orig_text": "x+y", "display": True}, "x + y")
    assert len(remembered.load()["formulas"]) == 2
    math = {"formulas": [dict(rec, id="r1.0", page=1, check=[]),
                         dict(rec, id="r2.0", page=2, near="sub | of the", check=[]),
                         {"id": "d3.1", "page": 3, "orig_text": "x+y", "latex": "x+y", "display": True, "check": []}],
            "unmatched": [dict(rec, id="r4.0", page=4, held=True, why="held", latex="S_1")]}
    by_id = lambda review: {g["ids"][0]: g for g in webapp.main._formula_rows(math, review, every=True)}
    got = by_id({})
    assert got["r1.0"]["suggested"] == "\\mathcal{S}" and got["r1.0"]["box"] == "S"      # offered, never filled in
    assert not got["r2.0"]["suggested"]                     # the same letter with other words around it
    assert not got["d3.1"]["suggested"]                     # the suggestion reads the same: nothing to offer
    assert got["r4.0"]["suggested"] == "\\mathcal{S}" and got["r4.0"]["state"] == "missing"
    # once the reviewer has approved what the tool read, nothing is suggested
    assert not by_id({"math_checked": ["r1.0"]})["r1.0"]["suggested"]
    os.remove(webapp.jobs.remembered_path())


def test_no_named_checkers_or_lms_in_what_people_see():
    """Checkers and LMSs differ by campus, so pages, reports, messages, and the user guide name none of them."""
    import glob
    from pdfa11y import allowed_changes
    from webapp import main
    named = re.compile(r"panorama|\bally\b|\bPAC\b|verapdf|axe-core|moodle|blackboard|\bcanvas\b", re.I)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    seen = {p: open(p, encoding="utf-8").read() for p in
            glob.glob(os.path.join(root, "webapp", "templates", "*.html"))
            + [os.path.join(root, "docs", "USER-GUIDE.md")]}
    seen["messages"] = " ".join(main.MESSAGES.values()) + main.PRINTED_COPY
    seen["allowed changes"] = str(allowed_changes.itemized())
    assert {k: named.findall(v) for k, v in seen.items() if named.search(v)} == {}


def test_report_says_what_did_not_pass(app_env, tmp_path):
    """A failed test, a test with nothing to look at, and one that didn't run must not read as passed."""
    client, webapp, pdfdir = app_env
    job_id = upload(client, make_pdf(str(pdfdir / "fails.pdf"))).headers["location"].split("/jobs/")[1].split("?")[0]
    while (j := webapp.db.claim_next()) and j != job_id:
        webapp.worker.run_job(j)
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    p = Path(webapp.jobs.run_dir(job_id, 1)) / f"{job['short_name']}_result.json"
    r = json.loads(p.read_text())
    assert set(r["html_counts"]) == {"tables", "links", "emails", "images", "headers"}
    r["html_counts"].update(tables=0, headers=0, links=3)
    r["lms"] = [{"rule": "link-text-vague", "severity": "major", "count": 2, "message": ""}]
    r["pdf_structure"].update(figures=3, figures_with_alt=1, lang="", empty_tags=1)
    r["axe"].pop("reflow", None)
    r["attribution_check"].update(ok=False, violations=[{"what": "copyright notice missing", "text": "© 2021 Example"}])
    r["notes"] = ["Math reading didn’t finish, so formulas stay as styled text: x"]
    p.write_text(json.dumps(r))
    for path in ("report", "files/report"):
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", client.get(f"/jobs/{job_id}/{path}").text))
        for words in ("Every table has a caption LMS checker rule Not applicable", "Failed: 2 vague links",
                      "Failed: 1 image needs your review in Review Alt Text.", "Failed: no language", "Failed: 1 empty tag",
                      "without sideways scrolling WCAG 1.4.10 Failed: this test didn’t run.", "Copyright notices match the original None Failed: 1 difference, listed below",
                      "Text in the PDF matches the original None Passed", "Images in the HTML page and PDF match the original None Passed",
                      "Copyright notice © 2021 Example Missing", "The formula reading didn’t finish"):
            assert words in text, (path, words)
        assert "copyright rules allow" not in text and "Content Check Results" not in text
    assert "The tool only made" not in text and "The tool made a change that" not in text      # a lost notice, not a change
    # text that differs: the count is the result, each difference is listed
    saved_result = p.read_text()
    r2 = json.loads(saved_result)
    r2["attribution_check"].update(ok=True, violations=[])
    r2["pdf_text_check"].update(identical=False, differences=[{"type": "only in PDF", "token": "zeta", "count": 2}])
    p.write_text(json.dumps(r2))
    flat = lambda: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", client.get(f"/jobs/{job_id}/report").text))
    assert "PDF matches the original None Failed: 1 difference, listed below" in flat() and "Not in the original zeta (2 times), in the PDF only" in flat()
    assert "The tool only made" not in flat()
    # words the HTML page lost are lost in the PDF too: it is compared with the original through the HTML page
    r3 = json.loads(saved_result)
    r3["attribution_check"].update(ok=True, violations=[])
    r3["content_check"].update(identical=False, unexplained_count=1, unexplained=[{"type": "missing from copy", "token": "eta", "context": "eta"}])
    p.write_text(json.dumps(r3))
    assert flat().count("matches the original None Failed: 1 difference, listed below") == 2
    p.write_text(saved_result)
    # a scan was compared as the tool read it, so its text matches the original once a person has approved the text
    r3 = json.loads(saved_result) | {"kind": "scanned"}
    p.write_text(json.dumps(r3))
    waiting = "matches the original None Failed: the scanned text needs your review in Review Scanned Text."
    assert flat().count(waiting) == 2 and "Images in the HTML page and PDF match the original None Passed" in flat()
    review = webapp.jobs.load_review(job_id)
    webapp.jobs.save_review(job_id, review | {"ocr_reviewed": True})
    assert waiting not in flat() and flat().count("matches the original None Passed") == 2
    webapp.jobs.save_review(job_id, review)
    p.write_text(saved_result)
    # each failure says what to do: a review step is named, not linked (the document's steps lead there)
    ORIGINAL, TOOL = "This comes from the original.", \
        "This is a problem in the tool. Please tell the tool’s administrator."
    page, saved = client.get(f"/jobs/{job_id}/report").text, client.get(f"/jobs/{job_id}/files/report").text
    assert f'href="/jobs/{job_id}/review' not in page and f"/jobs/{job_id}/" not in saved
    for text in (page, saved):
        flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
        assert f"2 vague links. {ORIGINAL}" in flat and f"1 empty tag. {TOOL}" in flat
        assert "This Document Is Locked The copyright notice is missing from the accessible version." in flat
        assert flat.count(ORIGINAL) == 1 and flat.count("1 image needs your review in Review Alt Text.") == 1
    # a full-page image waits for its alt text to be approved, and then passes
    r["after_pdf"]["issues"] = [{"check": "image-of-text-review", "wcag": "1.4.5", "severity": "minor", "message": "Needs a person"}]
    p.write_text(json.dumps(r))
    assert "the alt text needs your review in Review Alt Text." in client.get(f"/jobs/{job_id}/report").text
    review = webapp.jobs.load_review(job_id)
    for v in review["alts"].values():
        v.update(alt="A chart.", approved=True)
    webapp.jobs.save_review(job_id, review)
    text = client.get(f"/jobs/{job_id}/report").text
    assert re.search(r"A second audit of the PDF finds no problems</th><td>[^<]*</td><td>Passed</td>", text) and "Needs a person" not in text
    # the alt text is approved and the document rebuilt with it, but its tag has none: only the tool can fix that
    webapp.db.update(job_id, inputs_hash=webapp.jobs.inputs_hash(review))
    text = client.get(f"/jobs/{job_id}/report").text
    assert "2 figures have no alt text" in text and "Fix this on" not in text
    # every image decorative: no figure tags, which must not read as if the document had no images
    r["pdf_structure"].update(figures=0, figures_with_alt=0)
    r["alts"] = {"k": {"alt": "", "decorative": True}}
    p.write_text(json.dumps(r))
    assert re.search(r"Figures in the PDF have alt text</th><td>[^<]*</td><td>Not applicable</td>", client.get(f"/jobs/{job_id}/report").text)


def test_report_names_every_allowed_difference_plainly():
    """The report's one table of check results shows allowed differences in plain words, never the checks' own names."""
    from pdfa11y import allowed_changes as ac, verify
    from webapp.wording import allowed_differences
    names = ac.LAYOUT_DISPOSITIONS | ac.SCAN_CORRECTIONS | ac._LAYOUT_CATS | set(verify.IMAGE_ALLOWED.values())
    assert not {n for n, _ in allowed_differences(dict.fromkeys(names, 1))} & names
    assert allowed_differences({"moved (reading order)": 7, "dot leaders (layout)": 4, "list bullet → list markup": 5}) == [
        ("Spacing, hyphens, and list marks", 9), ("Put in reading order", 7)]
    assert allowed_differences(None) == []


def test_repeated_formula_is_one_row(app_env):
    """The same formula several times is approved once, for all of its places."""
    client, webapp, _ = app_env
    f = lambda i: {"id": i, "latex": "N_0", "orig_text": "N0", "page": 1, "near": ""}
    f = lambda i, f=f: dict(f(i), check=["scanned"])               # (a kind that needs approval)
    math = {"formulas": [f("a1"), f("a2"), f("a3")], "unmatched": []}
    assert webapp.jobs.formulas_status(math, {})["left"] == 1
    rows = webapp.main._formula_rows(math, {})
    assert [r["ids"] for r in rows] == [["a1", "a2", "a3"]]
    assert webapp.jobs.formulas_status(math, {"math_checked": ["a1"]})["left"] == 1
    assert webapp.jobs.formulas_status(math, {"math_checked": rows[0]["ids"]})["left"] == 0


@pytest.mark.parametrize("how", ["person", "retention"])
def test_deleting_leaves_neither_the_file_nor_its_name(app_env, how, caplog):
    client, webapp, pdfdir = app_env
    name = f"zebrafinch{how}"
    with caplog.at_level("INFO"):
        job_id = upload(client, make_pdf(str(pdfdir / f"{name}.pdf"))).headers["location"].split("/jobs/")[1].split("?")[0]
        while (j := webapp.db.claim_next()) and j != job_id:
            webapp.worker.run_job(j)
        webapp.worker.run_job(job_id)
        db_file = Path(webapp.db.settings.db_path)
        assert name.encode() in db_file.read_bytes()
        if how == "person":
            client.post(f"/jobs/{job_id}/delete", data={"csrf": csrf(client), "confirm": "1"})
        else:
            with webapp.db.connect() as con:
                con.execute("UPDATE jobs SET created_at=0 WHERE id=?", (job_id,))
            assert webapp.worker.cleanup_old() == 1
    assert webapp.db.get(job_id) is None and not os.path.exists(webapp.jobs.job_dir(job_id))
    assert name.encode() not in db_file.read_bytes()
    assert name not in "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("webapp"))
    assert job_id in caplog.text                       # the log still says which run it was


def test_form_box_picture_shows_where_the_box_is(app_env):
    """A box in an empty part of the page isn't shown as a blank picture: it reaches the nearest printed words."""
    import pymupdf
    from webapp.main import _with_words
    with pymupdf.open() as d:
        p = d.new_page()
        p.insert_text((72, 100), "Comments for the registrar:")
        p.insert_text((72, 700), "Page one of the form")
        box = pymupdf.Rect(300, 300, 450, 320)
        near = _with_words(p, box, pymupdf.Rect(40, 270, 510, 336))
        assert "Comments for the registrar:" in p.get_text(clip=near) and box in near and "Page one" not in p.get_text(clip=near)
        # words are close: the picture stays small, and cuts no line in half
        close = _with_words(p, pymupdf.Rect(230, 90, 400, 104), pymupdf.Rect(0, 92, 460, 120))
        assert close.height < 45 and "Comments for the registrar:" in p.get_text(clip=close) and close.y0 < 90
        # a scanned form has no text to look for
        blank = d.new_page()
        assert _with_words(blank, box, pymupdf.Rect(40, 270, 510, 336)).height > 200
