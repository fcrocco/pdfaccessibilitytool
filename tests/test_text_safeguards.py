"""Safeguards that keep the author's text unchanged (see docs/ENGINE.md, "Content fidelity rule")."""
import json
import os
import re

import pytest

from .conftest import make_pdf
from .test_webapp import app_env, csrf, upload  # noqa: F401  (shared fixture and helpers)


# ---------------------------------------------------------------- engine
def test_keep_as_read_skips_automatic_ocr_correction():
    from pdfa11y import extract_scan
    fixes = []
    assert extract_scan._ocr_correct("The rnan said", fixes) == "The man said" and fixes
    try:
        extract_scan.KEEP_AS_READ = {"rnan"}
        fixes = []
        assert extract_scan._ocr_correct("The rnan said", fixes) == "The rnan said" and not fixes
        # other words are still corrected
        assert extract_scan._ocr_correct("it is tirne", []) == "it is time"
    finally:
        extract_scan.KEEP_AS_READ = set()


def test_apply_fixes_ignores_keep_as_read_list():
    from pdfa11y.model import Block, Document
    from pdfa11y.pipeline import apply_fixes
    doc = Document("t", "en", [Block("para", text="a rnan here")], "x.pdf", "scanned")
    assert apply_fixes(doc, {"__keep_as_read__": ["rnan"]}) == 0
    assert doc.blocks[0].text == "a rnan here"


def _equation_doc():
    from pdfa11y.model import Block, Document
    import pymupdf
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 10), 0)
    pix.clear_with(255)
    b = Block("equation", text="a = b + c", caption="1", img_bytes=pix.tobytes("png"), img_id="eq:1")
    return Document("Eq", "en", [b], "x.pdf", "born-digital")


def test_ai_drafted_equation_is_not_shown_until_approved():
    from pdfa11y import render
    doc = _equation_doc()
    meta = {"alt": "a equals b plus c", "latex": "a = b + d"}       # an AI transcription with a mistake
    draft = render.render_html(doc, {"eq:1": {**meta, "source": "ai-draft"}}, {})
    assert "<math" not in draft and 'class="eq-img"' in draft         # the original typeset equation
    approved = render.render_html(doc, {"eq:1": {**meta, "source": "reviewer"}}, {})
    assert "<math" in approved


# ---------------------------------------------------------------- web app
def _job(client, webapp, pdfdir, name):
    pdf = make_pdf(str(pdfdir / name))
    job_id = upload(client, pdf).headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    return job_id


def _edit_result(webapp, job_id, fn):
    job = webapp.db.get(job_id)
    p = os.path.join(webapp.jobs.run_dir(job_id, job["run_no"]), f"{job['short_name']}_result.json")
    with open(p) as f:
        r = json.load(f)
    fn(r)
    with open(p, "w") as f:
        json.dump(r, f)


def test_content_check_differences_inform_and_do_not_lock(app_env):
    """The report lists text that differs, with its page and both versions; nobody has to confirm anything (owner, 12-22)."""
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "diff.pdf")
    tok = csrf(client)
    key = re.search(r'name="key_0" value="([^"]+)"', client.get(f"/jobs/{job_id}/review").text).group(1)
    client.post(f"/jobs/{job_id}/review", data={"csrf": tok, "key_0": key, "alt_0": "Gray box", "action": "approve:0"})
    webapp.worker.run_job(webapp.db.claim_next())
    client.get(f"/jobs/{job_id}/report")
    job = webapp.db.get(job_id)
    assert webapp.jobs.review_status(job, webapp.jobs.load_result(job), webapp.jobs.load_review(job_id))["complete"]
    webapp.db.update(job_id, status="review")       # as a document that waited for a confirmation

    def fail(r):
        r["content_check"].update(identical=False, unexplained_count=2, unexplained=[
            {"type": "missing from copy", "token": "schedule", "context": "x"}, {"type": "not in original", "token": "schedules", "context": "x"}],
            differences=[{"page": 4, "original": ["the weekly", "schedule", "of readings"], "accessible": ["the weekly", "schedules", "of readings"]},
                         {"page": 5, "original": ["a", "lost", "word"], "accessible": None}])
    _edit_result(webapp, job_id, fail)
    client.get(f"/jobs/{job_id}")
    assert webapp.db.get(job_id)["status"] == "ready"
    assert "These are the final files" in client.get(f"/jobs/{job_id}/download").text
    for path in ("report", "files/report"):
        page = client.get(f"/jobs/{job_id}/{path}").text
        flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
        assert "Differences Between the Original and the Accessible Version Where Original Accessible version" in flat
        assert "Page 4 the weekly schedule of readings the weekly schedules of readings Page 5 a lost word Missing" in flat
        assert "<form" not in page.split('id="content-check"')[1] and "Not passed: 2 differences, listed below" in flat
    assert client.post(f"/jobs/{job_id}/report/confirm", data={"csrf": tok}).status_code == 404
    # a result from before pages were recorded still lists its words
    _edit_result(webapp, job_id, lambda r: r["content_check"].pop("differences"))
    assert "Missing: schedule" in client.get(f"/jobs/{job_id}/report").text
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_review_lists_automatic_ocr_corrections_and_undo(app_env):
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "scanlike.pdf")

    def as_scan(r):
        r["kind"] = "scanned"
        r["corrections"] = [{"category": "OCR correction (look-alike characters)", "before": "rnan", "after": "man"},
                            {"category": "OCR correction (look-alike characters)", "before": "rnan", "after": "man"},
                            {"category": "OCR cleanup (specks, look-alike characters)", "before": ".", "after": ""}]
    _edit_result(webapp, job_id, as_scan)
    page = client.get(f"/jobs/{job_id}/review").text
    assert "Corrections the Tool Made on Its Own" in page and "Automatic corrections (1)" in page
    assert re.search(r'<th scope="row" id="ab_0">rnan</th>\s*<td>No picture</td>\s*<td id="aa_0">man</td>\s*<td>2</td>', page)

    tok = csrf(client)
    key = re.search(r'name="key_0" value="([^"]+)"', page).group(1)
    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False, data={
        "csrf": tok, "key_0": key, "alt_0": "Gray box", "auto_count": "1", "action": "approve:0",
        "auto_before_0": "rnan", "auto_after_0": "man", "auto_undo_0": "1"})
    assert r.headers["location"].endswith("/review#image-0") and webapp.db.get(job_id)["status"] == "review"
    # undoing a correction rebuilds, once the last item on the page is approved
    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False, data={
        "csrf": tok, "key_0": key, "alt_0": "Gray box", "auto_count": "1", "action": "approve:ocr",
        "auto_before_0": "rnan", "auto_after_0": "man", "auto_undo_0": "1"})
    assert r.headers["location"].endswith("msg=rebuilding")
    review = webapp.jobs.load_review(job_id)
    assert review["keep_as_read"] == {"rnan": "man"}
    _, fixes_path = webapp.jobs.write_sidecars(job_id, review, str(pdfdir))
    assert json.load(open(fixes_path))["__keep_as_read__"] == ["rnan"]
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_approving_an_equation_rebuilds_so_its_mathml_appears():
    from webapp import jobs
    base = {"alts": {"eq:1": {"alt": "a equals b", "latex": "a=b", "approved": False}}}
    approved = {"alts": {"eq:1": {"alt": "a equals b", "latex": "a=b", "approved": True}}}
    assert jobs.inputs_hash(base) != jobs.inputs_hash(approved)
    fig = {"alts": {"f": {"alt": "x", "approved": False}}}
    assert jobs.inputs_hash(fig) == jobs.inputs_hash({"alts": {"f": {"alt": "x", "approved": True}}})


# ---------------------------------------------------------------- the itemized list of allowed changes
PAGE = """<!DOCTYPE html><html lang="en"><head><title>Handout</title></head><body><main>
<h1 id="h1">Handout</h1>
<nav class="contents" data-a11y="added"><h2>Contents</h2><ol><li><a href="#a">Reading schedule</a></li></ol></nav>
<h2 id="a">READING SCHEDULE</h2>
<p>Below you will find an overview of the readings:</p>
<div class="table-wrap"><table><caption data-a11y="added">Overview of the readings</caption><tr><td>1</td></tr></table></div>
<p>See <a href="https://example.edu/x" data-a11y-original="https://example.edu/x">Example page</a>.</p>
<figure><img src="x.png" alt="Bar chart of enrollment"><details class="imgdesc" data-a11y="added"><summary>Image description</summary><p>Rises each year.</p></details></figure>
<p><mark>Due Friday</mark><span class="sr-only" data-a11y="added"> (highlighted)</span></p>
{extra}
</main></body></html>"""


def test_allowed_changes_pass_and_are_counted():
    from pdfa11y import allowed_changes
    r = allowed_changes.check(PAGE.format(extra=""), [{"category": "page header/footer/number (artifact)", "text": "3"}])
    assert r["ok"], r["violations"]
    for k in ("contents", "table_caption", "link_text", "image_description", "labels", "alt_text", "artifacts"):
        assert r["counts"].get(k), k


@pytest.mark.parametrize("extra, what", [
    ('<p data-a11y="added">This reading is optional.</p>', "not on the list"),            # invented sentence
    ('<span class="label" data-a11y="added">Important:</span>', "not on the list"),      # invented label
    ('<p><span data-a11y-original="teh">the</span></p>', "replaced text"),               # spelling "fix"
    ('<p><a href="https://x.edu" data-a11y-original="click here">Course site</a></p>', "replaced text"),
    ('<div class="table-wrap"><table><caption data-a11y="added">Summary of grades</caption></table></div>',
     "caption"),                                                                         # caption not from the text
    ('<h2 data-a11y="added">Key points</h2>', "added heading"),
])
def test_changes_outside_the_list_fail(extra, what):
    from pdfa11y import allowed_changes
    r = allowed_changes.check(PAGE.format(extra=extra))
    assert not r["ok"] and any(what in v["what"] for v in r["violations"]), r["violations"]


def test_born_digital_text_corrections_and_unknown_removals_fail():
    from pdfa11y import allowed_changes
    page = PAGE.format(extra="")
    r = allowed_changes.check(page, corrections=[{"category": "OCR correction (look-alike characters)",
                                                  "before": "colour", "after": "color"}], scanned=False)
    assert not r["ok"]
    r = allowed_changes.check(page, dispositions=[{"category": "boring paragraph", "text": "..."}])
    assert not r["ok"]
    r = allowed_changes.check(page, corrections=[{"category": "OCR correction (look-alike characters)",
                                                  "before": "rnan", "after": "man"}], scanned=True)
    assert r["ok"] and r["counts"]["ocr_restoration"] == 1


