"""The layout check: a formula whose characters match the page but whose parts sit somewhere else than its
reading says stays as printed (pdfa11y/math_layout.py)."""
import shutil

import pytest

from pdfa11y import math_layout, math_reader as mr
from pdfa11y.math_page import Glyph

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node for MathJax")
M = '<math xmlns="http://www.w3.org/1998/Math/MathML">{}</math>'


def g(ch, x, base, size=10.0, font="CMMI10"):
    """A printed character: its left edge, its baseline, and its size."""
    return Glyph(1, x, base - 0.7 * size, x + 0.5 * size, base + 0.2 * size, base, size, font, 0, ch)


def rules(mathml, glyphs, bars=(), display=True):
    return {name for name, _ in math_layout.check(M.format(mathml), glyphs, bars, display)}


def test_a_subscript_read_as_a_superscript_is_caught():
    page = [g("x", 100, 200), g("1", 105.5, 202.5, 7)]              # x with a lowered 1
    assert rules("<msub><mi>x</mi><mn>1</mn></msub>", page) == set()
    assert "script" in rules("<msup><mi>x</mi><mn>1</mn></msup>", page)


def test_a_subscript_of_a_subscript_run_together_is_caught():
    page = [g("x", 100, 200), g("t", 105.5, 202.5, 7), g("0", 109.5, 204, 5)]      # x, lowered t, lower 0
    nested = "<msub><mi>x</mi><msub><mi>t</mi><mn>0</mn></msub></msub>"
    flat = "<msub><mi>x</mi><mrow><mi>t</mi><mn>0</mn></mrow></msub>"
    assert rules(nested, page) == set()
    assert rules(flat, page) & {"size", "level"}


def test_a_fraction_is_top_over_bottom_with_its_bar():
    page = [g("a", 100, 194), g("b", 100, 208)]
    bar = [(99, 199.8, 107, 200.2)]
    frac = "<mfrac><mi>a</mi><mi>b</mi></mfrac>"
    assert rules(frac, page, bar) == set()
    assert "fraction" in rules("<mfrac><mi>b</mi><mi>a</mi></mfrac>", page, bar)      # upside down
    assert rules("<mi>a</mi><mi>b</mi>", page, bar)                                   # the fraction lost
    assert "bars-" in rules(frac, page, ())                                           # no bar drawn
    # a line the file draws twice (filled, then stroked) is one line
    assert rules(frac, page, bar + [(98.9, 199.7, 107, 200.2)]) == set()


def test_two_copies_of_a_character_are_tried_before_a_rule_counts_as_broken():
    # x_1 + x^1: whichever printed 1 the text matching took first, the reading is right
    page = [g("x", 100, 200), g("1", 105.5, 202.5, 7), g("+", 112, 200), g("x", 122, 200), g("1", 127.5, 196, 7)]
    ok = "<msub><mi>x</mi><mn>1</mn></msub><mo>+</mo><msup><mi>x</mi><mn>1</mn></msup>"
    swapped = "<msup><mi>x</mi><mn>1</mn></msup><mo>+</mo><msub><mi>x</mi><mn>1</mn></msub>"
    assert rules(ok, page) == set()
    assert "script" in rules(swapped, page)


def test_no_verdict_without_one_place_on_the_page():
    two_pages = [g("x", 100, 200), Glyph(2, 105, 195, 110, 204, 202, 7, "CMR7", 0, "1")]
    assert math_layout.check(M.format("<msup><mi>x</mi><mn>1</mn></msup>"), two_pages) == []
    assert math_layout.check(M.format("<msup><mi>x</mi><mn>1</mn></msup>"), []) == []
    assert math_layout.check("<math><broken", [g("x", 100, 200)]) == []


