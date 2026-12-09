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


def test_content_check_differences_keep_files_as_drafts(app_env):
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "diff.pdf")
    tok = csrf(client)
    key = re.search(r'name="key_0" value="([^"]+)"', client.get(f"/jobs/{job_id}/review").text).group(1)
    client.post(f"/jobs/{job_id}/review", data={"csrf": tok, "key_0": key, "alt_0": "Gray box", "approved_0": "1"})
    webapp.worker.run_job(webapp.db.claim_next())
    job = webapp.db.get(job_id)
    assert webapp.jobs.review_status(job, webapp.jobs.load_result(job), webapp.jobs.load_review(job_id))["complete"]

    def fail(r):
        r["content_check"]["identical"] = False
        r["content_check"]["unexplained_count"] = 1
        r["content_check"]["unexplained"] = [{"type": "changed", "token": "schedule", "context": "the weekly reading"}]
    _edit_result(webapp, job_id, fail)
    st = lambda: webapp.jobs.review_status(webapp.db.get(job_id), webapp.jobs.load_result(webapp.db.get(job_id)),
                                           webapp.jobs.load_review(job_id))
    assert not st()["complete"] and st()["content_pending"]
    assert "These are drafts" in client.get(f"/jobs/{job_id}/download").text
    page = client.get(f"/jobs/{job_id}/report").text
    assert "Check these differences before using the files" in page and "words are unchanged" in page

    # a person confirms, for this version only
    r = client.post(f"/jobs/{job_id}/report/confirm", data={"csrf": tok, "confirmed": "1"}, follow_redirects=False)
    assert r.status_code == 303
    assert st()["complete"] and st()["diffs_confirmed"]
    assert webapp.db.get(job_id)["status"] == "ready"
    # a confirmation from an earlier version doesn't carry over to a rebuild
    review = webapp.jobs.load_review(job_id)
    review["differences_confirmed_run"] = webapp.db.get(job_id)["run_no"] - 1
    webapp.jobs.save_review(job_id, review)
    assert st()["content_pending"] and not st()["complete"]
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
    assert "Corrections the tool made on its own" in page and "Automatic corrections (1)" in page
    assert re.search(r'<th scope="row" id="ab_0">rnan</th>\s*<td id="aa_0">man</td>\s*<td>2</td>', page)

    tok = csrf(client)
    key = re.search(r'name="key_0" value="([^"]+)"', page).group(1)
    r = client.post(f"/jobs/{job_id}/review", follow_redirects=False, data={
        "csrf": tok, "key_0": key, "alt_0": "Gray box", "auto_count": "1",
        "auto_before_0": "rnan", "auto_after_0": "man", "auto_undo_0": "1"})
    assert r.headers["location"].endswith("msg=rebuilding")         # undoing a correction rebuilds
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


def test_change_outside_the_list_cannot_be_confirmed(app_env):
    client, webapp, pdfdir = app_env
    job_id = _job(client, webapp, pdfdir, "outside.pdf")

    def bad(r):
        r["allowed_changes_check"] = {"ok": False, "counts": {}, "violation_count": 1,
                                      "violations": [{"what": "added p that is not on the list", "text": "Optional."}]}
    _edit_result(webapp, job_id, bad)
    job = webapp.db.get(job_id)
    st = webapp.jobs.review_status(job, webapp.jobs.load_result(job), webapp.jobs.load_review(job_id))
    assert not st["content_ok"] and not st["allowed_ok"] and st["content_pending"]
    page = client.get(f"/jobs/{job_id}/report").text
    assert "can&#39;t be confirmed away" in page or "can't be confirmed away" in page
    assert "added p that is not on the list" in page
    r = client.post(f"/jobs/{job_id}/report/confirm", data={"csrf": csrf(client), "confirmed": "1"})
    assert r.status_code == 409
    webapp.jobs.remove(job_id); webapp.db.delete(job_id)