def test_change_outside_the_list_keeps_the_files_locked(app_env):
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "outside.pdf")

    def bad(r):
        r["allowed_changes_check"] = {"ok": False, "counts": {}, "violation_count": 1,
                                      "violations": [{"what": "added p that is not on the list", "text": "Optional."}]}
    _edit_result(webapp, job_id, bad)
    job = webapp.db.get(job_id)
    st = webapp.jobs.review_status(job, webapp.jobs.load_result(job), webapp.jobs.load_review(job_id))
    assert not st["content_ok"] and not st["allowed_ok"] and not st["review_done"]
    page = client.get(f"/jobs/{job_id}/report").text
    assert "The tool changed something in the document that it isn’t allowed to change." in page
    assert "Added p that is not on the list" in page
    # the document, its report, and the Download page say the same: what happened, whose problem it is, what to do
    home = client.get(f"/jobs/{job_id}").text
    assert webapp.db.get(job_id)["status"] == "locked" and "Steps to Finish" not in home
    for text in (page, home, client.get(f"/jobs/{job_id}/download").text):
        assert "This Document Is Locked" in text and "You didn’t do anything wrong." in text
        assert "Please tell the tool’s administrator." in text
    assert client.get(f"/jobs/{job_id}/files/html", follow_redirects=False).status_code == 303
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_lost_title_or_author_informs_and_a_lost_notice_locks(app_env):
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "details.pdf")
    status = lambda: webapp.jobs.review_status(webapp.db.get(job_id), webapp.jobs.load_result(webapp.db.get(job_id)),
                                               webapp.jobs.load_review(job_id))

    def lose(*what):
        def edit(r):
            r["attribution_check"] = {"ok": False, "title": "A Title", "author": "A. Author", "notices": ["© 2020 Example"],
                                      "violations": [{"what": w, "text": "x"} for w in what]}
        _edit_result(webapp, job_id, edit)
    lose("author missing or changed in the HTML", "author missing or changed in the PDF’s metadata",
         "the source’s title is neither the copy’s title nor in its text")
    page = client.get(f"/jobs/{job_id}/report").text
    assert status()["allowed_ok"] and not status()["content_ok"] and "This Document Is Locked" not in page
    assert "2 differences, listed below" in page and "Details for the Administrator" not in page
    assert "<td>File properties</td><td>Author: x</td><td>Missing or changed</td>" in page
    lose("copyright or permission notice missing from the HTML")
    page = client.get(f"/jobs/{job_id}/report").text
    assert not status()["allowed_ok"] and "The copyright notice is missing from the accessible version." in page
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_text_the_tool_is_unsure_of_is_settled_in_the_review(app_env):
    """A place where the text differs is a required item of the review, with its text to edit; the report only says
    where to resolve it. An approved change is built into the files."""
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "textreview.pdf")
    get = lambda: webapp.db.get(job_id)
    status = lambda: webapp.jobs.review_status(get(), webapp.jobs.load_result(get()), webapp.jobs.load_review(job_id))
    old = "Students should complete each reading before the class meeting."
    items = [{"id": "t1", "page": 1, "how": "edit", "passage": old, "text": old.replace("each", "every"), "place": "",
              "formula": False, "original": ["should complete", "every", "reading before"], "count": 1},
             {"id": "t2", "page": 1, "how": "look", "passage": "", "text": "", "place": "", "formula": True,
              "original": ["", "", ""], "count": 2}]

    def edit(r):
        r["content_check"].update(identical=False, unexplained_count=2, review_items=items, differences=[
            {"page": 1, "original": items[0]["original"], "accessible": None}], unexplained=[{"token": "every"}])
    _edit_result(webapp, job_id, edit)
    token = re.search(r'name="csrf" value="([^"]+)"', client.get(f"/jobs/{job_id}/review").text).group(1)
    page = client.get(f"/jobs/{job_id}/review").text
    assert "Check the Text (2)" in page and "Approve All Text" in page and "Review Text" in page
    report = client.get(f"/jobs/{job_id}/report").text
    assert "2 differences." in report and "/review#text-heading" in report
    assert "Differences Between the Original" not in report
    assert status()["text_pending"] == 2 and not status()["review_done"]
    alts = {k: v for i, key in enumerate(webapp.jobs.load_review(job_id)["alts"])
            for k, v in ((f"key_{i}", key), (f"alt_{i}", "A gray box"))}
    form = {"csrf": token, "text_t1": items[0]["text"], **alts}
    built = lambda: webapp.jobs.inputs_hash({**webapp.jobs.load_review(job_id), "alts": {}})
    before = built()
    client.post(f"/jobs/{job_id}/review", data={**form, "action": "approve:t2"})
    assert status()["text_pending"] == 1
    client.post(f"/jobs/{job_id}/review", data={**form, "action": "approve_text"})
    assert status()["text_pending"] == 0 and status()["text_ok"] and built() != before     # a change to build in
    client.post(f"/jobs/{job_id}/review", data={**form, "action": "undo:t1"})
    assert status()["text_pending"] == 1 and built() == before
    client.post(f"/jobs/{job_id}/review", data={**form, "text_t1": old, "action": "approve:t1"})
    assert status()["text_ok"] and built() == before                         # approved as it stands: nothing to build
    log = webapp.jobs.load_review(job_id)["text_review"]
    assert log["t1"]["approved"] and not log["t1"]["changes"]
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_report_this_problem_opens_the_document_only_with_the_emailed_link(app_env):
    from urllib.parse import unquote
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "contact.pdf")
    _edit_result(webapp, job_id, lambda r: r["allowed_changes_check"].update(ok=False, violations=[{"what": "x", "text": "y"}]))
    page = client.get(f"/jobs/{job_id}/report").text
    assert "Please tell the tool’s administrator" in page and "mailto:" not in page
    webapp.contact.save("help@example.edu")
    try:
        page = client.get(f"/jobs/{job_id}/report").text
        mail = unquote(re.search(r'mailto:[^"]+', page).group(0))
        assert "Report This Problem" in page and mail.startswith("mailto:help@example.edu?subject=")
        assert "contact.pdf" not in mail                                   # the file name can be private
        path = re.search(r"/reported/\S+", mail).group(0)
        shown = client.get(path).text
        assert "The tool made a change it isn’t allowed to make" in shown and "contact.pdf" in shown
        assert client.get(path + "/original").content[:4] == b"%PDF"
        assert client.get(f"/reported/{job_id}/wrong").status_code == 404
        assert "mailto:" not in client.get(f"/jobs/{job_id}/files/report").text        # a copy that travels names nobody
        assert "Email the Administrator" in client.get("/about").text
        client.post(path + "/fixed", data={"csrf": csrf(client)})
        assert client.get(path).status_code == 404 and client.get(path + "/original").status_code == 404
    finally:
        webapp.contact.save("")
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)


def test_error_log_says_what_failed_and_never_quotes_the_document(app_env):
    client, webapp, pdfdir = app_env
    trace = 'Traceback:\n  File "/x/pdfa11y/verify.py", line 12, in f\n    g()\nValueError: could not read “My Private Title.pdf”'
    what = webapp.problems.of_failure(trace)
    assert what == "Processing failed (ValueError, verify.py line 12)"
    webapp.problems.record([what], "a" * 32); webapp.problems.record([what], "a" * 32); webapp.problems.record([what], "b" * 32)
    row = next(r for r in webapp.problems.logged() if r["what"] == what)
    assert row["documents"] == 2


def test_differences_say_the_page_and_both_versions():
    from pdfa11y import verify
    lines = [(1, 100, 110, 800, "The first page has a well-"), (1, 112, 122, 800, "known opening sentence (it is short)."),
             (2, 100, 110, 800, "The second page tells how the experiment was measured by hand."), (3, 100, 110, 800, "Then it ends quietly.")]
    page = "<main><p>The first page has a well-known opening sentence (it is short).</p>" \
           "<p>The second page tells how the experiment was weighed by hand.</p><p>Then it ends very quietly.</p></main>"
    r = verify.content_check(lines, page)
    # (with each place's page area and words, which the review step uses: pdfa11y/text_review.py)
    assert [d.pop("spot")["lines"][0][0] for d in r["differences"]] == [2, 3]
    assert r["unexplained_count"] == 3 and r["differences"] == [
        {"page": 2, "original": ["tells how the experiment was", "measured", "by hand. Then it"],
         "accessible": ["tells how the experiment was", "weighed", "by hand. Then it"]},
        {"page": 3, "original": None, "accessible": ["hand. Then it ends", "very", "quietly."]}]
    assert verify.content_check(lines, page.replace("weighed", "measured").replace("very ", ""))["differences"] == []


# ---------------------------------------------------------------- attribution, cover page, change log
def test_copyright_footer_is_kept_once_and_counted_as_content(tmp_path):
    import pymupdf
    from pdfa11y import verify
    path = str(tmp_path / "footer.pdf")
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 100), f"Body text of page {i + 1} for the reading.", fontsize=11)
        page.insert_text((72, 780), "© 2020 Example Press. All rights reserved.", fontsize=8)
        page.insert_text((300, 800), str(i + 1), fontsize=8)
    doc.set_metadata({"title": "Footer Test Reading", "author": "A. Author", "subject": "Testing"})
    doc.save(path)
    lines = verify.original_pdf_lines(path)
    keep = verify.attribution_notices(lines)
    assert len(keep) == 1 and "Example Press" in lines[keep[0]][4]

    from pdfa11y.pipeline import remediate
    r = remediate(path, str(tmp_path / "out"), name="footer", ai=False)
    assert r["attribution_check"]["ok"], r["attribution_check"]
    assert r["attribution_check"]["author"] == "A. Author"
    assert r["content_check"]["identical"], r["content_check"]["unexplained"]
    html = open(r["outputs"]["html"]).read()
    assert html.count("Example Press") == 1 and '<meta name="author" content="A. Author">' in html
    assert pymupdf.open(r["outputs"]["pdf"]).metadata["author"] == "A. Author"


def test_attribution_check_catches_a_dropped_author_or_notice(tmp_path):
    from types import SimpleNamespace
    from pdfa11y import allowed_changes
    doc = SimpleNamespace(meta={"title": "Real Title Here", "author": "A. Author", "subject": "", "keywords": ""})
    good = ('<html><head><title>Real Title Here</title><meta name="author" content="A. Author"></head>'
            '<body><p>Text.</p><p>© 2020 Example Press</p></body></html>')
    assert allowed_changes.attribution_check("x.pdf", doc, good, None, ["© 2020 Example Press"])["ok"]
    no_author = good.replace('<meta name="author" content="A. Author">', "")
    assert not allowed_changes.attribution_check("x.pdf", doc, no_author, None, [])["ok"]
    no_notice = good.replace("<p>© 2020 Example Press</p>", "")
    assert not allowed_changes.attribution_check("x.pdf", doc, no_notice, None, ["© 2020 Example Press"])["ok"]
    retitled = good.replace("<title>Real Title Here</title>", "<title>Something else</title>")
    assert not allowed_changes.attribution_check("x.pdf", doc, retitled, None, [])["ok"]


