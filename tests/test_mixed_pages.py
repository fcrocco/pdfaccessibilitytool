"""Files of typed pages and scanned pages are read page by page (pdfa11y/mixed.py): each whole page by the reader
that fits it. Files of one kind are never split."""
import os
import shutil

import pymupdf
import pytest

from pdfa11y import audit, mixed
from pdfa11y.model import Block, Document

from .conftest import make_pdf

COVER = ("This article was downloaded from a digital archive for course use. It names the article, its author, "
         "the journal, the volume, and the pages, and it explains the terms of use of the archive.")
BODY = [
    "The harbor survey measured the tides at three points along the wall every morning during the summer.",
    "The readings were taken at the same hour by two members of the party, who kept a careful log.",
    "This report sets down their figures and a brief account of the methods that the party employed.",
    "Where the connection between wind and tide was doubtful, the party made a second reading at noon.",
]


def _scan_page(doc, lines, invisible=True):
    """A scanned page: a picture of printed lines filling the page, with (optionally) an invisible OCR layer."""
    src = pymupdf.open()
    p = src.new_page()
    y = 90
    for t in lines:
        p.insert_text((72, y), t, fontsize=11)
        y += 18
    pix = p.get_pixmap(dpi=150)
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)
    if invisible:
        y = 90
        for t in lines:
            page.insert_text((72, y), t, fontsize=11, render_mode=3)
            y += 18
    return page


def make_mixed(path, invisible=True):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 80), "The Harbor Tide Survey", fontsize=16)
    tw = pymupdf.TextWriter(page.rect)
    tw.fill_textbox(pymupdf.Rect(72, 110, 540, 300), COVER, fontsize=11)
    tw.write_text(page)
    _scan_page(doc, BODY[:2], invisible)
    _scan_page(doc, BODY[2:], invisible)
    doc.save(path)
    return path


def _split(path):
    info = audit.audit_pdf(path)["info"]
    scan_route = info["scanned_pages"] >= 0.5 * info["pages"]
    return mixed.split_pages(path, info, scan_route)


def test_typed_file_is_not_split(tmp_path):
    assert _split(make_pdf(str(tmp_path / "typed.pdf"))) is None


def test_scan_with_typed_cover_is_split(tmp_path):
    typed, scans = _split(make_mixed(str(tmp_path / "mixed.pdf")))
    assert typed == {1} and scans == {2, 3}


def test_picture_cover_on_typed_file_stays_typed(tmp_path):
    """A typed booklet whose cover is a full-page photo with no text: one kind, read as before."""
    doc = pymupdf.open()
    cover = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 260), 0)
    pix.clear_with(120)
    cover.insert_image(cover.rect, pixmap=pix)
    for _ in range(3):
        p = doc.new_page()
        tw = pymupdf.TextWriter(p.rect)
        tw.fill_textbox(pymupdf.Rect(72, 72, 540, 400), " ".join(BODY), fontsize=11)
        tw.write_text(p)
    path = str(tmp_path / "booklet.pdf")
    doc.save(path)
    assert _split(path) is None


def test_only_pages_blanks_the_others(tmp_path):
    src = make_mixed(str(tmp_path / "mixed.pdf"))
    out = mixed.only_pages(src, {1}, str(tmp_path / "typed-pages.pdf"))
    d = pymupdf.open(out)
    assert len(d) == 3
    assert "harbor tide survey" in d[0].get_text().lower()
    assert not d[1].get_text().strip() and not d[1].get_images()
    assert d[2].rect == pymupdf.open(src)[2].rect
    # the same file gives the same copy, so its saved readings are reused
    again = mixed.only_pages(src, {1}, str(tmp_path / "again.pdf"))
    assert open(out, "rb").read() == open(again, "rb").read()


def test_merge_keeps_page_order_and_joins_a_paragraph_across_the_switch():
    sdoc = Document(title="Scan title", lang="en", source_name="x", source_kind="scanned",
                    blocks=[Block("para", text="continues on the scanned page.", page=2),
                            Block("para", text="A new paragraph.", page=3)])
    sdoc.corrections = [{"category": "c", "before": "a", "after": "b"}]
    tdoc = Document(title="Cover title", lang="en", source_name="x", source_kind="born-digital",
                    blocks=[Block("heading", text="Cover title", level=1, page=1),
                            Block("para", text="A sentence that", page=1)])
    tdoc.form_fields = []
    doc = mixed.merge(sdoc, tdoc, {1}, {2, 3})
    assert [b.text for b in doc.blocks] == ["Cover title", "A sentence that continues on the scanned page.",
                                            "A new paragraph."]
    assert doc.title == "Cover title" and doc.source_kind == "scanned"
    assert [b.from_scan for b in doc.blocks] == [False, False, True]
    assert doc.corrections == sdoc.corrections


