"""Formulas inside a line of text, read with the page's fonts and drawn lines (pdfa11y/math_page.py, math_rules)."""
import shutil

import pytest

from pdfa11y import math_reader as mr
from pdfa11y.model import Block, Document

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node for MathJax")


def _pdf(path):
    """One page: an overlined z, a fraction (a + b over c), a lone n, and y with a lowered k."""
    import pymupdf
    pdf = pymupdf.open()
    pg = pdf.new_page(width=400, height=300)

    def put(x, y, t, font="tiro", size=11):
        pg.insert_text((x, y), t, fontname=font, fontsize=size)
        return x + pymupdf.get_text_length(t, fontname=font, fontsize=size)
    x = put(40, 60, "Here the closure ")
    x0 = x
    x = put(x, 60, "z", "tiit")
    pg.draw_line((x0, 51.5), (x, 51.5), width=0.4)
    x = put(x, 60, " is taken, and the mean ")
    x0 = x
    x = put(x, 55, "a + b", "tiit")          # a fraction's numerator stands above the text line
    pg.draw_line((x0, 57.5), (x, 57.5), width=0.4)
    put(x0 + 8, 67, "c", "tiit")
    x = put(x + 2, 60, " is large for every ")
    x = put(x, 60, "n", "tiit")
    put(x, 60, ".")
    x = put(40, 100, "A second line of ordinary words follows here, with ")
    x = put(x, 100, "y", "tiit")
    x = put(x, 102, "k", "tiit", 7)
    put(x, 100, " as well.")
    pdf.save(path)
    pdf.close()
    return str(path)


def _read(tmp_path, reader=None):
    from pdfa11y import extract_digital, math_rules
    src = _pdf(tmp_path / "a.pdf")
    doc = extract_digital.build_document(src, "a.pdf")
    notes = {}
    md = math_rules.read(doc, src, notes, reader)
    return doc, src, md, notes


def test_every_character_gets_its_place_on_the_page(tmp_path):
    from pdfa11y import extract_digital, math_rules
    from pdfa11y.math_page import PageMap, math_font, ext_font
    src = _pdf(tmp_path / "a.pdf")
    doc = extract_digital.build_document(src, "a.pdf")
    pm = PageMap(src)
    b = doc.blocks[0]
    st = mr.Stream(b.html)
    gl = pm.glyphs(b, [st])[0]
    assert all(g is not None for g in gl)
    z = gl[st.raw.index("z")]
    assert z.ch == "z" and z.page == 1 and "Italic" in z.font and 50 < z.oy < 62
    assert len(pm.bars(1, 45, 70)) == 2 and pm.special(1) == []
    pm.close()
    assert math_font("ABCDEF+CMMI10") and not math_font("Times-Roman")
    assert ext_font("CMEX10") and not ext_font("CMMI10")
    assert math_rules.font_style(type("G", (), {"font": "MSBM10", "flags": 0, "ch": "R"})()) == "mathbb"


def test_overline_is_read_and_half_a_fraction_is_held(tmp_path):
    doc, src, md, notes = _read(tmp_path)
    formulas = mr.inline_formulas(md[1])
    assert formulas[0] == "\\overline{z}"            # the line drawn over the z
    assert "n" in formulas and "y_{k}" in formulas
    held = {formulas[n] for (_, n) in notes["holds"]}
    assert held == {"a+b", "c"}                       # the two halves of the fraction: never "underlined a + b"
    assert set(notes["holds"].values()) == {"bar"}
    # each formula knows where it stands
    bi, key, a, e = notes["where"][(1, 0)]
    assert "".join(mr.Stream(doc.blocks[bi].html).raw[a:e]) == "z"


@needs_node
def test_held_formulas_stay_text_and_are_listed(tmp_path, monkeypatch):
    from pdfa11y import pipeline
    monkeypatch.setenv("MATH_RULES", "1")
    doc, src, _, _ = _read(tmp_path)
    counts = pipeline.place_readings(doc, {"edits": {}, "keep_text": [], "log": [], "pages": {}}, src, str(tmp_path))
    assert counts["held"] == 2
    placed = {f["latex"] for f in doc.math.values()}
    assert "\\overline{z}" in placed and "a+b" not in placed
    assert "<em>a + b</em>" in doc.blocks[0].html     # still the page's own styled text
    held = [u for u in doc.math_unmatched if u.get("held")]
    assert {u["orig_text"] for u in held} == {"a + b", "c"} and "line drawn" in held[0]["why"]