def test_lost_notice_title_and_author_are_put_back(tmp_path, monkeypatch):
    """The repair runs before the review: what the page lost comes back word for word, in both copies."""
    import pymupdf
    from pdfa11y import render
    path = str(tmp_path / "lost.pdf")
    src = pymupdf.open()
    for i in range(3):
        page = src.new_page()
        page.insert_text((72, 100), f"Body text of page {i + 1} for the reading.", fontsize=11)
        page.insert_text((72, 780), "© 2020 Example & Sons Press. All rights reserved.", fontsize=8)
    src.set_metadata({"title": "Lost Title Reading", "author": "A. Author"})
    src.save(path)
    real = render.render_html

    def loses(*a, **k):
        out = real(*a, **k)
        out = re.sub(r"<p[^>]*>© 2020[^<]*</p>", "", out)
        out = re.sub(r'<meta name="author"[^>]*>', "", out)
        out = re.sub(r"<title>.*?</title>", "<title>Something else</title>", out).replace("Lost Title Reading", "Else")
        return out
    monkeypatch.setattr(render, "render_html", loses)
    from pdfa11y.pipeline import remediate
    r = remediate(path, str(tmp_path / "out"), name="lost", ai=False)
    assert r["attribution_check"]["ok"], r["attribution_check"]
    assert r["content_check"]["identical"], r["content_check"]["unexplained"]
    assert any("Put back from the original" in n for n in r["notes"])
    page = open(r["outputs"]["html"]).read()
    assert page.count("© 2020 Example &amp; Sons Press. All rights reserved.") == 1
    pdf = pymupdf.open(r["outputs"]["pdf"])
    assert (pdf.metadata["title"], pdf.metadata["author"]) == ("Lost Title Reading", "A. Author")
    assert "All rights reserved." in " ".join(p.get_text() for p in pdf)


def test_cover_page_only_with_approved_wording_and_only_when_asked():
    from pdfa11y import allowed_changes
    notice = allowed_changes.fair_use_notice()
    assert notice[0] == ("This document has been made accessible so that it can be read "
                         "with screen readers and other assistive technology.")
    assert "17 U.S.C. § 107" in notice[2] and "§ 121" not in notice[2]
    assert len(notice) == 3 and notice[1].endswith("clearer names for some links, and navigation.")
    cover = ('<section class="fair-use-notice" data-a11y="added"><h2>About this accessible copy</h2>'
             + "".join(f"<p>{t}</p>" for t in notice) + "</section>")
    page = PAGE.format(extra=cover)
    r = allowed_changes.check(page, notice=notice)
    assert r["ok"] and r["counts"]["fair_use_notice"] == 1
    assert not allowed_changes.check(page)["ok"]                         # not asked for
    assert not allowed_changes.check(page.replace("Please do not share", "Feel free to share"), notice=notice)["ok"]


def test_cover_page_toggle_and_change_log(app_env):
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "notice.pdf"))
    job_id = upload(client, pdf, notice="1").headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.jobs.load_review(job_id)["fair_use_notice"] is True
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    html = open(webapp.jobs.outputs(job)["html"]).read()
    assert "About this accessible copy" in html and "share, post, or sell it without permission" in html and "student" not in html
    page = client.get(f"/jobs/{job_id}").text
    assert "Remove the cover page" in page and "Deleted automatically" in page and "Change log" in page

    tok = csrf(client)
    r = client.post(f"/jobs/{job_id}/notice", data={"csrf": tok, "notice": ""}, follow_redirects=False)
    assert r.status_code == 303 and webapp.db.get(job_id)["status"] == "queued"
    webapp.worker.run_job(webapp.db.claim_next())
    job = webapp.db.get(job_id)
    assert "About this accessible copy" not in open(webapp.jobs.outputs(job)["html"]).read()

    key = re.search(r'name="key_0" value="([^"]+)"', client.get(f"/jobs/{job_id}/review").text).group(1)
    client.post(f"/jobs/{job_id}/review", data={"csrf": tok, "key_0": key, "alt_0": "Gray box", "action": "approve:0"})
    events = webapp.jobs.read_changes(job_id)
    assert [e["event"] for e in events][:2] == ["uploaded", "run"]
    assert any("Fair use cover page removed" in c for e in events if e["event"] == "review" for c in e["changes"])
    assert any("alt text changed" in c for e in events if e["event"] == "review" for c in e["changes"])
    run = next(e for e in events if e["event"] == "run")
    assert run["text_unchanged"] and run["only_allowed_changes"] and run["attribution_kept"]
    log = client.get(f"/jobs/{job_id}/changes").text
    assert "Processing Run 1" in log and "Image 1: alt text changed" in log and "Deleted on " in log
    # the log is deleted with the document
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)
    assert not os.path.exists(webapp.jobs.job_dir(job_id))


# ---------------------------------------------------------------- desktop-publishing layouts (ez6 sample)
def test_columns_a_few_points_apart_stay_apart(tmp_path):
    """Publisher-style justified columns 4 pt apart: lines on the same baseline must not be merged
    across the columns, and the left column is read before the right one."""
    import pymupdf
    from pdfa11y.extract_digital import build_document
    path = str(tmp_path / "cols.pdf")
    doc = pymupdf.open()
    page = doc.new_page()
    left = " ".join(f"Left column sentence {i} talks about armor and shields." for i in range(24))
    right = " ".join(f"Right column sentence {i} talks about spells and slots." for i in range(24))
    page.insert_textbox(pymupdf.Rect(40, 40, 304, 500), left, fontsize=10, align=3)
    page.insert_textbox(pymupdf.Rect(308, 40, 572, 500), right, fontsize=10, align=3)
    doc.save(path)
    text = "\n".join(b.text or "" for b in build_document(path, "cols").blocks)
    assert "shields. Right" not in text and "armor and Right" not in text
    assert text.index("Left column sentence 23") < text.index("Right column sentence 0")


def test_touching_ruled_tables_are_split():
    import pymupdf
    from pdfa11y.extract_digital import _split_stacked_tables
    R = pymupdf.Rect
    narrow = [[R(40, y, 150, y + 10), R(150, y, 300, y + 10), None] for y in (300, 310, 320)]
    wide = [[R(40, y, 150, y + 10), R(150, y, 300, y + 10), R(300, y, 560, y + 10)] for y in (330, 340, 350)]
    rows = [["a", "b", None]] * 3 + [["c", "d", "e"]] * 3
    parts = _split_stacked_tables(rows, narrow + wide)
    assert [len(r) for r, _ in parts] == [3, 3]
    # one grid, or a single ragged row, stays one table
    assert len(_split_stacked_tables(rows[3:], wide)) == 1
    assert len(_split_stacked_tables(rows[2:], narrow[2:] + wide)) == 1


def test_abbreviation_before_a_word_is_not_joined():
    from pdfa11y.extract_digital import _rejoin_split_words
    from pdfa11y.model import Block
    b = Block("para", text="Your STR and CON each increase by 2.")
    assert _rejoin_split_words([b])[0].text == "Your STR and CON each increase by 2."


def test_symbol_font_bullet_becomes_a_real_bullet():
    from pdfa11y.symbols import fix_text
    assert fix_text("SymbolMT", " Darkvision") == "• Darkvision"


def test_numbered_list_marker_in_bold_leaves_balanced_markup():
    from pdfa11y.model import Block, Document
    from pdfa11y.render import render_html
    items = ["<strong>1. </strong>Use DEX for attack.", "<strong>2</strong>. Roll 1d4 instead."]
    doc = Document("t", "en", [Block("list", items=items, ordered=True)], "x.pdf", "born-digital")
    h = render_html(doc, {}, {})
    assert "<li>Use DEX for attack.</li>" in h and "<li>Roll 1d4 instead.</li>" in h


# --- what YuJa Panorama checks in the output PDF (heading order, empty tags, reading order of the contents list)
def test_headings_start_at_one_and_never_skip():
    from pdfa11y.render import _nest_headings
    out = _nest_headings(['<h2 id="a">Cover</h2>', '<h1 id="t">Title</h1>', '<p>x</p>', '<h3 id="b">B</h3>',
                          '<h3 id="c">C</h3>', '<h4 id="d">D</h4>', '<h2 id="e">E</h2>'])
    levels = [int(x[2]) for x in out if x.startswith("<h")]
    assert levels == [1, 1, 2, 2, 3, 2]
    assert out[3] == '<h2 id="b">B</h2>' and out[2] == "<p>x</p>"


def test_covers_with_earlier_wordings_are_still_recognized(tmp_path):
    """Files made before the wording changed (12-22), scanned ones with their extra sentence included."""
    import pymupdf
    from pdfa11y import allowed_changes, carried
    now = allowed_changes.fair_use_notice()
    extra = " The text was read from images of the printed pages and checked by a person."
    first = now[0].replace("accessible so", "accessible for educational purposes so")
    for n, paras in enumerate([now, [now[0], now[1] + extra, now[2]], [first, now[1] + extra, now[2]]]):
        path = str(tmp_path / f"{n}.pdf")
        with pymupdf.open() as d:
            d.new_page().insert_textbox(pymupdf.Rect(72, 72, 540, 700),
                                        "\n\n".join([allowed_changes.NOTICE_HEADING, *paras]), fontsize=10)
            d.new_page().insert_text((72, 100), "Chapter One", fontsize=12)
            d.save(path)
        assert carried.cover_pages(path) == [0]
        assert carried.printed_copy(open(path, "rb").read())


def test_output_pdf_has_no_empty_tags_and_starts_at_h1(tmp_path):
    from pdfa11y import render, verify
    from pdfa11y.allowed_changes import fair_use_notice
    from pdfa11y.model import Document, Block
    doc = Document(title="T", lang="en", blocks=[], source_kind="born-digital", source_name="t.pdf")
    words = " ".join(f"<em>word{i}</em>" for i in range(200))       # inline elements broken across lines
    doc.blocks = [Block("heading", text="The title", level=1), Block("para", text="x", html=words)]
    doc.blocks += [Block("heading", text=f"{i}. Section", level=2) for i in range(1, 8)]
    # a table whose first cell wraps onto three lines: the next cell starts higher up the page
    doc.blocks.append(Block("table", rows=[["Kind", "Value"], ["A rather long row label " * 12, "1"],
                                           ["Short", "2"]], header_rows=1))
    doc.notice = fair_use_notice()
    html_str = render.render_html(doc, {}, {})
    assert '<h1 id="notice-h">' in html_str
    # what WeasyPrint makes on its own fails the checks (so the checks can see the problems) ...
    import weasyprint
    raw = str(tmp_path / "raw.pdf")
    weasyprint.HTML(string=html_str).write_pdf(raw, pdf_variant="pdf/ua-1")
    st = verify.pdf_structure_check(raw)
    assert st["empty_tags"] > 0
    # ... and the tool's output passes them, with the same text
    path = str(tmp_path / "o.pdf")
    render.render_pdf(html_str, path, "T")
    st = verify.pdf_structure_check(path)
    assert st["empty_tags"] == 0 and st["heading_order_problems"] == 0 and st["reading_order_jumps"] == []
    import pymupdf
    assert [p.get_text() for p in pymupdf.open(path)] == [p.get_text() for p in pymupdf.open(raw)]


def test_reading_order_check_finds_a_two_column_list(tmp_path):
    import weasyprint
    from pdfa11y import verify
    items = "".join(f"<li>Item number {i}</li>" for i in range(1, 21))
    path = str(tmp_path / "cols.pdf")
    weasyprint.HTML(string=f'<html lang="en"><title>T</title><ol style="columns: 2">{items}</ol>').write_pdf(
        path, pdf_variant="pdf/ua-1")
    jumps = verify.reading_order_jumps(path)
    assert len(jumps) == 1 and "11" in jumps[0]["text"]