def test_lines_and_page_words():
    typed = [(1, 0, 10, 792, "cover"), (2, 0, 10, 792, "stamp on a scan")]
    scan = [(2, 0, 10, 792, "ocr two"), (3, 0, 10, 792, "ocr three"), (1, 0, 10, 792, "ocr of cover")]
    assert [x[4] for x in mixed.lines_in_page_order(typed, scan, {1})] == ["cover", "ocr two", "ocr three"]
    assert mixed.page_list({1}) == "page 1"
    assert mixed.page_list({2, 3, 4}) == "pages 2 to 4"
    assert mixed.page_list({2, 3}) == "pages 2 and 3"
    assert mixed.page_list({1, 3, 5, 6, 7}) == "pages 1, 3, and 5 to 7"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")
def test_mixed_file_end_to_end(tmp_path):
    from pdfa11y.pipeline import remediate
    src = make_mixed(str(tmp_path / "mixed.pdf"))
    r = remediate(src, str(tmp_path / "out"), ai=False)
    assert r["page_readers"] == {"typed": [1], "scanned": [2, 3], "scanned_words": "pages 2 and 3"}
    assert r["kind"] == "scanned"                    # its scanned pages are proofread by a person
    assert r["content_check"]["identical"], r["content_check"].get("unexplained")
    html = open(r["outputs"]["html"]).read()
    assert "explains the terms of use of the archive" in html     # the typed cover, read from its text
    assert "second reading at noon" in html                        # the scanned pages, read by OCR
    assert not os.path.exists(str(tmp_path / "out" / "_pages"))


def test_scanned_page_formulas_are_added_to_the_typed_ones(tmp_path, monkeypatch):
    """A mixed file: the scanned pages' formulas join the typed pages' formulas (none is dropped or renumbered)."""
    from pdfa11y import extract_scan, formula_model, pipeline
    monkeypatch.setenv("MATH_READER", "free")
    monkeypatch.setenv("MATH_MODEL_GRANITE", "x")
    monkeypatch.setattr(formula_model, "run_model",
                        lambda name, items, log: log.append({"program": "free model"}) or
                        {it["id"]: r"\frac{1}{n}\sum_{i=1}^{n} h_i" for it in items})
    monkeypatch.setitem(extract_scan.FORMULA_PNG, "5.0.0", b"png")
    b = Block("para", text="h = 1/n sum h_i", page=5)
    b.scan_formula = "5.0.0"
    doc = Document(title="t", lang="en", blocks=[Block("para", text="typed", page=1), b], source_name="x",
                   source_kind="scanned")
    doc.math, doc.math_unmatched = {0: {"id": "r1.1", "page": 1}, "rd1.1": {"id": "rd1.1", "page": 1}}, [{"id": "r1.2"}]
    out = pipeline.read_scan_math(doc, str(tmp_path), "x", {}, adding=True)
    assert set(doc.math) == {0, "rd1.1", 1} and doc.math[1]["id"] == "s5.0.0"
    assert doc.math_unmatched == [{"id": "r1.2"}]
    assert [f["id"] for f in out["_info"]["formulas"]] == ["s5.0.0"]
    assert not os.path.exists(tmp_path / "x_math.json")       # saved together with the typed reading instead


def test_uneven_table_rows_are_flagged():
    """A table whose header row covers more columns than its other rows fails PDF/UA (veraPDF 7.2-43)."""
    from pdfa11y.verify import uneven_tables
    bad = "<table><tr><th colspan=2>a</th><th colspan=2>b</th><th>c</th></tr><tr><td>1</td><td>2</td><td>3</td><td>4</td></tr></table>"
    good = "<table><tr><th colspan=2>a</th></tr><tr><td rowspan=2>x</td><td>y</td></tr><tr><td>z</td></tr></table>"
    assert uneven_tables(bad) == ["a"] and uneven_tables(good) == []


