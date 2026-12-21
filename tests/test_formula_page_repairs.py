"""The page side of the formula check: stray letters from extension fonts repaired, signs built from pieces read
as one sign, and the article's own LaTeX placed by its characters when the equation numbers differ."""
import pytest

from pdfa11y import math_reader as mr, symbols
from pdfa11y.model import Block, Document


@pytest.fixture(autouse=True)
def _no_document():
    symbols.RAW_OMX.clear(); symbols.NAMED.clear(); symbols._LEARNT.clear()
    yield
    symbols.RAW_OMX.clear(); symbols.NAMED.clear(); symbols._LEARNT.clear()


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


def test_more_signs_built_from_pieces():
    assert _matches(r"a \iff b", "a ⇐⇒ b")                                # a long double arrow in two pieces
    assert _matches(r"a \cong b", "a ∼= b")
    assert _matches(r"\left\| x \right\| = 1", "‖‖ x ‖‖ = 1")              # a tall double bar in pieces
    assert _matches(r"\underbrace{a + b}_{n} = c", "a + b ⏟⏟ n = c")       # the tips of a brace are not content
    assert not _matches(r"a + b = c", "a + b ⏟ = c")
    assert not _matches(r"a \cong b", "a = b")


def test_a_glyph_name_says_which_sign_it_is():
    assert symbols.glyph_char("summationdisplay") == "∑"
    assert symbols.glyph_char("parenleftBigg") == "("
    assert symbols.glyph_char("integraldisplaydouble") == "∬"
    assert symbols.glyph_char("uni2211") == "∑"
    assert symbols.glyph_char("a11") is None and symbols.glyph_char("g37") is None   # a name that says nothing
    assert symbols.glyph_char("mapsto") is None                           # drawn from two pieces: left alone


class _NamedPdf:
    """Fonts with glyph names and no characters given for them: (font name, {slot: glyph name})."""
    def __init__(self, fonts):
        self.fonts = fonts

    def __iter__(self):
        return iter([self])

    def get_fonts(self, full=False):
        return [(i + 1, "", "Type1", "ABCDEF+" + name) for i, (name, _) in enumerate(self.fonts)]

    def xref_object(self, xref, compressed=True):
        return str(xref)


def _named(monkeypatch, fonts, given=None):
    pdf = _NamedPdf(fonts)
    monkeypatch.setattr(symbols, "_glyph_names", lambda pdf, xref, obj, kind: (pdf.fonts[xref - 1][1], True))
    monkeypatch.setattr(symbols, "_to_unicode", lambda pdf, obj: (given or {}).get(int(obj), {}))
    symbols._learn_names(pdf)


def test_signs_are_repaired_from_the_names_in_the_font(monkeypatch):
    _named(monkeypatch, [("fourier-mex", {88: "summationdisplay", 90: "integraldisplay", 32: "parenleftbig"})])
    assert symbols.fix_text("ABCDEF+fourier-mex", "XZ") == "∑∫"
    assert symbols.fix_text("fourier-mex", " ") == " "                     # a space may be a real space


def test_no_repair_where_the_pdf_already_gives_the_character(monkeypatch):
    _named(monkeypatch, [("mathfont", {88: "summationdisplay"})], given={1: {88: "∑"}})
    assert symbols.fix_text("mathfont", "X") == "X"


def test_no_repair_where_two_glyphs_give_the_same_character(monkeypatch):
    # a text font and its math companion under one name: "(" from the text font must stay "("
    _named(monkeypatch, [("Iwona", {40: "braceleftbig"}), ("Iwona", {40: "parenleft"})])
    assert symbols.fix_text("Iwona", "(") == "("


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