def test_wrapped_cell_lines_become_one_tag(tmp_path):
    """Each line of a wrapped cell was its own tag, so the next cell started 'above' it (Panorama)."""
    import pikepdf
    from pdfa11y import render
    html_str = ('<html lang="en"><title>T</title><table><tr><th scope="row" style="width:3em">Not constrained at all</th>'
                '<td>1</td></tr></table>')
    path = str(tmp_path / "t.pdf")
    render.render_pdf(html_str, path, "T")
    pdf = pikepdf.open(path)

    def spans(e, out):
        if isinstance(e, pikepdf.Array):
            for x in e:
                spans(x, out)
        elif isinstance(e, pikepdf.Dictionary) and "/S" in e:
            if str(e.S) == "/TH":
                k = e.K
                out.extend(x for x in (k if isinstance(k, pikepdf.Array) else [k]))
            elif "/K" in e:
                spans(e.K, out)
        return out
    kids = spans(pdf.Root.StructTreeRoot.K, [])
    assert len(kids) == 1 and len(kids[0].K) == 1        # one span, one piece of marked content, every line
    import pymupdf
    assert pymupdf.open(path)[0].get_text().split() == "Not constrained at all 1".split()


def test_lms_checks_do_not_flag_length():
    """A reading's length can't change without changing the author's text, so it isn't flagged."""
    from pdfa11y import verify
    html = "<main><p>" + "word " * 9000 + "</p></main>"
    assert verify.lms_checks(html) == []


def test_pictures_are_not_empty_tags_and_numbers_follow_tag_order(tmp_path):
    """Panorama: a wrapper tag around a picture counts as empty, and a page whose marked-content numbers don't
    go up in tag order (WeasyPrint draws pictures last) gets "Check reading order"."""
    import base64
    import io
    import weasyprint
    import pymupdf
    from PIL import Image
    from pdfa11y import render, verify
    b = io.BytesIO(); Image.new("RGB", (60, 40), (200, 0, 0)).save(b, "PNG")
    src = "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()
    html_str = (f'<html lang="en"><title>T</title><h1>T</h1><p>Before the picture.</p><figure><img src="{src}" '
                f'alt="A red box"><figcaption>Figure 1. Red.</figcaption></figure><p>After.</p>'
                f'<p><img src="{src}" alt="Another red box"></p>')
    raw = str(tmp_path / "raw.pdf")
    weasyprint.HTML(string=html_str).write_pdf(raw, pdf_variant="pdf/ua-1")
    st = verify.pdf_structure_check(raw)
    assert st["mcid_order_pages"] == [1] and st["empty_tags"] > 0
    out = str(tmp_path / "o.pdf")
    render.render_pdf(html_str, out, "T")
    st = verify.pdf_structure_check(out)
    assert st["mcid_order_pages"] == [] and st["empty_tags"] == 0 and st["figures_with_alt"] == 2
    # the page looks exactly the same
    assert pymupdf.open(out)[0].get_pixmap(dpi=40).samples == pymupdf.open(raw)[0].get_pixmap(dpi=40).samples


def test_heading_text_sits_in_the_heading_tag(tmp_path):
    """Panorama reports a heading whose only content is one span (H > Span > one piece) as an empty tag."""
    import pikepdf
    import weasyprint
    from pdfa11y import render, verify
    html_str = '<html lang="en"><title>T</title><h1>Short title</h1><p>Body text.</p><h2>Part</h2><p>More.</p>'
    raw = str(tmp_path / "raw.pdf")
    weasyprint.HTML(string=html_str).write_pdf(raw, pdf_variant="pdf/ua-1")
    assert verify.pdf_structure_check(raw)["empty_tags"] >= 2
    path = str(tmp_path / "o.pdf")
    render.render_pdf(html_str, path, "T")
    assert verify.pdf_structure_check(path)["empty_tags"] == 0
    pdf = pikepdf.open(path)
    found = []

    def walk(e):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x)
        elif isinstance(e, pikepdf.Dictionary) and "/S" in e:
            if str(e.S) in ("/H1", "/H2"):
                found.append(e)
            elif "/K" in e:
                walk(e.K)
    walk(pdf.Root.StructTreeRoot.K)
    assert len(found) == 2
    for h in found:
        kids = h.K if isinstance(h.K, pikepdf.Array) else [h.K]
        assert all(isinstance(k, int) for k in kids) and "/Pg" in h


def test_table_row_broken_across_pages_is_joined():
    """The rest of a cell at the top of the next page, with the points column blank, joins the row above."""
    from pdfa11y.extract_digital import _merge_split_tables
    from pdfa11y.model import Block
    a = Block("table", rows=[["What", "Points"], ["Quiz", "5"],
                             ["<p>Project:</p><ul><li>Final submission on the Discussion</li></ul>", "28"]],
              header_rows=1, page=2)
    b = Block("table", rows=[["<p>Board (LSA 14), and the text.</p><p>Notes: more.</p>", ""], ["Total", "100%"]],
              header_rows=0, page=3)
    out = _merge_split_tables([a, b])
    assert len(out) == 1 and len(out[0].rows) == 4
    assert out[0].rows[2] == ["<p>Project:</p><ul><li>Final submission on the Discussion Board (LSA 14), and the "
                              "text.</li></ul><p>Notes: more.</p>", "28"]
    # a complete row followed by a row with a blank cell stays two rows
    c = Block("table", rows=[["What", "Points"], ["Quiz.", "5"]], header_rows=1, page=2)
    d = Block("table", rows=[["Extra credit", ""]], header_rows=0, page=3)
    assert len(_merge_split_tables([c, d])[0].rows) == 3


def test_html_table_headers_have_scope_and_stay_short():
    from pdfa11y import render, verify
    from pdfa11y.model import Document, Block
    doc = Document(title="T", lang="en", blocks=[], source_kind="born-digital", source_name="t.pdf")
    grid = Block("table", rows=[["A", "93-100", "A-", "90-92"], ["B", "83-86", "", ""]], header_rows=0)
    grid.pair_headers = True
    long = Block("table", rows=[["Assignment", "Points"], ["A very long description of the assignment " * 4, "10"],
                                ["Quiz", "5"]], header_rows=1)
    doc.blocks = [Block("heading", text="T", level=1), grid, long]
    html_str = render.render_html(doc, {}, {})
    rules = {i["rule"] for i in verify.lms_checks(html_str)}
    assert "th-no-scope" not in rules and "th-too-long" not in rules
    assert "<th></th>" not in html_str and '<th scope="row" id=' in html_str
    assert {i["rule"] for i in verify.lms_checks('<table><tr><th>X</th></tr></table>')} >= {"th-no-scope"}


def test_link_text_sits_directly_in_the_link_tag(tmp_path):
    """Raised or lowered text inside a link got its own tag nested in the Link; Panorama reports
    "Check reading order" for that (confirmed with test copies of a journal article)."""
    import weasyprint
    import pymupdf
    from pdfa11y import render, verify
    html_str = ('<html lang="en"><title>T</title><h1>T</h1><p><a href="https://example.org/x">M. Duvail, '
                'UO<sub>2</sub><sup>2+</sup> structure in solvent</a>.</p>')
    raw = str(tmp_path / "raw.pdf")
    weasyprint.HTML(string=html_str).write_pdf(raw, pdf_variant="pdf/ua-1")
    assert verify.pdf_structure_check(raw)["nested_link_pages"] == [1]
    path = str(tmp_path / "o.pdf")
    render.render_pdf(html_str, path, "T")
    st = verify.pdf_structure_check(path)
    assert st["nested_link_pages"] == [] and st["empty_tags"] == 0 and st["mcid_order_pages"] == []
    assert [p.get_text() for p in pymupdf.open(path)] == [p.get_text() for p in pymupdf.open(raw)]
    assert len(pymupdf.open(path)[0].get_links()) == len(pymupdf.open(raw)[0].get_links())


def _elems(pdf):
    import pikepdf
    out = []

    def walk(e, parent):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x, parent)
        elif isinstance(e, pikepdf.Dictionary) and "/S" in e:
            out.append((e, parent))
            if "/K" in e:
                walk(e.K, e)
    walk(pdf.Root.StructTreeRoot.K, None)
    return out


def _attr(e, owner):
    import pikepdf
    a = e.get("/A")
    for x in (list(a) if isinstance(a, pikepdf.Array) else [a]) if a is not None else []:
        if isinstance(x, pikepdf.Dictionary) and str(x.get("/O", "")) == owner:
            return x
    return {}


def test_pac_table_headers_spans_and_placement(tmp_path):
    """PAC (axes4): a corner header over a column of row labels was linked to nothing ("Table header cell has
    no associated subcells"); bare Spans in captions and Figures without Placement Block were warnings."""
    import base64
    import io
    import pikepdf
    import pymupdf
    import weasyprint
    from PIL import Image
    from pdfa11y import render
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "orange").save(buf, "PNG")
    img = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    html_str = ('<html lang="en"><title>T</title><table><caption>Table 1 Samples</caption><thead>'
                '<tr><th scope="colgroup" colspan="2">Sample</th><th scope="col">Size</th></tr>'
                '<tr><th scope="col">Name</th><th scope="col">Count</th><th scope="col">nm</th></tr></thead>'
                '<tbody><tr><th scope="row">A</th><td>1</td><td>2</td></tr>'
                '<tr><th scope="row">B</th><td>3</td><td>4</td></tr></tbody></table>'
                f'<figure><img src="{img}" alt="An orange box"><figcaption>Fig. 1. An orange box.'
                '<details><summary>Image description</summary><p>Plain orange.</p></details></figcaption></figure>')
    raw = str(tmp_path / "raw.pdf")
    weasyprint.HTML(string=html_str).write_pdf(raw, pdf_variant="pdf/ua-1")
    path = str(tmp_path / "o.pdf")
    render.render_pdf(html_str, path, "T")
    pdf = pikepdf.open(path)
    els = _elems(pdf)
    # every header cell is named by some cell's Headers, and every ID can be looked up
    ths = [e for e, _ in els if str(e.S) == "/TH"]
    named = {str(h) for e, _ in els if str(e.S) in ("/TH", "/TD") for h in _attr(e, "/Table").get("/Headers", [])}
    assert ths and all(str(t.ID) in named for t in ths)
    ids = pikepdf.NameTree(pdf.Root.StructTreeRoot.IDTree)
    assert all(str(t.ID) in ids for t in ths)
    by_text = {}
    for t in ths:
        by_text[str(_attr(t, "/Table").get("/Scope"))] = by_text.get(str(_attr(t, "/Table").get("/Scope")), 0) + 1
    assert by_text == {"/Column": 5, "/Row": 2}
    # the spanning "Sample" header covers both of its columns: the Count cells name it
    sample_id = str(ths[0].ID)
    tds = [e for e, _ in els if str(e.S) == "/TD"]
    assert sample_id in [str(h) for h in _attr(tds[0], "/Table").Headers]
    # no bare Span straight inside a grouping tag; the picture is a block
    assert not [1 for e, p in els if str(e.S) == "/Span" and p is not None
                and str(p.S) in ("/Caption", "/Div", "/NonStruct", "/Part")]
    figs = [e for e, _ in els if str(e.S) == "/Figure"]
    assert figs and all(str(_attr(f, "/Layout").get("/Placement")) == "/Block" for f in figs)
    # nothing on the page changed
    assert [p.get_text() for p in pymupdf.open(path)] == [p.get_text() for p in pymupdf.open(raw)]