def _dialogue_pdf(path):
    """A two-column dialogue (pinyin beside English) that starts low on page 1 and ends high on page 2."""
    doc = pymupdf.open()
    doc.new_page(width=612, height=792)
    doc.new_page(width=612, height=792)
    p1, p2 = doc[0], doc[1]
    p1.insert_text((90, 100), "Lesson Two", fontsize=16)
    for k in range(20):
        p1.insert_text((90, 140 + 22 * k), "This line of the lesson's opening text runs across the page width.", fontsize=11)
    left = [("Pinyin", "English"), ("Jinni: Tamen shi shei?", "Ginny: Who are they?"),
            ("Ouwen: Ta shi Aimei, ta shi Zhongguoren.", "Owen: She is Amy. She's Chinese. He's")]
    for k, (a, b) in enumerate(left):
        p1.insert_text((100, 640 + 17 * k), a, fontsize=11)
        p1.insert_text((330, 640 + 17 * k), b, fontsize=11)
    right = [("Ta shi Dongni, shi Meiguoren.", "Tony, an American."),
             ("Jinni: Ni ye shi Meiguoren ma?", "Ginny: Are you also American?"),
             ("Jinni: Wo shi Faguoren.", "Ginny: I'm French.")]
    for k, (a, b) in enumerate(right):
        p2.insert_text((100, 80 + 17 * k), a, fontsize=11)
        p2.insert_text((330, 80 + 17 * k), b, fontsize=11)
    p2.insert_text((90, 180), "Vocabulary", fontsize=16)
    p2.insert_text((90, 210), "The words of the dialogue are listed in the table that follows on this page.", fontsize=11)
    doc.save(str(path))


def test_parallel_columns_across_a_page_break_stay_whole(tmp_path):
    """Each column of a dialogue that crosses a page break is read whole: pinyin on both pages, then English,
    and the English line cut by the page break ("He's / Tony") is one sentence again."""
    from pdfa11y.extract_digital import build_document
    path = tmp_path / "dialogue.pdf"
    _dialogue_pdf(path)
    text = " ".join(b.text for b in build_document(str(path), "dialogue.pdf").blocks)
    assert text.index("Faguoren") < text.index("English") < text.index("Ginny: Who")
    assert "He's Tony, an American." in text


def test_justified_article_columns_are_not_regrouped():
    """Two columns of running text (every line the full column width) keep their page-by-page order."""
    from pdfa11y.extract_digital import _parallel_columns_across_pages

    def para(page, x0, y0, n, text):
        b = Block("para", text=text, page=page)
        b.rect, b.line_ws = pymupdf.Rect(x0, y0, x0 + 200, y0 + 14 * n), [200.0] * n
        return b
    blocks = [para(1, 72, 100, 20, "above"), para(1, 72, 500, 10, "L1"), para(1, 330, 500, 10, "R1"),
              para(2, 72, 72, 10, "L2"), para(2, 330, 72, 10, "R2"), para(2, 72, 300, 3, "below")]
    assert [b.text for b in _parallel_columns_across_pages(blocks)] == ["above", "L1", "R1", "L2", "R2", "below"]


# ---- a mostly typed file with a few scans that have no hidden text behind them (mixed.text_scans)

def _typed_page(doc):
    p = doc.new_page()
    tw = pymupdf.TextWriter(p.rect)
    tw.fill_textbox(pymupdf.Rect(72, 72, 540, 400), " ".join(BODY + [COVER]), fontsize=11)
    tw.write_text(p)
    return p


def _picture_of_text(lines, turn=0):
    src = pymupdf.open()
    p = src.new_page()
    for k, t in enumerate(lines):
        p.insert_text((60, 90 + 18 * k), t, fontsize=11)
    p.set_rotation(turn)
    return p.get_pixmap(dpi=150)


def _photo():
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 260), 0)
    pix.clear_with(120)
    return pix


def _found(path):
    info = audit.audit_pdf(path)["info"]
    assert info["scanned_pages"] < 0.5 * info["pages"]
    return mixed.text_scans(path, info)


needs_ocr = pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")


@needs_ocr
def test_scans_without_hidden_text_are_found_and_photos_are_not(tmp_path):
    doc = pymupdf.open()
    for _ in range(6):
        _typed_page(doc)
    p = doc.new_page()                                   # 7: a whole-page scan
    p.insert_image(p.rect, pixmap=_picture_of_text(BODY))
    p = doc.new_page()                                   # 8: the scan's last page, a few words long
    p.insert_image(p.rect, pixmap=_picture_of_text(["The survey closed in the autumn of that same year, and"]))
    p = doc.new_page()                                   # 9: a photo
    p.insert_image(p.rect, pixmap=_photo())
    _typed_page(doc)
    p = doc.new_page(width=792, height=612)              # 11: a page scanned sideways
    p.insert_image(p.rect, pixmap=_picture_of_text(BODY + [COVER[:95]] + BODY, 90))
    path = str(tmp_path / "typed.pdf")
    doc.save(path)
    assert _found(path) == {7, 8, 11}