def test_lone_zero_code_and_icon_marks_are_single_tokens():
    st = mr.Stream("a\x00b \x00ICON:k1\x00 c \x00MATH:3\x00 d")
    assert "".join(c for c in st.raw if c.isalpha()) == "abcd"


@needs_node
def test_a_formula_is_checked_at_its_own_place_only():
    doc = Document("t", "en", [Block(kind="para", page=1, html="<em>x</em> and then <em>x</em> again")], "t.pdf", "born-digital")
    st = mr.Stream(doc.blocks[0].html)
    second = max(i for i, c in enumerate(st.raw) if c == "x")
    c = mr.apply(doc, {1: "$x$"}, prefix="r", where={"r1.0": (0, None, second, second + 1)})
    assert c["used"] == 1
    assert doc.blocks[0].html.startswith("<em>x</em> and then ") and "MATH:0" in doc.blocks[0].html
    # held: found, counted, left as text
    doc = Document("t", "en", [Block(kind="para", page=1, html="<em>x</em> and then <em>x</em> again")], "t.pdf", "born-digital")
    c = mr.apply(doc, {1: "$x$"}, prefix="r", where={"r1.0": (0, None, second, second + 1)}, hold={"r1.0": "why"})
    assert c["used"] == 0 and c["held"] == 1 and doc.math_unmatched[0]["held"] and "MATH" not in doc.blocks[0].html


@needs_node
def test_granite_reads_a_held_formula_from_its_picture(tmp_path, monkeypatch):
    """The model's reading of a held formula is used only when it shows the printed characters at that place and
    says how they are set (the rules' own flat reading is what was held back)."""
    from pdfa11y import formula_model as fm
    src = _pdf(tmp_path / "a.pdf")
    st = mr.Stream("Take <em>x</em><em>y</em> here")
    item = {"key": (1, 0), "page": 1, "rect": (38, 48, 60, 76), "stream": st, "start": 4, "end": 6, "why": "bar"}
    answers = []

    def fake_model(name, items, log):
        assert name == "granite" and len(items) == 1 and items[0]["png"].endswith(".png")
        log.append({"program": "free model: granite", "formulas": len(items), "seconds": 0})
        return {items[0]["id"]: answers.pop(0)}
    monkeypatch.setattr(fm, "run_model", fake_model)
    log = []
    answers.append("<formula>\\frac{x}{y}.</formula>")
    assert fm.read_inline(src, [item], log, str(tmp_path)) == {(1, 0): "\\frac{x}{y}"}
    assert log[0]["inline"] and log[0]["used"] == 1
    for wrong in ("\\frac{a}{b}", "xy", "\\frac{x}{y}+1", ""):
        answers.append(wrong)
        assert fm.read_inline(src, [item], log, str(tmp_path)) == {}
    answers.append("\\frac{x}{v}")                 # one letter misread: repaired from what the page prints
    assert fm.read_inline(src, [item], log, str(tmp_path)) == {(1, 0): "\\frac{x}{y}"}
    assert log[-1]["repaired_from_page"] == 1


def test_held_formulas_on_one_line_go_to_the_picture_reader(tmp_path, monkeypatch):
    from pdfa11y import extract_digital, math_rules
    src = _pdf(tmp_path / "a.pdf")
    doc = extract_digital.build_document(src, "a.pdf")
    real = math_rules.structure

    def structure(pm, st, gl, a, b, bold_names=False):
        return (None, "stacked") if "".join(st.raw[a:b]) == "yk" else real(pm, st, gl, a, b, bold_names)
    monkeypatch.setattr(math_rules, "structure", structure)
    asked = []

    def reader(items):
        asked.extend(items)
        return {items[0]["key"]: "\\frac{y}{k}"}
    notes = {}
    md = math_rules.read(doc, src, notes, reader)
    # the two halves of the fraction are no picture of a whole formula; y with its k is
    assert len(asked) == 1 and asked[0]["why"] == "stacked" and asked[0]["page"] == 1
    x0, y0, x1, y1 = asked[0]["rect"]
    assert 0 < x1 - x0 < 20 and 85 < y0 < y1 < 110
    assert "\\frac{y}{k}" in mr.inline_formulas(md[1])
    assert notes["pictures"] == [asked[0]["key"]] and asked[0]["key"] not in notes["holds"]
    # without a reader they are simply held
    notes = {}
    math_rules.read(doc, src, notes)
    assert "stacked" in notes["holds"].values() and "pictures" not in notes