def test_inline_math_is_not_wrapped_in_a_paragraph(tmp_path):
    """PR 66 wrapped the spans of an inline <sub> (a NonStruct inside a P) in a new P: a paragraph inside a
    paragraph (PAC: 1,949 "Possibly inappropriate use of a P" on a math article)."""
    import pikepdf
    from pdfa11y import render
    html_str = ('<html lang="en"><title>T</title><p>The family <em>X</em><sub><em>X</em><em>t</em></sub> has '
                'class 2<em>c</em><sub>1</sub>(<em>L</em>).</p>'
                '<figure><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="A dot">'
                '<figcaption>Fig. 1. A dot.</figcaption></figure>')
    path = str(tmp_path / "m.pdf")
    render.render_pdf(html_str, path, "T")
    pdf = pikepdf.open(path)
    els = _elems(pdf)

    def inside_p(e):
        p = e.get("/P")
        while isinstance(p, pikepdf.Dictionary) and "/S" in p:
            if str(p.S) == "/P":
                return True
            p = p.get("/P")
        return False
    assert not [1 for e, _ in els if str(e.S) == "/P" and inside_p(e)]
    assert not [1 for e, p in els if str(e.S) == "/Span" and p is not None and str(p.S) == "/Caption"]


def test_dotted_contents_table_becomes_a_contents_list():
    """A printed contents page read as a grid with a cell per leader dot (22-26 columns, off the page)."""
    from pdfa11y.extract_digital import _toc_tables
    from pdfa11y.model import Block
    dots = ["."] * 20
    rows = [["Contents"] + [""] * 22,
            ["1", "Introduction"] + dots + ["2"],
            ["1.1", "Background and main results . . . ."] + dots + ["2"],
            ["1.2", "Outline of the proof of the main theorem"] + dots + ["11"],
            ["2", "Calabi-Yau metrics with torus symmetry"] + dots + ["16"]]
    out = _toc_tables([Block("table", rows=rows, header_rows=1, page=3), Block("para", text="Next", page=4)])
    assert [b.kind for b in out] == ["heading", "toc", "para"]
    assert out[0].text == "Contents" and out[0].level == 1
    assert out[1].items == ["1 Introduction – page 2", "1.1 Background and main results – page 2",
                            "1.2 Outline of the proof of the main theorem – page 11",
                            "2 Calabi-Yau metrics with torus symmetry – page 16"]
    # an ordinary data table with a few dots is left alone
    data = [["Name", "Value"], ["a", "."], ["b", "2"], ["c", "3"]]
    assert _toc_tables([Block("table", rows=data, header_rows=1)])[0].kind == "table"


def test_plain_text_email_becomes_a_link():
    from pdfa11y import allowed_changes, render
    h = render.fix_links("E-mail: songsun@zju.edu.cn. Also <a href=\"mailto:x@y.org\">x@y.org</a>.")
    assert h.count("<a ") == 2 and 'href="mailto:songsun@zju.edu.cn" data-a11y="email-link">songsun@zju.edu.cn</a>.' in h
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(f'<html lang="en"><title>T</title><body><p>{h}</p></body></html>', "html.parser")
    a = soup.select_one('a[data-a11y="email-link"]')
    assert a.get_text() == "songsun@zju.edu.cn"
    assert "email_links" in dict((k, 1) for k, *_ in allowed_changes.itemized())


def test_contents_pieces_join_in_page_order_with_title_and_links():
    """Math article: the contents came out as two lists with the page number "2" (and a page-foot licence line)
    between them, a column read after the next page's, "Contents" lost (it was the table's header row),
    a stray " ." left on an entry, and no links (headings read "1.1. Background", entries "1.1 Background")."""
    from pdfa11y import render
    from pdfa11y.extract_digital import _toc_tables
    from pdfa11y.model import Block, Document
    d = ["."] * 20
    t1 = Block("table", rows=[["1", "Introduction", "2"],
                              ["1.1", "Background and main results . . . ."] + d + ["2"],
                              ["1.2", "Outline of the proof of the main theorem ."] + d + ["6"],
                              ["2", "Calabi-Yau metrics", "7"]], page=1)
    t1.header_spans = [[("Contents", 0, 3)]]
    t2 = Block("table", rows=[["5", "Perturbation"] + d + ["89"], ["References", "131"],
                              ["5.1", "Framework . . ."] + d + ["90"]], page=2)
    t3 = Block("table", rows=[["4.2", "Kähler geometry . . ."] + d + ["66"], ["4.3", "Scales"] + d + ["76"],
                              ["4.4", "Estimates"] + d + ["82"]], header_rows=1, page=2)
    out = _toc_tables([t1, Block("para", text="© The Author(s), 2026.", page=1), Block("para", text="2", page=2),
                       t2, t3, Block("heading", text="1. Introduction", level=1, page=2)])
    assert [b.kind for b in out] == ["heading", "toc", "para", "para", "heading"]
    assert out[0].text == "Contents" and [b.text for b in out[2:4]] == ["© The Author(s), 2026.", "2"]
    assert out[1].items == ["1 Introduction – page 2", "1.1 Background and main results – page 2",
                            "1.2 Outline of the proof of the main theorem – page 6", "2 Calabi-Yau metrics – page 7",
                            "4.2 Kähler geometry – page 66", "4.3 Scales – page 76", "4.4 Estimates – page 82",
                            "5 Perturbation – page 89", "5.1 Framework – page 90", "References – page 131"]
    doc = Document(title="T", lang="en", source_name="t.pdf", source_kind="born-digital", blocks=out + [
        Block("heading", text="1.1. Background and main results", level=2, page=2)])
    h = render.render_html(doc, {}, {})
    assert h.count('<a href="#') >= 2 and ">1.1 Background and main results</a>" in h


def test_page_number_beside_running_header_and_math_headings_and_controls():
    from pdfa11y.extract_digital import _strip_controls, _toc_headings
    from pdfa11y.model import Block
    blocks = [Block("para", text="4.1. Construction of a family of 𝐶2, 𝛼-Kähler structures", page=57),
              Block("para", text="On the \x02𝑋𝑡 side", html="On the \x02<em>𝑋𝑡</em> side", page=57),
              Block("list", items=["a \x07b"], page=57)]
    out = _toc_headings(blocks, [[1, "4 Neck", 56], [2, "4.1 Construction of a family of C2,α-Kähler structures", 57]])
    assert out[0].kind == "heading" and out[0].level == 2
    out = _strip_controls(out)
    assert out[1].text == "On the 𝑋𝑡 side" and out[1].html == "On the <em>𝑋𝑡</em> side" and out[2].items == ["a b"]
    assert _strip_controls([Block("para", text="class\x022𝜋")])[0].text == "class 2𝜋"


def test_page_number_on_the_running_header_line_is_an_artifact(tmp_path):
    """Math article: "2   S. Sun and R. Zhang" at the top of each page; the number was read as a paragraph."""
    import pymupdf
    from pdfa11y.extract_digital import build_document
    path = str(tmp_path / "rh.pdf")
    d = pymupdf.open()
    for n in range(1, 6):
        p = d.new_page()
        p.insert_text((72, 40), str(n), fontsize=9)
        p.insert_text((300, 40), "S. Sun and R. Zhang" if n % 2 == 0 else "Forum of Mathematics, Pi", fontsize=9)
        p.insert_text((72, 120), f"Body text of page {n} about collapsing metrics and degenerations.", fontsize=11)
    d.save(path)
    doc = build_document(path, "rh.pdf")
    texts = [b.text.strip() for b in doc.blocks if b.kind == "para"]
    assert not [t for t in texts if t.isdigit()], texts
    assert any("Body text of page 3" in t for t in texts)


def test_run_in_section_title_becomes_its_own_heading():
    """Math article: "4.1.1. Kähler metrics on 𝑆1-bundles away from P For 𝑇≫1, we define …" was one paragraph."""
    from pdfa11y.extract_digital import _toc_headings
    from pdfa11y.model import Block
    toc = [[1, "4 Neck", 56], [2, "4.1 Construction of a family of C2,α-Kähler structures", 57],
           [3, "4.1.1 Kähler metrics on S1-bundles away from P", 57]]
    blocks = [Block("para", text="4.1. Construction of a family of 𝐶2, 𝛼-Kähler structures", page=57),
              Block("para", text="4.1.1. Kähler metrics on 𝑆1-bundles away from P For 𝑇≫1, we define",
                    html="<strong>4.1.1. Kähler metrics on <em>𝑆</em>1-bundles away from P</strong> For "
                         "<em>𝑇</em>≫1, we define", page=57)]
    out = _toc_headings(blocks, toc)
    assert [(b.kind, b.level, b.text) for b in out] == [
        ("heading", 2, "4.1. Construction of a family of 𝐶2, 𝛼-Kähler structures"),
        ("heading", 3, "4.1.1. Kähler metrics on 𝑆1-bundles away from P"),
        ("para", 0, "For 𝑇≫1, we define")]
    assert out[2].html == "For <em>𝑇</em>≫1, we define"


def test_run_in_titles_with_bold_math_and_broken_outline_codes():
    """6.3.3 left a stray ")" in the next paragraph; 6.4's outline title held an escape code ('"0362')."""
    from pdfa11y import render
    from pdfa11y.extract_digital import _toc_headings
    from pdfa11y.model import Block
    toc = [[2, "6.3 Construction", 112], [3, "6.3.3 Construction of ω(t)", 116],
           [2, '6.4 Global weighted analysis on "0362Xt and the proof of the main theorem', 124]]
    blocks = [Block("para", text="6.3.3. Construction of 𝝎(𝒕) We will divide a neighborhood",
                    html="<strong>6.3.3. Construction of <em>𝝎</em>(<em>𝒕</em></strong><strong>)</strong> We will "
                         "divide a neighborhood", page=116),
              Block("para", text="6.4. Global weighted analysis on 𝑿𝒕and the proof of the main theorem We are now",
                    html="<em><strong>6.4.</strong></em> <em><strong>Global weighted analysis on</strong></em> "
                         "<strong></strong><em>𝑿</em><sub><em><strong>𝒕</strong></em></sub><em><strong>and the proof "
                         "of the main theorem</strong></em> We are <em>now</em>", page=124)]
    out = _toc_headings(blocks, toc)
    assert [(b.kind, b.level) for b in out] == [("heading", 3), ("para", 0), ("heading", 2), ("para", 0)]
    assert out[1].html == "We will divide a neighborhood" and out[3].html == "We are <em>now</em>"
    assert render._toc_key("4.1.1 Kähler metrics on 𝑆1-bundles") == render._toc_key("4.1.1. Kähler metrics on 𝑺1-bundles")


