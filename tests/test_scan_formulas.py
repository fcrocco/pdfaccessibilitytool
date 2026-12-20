"""Formulas on scanned pages: the safety check on picture readings, and formula areas kept as paragraphs of their
own (pdfa11y/pipeline.py read_scan_math, pdfa11y/extract_scan.py _place_model_formulas)."""
from types import SimpleNamespace

from pdfa11y import extract_scan
from pdfa11y.pipeline import _runaway, scan_reading_ok


def test_good_reading_passes():
    assert scan_reading_ok(r"P _ { E O } = \frac { 1 } { 2 } \sin ^ { 2 } ( \phi _ { 2 } - \phi _ { 1 } )",
                           "Pro = 4 sin?(d2 — 41)") == ""


def test_runaway_reading_stays_text():
    latex = "& a = ANNIHILATE = OCC 0 0 0 1 1 " + "0 " * 200
    assert _runaway(latex)
    assert scan_reading_ok(latex, "a= ANNIHILATE = (8 1)") == "the reader lost its place"
    assert _runaway(r"\begin{smallmatrix} " + "0 & " * 40 + r"\end{smallmatrix}")


def test_short_repeats_are_fine():
    assert not _runaway(r"f _ { + + } + f _ { - - }")
    assert not _runaway("0 0 0 0")


def test_letters_must_overlap_the_page():
    assert scan_reading_ok(r"x " * 60, "x") == "the reader lost its place"
    assert scan_reading_ok(r"\text {Prob} ( \text {match} ) = f _ { + + } + f _ { - - }",
                           "Prob(match) = f++ + f--") == ""


def test_empty_reading():
    assert scan_reading_ok("  ", "x = 1") == "nothing was read"


def test_formula_lines_marked(monkeypatch):
    line = lambda y, words: {"x0": 100, "x1": 500, "y0": y, "y1": y + 30, "words": words, "conf": [90] * len(words)}
    lines = [line(100, ["We", "have"]), line(200, ["P", "=", "1/2", "sin"]), line(300, ["so", "that"])]
    monkeypatch.setattr(extract_scan, "ocr_document", SimpleNamespace(
        formulas={(1, 0): [{"box": (90, 190, 510, 240), "png": b"png"}]}, halves={}), raising=False)
    assert extract_scan._place_model_formulas([(1, 0)], [lines]) == 1
    assert [L.get("formula") for L in lines] == [None, "1.0.0", None]
    assert extract_scan.FORMULA_PNG == {"1.0.0": b"png"}


def test_prose_box_is_not_a_formula(monkeypatch):
    words = "this is a long line of ordinary prose with many words".split()
    lines = [{"x0": 100, "x1": 500, "y0": 200, "y1": 230, "words": words, "conf": [90] * len(words)}]
    monkeypatch.setattr(extract_scan, "ocr_document", SimpleNamespace(
        formulas={(1, 0): [{"box": (90, 190, 510, 240), "png": b"png"}]}, halves={}), raising=False)
    assert extract_scan._place_model_formulas([(1, 0)], [lines]) == 0
    assert "formula" not in lines[0]


def test_misspelled_words_stay_text():
    # the live reader on Feynman's scan: "Prob" read as letters "P B O", "first index is" as "f s i s"
    ocr = "Prob(second index is ++)=f,,+f_, [spinx up]"
    bad = (r"\operatorname { P B O } ( \operatorname { s e c o n d } \operatorname { i n d e x } \operatorname { i s } + )"
           r" = f _ { + + } + f _ { - + }")
    assert scan_reading_ok(bad, ocr) == "the words printed in it were misread"
    bad2 = r"\operatorname { P B } ( \operatorname { f } \operatorname { s } \operatorname { i } \operatorname { s } + ) = f"
    assert scan_reading_ok(bad2, "Prob(first indexis+)=f,,+f,—[spinz up]") == "the words printed in it were misread"
    good = r"\operatorname { P r o b } ( \operatorname { n o m a t c h } ) = f _ { + - } + f _ { - + }"
    assert scan_reading_ok(good, "Prob(no match)= f,_+/f_, [spin y down]") == ""


def test_garbled_math_letters_are_not_words():
    # OCR of math makes look-alike words ("pate", "Dasisjesi"); they don't count against a reading
    assert scan_reading_ok(r"\rho ( x , x ^ { \prime } ) = \sum _ { \alpha } p _ { \alpha }",
                           "Ep(x, x’)= 2 pate\"(x)pa(x’).") == ""
    assert scan_reading_ok(r"F _ { t + 1 } ( \{ s \} ) = \sum _ { \{ s ^ { \prime } \} }",
                           "Faui(())= & [Dasisjesi.--) ACC)") == ""