def _pdf(path):
    """A line with x, a lowered t, and a 0 lowered again (x with the subscript t-sub-0)."""
    import pymupdf
    d = pymupdf.open()
    p = d.new_page(width=400, height=300)
    p.insert_text((40, 60), "For every time the path", fontsize=11, fontname="tiro")
    p.insert_text((160, 60), "x", fontsize=11, fontname="tiit")
    p.insert_text((165.5, 62.5), "t", fontsize=7.5, fontname="tiit")
    p.insert_text((168.2, 64.2), "0", fontsize=5.5, fontname="tiro")
    p.insert_text((174, 60), "stays inside the region.", fontsize=11, fontname="tiro")
    d.save(path)
    d.close()
    return str(path)


@needs_node
def test_a_flattened_subscript_stays_as_printed_and_can_be_used_as_math(tmp_path, monkeypatch):
    from pdfa11y import extract_digital
    src = _pdf(tmp_path / "a.pdf")

    def place(latex, **kw):
        doc = extract_digital.build_document(src, "a.pdf")
        layout = math_layout.Review(doc, src) if kw.pop("check", True) else None
        counts = mr.apply(doc, {1: f"${latex}$"}, layout=layout, **kw)
        return doc, counts

    # the characters match either way; only the nested reading sits as printed
    doc, counts = place("x_{t0}")
    assert counts["used"] == 0 and counts["held"] == 1 and counts["layout"] == 1
    u = doc.math_unmatched[0]
    assert u["layout"] and u["held"] and u["why"].startswith("where its parts sit differs from the page")
    assert "<math" in u["mathml"] and u["speech"] and "\x00MATH" not in doc.blocks[0].html
    doc, counts = place("x_{t_0}")
    assert counts["used"] == 1 and not counts.get("layout")
    # a person's choice on Review Formulas, and the switch
    doc, counts = place("x_{t0}", layout_ok=["1.0"])
    assert counts["used"] == 1 and not counts.get("layout")
    doc, counts = place("x_{t0}", check=False)
    assert counts["used"] == 1
    monkeypatch.setenv("MATH_LAYOUT_CHECK", "0")
    assert not math_layout.enabled()


def test_the_rules_reader_gets_the_same_line_up(tmp_path):
    """The text is lined up with the page once: what the layout check hands the rules reader is what the reader
    would have worked out itself."""
    from pdfa11y import extract_digital, math_rules
    from tests.test_math_page import _pdf as page_with_formulas
    src = page_with_formulas(tmp_path / "a.pdf")
    doc = extract_digital.build_document(src, "a.pdf")
    alone = math_rules.read(doc, src, {})
    notes = {}
    review = math_layout.Review(doc, src)
    shared = math_rules.read(doc, src, notes, lined=review)
    assert shared == alone and notes.get("where")
    b = doc.blocks[0]
    st = mr.Stream(b.html)
    assert review.stream_glyphs(b, None, st) == review.pm.glyphs(b, [st])[0]
    review.close()


def test_a_table_rule_under_a_letter_is_not_a_missing_bar():
    page = [g("n", 100, 200)]
    assert rules("<mi>n</mi>", page, [(40, 201.5, 290, 202)], display=False) == set()       # a rule across the table
    assert "bars+" in rules("<mi>n</mi>", page, [(99, 201.5, 107, 202)], display=False)     # a bar under the letter


def test_a_sum_sign_drawn_above_the_baseline_is_not_another_line():
    # a publisher's symbol font: the sum sign's origin sits most of a line above the text baseline
    page = [g("a", 100, 200), g("=", 107, 200), g("∑", 116, 192, font="AdvP4C4E46"),
            g("i", 116, 209, 6), g("d", 126, 200)]
    below = "<mi>a</mi><mo>=</mo><munder><mo>∑</mo><mi>i</mi></munder><mi>d</mi>"
    above = "<mi>a</mi><mo>=</mo><mover><mo>∑</mo><mi>i</mi></mover><mi>d</mi>"
    assert rules(below, page) == set()
    assert rules(above, page)