def test_download_stamp_up_the_page_edge_is_page_furniture(tmp_path):
    """A publisher's "Downloaded from ... by <institution> on <date>" stamp up the side of every page is an
    artifact, like a running footer (even when it mentions a Creative Commons licence); a sideways table in the
    middle of a page is not; keywords "a,b" equal "a, b"."""
    import pymupdf
    from pdfa11y import verify
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    stamp = ("Downloaded from https://example.org/doi/10.1000/xyz.123 by A University, Wiley Online Library on "
             "[15/12/2026]. OA articles are governed by the applicable Creative Commons License")
    for k in range(3):
        p = d.new_page()
        p.insert_text((72, 90), f"Section {k + 1}", fontsize=15)
        p.insert_text((72, 120), f"This is the body text of page {k + 1}, which says something useful.", fontsize=11)
        p.insert_text((585, 760), stamp, fontsize=5, rotate=90)
    d.set_metadata({"title": "Stamped Article", "keywords": "Faculty learning,Extended reality,STEM"})
    path = str(tmp_path / "s.pdf")
    d.save(path)
    lines = verify.original_pdf_lines(path)
    stamps = verify.download_stamps(lines)
    assert len(stamps) == 3 and all(lines[i][5] for i in stamps)
    assert not verify.attribution_notices(lines)
    r = remediate(path, str(tmp_path / "out"), name="s", ai=False)
    assert r["content_check"]["identical"], r["content_check"]["unexplained"][:5]
    assert r["attribution_check"]["ok"], r["attribution_check"]
    # the same words in the middle of one page, sideways, are content
    assert not verify.download_stamps([(1, 100, 400, 800, "Table 2: results by state", True)])


def test_sideways_landscape_table_is_kept(tmp_path, monkeypatch):
    """A landscape table printed sideways on a portrait page (with its caption and notes) is read turned upright:
    its text is in the copy, as a table, and a download stamp up the page edge stays out."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    land = pymupdf.open()
    lp = land.new_page(width=782, height=595)
    lp.insert_text((50, 60), "Table 3. Long-run effects of climate change on growth", fontsize=9)
    rows = [["Measure", "Real GSP", "Per Capita", "Employment", "Per Worker"]] + \
        [[f"Row {i}", f"-0.0{i}91***", f"(0.0{i}08)", f"0.{i}092", f"-0.{i}245"] for i in range(1, 9)]
    y = 90
    for r in rows:
        for x, c in zip([50, 200, 320, 440, 560], r):
            lp.insert_text((x, y), c, fontsize=8)
        y += 18
    lp.draw_line((45, 78), (700, 78))
    lp.draw_line((45, y - 10), (700, y - 10))
    lp.insert_text((50, y + 10), "Notes: standard errors in parentheses; stars mark significance levels.", fontsize=7)
    d = pymupdf.open()
    for k in range(3):
        p = d.new_page(width=595, height=782)
        if k == 1:
            p.show_pdf_page(p.rect, land, 0, rotate=90)
        else:
            p.insert_text((72, 90), f"Section {k + 1}", fontsize=15)
            p.insert_text((72, 120), f"Body text of page {k + 1} explains the results in plain words.", fontsize=11)
        p.insert_text((585, 700), "Downloaded from academic.example.org/ooec/article/doi/10.1093/x/6824397 by A "
                      "University user on 15 December 2026", fontsize=6, rotate=90)
    path = str(tmp_path / "side.pdf")
    d.save(path)
    from pdfa11y import extract_digital
    made, real = [], extract_digital._upright_copy
    monkeypatch.setattr(extract_digital, "_upright_copy", lambda *a: made.append(real(*a)) or made[-1])
    r = remediate(path, str(tmp_path / "out"), name="s", ai=False)
    # the upright copy of the whole PDF is made in the run's own folder and removed after reading
    assert made[0][0].startswith(str(tmp_path / "out")) and not os.path.exists(made[0][0])
    assert r["content_check"]["identical"], r["content_check"]["unexplained"][:5]
    h = open(r["outputs"]["html"]).read()
    assert h.count("<table") == 1 and "-0.0391***" in h and "Notes:" in h and "Downloaded" not in h
    assert r["allowed_changes_check"]["ok"] and r["pdf_text_check"]["identical"]


def test_wide_sideways_table_fits_a_landscape_page_and_running_head_stays_furniture(tmp_path):
    """A 13-column landscape table read from two sideways pages prints on landscape pages of the accessible PDF
    (no column runs off the page), and the running head those pages carried still counts as page furniture."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    land = pymupdf.open()
    lp = land.new_page(width=782, height=595)
    lp.insert_text((40, 60), "Table 3. Long-run effects of climate change on growth", fontsize=9)
    rows = [["Measure"] + [f"{k * 10} Year MA" for k in range(2, 14)]] + \
        [[f"Row {i}"] + [f"-0.{i}{c:02d}1***" for c in range(12)] for i in range(1, 15)]
    y = 90
    for r in rows:
        for j, c in enumerate(r):
            lp.insert_text((40 + 56 * j, y), c, fontsize=7)
        y += 18
    lp.draw_line((35, 78), (760, 78))
    lp.draw_line((35, y - 10), (760, y - 10))
    lp.insert_text((40, y + 10), "Notes: standard errors in parentheses.", fontsize=7)
    d = pymupdf.open()
    for k in range(11):
        p = d.new_page(width=595, height=782)
        if k in (4, 6):
            p.show_pdf_page(p.rect, land, 0, rotate=90)
        else:
            p.insert_text((72, 120), f"Section {k + 1}", fontsize=15)
            for i in range(8):
                p.insert_text((72, 150 + 16 * i), f"Body text of page {k + 1} line {i} explains the results.",
                              fontsize=11)
        if k % 2 == 0:
            p.insert_text((250, 40), "Mohaddes et al.", fontsize=8)
        p.insert_text((540, 40), str(k + 3), fontsize=8)
    path = str(tmp_path / "wide.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="w", ai=False)
    assert r["content_check"]["identical"], r["content_check"]["unexplained"][:5]
    assert r["pdf_text_check"]["identical"]
    h = open(r["outputs"]["html"]).read()
    assert h.count("<table") == 2 and "Mohaddes" not in h
    out = pymupdf.open(r["outputs"]["pdf"])
    assert any(pg.rect.width > pg.rect.height for pg in out)
    for pg in out:
        assert not [w for w in pg.get_text("words") if w[2] > pg.rect.width + 0.5]


def _table_page(path, cells, rules, extra_pages=2):
    import pymupdf
    d = pymupdf.open()
    for k in range(extra_pages + 1):
        p = d.new_page(width=595.3, height=782.4)
        if k == 1:
            for x, y, t, bold in cells:
                p.insert_text((x, y + 6.8), t, fontsize=8, fontname="hebo" if bold else "helv")
            for y in rules:
                p.draw_rect(pymupdf.Rect(45.4, y, 549.9, y + 0.6), color=None, fill=(0, 0, 0))
            y0 = 460
        else:
            y0 = 80
        for i in range(12):
            p.insert_text((45.4, y0 + 11.45 * i), f"Plain body text of the article, line {i}, explains the method.", fontsize=9)
    d.save(path)


def test_table_with_wrapped_cells_and_cited_references_stays_one_table(tmp_path):
    """Borderless tables whose cells wrap to a second line ("[B, 128," / "1024]"), whose first column cites
    references ("[22]"), or whose header label sits over long left-aligned names stay one table, row by row."""
    from pdfa11y.pipeline import remediate
    X = [50.3, 113.1, 190.0, 255.3, 307.0, 387.5, 434.2, 505.5]
    cells = [(45.4, 34.3, "TABLE 2 | Layer settings of the model.", True)]
    for x, t in zip(X, ["Stage", "Layer type", "Kernel", "Units", "Map size", "Activation", "Output", "Weights"]):
        cells.append((x, 60, t, True))
    rows = [("Input stage", "Filter bank", "1 x 15", "64", "[B, 64,", "ReLU", "[B, 64,", "9728"),
            ("Branch one", "Conv + Conv", "1 x 1,", "32", "[B, 32,", "ReLU", "[B, 32,", "32896"),
            ("Branch two", "Conv + Conv", "1 x 1,", "64", "[B, 64,", "ReLU", "[B, 64,", "144768"),
            ("Fusion", "Pool + conv", "1 x 1", "128", "[B, 128,", "Softmax", "[B, 128,", "16512")]
    y = 77.8
    for r in rows:
        for x, t in zip(X, r):
            cells.append((x, y, t, False))
        for x, t in ((190.0, "1 x 3"), (307.0, "1024]"), (434.2, "1024]")):
            cells.append((x, y + 11.45, t, False))
        y += 25.2
    cells.append((45.4, 200, "TABLE 3 | Comparison with earlier methods.", True))
    for x, t in ((50.3, "Reference"), (191.6, "Method"), (331.3, "Accuracy"), (392.4, "Precision"), (453.8, "Recall")):
        cells.append((x, 224, t, True))
    y = 238
    for ref, m, vals in (("[22]", "Deep learning", "90.76 89.23 91.05"), ("[23]", "Deep metric learning", "86.68 85.17 87.02"),
                         ("[24]", "Convolutional network on short time", "92.63 93.58 91.85"),
                         ("[26]", "Transfer learning", "85.41 84.06 86.25"), ("This paper", "Our model", "94.31 95.17 93.69")):
        cells += [(50.3, y, ref, False), (98.8, y, m, False)]
        cells += [(x, y, v, False) for x, v in zip((340.9, 402.1, 456.9), vals.split())]
        y += 13.9
    path = str(tmp_path / "t.pdf")
    _table_page(path, cells, (49.4, 74.3, 182.0, 215.5, 233.0, 310.0))
    r = remediate(path, str(tmp_path / "out"), name="t", ai=False)
    assert r["content_check"]["identical"], r["content_check"]["unexplained"][:5]
    assert r["pdf_text_check"]["identical"]
    h = open(r["outputs"]["html"]).read()
    assert h.count("<table") == 2
    assert "<td>[B, 128, 1024]</td>" in h and "<td>1 x 1, 1 x 3</td>" in h
    assert "<td>Convolutional network on short time</td>" in h and ">Method<" in h


def test_page_of_drawn_ink_only_becomes_a_picture(tmp_path):
    """Handwritten notes in digital ink (drawn strokes, no text, no pictures) don't crash the PDF step: each page's
    drawing is kept as one picture that needs a description."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    p = d.new_page()
    for k in range(20):
        p.draw_bezier((50 + k * 10, 100), (80 + k * 10, 60), (90 + k * 10, 160), (100 + k * 10, 120), width=1.5)
    path = str(tmp_path / "ink.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="ink", ai=False)
    assert r["pdf_structure"]["figures"] == 1 and r["content_check"]["identical"]


def test_table_with_no_rows_is_left_out():
    from pdfa11y import render
    from pdfa11y.model import Block, Document
    doc = Document(title="t", lang="en", blocks=[Block("para", text="Hello.", html="Hello."), Block("table", rows=[])],
                   source_name="t.pdf", source_kind="born-digital")
    assert "<table" not in render.render_html(doc, {}, {})


def test_fillable_form_fields_are_counted(tmp_path):
    """A fillable form's boxes are counted by kind, so the report can say how many the copies keep."""
    import pymupdf
    from pdfa11y.pipeline import form_fields
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 72), "Your name", fontsize=11)
    w = pymupdf.Widget()
    w.field_type, w.field_name, w.rect = pymupdf.PDF_WIDGET_TYPE_TEXT, "name", pymupdf.Rect(150, 60, 350, 80)
    p.add_widget(w)
    path = str(tmp_path / "form.pdf")
    d.save(path)
    assert form_fields(path) == {"count": 1, "kinds": {"text": 1}, "xfa": None}
    assert form_fields(str(tmp_path / "missing.pdf"))["count"] == 0