def test_inline_pictures_switch(monkeypatch):
    from pdfa11y import formula_model as fm
    monkeypatch.setenv("MATH_READER", "free")
    monkeypatch.setenv("MATH_MODEL_GRANITE", "/x/granite")
    monkeypatch.delenv("MATH_INLINE_MODEL", raising=False)
    assert fm.inline_on()
    monkeypatch.setenv("MATH_INLINE_MODEL", "0")
    assert not fm.inline_on()
    monkeypatch.setenv("MATH_INLINE_MODEL", "1")
    monkeypatch.delenv("MATH_MODEL_GRANITE")
    assert not fm.inline_on()


def test_old_math_font_slot_letters_become_their_signs():
    from pdfa11y.symbols import fix_text
    # Computer Modern's extension font with no character table: P is a sum sign, Z an integral, e a wide tilde
    assert fix_text("ABCDEF+CMEX10", "P") == "∑" and fix_text("CMEX7", "Z") == "∫"
    assert fix_text("CMEX10", "e") == "˜" and fix_text("CMEX10", "b") == "ˆ" and fix_text("CMEX10", "\x00") == "("
    # ordinary punctuation is left alone (a copy of the font with a character table gives a real one), and so
    # are real signs
    assert fix_text("CMEX10", "(") == "(" and fix_text("CMEX10", "∑") == "∑"
    # TeX's mapsto is a short bar (stored as 7) and an arrow; other fonts are untouched
    assert fix_text("CMSY10", "x 7→ y") == "x ↦ y" and fix_text("Times-Roman", "7→ P") == "7→ P"


def _own_line_pdf(path):
    """A paragraph whose second line is an equation by itself: s = (a + b) / c, the fraction drawn with a bar."""
    import pymupdf
    pdf = pymupdf.open()
    pg = pdf.new_page(width=400, height=300)

    def put(x, y, t, font="tiro", size=11):
        pg.insert_text((x, y), t, fontname=font, fontsize=size)
        return x + pymupdf.get_text_length(t, fontname=font, fontsize=size)
    put(40, 60, "We define the mean of the three values as")
    x = put(150, 90, "s", "tiit")
    x = put(x + 3, 90, "=")
    x0 = x + 4
    x1 = put(x0, 84.5, "a + b", "tiit")
    pg.draw_line((x0, 86.5), (x1, 86.5), width=0.4)
    put(x0 + 8, 95.5, "c", "tiit")
    put(40, 120, "and use it in what follows.")
    pdf.save(path)
    pdf.close()
    return str(path)