def test_a_lone_big_sign_counts_with_the_row_it_hangs_in():
    """A ∑ or tall bracket of an extension font hangs below its baseline; the PDF's box for it sits above."""
    import pymupdf
    from pdfa11y.extract_digital import _ink
    piece = {"text": "∑", "bbox": pymupdf.Rect(267, 204, 280, 214),
             "spans": [{"text": "∑", "font": "txexs", "origin": (267, 212), "size": 10}]}
    tall = {"text": "(", "bbox": pymupdf.Rect(229, 231, 235, 268),
            "spans": [{"text": "(", "font": "CMEX10", "origin": (229, 238), "size": 10}]}
    assert _ink(tall) == tall["bbox"]            # (a box that already spans the tall piece is left as it is)
    assert _ink(piece).y0 == 211 and _ink(piece).y1 == 221
    letter = {"text": "x", "bbox": pymupdf.Rect(267, 204, 280, 214),
              "spans": [{"text": "x", "font": "NewTXMI", "origin": (267, 212)}]}
    assert _ink(letter) == letter["bbox"]
    hat = dict(piece, text="ˆ", spans=[{"text": "ˆ", "font": "txexs", "origin": (267, 212)}])
    assert _ink(hat) == hat["bbox"]


def test_allowed_changes_take_an_arrow_built_from_pieces_as_the_one_sign():
    from bs4 import BeautifulSoup
    from pdfa11y.allowed_changes import _math_shows_printed
    m = lambda t: BeautifulSoup(f"<math><mi>a</mi><mo>{t}</mo><mi>b</mi></math>", "lxml").find("math")
    assert _math_shows_printed(m("⟺"), "a ⇐⇒ b")
    assert not _math_shows_printed(m("⟺"), "a ⇐ b")
    assert not _math_shows_printed(m("="), "a ⇐⇒ b")


def test_a_hat_before_a_math_letter_is_no_lost_space():
    from pdfa11y.verify import _space_lost
    assert not _space_lost(["ˆ𝑋𝑡and"], ["ˆ𝑋𝑡", "and"])
    assert _space_lost(["Correspondingauthors"], ["Corresponding", "authors"])


def test_maps_to_arrow_in_latin_modern_and_computer_modern():
    # TeX draws \mapsto from a short bar (stored as "7") and an arrow
    assert symbols.fix_text("ABCDEF+LMMathSymbols10-Regular", "x 7→ y") == "x ↦ y"
    assert symbols.fix_text("CMSY10", "7→") == "↦"
    assert symbols.fix_text("Times-Roman", "7→") == "7→"                   # a real seven before an arrow


def test_capital_greek_glyph_names_with_a_digit():
    # MathTime's slanted capitals are named "Delta1", "Sigma1"
    assert symbols.glyph_char("Delta1") == "Δ"
    assert symbols.glyph_char("Sigma1") == "Σ"


class _SlotPage:
    def __init__(self, slots):
        self.slots, self.reads = slots, 0

    def get_text(self, kind, flags=None):
        self.reads += 1
        return {"blocks": [{"lines": [{"spans": [{"font": "MTMI", "chars": [
            {"c": s, "bbox": (10 + 5 * i, 0, 15 + 5 * i, 10), "origin": (10 + 5 * i, 8)}
            for i, s in enumerate(self.slots)]}]}]}]}


def _raw(chars, font="MTMI"):
    return {"blocks": [{"lines": [{"spans": [{"font": font, "chars": [
        {"c": c, "bbox": (10 + 5 * i, 0, 15 + 5 * i, 10), "origin": (10 + 5 * i, 8)} for i, c in enumerate(chars)]}]}]}]}


def test_a_character_the_pdf_does_not_give_is_named_from_its_glyph(monkeypatch):
    _named(monkeypatch, [("MTMI", {161: "Delta1"})])
    page = _SlotPage("\u00a1y")
    d = symbols.name_unknowns(page, _raw("\ufffdy"))
    assert [c["c"] for c in d["blocks"][0]["lines"][0]["spans"][0]["chars"]] == ["Δ", "y"]
    # a page with no such character is not read a second time
    page = _SlotPage("xy")
    symbols.name_unknowns(page, _raw("xy"))
    assert page.reads == 0
    # a font whose glyph names say nothing keeps the unknown character
    d = symbols.name_unknowns(_SlotPage("\u00a1"), _raw("\ufffd", font="Other"))
    assert d["blocks"][0]["lines"][0]["spans"][0]["chars"][0]["c"] == "\ufffd"


def test_a_vector_arrow_after_its_letter_is_written_as_vec():
    from pdfa11y.math_rules import Stream, latex
    st = Stream("<em>J</em>\u20d7<sub><em>s</em></sub> = <em>F</em><em>J</em>\u20d7<sub><em>k</em></sub>")
    assert latex(st, 0, len(st.chars)) == "\\vec{J}_{s}=F\\vec{J}_{k}"