def test_a_typed_file_is_never_looked_at(tmp_path, monkeypatch):
    monkeypatch.setattr(mixed, "_look", lambda img: pytest.fail("no page here is mostly a picture"))
    path = make_pdf(str(tmp_path / "typed.pdf"))
    assert mixed.text_scans(path, audit.audit_pdf(path)["info"]) == set()


def test_a_slide_background_is_not_a_scan(tmp_path, monkeypatch):
    """The same picture behind every slide: the few words typed on it are read as text, and no slide is looked at."""
    monkeypatch.setattr(mixed, "_look", lambda img: pytest.fail("a background is not a scan"))
    doc = pymupdf.open()
    xref = 0
    for _ in range(4):
        p = doc.new_page()
        xref = p.insert_image(p.rect, pixmap=_photo()) if not xref else p.insert_image(p.rect, xref=xref)
        p.insert_text((72, 90), "Three points about tides", fontsize=20)
    path = str(tmp_path / "slides.pdf")
    doc.save(path)
    info = audit.audit_pdf(path)["info"]
    assert info["maybe_scan_pages"] == [1, 2, 3, 4]
    assert mixed.text_scans(path, info) == set()


def test_form_boxes_keep_a_page_with_the_typed_reader(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_image(p.rect, pixmap=_picture_of_text(BODY))
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect = "name", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(72, 600, 300, 620)
    p.add_widget(w)
    path = str(tmp_path / "form.pdf")
    doc.save(path)
    assert audit.audit_pdf(path)["info"]["maybe_scan_pages"] == []


@needs_ocr
def test_scan_without_hidden_text_end_to_end(tmp_path):
    """A scan pasted with margins into a typed file, with a caption typed above it and a source note under it: its
    words are read, and the typed words stay as typed, in their places."""
    from pdfa11y.pipeline import remediate
    doc = pymupdf.open()
    for _ in range(3):
        _typed_page(doc)
    p = doc.new_page()
    p.insert_image(pymupdf.Rect(90, 110, 522, 690), pixmap=_picture_of_text(BODY), keep_proportion=False)
    p.insert_text((90, 95), "Appendix Q: the harbour log", fontsize=11)
    p.insert_text((90, 720), "Copied with the kind permission of the harbour office.", fontsize=11)
    path = str(tmp_path / "pasted.pdf")
    doc.save(path)
    r = remediate(path, str(tmp_path / "out"), ai=False)
    assert r["page_readers"]["typed"] == [1, 2, 3] and r["page_readers"]["scanned"] == [4]
    assert r["content_check"]["identical"], r["content_check"].get("unexplained")
    assert r["image_check"]["ok"] and r["blocks"]["figure"] == 0
    html = open(r["outputs"]["html"]).read()
    html = html[html.rindex("terms of use of the archive"):]
    order = [html.index(t) for t in ("Appendix Q: the harbour log", "three points along the wall",
                                     "kind permission of the harbour office")]
    assert order == sorted(order)


@needs_ocr
def test_all_pages_pasted_scans_are_read_as_a_scan(tmp_path):
    """Every page a scan pasted with margins, and nothing typed: read as a scan, though no picture fills its page."""
    from pdfa11y.pipeline import remediate
    doc = pymupdf.open()
    for part in (BODY, BODY[::-1]):
        p = doc.new_page()
        p.insert_image(pymupdf.Rect(110, 130, 502, 650), pixmap=_picture_of_text(part), keep_proportion=False)
    path = str(tmp_path / "pasted.pdf")
    doc.save(path)
    assert audit.audit_pdf(path)["info"]["scanned_pages"] == 0
    r = remediate(path, str(tmp_path / "out"), ai=False)
    assert r["kind"] == "scanned" and "page_readers" not in r and r["blocks"]["figure"] == 0
    assert r["content_check"]["identical"], r["content_check"].get("unexplained")
    assert "second reading at noon" in open(r["outputs"]["html"]).read()
