"""Scanned pages that can't be read stay in the copy as pictures, and Review Scanned Text says so (pdfa11y/unread.py)."""
import io
import json
import re
import shutil
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFilter

from pdfa11y import mixed, unread

from .test_mixed_pages import BODY, _photo, _picture_of_text, _typed_page
from .test_webapp import app_env, csrf, upload  # noqa: F401

needs_ocr = pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")


def _image(pix) -> Image.Image:
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")


def _print() -> Image.Image:
    return _image(_picture_of_text(BODY * 3))


def _blurry() -> Image.Image:
    im = _print()
    return im.filter(ImageFilter.GaussianBlur(im.width / 200))


def _png(im) -> bytes:
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def _line(words, conf):
    return {"words": words.split(), "conf": [conf] * len(words.split()), "text": words}


def test_which_pages_count_as_unreadable():
    clear, garbage = [_line("the harbour log lists every tide", 92)] * 6, [_line("tne harhcur iog lisls evcry tidc", 21)] * 6
    blank = Image.fromarray((240 + np.random.default_rng(1).normal(0, 6, (2200, 1700))).clip(0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(blank)
    draw.rectangle((0, 0, 60, 2200), fill=50)                                # the shadow of the book's edge
    for x, y in ((400, 500), (900, 1400), (1300, 800)):
        draw.rectangle((x, y, x + 6, y + 6), fill=60)
    assert not unread.unreadable(clear, _print())
    assert unread.unreadable(garbage, _blurry()) and unread.unreadable([], _blurry())
    assert not unread.unreadable([], blank) and not unread.unreadable(garbage, blank)
    # the layout model takes blurry print for a picture; a photo stays a picture for Review Alt Text
    assert unread.unreadable([], _blurry(), picture=True)
    photo = _image(_photo()).resize((1200, 1500))
    assert not unread.unreadable([], photo, picture=True)
    # a heading read well above print that can't be made out: the page isn't lost for it
    assert unread.unreadable([_line("Chapter Two", 95)], _blurry())
    title = Image.new("L", (1200, 1500), 245)
    ImageDraw.Draw(title).rectangle((400, 600, 800, 640), fill=20)
    assert not unread.unreadable([_line("Chapter Two", 95)], title)


@needs_ocr
def test_print_too_poor_to_read_in_a_typed_file_counts_as_a_scan():
    im = _print()
    small = im.resize((1100, round(im.height * 1100 / im.width)))
    seen = {n: mixed._look(x) for n, x in (("clear", small), ("photo", _image(_photo()).resize((1100, 1400))))}
    assert seen["clear"][0] >= mixed.RUNNING_WORDS and not seen["clear"][2] and not seen["photo"][2]


@needs_ocr
def test_unreadable_page_is_kept_and_asked_about_in_review_scanned_text(app_env):  # noqa: F811
    client, webapp, pdfdir = app_env
    doc = pymupdf.open()
    for im in (_print(), _blurry(), Image.new("L", (1700, 2200), 245)):
        p = doc.new_page()
        p.insert_image(p.rect, stream=_png(im))
    path = str(pdfdir / "blurry.pdf")
    doc.save(path)
    job_id = upload(client, path).headers["location"].split("/jobs/")[1].split("?")[0]
    while (j := webapp.db.claim_next()) not in (job_id, None):
        webapp.db.update(j, status="failed")
    webapp.worker.run_job(job_id)

    def built():
        job = webapp.db.get(job_id)
        r = webapp.jobs.load_result(job)
        return r, webapp.jobs.html_bytes(job).decode()
    r, html = built()
    said = "Scanned page 2, text not readable."
    assert [(u["page"], u["alt"]) for u in r["unreadable_pages"]] == [(2, said)]       # and not the blank page
    assert f'alt="{said}"' in html and r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    assert r["image_check"]["ok"] and r["image_check"]["kept"] == 1
    # it isn't an image for Review Alt Text, and the warning and the description are on Review Scanned Text
    assert not r["alts"] and "1 page the tool couldn’t read" in client.get(f"/jobs/{job_id}").text
    page = client.get(f"/jobs/{job_id}/scanned").text
    assert "Page the Tool Couldn’t Read" in page and "Upload a clearer scan</a> if you have one" in page and f">{said}</textarea>" in page
    key = re.search(r'name="unread_key_0" value="([^"]+)"', page).group(1)
    src = re.search(r'src="(/jobs/[^"]+/images/[^"]+)" alt="Scan of page 2"', page).group(1)
    assert client.get(src).status_code == 200
    assert "Scanned pages kept as pictures because the tool couldn’t read them: 1" in client.get(f"/jobs/{job_id}/report").text

    tok = csrf(client)

    def post(action, text):
        return client.post(f"/jobs/{job_id}/scanned", follow_redirects=False,
                           data={"csrf": tok, "action": action, "unread_count": "1", "unread_key_0": key, "unread_alt_0": text})
    before = webapp.jobs.inputs_hash(webapp.jobs.load_review(job_id))
    too_long = post("approve_all", "word " * 40)
    assert too_long.status_code == 400 and "The description of page 2 is too long" in too_long.text
    # Approve All works at once, with the description filled in; an emptied box takes it back
    assert post("approve_all", "").headers["location"].endswith("/scanned?done=approved_all")
    review = webapp.jobs.load_review(job_id)
    assert review["unread_pages"][key]["alt"] == said and webapp.jobs.inputs_hash(review) == before
    # a person's own words go into the document at the next build, and stay
    mine = "A handwritten letter from the harbour master, not readable."
    assert post("save", mine).headers["location"] == f"/jobs/{job_id}?msg=rebuilding"
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    r, html = built()
    assert f'alt="{mine}"' in html and webapp.jobs.load_review(job_id)["ocr_reviewed"]
    assert f">{mine}</textarea>" in client.get(f"/jobs/{job_id}/scanned").text
    log = json.dumps([p.read_text() for p in Path(webapp.jobs.job_dir(job_id)).glob("*.json*")], ensure_ascii=False)
    assert "that couldn’t be read: description changed" in log
    webapp.jobs.remove(job_id)
    webapp.db.delete(job_id)


@needs_ocr
def test_a_scan_with_nothing_readable_is_still_made(tmp_path):
    from pdfa11y.pipeline import remediate
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_image(p.rect, stream=_png(_blurry()))
    path = str(tmp_path / "nothing.pdf")
    doc.save(path)
    r = remediate(path, str(tmp_path / "out"), ai=False)
    assert [u["alt"] for u in r["unreadable_pages"]] == ["Scanned page 1, text not readable."] and r["blocks"]["figure"] == 1


@needs_ocr
def test_unreadable_scan_in_a_typed_file(tmp_path, monkeypatch):
    """A page of blurry print in a mostly typed file goes to the scan reader, so its warning is on the same step."""
    from pdfa11y.pipeline import remediate
    monkeypatch.setattr(mixed, "_look", lambda img: (0, 0, True))
    doc = pymupdf.open()
    for _ in range(3):
        _typed_page(doc)
    p = doc.new_page()
    p.insert_image(p.rect, stream=_png(_blurry()))
    path = str(tmp_path / "typed.pdf")
    doc.save(path)
    r = remediate(path, str(tmp_path / "out"), ai=False)
    assert r["page_readers"]["scanned"] == [4] and [u["page"] for u in r["unreadable_pages"]] == [4]
    assert r["content_check"]["identical"] and not r["alts"]