def test_a_list_number_after_the_full_stop_is_not_part_of_the_formula():
    from pdfa11y.math_rules import Stream, _trim
    st = Stream("<em>H</em>. (2)")
    a, b = _trim(st, 0, len(st.chars))
    assert "".join(st.chars[a:b]) == "H"
    st = Stream("<em>f</em>(2)")
    assert _trim(st, 0, len(st.chars)) == (0, len(st.chars))


def test_a_quantum_state_keeps_its_closing_bracket():
    from pdfa11y.math_rules import Stream, _trim
    def cut(h):
        st = Stream(h)
        a, b = _trim(st, 0, len(st.chars))
        return "".join(st.raw[a:b])
    assert cut("|<em>ψ</em>⟩") == "|ψ⟩"
    assert cut("|<em>ψ</em>⟩. (5)") == "|ψ⟩"
    assert cut("⟨<em>ψ</em>|") == "⟨ψ|"
    assert cut("<em>x</em>⟩") == "x"                      # no bar opens it: a stray bracket is still dropped


def _glyphs(st, places):
    """One Glyph per character of the stream: (x0, x1, baseline, size)."""
    from pdfa11y.math_page import Glyph
    return [Glyph(1, x0, oy - 0.7 * size, x1, oy + 0.2 * size, oy, size, "F", 0, st.raw[i])
            for i, (x0, x1, oy, size) in enumerate(places)]


def test_a_mark_with_no_width_belongs_to_the_letter_the_text_puts_it_on():
    # a publisher's hat: the PDF gives the place of the pen (a word space left of the letter), not of the ink
    from pdfa11y.math_rules import Stream, latex
    st = Stream("= <em>u</em>\u0302<sub>2</sub>")
    gl = _glyphs(st, [(447, 453, 120, 8), (455.4, 460, 120, 8), (453.1, 453.1, 120, 8), (460, 463, 122, 6)])
    assert latex(st, 0, len(st.chars), gl) == "=\\hat{u}_{2}"


def test_no_accent_is_put_on_a_comma_or_a_relation_sign():
    # the hat's own letter is not in the text (a glyph with no character): the formula is left unread
    from pdfa11y.math_rules import Stream, latex
    st = Stream("<em>U</em>(0) =\u0302 , <em>I</em>")
    assert latex(st, 0, len(st.chars)) is None


def test_a_part_set_one_level_deeper_on_the_page_is_read_that_way():
    # θ with "ΔT it (m) +" below: "it" is smaller and lower than the lowered part, "+" smaller and raised on it
    from pdfa11y.math_rules import Stream, latex
    st = Stream("<em>θ</em><sub>Δ<em>T</em><em>it</em>(<em>m</em>)</sub>+ = 1")
    gl = _glyphs(st, [(360, 364, 738.6, 7.8), (364, 368, 740.9, 5.5), (368.6, 371.8, 740.9, 5.5),
                      (371.8, 372.9, 742.1, 4.0), (372.9, 374.8, 742.1, 4.0), (374.8, 376.9, 740.9, 5.5),
                      (376.9, 381.5, 740.9, 5.5), (381.5, 383.6, 740.9, 5.5), (383.6, 386.7, 738.8, 4.0),
                      (390, 396, 738.6, 7.8), (399, 403, 738.6, 7.8)])
    assert latex(st, 0, len(st.chars), gl) == "θ_{ΔT_{it}(m)^{+}}=1"
    # with no page to ask, the text's levels stand
    assert latex(st, 0, len(st.chars)) == "θ_{ΔTit(m)}+=1"


def test_a_reading_that_starts_with_a_script_on_nothing_is_left_unread():
    # "∑_{j∈J} α = 1" where the page text has no ∑: the lowered part would hang on nothing
    from pdfa11y.math_rules import Stream, latex
    st = Stream("<sub><em>j</em></sub> <em>α</em> = 1")
    assert latex(st, 0, len(st.chars)) is None
    st = Stream("<em>α</em><sub><em>j</em></sub> = 1")
    assert latex(st, 0, len(st.chars)) == "α_{j}=1"