@needs_node
def test_equation_on_its_own_line_inside_a_paragraph_is_read_whole(tmp_path, monkeypatch):
    from pdfa11y import formula_model as fm
    from pdfa11y import math_rules, pipeline
    src = _own_line_pdf(tmp_path / "e.pdf")
    html = ("We define the mean of the three values as <em>s</em> = <em>c</em> <em>a + b</em> "
            "and use it in what follows.")           # the text stores the denominator first: the rules hold it

    def doc():
        d = Document("t", "en", [Block(kind="para", page=1, html=html)], "t.pdf", "born-digital")
        d.blocks[0].rect = (38, 48, 300, 124)
        return d
    asked = []

    def reader(items):
        asked.extend(items)
        return {}
    notes = {}
    math_rules.read(doc(), src, notes, reader)
    assert len(asked) == 1 and asked[0]["why"] == "lines" and len(asked[0]["group"]) >= 1
    st = asked[0]["stream"]
    assert "".join(st.raw[asked[0]["start"]:asked[0]["end"]]) == "s=ca+b"
    x0, y0, x1, y1 = asked[0]["rect"]
    assert x0 < 151 and x1 > 185 and y0 < 78 and y1 > 97          # the whole equation, both halves
    assert "bar" in notes["holds"].values()

    # through the pipeline, with a model that reads it right: one formula, checked like a display equation
    monkeypatch.setenv("MATH_RULES", "1")
    monkeypatch.setenv("MATH_READER", "free")
    monkeypatch.setenv("MATH_MODEL_GRANITE", "/x/granite")

    def answer(text):
        def fake_model(name, items, log):
            log.append({"program": "free model: granite", "formulas": len(items), "seconds": 0})
            return {it["id"]: text for it in items}
        monkeypatch.setattr(fm, "run_model", fake_model)
        monkeypatch.setattr(fm, "_pending", lambda d: [])
        d = doc()
        c = pipeline.place_readings(d, {"edits": {}, "keep_text": [], "log": [], "pages": {}}, src, str(tmp_path))
        return d, c
    d, c = answer("s = \\frac{a+b}{c}")
    assert [f["latex"] for f in d.math.values()] == ["s = \\frac{a+b}{c}"]
    assert c["by_reading"]["granite"]["inline_used"] == 1 and not c.get("held")
    assert d.blocks[0].html.startswith("We define the mean of the three values as \x00MATH:0\x00")
    assert d.blocks[0].html.endswith(" and use it in what follows.")
    # a reading with another character in it is not used: the pieces stay as they were, held
    d, c = answer("s = \\frac{a+b}{d}+1")
    assert c["held"] >= 1 and not any("frac" in f["latex"] for f in d.math.values())
    assert "<em>a + b</em>" in d.blocks[0].html


def test_a_picture_reading_must_agree_with_the_lines_drawn_in_the_picture():
    from pdfa11y.formula_model import _sound
    assert _sound({"bars": 1}, r"\frac{a}{b}")
    assert not _sound({"bars": 1}, r"\frac{2(S_{t}-R_{t})}{}")          # half a fraction was in the picture
    assert not _sound({"bars": 0}, r"\frac{\dot{b}_{91}}{0}")           # a column of a matrix has no bar
    assert _sound({"bars": 0}, r"\binom{n}{k}")
    assert _sound({"bars": 2}, r"\bar{x}+\frac{a}{b}")                  # a bar accent may be a drawn line
    assert not _sound({"bars": 2}, r"\frac{a}{b}")


def _g(ch, x, y, size=10, font="CMMI10"):
    from types import SimpleNamespace
    return SimpleNamespace(ch=ch, x0=x, x1=x + 0.5 * size, y0=y - 0.7 * size, y1=y + 0.2 * size, oy=y, size=size,
                           font=font, page=1)


def test_only_whole_equations_on_their_own_lines_go_to_the_model():
    from types import SimpleNamespace
    from pdfa11y import math_rules
    pm = SimpleNamespace(bars=lambda page, y0, y1: [], special=lambda page: [])
    row = [_g(c, 100 + 6 * k, 200) for k, c in enumerate("Q=a+b+c+d+e+f")]
    assert math_rules._whole_equation(pm, row, 10)
    assert not math_rules._whole_equation(pm, [_g(c, 100 + 6 * k, 200) for k, c in enumerate("a+b")], 10)
    # a column of a matrix: short rows one over another, no line between
    column = [_g("λ", 100, 200), _g("=", 106, 200), _g("0", 100, 215), _g("0", 100, 230)]
    assert not math_rules._whole_equation(pm, column, 10)
    assert math_rules._column(pm, column, None)
    # the same two rows with a fraction's bar between them are no column
    barred = SimpleNamespace(bars=lambda page, y0, y1: [(98, 205, 112, 205.4)], special=lambda page: [])
    assert not math_rules._column(barred, column[:3], None)


def test_sideways_line_is_placed_along_its_own_direction():
    import pymupdf
    from pdfa11y.math_page import page_glyphs
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((100, 400), "ab", fontsize=12, rotate=90)          # reads bottom to top
    page.insert_text((96, 380), "2", fontsize=7, rotate=90)            # set small, to the left: raised
    gs = page_glyphs(page, 1)
    a, b, two = (next(g for g in gs if g.ch == c) for c in "ab2")
    assert a.turned and b.turned and two.turned
    assert a.x0 < b.x0 < two.x0                                        # in reading order along the line
    assert abs(a.oy - b.oy) < 0.1 and two.oy < a.oy - 2                # the small one sits above the line
