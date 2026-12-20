"""The page side of the formula check: stray letters from extension fonts repaired, signs built from pieces read
as one sign, and the article's own LaTeX placed by its characters when the equation numbers differ."""
import pytest

from pdfa11y import math_reader as mr, symbols
from pdfa11y.model import Block, Document


@pytest.fixture(autouse=True)
def _no_document():
    symbols.RAW_OMX.clear()
    yield
    symbols.RAW_OMX.clear()


class _Page:
    def __init__(self, spans):
        self.spans = spans

    def get_fonts(self):
        return [(0, "", "", font) for font, _ in self.spans]

    def get_text(self, kind):
        return {"blocks": [{"lines": [{"spans": [{"font": font, "chars": [{"c": c} for c in text]}
                                                   for font, text in self.spans]}]}]}


def test_extension_fonts_that_keep_tex_slots_are_repaired():
    symbols.learn([_Page([("LMMathExtension10-Regula", "Z\x14\x15P"), ("txexs", "e\x10\x11"), ("txexas", "e")])])
    assert symbols.fix_text("LMMathExtension10-Regula", "Z") == "∫"        # Latin Modern
    assert symbols.fix_text("LMMathExtension10-Regula", "!") == ")"        # punctuation slots are pieces too
    assert symbols.fix_text("LMMathExtension10-Regula", " ") == " "        # a space stays a space
    assert symbols.fix_text("txexs", "e\u00cd") == "˜∑"                    # Times-style TeX fonts
    assert symbols.fix_text("txexas", "e") == "e"                          # their companion has other slots
    assert symbols.fix_text("esint10", "\u02c6") == "∫"


def test_a_renumbered_extension_font_is_left_alone():
    # some PDF makers renumber the glyphs 1, 2, 3, ... in order of use: slot 8 is then whatever came eighth
    symbols.learn([_Page([("cmex10", "".join(chr(c) for c in range(1, 28)))])])
    assert symbols.fix_text("cmex10", "\x08") == "\x08"
    symbols.learn([_Page([("LMMathExtension10-Regula", "".join(chr(c) for c in range(1, 60)))])])
    assert symbols.fix_text("LMMathExtension10-Regula", "\x08") == "\x08"  # letters, but no gaps: renumbered


def test_without_a_document_only_the_careful_repair_runs():
    assert symbols.fix_text("LMMathExtension10-Regula", "Z") == "Z"
    assert symbols.fix_text("CMEX10", "Z!") == "∫!"                        # as before


def test_tx_symbol_font_accents_become_combining_marks():
    assert symbols.fix_text("txsys", "\u00ae\u00a4\u00a5") == "\u20d7\u0307\u0308"


def _matches(latex, printed):
    c = mr.convert([latex])[0]
    return mr.display_matches(latex, c["mathml"], printed)


def test_signs_built_from_pieces():
    assert _matches(r"f(x) \Big|_{x=0} = 1", "f(x) |||| x=0 = 1")          # a tall bar set as short bars
    assert _matches(r"a \neq b", "a\u0338 = b")                            # TeX's \not, then the sign
    assert _matches(r"a \implies b", "a =⇒ b")
    assert _matches(r"\Delta x = \ddot{y} + \vec{z}", "∆x = y\u0308 + z\u20d7")
    assert _matches(r"\sum_k a_k", "∑\ufe01 k ak")                         # a variation selector is not a mark
    assert not _matches(r"a = b", "a\u0338 = b")
    assert not _matches(r"|x| = 1", "x| = 1")


def _doc(*eqs):
    blocks = []
    for num, text, page in eqs:
        b = Block("equation", text=text, page=page, caption=num)
        blocks.append(b)
    d = Document("t", "en", blocks, "t.pdf", "born-digital")
    d.math, d.math_unmatched = {}, []
    return d


def test_source_formula_placed_by_its_characters_when_numbers_differ():
    doc = _doc(("A.1", "E(x) = mc2 + px + qy + rz", 3), ("A.2", "F(y) = ab + cd + ef + gh", 3))
    md = {3: "$$E(x) = mc^{2} + px + qy + rz \\tag{12}$$\n\n$$F(y) = ab + cd + ef + gh \\tag{13}$$"}
    assert mr.apply_display(doc, md, prefix="a")["used"] == 0             # by number alone: nothing
    c = mr.apply_display(doc, md, prefix="a", by_content=True)
    assert c["used"] == 2 and c["by_content"] == 2
    assert doc.blocks[0].math["latex"].startswith("E(x)") and doc.blocks[1].math["latex"].startswith("F(y)")


def test_by_content_needs_one_candidate_and_enough_characters():
    doc = _doc(("A.1", "E(x) = mc2 + px + qy + rz", 3), ("A.2", "x = 1", 3))
    md = {3: "$$E(x) = mc^{2} + px + qy + rz \\tag{12}$$\n\n$$E(x) = mc_{2} + px + qy + rz \\tag{13}$$\n\n"
             "$$x = 1 \\tag{14}$$"}
    c = mr.apply_display(doc, md, prefix="a", by_content=True)
    assert c["used"] == 0                                                 # two candidates; and one too short
