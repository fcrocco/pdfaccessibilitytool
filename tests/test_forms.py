"""Simple fillable forms with known box names: each box stays fillable and is named by the printed words it answers."""
import re

import pymupdf
import pytest


def _add(page, kind, name, rect, **kw):
    w = pymupdf.Widget()
    w.field_type, w.field_name, w.rect = kind, name, pymupdf.Rect(rect)
    for k, v in kw.items():
        setattr(w, k, v)
    page.add_widget(w)


def _box(page, rect):
    page.draw_rect(pymupdf.Rect(rect), width=0.6)


def contact_form(path):
    """Labels left of each box, two Yes/No questions, and one group of option buttons."""
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Workshop Registration", fontsize=18)
    p.insert_text((72, 120), "Please fill in this form and return it by Friday.", fontsize=11)
    y = 160
    for i, lab in enumerate(["Name:", "Address:", "Email:", "Phone:"]):
        p.insert_text((72, y + 12), lab, fontsize=11)
        _box(p, (150, y, 450, y + 16))
        _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"Text{i + 1}", (150, y, 450, y + 16))
        y += 30
    for i, q in enumerate(["Will you attend the morning session?", "Do you need a parking pass?"]):
        p.insert_text((72, y + 10), q, fontsize=11)
        for j, (x, a) in enumerate(((330, "Yes"), (380, "No"))):
            _box(p, (x, y, x + 10, y + 10))
            p.insert_text((x + 14, y + 10), a, fontsize=11)
            _add(p, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, f"Check Box{i * 2 + j + 1}", (x, y, x + 10, y + 10))
        y += 28
    p.insert_text((72, y + 10), "Preferred contact:", fontsize=11)
    for x, a in ((200, "Email"), (270, "Phone"), (340, "Mail")):
        p.draw_circle((x + 5, y + 5), 5, width=0.6)
        p.insert_text((x + 14, y + 10), a, fontsize=11)
        _add(p, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, "contact", (x, y, x + 10, y + 10), button_caption=None)
    d.save(path)
    return ["Name", "Address", "Email", "Phone",
            "Will you attend the morning session?: Yes", "Will you attend the morning session?: No",
            "Do you need a parking pass?: Yes", "Do you need a parking pass?: No",
            "Preferred contact: Email", "Preferred contact: Phone", "Preferred contact: Mail"]


def application_form(path):
    """Labels above each box (two on one row), a date, a tall answer box, and a signature line."""
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Student Job Application", fontsize=18)
    p.insert_text((72, 140), "First name", fontsize=9)
    p.insert_text((320, 140), "Last name", fontsize=9)
    _box(p, (72, 144, 300, 162))
    _box(p, (320, 144, 540, 162))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text1", (72, 144, 300, 162))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text2", (320, 144, 540, 162))
    p.insert_text((72, 190), "Date of birth (MM/DD/YYYY)", fontsize=9)
    _box(p, (72, 194, 220, 212))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text3", (72, 194, 220, 212))
    p.insert_text((72, 240), "Why do you want this job?", fontsize=9)
    _box(p, (72, 244, 540, 330))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text4", (72, 244, 540, 330), field_flags=4096)
    p.insert_text((72, 380), "Signature", fontsize=11)
    p.draw_line((140, 382), (380, 382), width=0.6)
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text5", (140, 366, 380, 382))
    p.insert_text((400, 380), "Date", fontsize=11)
    p.draw_line((432, 382), (540, 382), width=0.6)
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text6", (432, 366, 540, 382))
    d.save(path)
    return ["First name", "Last name", "Date of birth (MM/DD/YYYY)", "Why do you want this job?", "Signature", "Date"]


def expense_form(path):
    """A small table of boxes under column headings, with a total."""
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Travel Expense Sheet", fontsize=18)
    p.insert_text((72, 120), "List each expense on its own row.", fontsize=11)
    cols = [(72, 172, "Date"), (172, 432, "Description"), (432, 540, "Amount")]
    y = 140
    for x0, x1, h in cols:
        _box(p, (x0, y, x1, y + 18))
        p.insert_text((x0 + 4, y + 13), h, fontsize=10)
    names = []
    for row in range(3):
        y += 18
        for c, (x0, x1, h) in enumerate(cols):
            _box(p, (x0, y, x1, y + 18))
            _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"Text{row * 3 + c + 1}", (x0 + 1, y + 1, x1 - 1, y + 17))
            names.append(f"{h}, row {row + 1}")
    y += 18
    p.insert_text((380, y + 13), "Total", fontsize=10)
    _box(p, (432, y, 540, y + 18))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text10", (433, y + 1, 539, y + 17))
    d.save(path)
    return names + ["Total"]