def test_footnotes_under_a_rule_are_separate_and_the_paragraph_continues(tmp_path):
    """Footnotes under a short rule (small type, each starting with a smaller number) become one paragraph each,
    after the paragraph they interrupt; the text cut by the page break is joined when the next page starts at the
    margin (a new paragraph would be indented)."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    p = d.new_page(width=420, height=640)
    y = 60
    for k in range(14):
        p.insert_text((66 if k == 0 else 54, y), f"line {k} of the long paragraph about royal visits to London", fontsize=10)
        y += 13
    p.insert_text((54, y), "the last line on this page is cut by", fontsize=10)
    p.draw_line((54, 520), (114, 520), width=0.5)
    p.insert_text((63, 532), "1", fontsize=5.3)
    p.insert_text((66, 532), "See the report on royal visits, London, 1881, and the", fontsize=8)
    p.insert_text((54, 542), "later correspondence on precedence.", fontsize=8)
    p.insert_text((63, 554), "2", fontsize=5.3)
    p.insert_text((66, 554), "Ibid., pp. 12-14.", fontsize=8)
    p2 = d.new_page(width=420, height=640)
    p2.insert_text((54, 60), "the page break and goes on with more words here", fontsize=10)
    p2.insert_text((54, 73), "and it ends at last.", fontsize=10)
    path = str(tmp_path / "fn.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="fn", ai=False)
    assert r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    h = open(r["outputs"]["html"]).read()
    notes = re.findall(r'<p class="footnote">(.*?)</p>', h)
    assert len(notes) == 2 and notes[1].endswith("Ibid., pp. 12-14.")
    assert re.search(r"cut by\s+the page break", re.sub(r"<[^>]+>", "", h))
    assert h.index("and it ends at last.") < h.index('<p class="footnote">')


def test_note_cut_at_the_page_foot_goes_on_in_the_next_notes_not_the_text(tmp_path):
    """A note cut off at the bottom of a page continues at the top of the next page's notes, never in the next
    page's body text; the body text cut by the same page break joins its own paragraph."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    for pg in range(2):
        p = d.new_page(width=420, height=640)
        y = 60
        first = "for hunting and more words about the court" if pg else "Royal visits to London were planned"
        p.insert_text((54 if pg else 66, y), first, fontsize=10)
        for k in range(12):
            y += 13
            p.insert_text((54, y), f"line {k} on page {pg + 1} of the long paragraph about the visits", fontsize=10)
        y += 13
        p.insert_text((54, y), "and this sentence is cut at the foot of" if not pg else "and it ends at last.", fontsize=10)
        p.draw_line((54, 520), (114, 520), width=0.5)
        if not pg:
            p.insert_text((63, 532), "5", fontsize=5.3)
            p.insert_text((66, 532), "See the report on royal visits, London, 1881, and the letters of", fontsize=8)
        else:
            p.insert_text((54, 532), "Martin Geyer, eds, on the royal nation.", fontsize=8)
            p.insert_text((63, 544), "6", fontsize=5.3)
            p.insert_text((66, 544), "Ibid., pp. 12-14.", fontsize=8)
    path = str(tmp_path / "fn2.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="fn2", ai=False)
    assert r["content_check"]["identical"]
    h = open(r["outputs"]["html"]).read()
    notes = [re.sub(r"<[^>]+>", "", n) for n in re.findall(r'<p class="footnote">(.*?)</p>', h)]
    assert len(notes) == 2 and "letters of Martin Geyer" in notes[0] and "hunting" not in notes[0]
    assert re.search(r"cut at the foot of\s+for hunting", re.sub(r"<[^>]+>", "", h))


def test_licence_notice_under_the_notes_stands_alone(tmp_path):
    """A licence notice printed under the notes ('© The Author(s) ...', two lines) is neither a note nor body text:
    the next page's text joins the paragraph cut by the page break, and the cut note goes on in the next notes."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    for pg in range(2):
        p = d.new_page(width=420, height=640)
        y = 60
        first = "of the world were treated as equals at court" if pg else "Royal visits to London were planned"
        p.insert_text((54 if pg else 66, y), first, fontsize=10)
        for k in range(12):
            y += 13
            p.insert_text((54, y), f"line {k} on page {pg + 1} of the long paragraph about the visits", fontsize=10)
        y += 13
        p.insert_text((54, y), "and the rulers" if not pg else "and it ends at last.", fontsize=10)
        p.draw_line((54, 500), (114, 500), width=0.5)
        if not pg:
            p.insert_text((63, 512), "1", fontsize=5.3)
            p.insert_text((66, 512), "See the report on royal visits, London, 1881.", fontsize=8)
            p.insert_text((63, 524), "2", fontsize=5.3)
            p.insert_text((66, 524), "On the court see the letters of", fontsize=8)
            p.insert_text((54, 540), "© The Author(s), 2026. Published by the Press. This is an Open Access article,", fontsize=8)
            p.insert_text((54, 550), "distributed under the terms of the Creative Commons Attribution licence.", fontsize=8)
        else:
            p.insert_text((54, 512), "Martin Geyer, eds, on the royal nation.", fontsize=8)
            p.insert_text((63, 524), "3", fontsize=5.3)
            p.insert_text((66, 524), "Ibid., pp. 12-14.", fontsize=8)
    path = str(tmp_path / "fn3.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="fn3", ai=False)
    assert r["content_check"]["identical"]
    h = open(r["outputs"]["html"]).read()
    plain = re.sub(r"<[^>]+>", "", h)
    notes = [re.sub(r"<[^>]+>", "", n) for n in re.findall(r'<p class="footnote">(.*?)</p>', h)]
    assert len(notes) == 3 and "letters of Martin Geyer" in notes[1]
    assert not any("Creative Commons" in n or "©" in n for n in notes)
    assert re.search(r"and the rulers\s+of the world", plain)
    assert re.search(r"Open Access article,\s+distributed under", plain)


def test_printed_form_boxes_stay_fillable_and_are_named_by_their_question(tmp_path):
    """Answer boxes printed on the page stay fillable in both copies, named by the question above or the label
    beside them; boxes over the page footer and invisible boxes laid over ordinary text are left out."""
    import pymupdf
    import pikepdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    p = d.new_page(width=595, height=842)
    p.insert_text((62, 80), "Course Worksheet", fontsize=16)
    p.insert_text((62, 120), "Make a note of the journal entry number:", fontsize=11)
    p.draw_line((62, 150), (260, 150), width=0.5)
    p.insert_text((62, 190), "Your name", fontsize=11)
    p.draw_rect(pymupdf.Rect(130, 178, 330, 194), width=0.5)
    p.insert_text((62, 240), "Click the icon to return to the launchpad.", fontsize=11)
    p.draw_rect(pymupdf.Rect(80, 270, 90, 280), width=0.5)
    p.insert_text((96, 279), "I finished the task", fontsize=11)
    p.insert_text((62, 800), "Worksheet footer", fontsize=9)
    def add(kind, name, rect):
        w = pymupdf.Widget()
        w.field_type, w.field_name, w.rect = kind, name, pymupdf.Rect(rect)
        p.add_widget(w)
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "Text1", (62, 134, 260, 150))
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "undefined", (130, 178, 330, 194))
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "undefined_2", (300, 228, 420, 244))      # nothing printed there
    add(pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "Check Box3", (80, 270, 90, 280))
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "Worksheet footer", (62, 790, 530, 805))   # over the footer
    path = str(tmp_path / "form.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="form", ai=False)
    assert r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    assert r["form_fields"]["count"] == 5 and r["form_fields"]["kept"] == 3
    h = open(r["outputs"]["html"]).read()
    labels = re.findall(r'<(?:div|span) class="form-field"><(?:input|select|textarea)[^>]*aria-label="([^"]*)"', h)
    assert labels == ["Make a note of the journal entry number", "Your name", "I finished the task"]
    assert re.search(r'journal entry number:<span class="form-field"><input[^>]*aria-label="Make a note', h)
    with pikepdf.open(r["outputs"]["pdf"]) as pdf:
        tus = [str(a.get("/TU")) for pg in pdf.pages for a in pg.get("/Annots", []) if a.get("/Subtype") == "/Widget"]
        assert tus == labels


def test_form_row_labels_are_cut_to_each_box(tmp_path):
    """On a form row with several labels in one text line, each box takes only the words over it; a bare Yes or
    No box also takes the question printed before the row's boxes; a form tool's field path is never a name."""
    import pymupdf
    from pdfa11y.pipeline import remediate
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((40, 80), "Tax Worksheet", fontsize=16)
    p.insert_text((40, 120), "Your first name and middle initial", fontsize=7)
    p.insert_text((300, 120), "Last name", fontsize=7)
    p.draw_line((40, 140), (560, 140), width=0.5)
    p.insert_text((40, 170), "Did you receive a digital asset?", fontsize=9)
    p.draw_rect(pymupdf.Rect(400, 162, 408, 170), width=0.5)
    p.insert_text((412, 170), "Yes", fontsize=9)
    p.draw_rect(pymupdf.Rect(440, 162, 448, 170), width=0.5)
    p.insert_text((452, 170), "No", fontsize=9)
    p.draw_rect(pymupdf.Rect(40, 192, 48, 200), width=0.5)
    p.insert_text((52, 200), "Single", fontsize=9)
    p.insert_text((40, 230), "You:", fontsize=9)
    p.insert_text((300, 230), "Spouse:", fontsize=9)
    for x in (100, 140, 360, 400):
        p.draw_rect(pymupdf.Rect(x, 222, x + 8, 230), width=0.5)
        p.insert_text((x + 12, 230), "Yes" if x in (100, 360) else "No", fontsize=9)
    def add(kind, name, rect):
        w = pymupdf.Widget()
        w.field_type, w.field_name, w.rect = kind, name, pymupdf.Rect(rect)
        p.add_widget(w)
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "f1_01", (40, 124, 290, 139))
    add(pymupdf.PDF_WIDGET_TYPE_TEXT, "f1_02", (300, 124, 560, 139))
    add(pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "c1_1", (400, 162, 408, 170))
    add(pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "c1_2", (440, 162, 448, 170))
    add(pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "topmostSubform[0].Page1[0].c1_3[0]", (40, 192, 48, 200))
    for i, x in enumerate((100, 140, 360, 400)):
        add(pymupdf.PDF_WIDGET_TYPE_CHECKBOX, f"c1_{4 + i}", (x, 222, x + 8, 230))
    path = str(tmp_path / "rowform.pdf")
    d.save(path)
    r = remediate(path, str(tmp_path / "out"), name="rowform", ai=False)
    assert r["content_check"]["identical"]
    h = open(r["outputs"]["html"]).read()
    labels = re.findall(r'<(?:div|span) class="form-field"><(?:input|select|textarea)[^>]*aria-label="([^"]*)"', h)
    assert labels == ["Your first name and middle initial", "Last name", "Did you receive a digital asset?: Yes",
                      "Did you receive a digital asset?: No", "Single", "You: Yes", "You: No", "Spouse: Yes",
                      "Spouse: No"]


def test_upright_two_column_page_is_not_split_as_a_spread():
    """A single upright page with two text columns is not a spread (its columns are found separately, to read
    them in order on one page); two pages photographed side by side (wider than tall) are split at the gutter."""
    from PIL import Image, ImageDraw
    from pdfa11y.extract_scan import find_gutter

    def page(w, h, cols):
        im = Image.new("L", (w, h), 255)
        dr = ImageDraw.Draw(im)
        for x0, x1 in cols:
            for y in range(int(h * 0.1), int(h * 0.9), 40):
                dr.rectangle((x0, y, x1, y + 14), fill=0)
        return im
    assert find_gutter(page(1700, 2200, [(150, 800), (900, 1550)])) is None
    c = find_gutter(page(1700, 2200, [(150, 800), (900, 1550)]), columns=True)   # read as two columns instead
    assert c is not None and 800 < c < 900
    g = find_gutter(page(2200, 1700, [(100, 1000), (1200, 2100)]))
    assert g is not None and 1000 < g < 1200


def test_symbol_font_bracket_pieces_become_unicode():
    """Tall brackets built from Adobe Symbol's private-use pieces read as the Unicode bracket pieces."""
    from pdfa11y.symbols import fix_text
    assert fix_text("CMSY10", " 1 0 ") == "⎡ 1 0 ⎤"
    assert fix_text("Times", "") == "⎣⎦⎜"


def test_scan_not_headings_chart_labels_and_sentence_starts():
    from pdfa11y.extract_scan import _not_headings
    from pdfa11y.model import Block
    blocks = [Block("heading", text="Space Physics", page=1),
              Block("para", text="Probes and satellites", page=2),
              Block("heading", text="No measurements", page=2),
              Block("para", text="-10 -5", page=2),
              Block("heading", text="Scientists want to know what the unadulterated", page=3),
              Block("para", text="primary cosmic ray flux looks like.", page=3),
              Block("heading", text="Cosmic Rays", page=3)]
    out = _not_headings(blocks)
    assert [(b.kind, b.text) for b in out] == [
        ("heading", "Space Physics"), ("para", "Probes and satellites"), ("para", "No measurements"),
        ("para", "-10 -5"),
        ("para", "Scientists want to know what the unadulterated primary cosmic ray flux looks like."),
        ("heading", "Cosmic Rays")]


def test_scan_not_headings_unit_legend():
    from pdfa11y.extract_scan import _not_headings
    from pdfa11y.model import Block
    blocks = [Block("heading", text="Space Physics", page=1),
              Block("para", text="= Angstrom unit = 10-3 x = x unit = 10-13 meters lkm", page=2),
              Block("heading", text="WAVELENGTH", page=2),
              Block("para", text="1 The Earth's magnetopause turns back most radiation", page=2)]
    assert _not_headings(blocks)[2].kind == "para"


def test_scan_cover_lines_dates_and_split_numbered_titles():
    from pdfa11y.extract_scan import _join_split_caps_titles, _not_headings, _numbered_peers
    from pdfa11y.model import Block
    blocks = [Block("heading", text="Space Physics", page=1, level=1),
              Block("para", text="National Aeronautics and Space Administration", page=1),
              Block("heading", text="America", page=2, level=2),
              Block("para", text="In", page=2), Block("para", text="Space The", page=2), Block("para", text="First", page=2),
              Block("heading", text="Received May 7, 1981", page=4, level=3),
              Block("heading", text="4. QUANTUM COMPUTERS—UNIVERSAL QUANTUM", page=5, level=2),
              Block("para", text="SIMULATORS", page=5),
              Block("para", text="5. CAN QUANTUM SYSTEMS BE", page=6),
              Block("heading", text="SIMULATED?", page=6, level=3),
              Block("heading", text="6. NEGATIVE PROBABILITIES", page=7, level=3),
              Block("heading", text="National Aeronautics and Space Administration", page=9, level=3)]
    out = _not_headings(_join_split_caps_titles(blocks))
    _numbered_peers(out)
    heads = [(b.text, b.level) for b in out if b.kind == "heading"]
    assert heads == [("Space Physics", 1), ("4. QUANTUM COMPUTERS—UNIVERSAL QUANTUM SIMULATORS", 3),
                     ("5. CAN QUANTUM SYSTEMS BE SIMULATED?", 3), ("6. NEGATIVE PROBABILITIES", 3)]


def test_two_table_n_lines_keep_both():
    """A "Table 3: ..." line in the text above the table's own "TABLE 3. ..." caption: the nearer one is the
    caption, the other stays a paragraph (it was lost)."""
    from pdfa11y.extract_digital import _captions
    from pdfa11y.model import Block
    blocks = [Block("para", text="Table 3: experimental Hamiltonian parameters.", page=1),
              Block("para", text="TABLE 3. Parameters employed in the cost Hamiltonian.", page=1),
              Block("table", page=1)]
    out = _captions(blocks)
    assert [b.kind for b in out] == ["para", "table"]
    assert out[0].text.startswith("Table 3:") and out[1].caption.startswith("TABLE 3.")


def test_arxiv_side_stamp_is_kept(tmp_path):
    """arXiv's identifier up the left edge of page 1 is part of the paper as published: kept as text."""
    import pymupdf
    from pdfa11y import extract_digital as ed
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "A Study of Things", fontsize=18)
    for i in range(12):
        p.insert_text((72, 130 + 14 * i), "Body text of the paper continues across the whole line here.", fontsize=11)
    p.insert_text((40, 580), "arXiv:2612.00353v1  [quant-ph]  30 Nov 2026", fontsize=20, rotate=90)
    path = str(tmp_path / "arx.pdf")
    d.save(path)
    doc = ed.build_document(path, "arx.pdf")
    texts = [b.text for b in doc.blocks]
    assert "arXiv:2612.00353v1 [quant-ph] 30 Nov 2026" in texts
    assert next(b for b in doc.blocks if b.kind == "heading").text == "A Study of Things"