@pytest.mark.parametrize("make", [contact_form, application_form, expense_form])
def test_simple_form_boxes_keep_their_names(tmp_path, make):
    import pikepdf
    from pdfa11y.pipeline import remediate
    path = str(tmp_path / f"{make.__name__}.pdf")
    want = make(path)
    r = remediate(path, str(tmp_path / "out"), name=make.__name__, ai=False)
    assert r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    assert r["form_fields"]["kept"] == len(want)
    h = open(r["outputs"]["html"]).read()
    got = [re.sub("&#x27;", "'", g) for g in
           re.findall(r'<(?:div|span) class="form-field"><(?:input|select|textarea)[^>]*aria-label="([^"]*)"', h)]
    assert got == want
    with pikepdf.open(r["outputs"]["pdf"]) as pdf:
        tus = []
        for pg in pdf.pages:
            for a in pg.get("/Annots", []):
                if a.get("/Subtype") == "/Widget":
                    tus.append(str(a.get("/TU") or a.get("/Parent", {}).get("/TU")))
        assert sorted(tus) == sorted(want)


def test_line_item_amount_boxes_take_their_line_words(tmp_path):
    """An amount box named only by its printed line number ("1a") takes the words of that line."""
    from pdfa11y import extract_digital as ed
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Income Worksheet", fontsize=18)
    for i, (num, words) in enumerate((("1a", "Wages from all jobs"), ("1b", "Tips not reported"))):
        y = 130 + 24 * i
        p.insert_text((72, y + 10), f"{num[0]} {num[1]} {words} . . . . . . . .", fontsize=10)
        p.insert_text((400, y + 10), num, fontsize=10)
        _box(p, (430, y, 540, y + 14))
        _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"f1_{i}", (430, y, 540, y + 14))
    path = str(tmp_path / "lines.pdf")
    d.save(path)
    doc = ed.build_document(path, "lines.pdf")
    assert [f["label"] for f in doc.form_fields] == ["1a, Wages from all jobs", "1b, Tips not reported"]
    assert not any(f["flag"] for f in doc.form_fields)


def test_doubtful_boxes_are_flagged_and_reviewer_names_win(tmp_path):
    from pdfa11y import extract_digital as ed
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Sign-Up Sheet", fontsize=18)
    p.insert_text((72, 132), "Name:", fontsize=11)
    _box(p, (150, 120, 450, 136))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text1", (150, 120, 450, 136))
    _box(p, (150, 300, 450, 316))                      # a box with no printed words near it
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "Text2", (150, 300, 450, 316))
    path = str(tmp_path / "signup.pdf")
    d.save(path)
    doc = ed.build_document(path, "signup.pdf")
    got = {f["label"]: (f["source"], f["flag"]) for f in doc.form_fields}
    assert got == {"Name": ("printed", ""), "Answer box": ("none", "none")}
    key = next(f["key"] for f in doc.form_fields if f["flag"])
    ed.FIELD_LABELS = {key: "Comments"}
    try:
        doc = ed.build_document(path, "signup.pdf")
    finally:
        ed.FIELD_LABELS = {}
    assert {f["label"]: (f["source"], f["flag"]) for f in doc.form_fields} == \
        {"Name": ("printed", ""), "Comments": ("reviewer", "")}


def test_shared_label_lines_and_split_answer_lines(tmp_path):
    """A label line over two boxes gives each box only its own words; an answer line cut into boxes side by side
    is numbered in parts; a tick box and a write-in box that share words are not flagged as the same name."""
    from pdfa11y import extract_digital as ed
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Mailing Address", fontsize=18)
    p.insert_text((72, 128), "Foreign province/state/county", fontsize=9)
    p.insert_text((330, 128), "Foreign postal code", fontsize=9)
    for i, rect in enumerate(((72, 132, 320, 148), (330, 132, 540, 148))):
        _box(p, rect)
        _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"addr{i}", rect)
    p.insert_text((72, 188), "Other", fontsize=9)
    for i, x in enumerate((72, 228, 384)):
        _box(p, (x, 192, x + 156, 208))
        _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"other{i}", (x, 192, x + 156, 208))
    _box(p, (72, 240, 82, 250))
    _add(p, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "cz", (72, 240, 82, 250))
    p.insert_text((88, 249), "Combat zone", fontsize=9)
    _box(p, (150, 238, 300, 252))
    _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, "czt", (150, 238, 300, 252))
    path = str(tmp_path / "split.pdf")
    d.save(path)
    doc = ed.build_document(path, "split.pdf")
    got = [(f["kind"], f["label"], f["flag"]) for f in doc.form_fields]
    assert got[:5] == [("text", "Foreign province/state/county", ""), ("text", "Foreign postal code", ""),
                       ("text", "Other", ""), ("text", "Other, part 2", ""), ("text", "Other, part 3", "")]
    assert sorted(got[5:]) == [("checkbox", "Combat zone", ""), ("text", "Combat zone", "")]


def test_numbered_option_rows_and_same_words_for_you_and_spouse(tmp_path):
    """Tax-style lines: option boxes take their line's words ("4c, Check if (see instructions): Rollover"), a box
    with no words of its own takes the words before it, the write-in after an option box is named for it, and two
    "Last name" boxes say whose they are."""
    from pdfa11y import extract_digital as ed
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 70), "Tax Return", fontsize=18)
    p.insert_text((72, 96), "Your first name", fontsize=8)
    p.insert_text((300, 96), "Last name", fontsize=8)
    p.insert_text((72, 126), "If joint return, spouse's first name", fontsize=8)
    p.insert_text((300, 126), "Last name", fontsize=8)
    for i, y in enumerate((100, 130)):
        for j, (x0, x1) in enumerate(((72, 290), (300, 520))):
            _box(p, (x0, y, x1, y + 14))
            _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"n{i}{j}", (x0, y, x1, y + 14))
    for i, (num, opt) in enumerate((("4c", "Rollover"), ("5c", "Rollover"))):
        y = 170 + 24 * i
        p.insert_text((72, y + 8), f"{num}  Check if (see instructions) . . . . .", fontsize=9)
        p.insert_text((252, y + 8), "1", fontsize=9)
        p.insert_text((272, y + 8), f"{opt}   2", fontsize=9)
        p.insert_text((332, y + 8), "QCD   3", fontsize=9)
        for k, x in enumerate((260, 320, 372)):
            _box(p, (x, y, x + 8, y + 8))
            _add(p, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, f"c{i}{k}", (x, y, x + 8, y + 8))
        _box(p, (384, y - 2, 450, y + 10))
        _add(p, pymupdf.PDF_WIDGET_TYPE_TEXT, f"w{i}", (384, y - 2, 450, y + 10))
    p.insert_text((72, 236), "27b  Clergy filing Schedule SE (see instructions) . . . . . . . . .", fontsize=9)
    _box(p, (380, 229, 388, 237))
    _add(p, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, "c27b", (380, 229, 388, 237))
    path = str(tmp_path / "tax.pdf")
    d.save(path)
    doc = ed.build_document(path, "tax.pdf")
    got = {f["label"] for f in doc.form_fields}
    assert {"Your last name", "Spouse's last name", "4c, Check if (see instructions): Rollover",
            "5c, Check if (see instructions): Rollover", "4c, Check if (see instructions): QCD",
            "4c, Check if (see instructions): 3", "4c, Check if (see instructions): 3, write-in",
            "27b, Clergy filing Schedule SE (see instructions)"} <= got, got
    assert not any(f["flag"] for f in doc.form_fields)


def test_dynamic_xfa_form_is_recognized(tmp_path):
    """A dynamic Adobe form shows only a "Please wait" page outside Adobe's programs: the tool says so."""
    import pikepdf
    from pdfa11y.pipeline import form_fields
    d = pymupdf.open()
    p = d.new_page(width=612, height=792)
    p.insert_text((72, 90), "Please wait...", fontsize=14)
    p.insert_text((72, 120), "If this message is not eventually replaced by the proper contents of the document,", fontsize=10)
    p.insert_text((72, 134), "your PDF viewer may not be able to display this type of document.", fontsize=10)
    plain = str(tmp_path / "plain.pdf")
    d.save(plain)
    path = str(tmp_path / "dynamic.pdf")
    with pikepdf.open(plain) as pdf:
        xfa = pdf.make_stream(b"<xdp:xdp xmlns:xdp='http://ns.adobe.com/xdp/'></xdp:xdp>")
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array(), XFA=xfa)
        pdf.Root.NeedsRendering = True
        pdf.save(path)
    assert form_fields(path)["xfa"] == "dynamic"
    assert form_fields(plain)["xfa"] is None


def test_lone_boxes_take_the_empty_cells_beside_them():
    from pdfa11y.extract_digital import _widen_lone_boxes
    from pdfa11y.model import Block
    b = Block("table", rows=[["", "\ue0001\ue001", None, "", "\ue0002\ue001"],     # boxes a column right of their own
                             ["", "", "", "\ue0003\ue001", ""],                     # one box alone: the whole row
                             ["Name", "\ue0004\ue001", "", "", ""]], page=1)
    b.html_cells = True
    _widen_lone_boxes([b])
    assert b.rows == [["\ue0001\ue001", None, None, "\ue0002\ue001", None],
                      ["\ue0003\ue001", None, None, None, None],
                      ["Name", "\ue0004\ue001", "", "", ""]]