def test_form_leader_lines_are_not_a_table():
    """A tax form's numbered lines run out to their amounts with dot leaders: text, not a table."""
    from pdfa11y.extract_digital import _leader_lines
    assert _leader_lines([["21", "Add lines 19 and 20", ". . . . .", ""],
                          ["22", "Subtract line 21 from line 18", ". . .", ""],
                          ["24a", "Add lines 22 and 23", ". . . .", ""]])
    assert not _leader_lines([["Year", "Sales", "Cost"], ["2024", "10", "4"], ["2025", "12", "5"]])


def test_letters_written_apart_are_put_back_in_place():
    """Quartz (PowerPoint on a Mac) writes narrow letters as separate pieces, out of order, with a space where
    each goes: the pieces on one baseline become one line again, without those spaces."""
    from pdfa11y import symbols
    def ch(c, x, w=3.6):
        return {"c": c, "origin": (x, 100.0), "bbox": (x, 93.0, x + w, 102.0)}
    def line(chars):
        return {"dir": (1.0, 0.0), "bbox": (chars[0]["bbox"][0], 93, chars[-1]["bbox"][2], 102),
                "spans": [{"font": "ArialMT", "size": 6.5, "color": 0, "flags": 0, "chars": chars,
                           "origin": chars[0]["origin"], "bbox": (0, 0, 0, 0), "text": ""}]}
    words, letters, x = [], [], 10.0
    for word in ("problems", "with", "complicated", "dynamics", "while", "it", "is"):
        for c in word:
            if c in "li":
                words.append(ch(" ", x, 1.44))            # the placeholder the PDF leaves
                letters.append(line([ch(c, x + 0.02, 1.42)]))
                x += 1.44
            else:
                words.append(ch(c, x))
                x += 3.6
        words.append(ch(" ", x, 1.8))
        x += 1.8
    d = {"blocks": [{"type": 0, "lines": letters}, {"type": 0, "lines": [line(words)]}]}
    assert symbols.placeholder_spaces(d) >= symbols.PLACEHOLDERS_MIN
    out = symbols.regather_scattered(d)
    lines = [l for b in out["blocks"] for l in b["lines"]]
    assert len(lines) == 1
    assert "".join(c["c"] for s in lines[0]["spans"] for c in s["chars"]).strip() == \
        "problems with complicated dynamics while it is"
    # a page without such placeholders is left exactly as it is (a subscript beside its letter, two columns)
    other = {"blocks": [{"type": 0, "lines": [line([ch("x", 10), ch(" ", 13.6, 1.8)]), line([ch("2", 12)])]}]}
    assert symbols.regather_scattered(other) is other and len(other["blocks"][0]["lines"]) == 2


def test_equation_pieces_are_never_headings():
    from pdfa11y.extract_digital import _never_heading
    for t in ("∫", "+ ∫", "= đq", "−ΔS"):
        assert _never_heading(t)
    assert not _never_heading("Entropy and Disorder")


def test_wingdings_bullets_read_as_bullets_only_in_wingdings():
    from pdfa11y.symbols import fix_text
    assert fix_text("XEGDHQ+Wingdings", "\uf0dc") == "•"
    assert fix_text("VBUCHQ+Symbol", "\uf0dc") != "•"      # the same code point is another sign in Symbol


def test_signs_named_by_shape():
    import numpy as np
    from pdfa11y import glyph_shapes
    tri = np.zeros((60, 60), dtype=bool)
    for y in range(60):
        half = y // 2
        tri[y, 30 - half:30 + half + 1] = True
    hole = np.zeros_like(tri)
    for y in range(20, 54):
        half = (y - 20) // 2
        hole[y, 30 - half:30 + half + 1] = True
    assert glyph_shapes.classify(glyph_shapes._square(tri & ~hole)) == "Δ"
    bar = np.ones((6, 60), dtype=bool)
    assert glyph_shapes.classify(glyph_shapes._square(bar)) == "−"
    ell = np.zeros((60, 40), dtype=bool)
    ell[:, :6] = True
    ell[54:, :] = True
    assert glyph_shapes.classify(glyph_shapes._square(ell)) is None       # no clear match: left as given


def test_sub_bullets_become_nested_lists():
    from pdfa11y.extract_digital import _group_lists
    from pdfa11y.model import Block
    from pdfa11y.render import _nested

    def item(t, x, y):
        b = Block("listitem", text=t, page=1)
        b.bullet_x, b.bullet_size, b.y = x, 10, y
        return b
    lst = _group_lists([item("Only applies:", 70, 100), item("Gravity", 85, 112), item("Springs", 85, 124),
                        item("Total work", 70, 136), item("Other column", 300, 100)])[0]
    assert lst.levels == [0, 1, 1, 0, 0]          # a column far to the right is not a sub-list
    html = _nested([f"<li>{t}</li>" for t in lst.items], lst.levels, "ul")
    assert html.startswith("<li>Only applies:<ul><li>Gravity</li><li>Springs</li></ul></li><li>Total work</li>")
