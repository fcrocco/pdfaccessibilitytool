"""Math reading: formulas are used only when they match the printed characters (no copyrighted samples needed)."""
import json
import os
import shutil
import sys

import pytest

from pdfa11y import math_reader as mr
from pdfa11y.model import Block, Document

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
needs_node = pytest.mark.skipif(not os.path.isdir(os.path.join(ROOT, "tools", "node_modules", "mathjax-full"))
                                or not shutil.which("node"), reason="cd tools && npm install")


def doc_with(*htmls):
    blocks = [Block("para", text="", html=h, page=1) for h in htmls]
    return Document("t", "en", blocks, "t.pdf", "born-digital")


def test_inline_formulas_in_markdown():
    assert mr.inline_formulas("Let $x_1$ be and $$y=1$$ then $\\alpha$.") == ["x_1", "\\alpha"]


@needs_node
def test_only_formulas_matching_the_page_are_used():
    doc = doc_with("Let <em>𝑥</em><sub>1</sub> be a point and <em>𝜔</em><sup>2</sup> its weight, with <em>𝑦</em> &gt; 0.")
    # the model reads x_1 right, misreads the superscript 2 as a subscript, and invents a hat on y
    md = "Let $x_1$ be a point and $\\omega_2$ its weight, with $\\hat{y} > 0$."
    counts = mr.apply(doc, {1: md})
    assert counts["used"] == 1 and counts["not_matched"] == 2
    f = doc.math[0]
    assert f["latex"] == "x_1" and f["orig_text"] == "𝑥1" and f["speech"] == "x sub 1"
    h = doc.blocks[0].html
    assert "\x00MATH:0\x00" in h and "𝜔" in h and "Let " in h


@needs_node
def test_rendered_copy_keeps_the_text_and_passes_the_checks():
    from pdfa11y import allowed_changes, render, verify
    doc = doc_with("The bundle <em>𝐿</em><sub><em>𝑖</em></sub> over <em>𝐷</em> is ample.")
    mr.apply(doc, {1: "The bundle $L_i$ over $D$ is ample."})
    out = render.render_html(doc, {}, {})
    assert '<span class="imath" data-a11y-original="𝐿𝑖"><math alttext="L sub i"' in out
    assert verify.remediated_text(out).split() == "The bundle 𝐿𝑖 over 𝐷 is ample.".split()
    ac = allowed_changes.check(out, [], [], False, None)
    assert ac["ok"] and ac["counts"]["inline_math"] == 2
    pdf_html = render.render_html(doc, {}, {}, for_pdf=True)
    assert 'data-formula-alt="L sub i"><em>𝐿</em><sub><em>𝑖</em></sub></span>' in pdf_html


@needs_node
def test_a_math_that_shows_other_characters_is_refused_by_the_final_check():
    from pdfa11y import allowed_changes
    bad = ('<p>Let <span class="imath" data-a11y-original="𝑥1"><math><msub><mi>x</mi><mn>2</mn></msub></math></span>.</p>')
    ac = allowed_changes.check(f"<html><body><main>{bad}</main></body></html>", [], [], False, None)
    assert not ac["ok"]


def test_final_check_treats_dots_and_drawn_bars_alike():
    from pdfa11y.allowed_changes import _same_marks
    assert _same_marks("w1,⋯,wn", "𝑤1, . . . , 𝑤𝑛") and _same_marks("x…y", "𝑥· · ·𝑦")
    assert _same_marks("ν―t", "𝜈𝑡")              # an underline drawn as a rule on the page
    assert not _same_marks("x2", "𝑥1")


@needs_node
def test_speech_fixes():
    out = mr.convert(["\\Omega_t \\wedge \\pi_t^*\\Omega_D", "\\Delta", "\\operatorname{Diam}_{\\omega}(X_t)"])
    s = [o["speech"] for o in out]
    assert "ohms" not in s[0] and "wedge" in s[0] and "star" in s[0] and "asterisk" not in s[0]
    assert s[1] == "Delta"
    assert "Diam sub omega of open paren" in s[2]


@needs_node
def test_speech_says_labels_marks_and_signs_plainly():
    """What a listener hears (tools/math_speech.js): a raised label isn't a power, and nothing is reordered."""
    cases = {
        r"C^{2,\alpha}(X)": "C superscript 2 comma alpha of X",
        r"g^{ij}": "g superscript i j",
        r"z^{\dagger}_{1t}": "z sub 1 t superscript dagger",
        r"n^{0}_{1}": "n sub 1 superscript 0",
        r"L^q(U)": "L superscript q of U",
        r"H^1(D)": "H superscript 1 of D",
        r"J^{\mathrm{int}}_{n}": "J sub n superscript int",
        r"U^{\hat{\dagger}}_{M}": "U sub M superscript dagger hat",
        r"x^{\hat{a}}": "x raised to the a hat power",
        r"\rho^{(k)}": "rho superscript open paren k close paren",
        r"x^2+y^{n-1}": "x squared plus y raised to the n minus 1 power",
        r"e^{-x}": "e raised to the negative x power",
        r"T^{-1}": "T to the negative 1 power",
        r"\int_0^1 f": "the integral from 0 to 1 of f",
        r"\|u\|": "the norm of u",
        r"\vec{J}_{s}": "vector J sub s",
        r"\tilde{T}_{it}(m)": "T tilde sub i t of m",
        r"x_{1}(a+b)": "x sub 1 times open paren a plus b close paren",
        r"\overrightarrow{AB}": "vector A B",
        r"a\rightarrow b": "a right arrow b",
        r"\mathfrak{s}(\boldsymbol{x})": "fraktur s of bold x",
        r"X_{\infty}": "X sub infinity",
        r"\bar{\partial}\phi": "partial bar phi",
        r"\dot{z}_t": "z dot sub t",
        r"\underline{\nu}_t": "nu underbar sub t",
        r"f\mapsto r": "f maps to r",
        r"L_1\otimes L_2": "L sub 1 tensor L sub 2",
        r"\lambda_j": "lambda sub j",
        r"|\psi\rangle": "ket psi",
        r"\langle\psi(0)|\psi(t)\rangle": "bra psi of 0 ket psi of t",
        r"\mathrm{d v o l}_T": "dvol sub T",
        r"\begin{aligned} a & = b \end{aligned}": "a equals b",
    }
    out = mr.convert(list(cases))
    assert {k: o["speech"] for k, o in zip(cases, out)} == cases
    # only the spoken text changes: the MathML is the formula as read
    assert "<msup>" in out[0]["mathml"] and "220E" not in "".join(o["mathml"] for o in out)


def make_math_pdf(path):
    """One line with an italic x and a lowered 1 (x₁), as LaTeX output prints it."""
    import pymupdf
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 80), "Notes on Points", fontsize=20)
    p.insert_text((72, 120), "Let", fontsize=11, fontname="helv")
    p.insert_text((92, 120), "x", fontsize=11, fontname="Times-Italic")
    p.insert_text((97.5, 123), "1", fontsize=7, fontname="Times-Roman")
    p.insert_text((104, 120), "be a point on the line, and let", fontsize=11, fontname="helv")
    p.insert_text((260, 120), "y", fontsize=11, fontname="Times-Italic")
    p.insert_text((268, 120), "be its height.", fontsize=11, fontname="helv")
    d.set_metadata({"title": "Notes on Points"})
    d.save(path)
    return path


# the text of make_math_pdf's page with its formulas, one of them misread (the page prints x_1)
READING = {"1": "Let $x_2$ be a point on the line, and let $y$ be its height."}


@pytest.fixture()
def fake_reading(monkeypatch):
    """The article's LaTeX from arXiv, without the network. Returns the module, for tests that make it fail."""
    from pdfa11y import arxiv_source

    def read(front, log):
        log.append({"arxiv": "1234.5678", "used": True})
        return {"id": "1234.5678", "pages": READING}
    monkeypatch.setenv("MATH_READER", "arxiv")
    monkeypatch.setenv("MATH_ARXIV", "1")
    monkeypatch.setattr(arxiv_source, "read", read)
    # base-14 test fonts aren't math fonts, so say which page has math
    monkeypatch.setattr(mr, "pages_with_math", lambda path: [1])
    return arxiv_source


@needs_node
def test_pipeline_end_to_end(tmp_path, fake_reading, monkeypatch):
    import pikepdf
    from pdfa11y.pipeline import remediate
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    r = remediate(pdf, str(tmp_path / "out"), name="n", ai=False)
    # y is used; x_2 isn't: the page prints x1
    assert r["math"]["counts"]["used"] == 1 and r["math"]["counts"]["not_matched"] == 1
    assert r["content_check"]["identical"] and r["pdf_text_check"]["identical"]
    assert r["allowed_changes_check"]["ok"]
    html = open(r["outputs"]["html"]).read()
    assert '<span class="imath" data-a11y-original="y"><math alttext="y"' in html
    with pikepdf.open(r["outputs"]["pdf"]) as p:
        alts = [str(o.get("/Alt")) for o in p.objects if isinstance(o, pikepdf.Dictionary) and o.get("/S") == "/Formula"]
    assert alts == ["y"]
    info = json.load(open(tmp_path / "out" / "n_math.json"))
    assert info["arxiv"]["pages"] and info["unmatched"][0]["latex"] == "x_2"
    # a rebuild reuses the reading (nothing is looked up again), and a reviewer's edit is checked the same way
    monkeypatch.setattr(fake_reading, "read", lambda front, log: 1 / 0)
    # the page's text doesn't mark the 1 as lowered, so x_1 is used and flagged for a look
    info["edits"] = {info["unmatched"][0]["id"]: "x_1"}
    side = tmp_path / "reviewed.math.json"
    side.write_text(json.dumps(info))
    r2 = remediate(pdf, str(tmp_path / "out2"), name="n", ai=False, math_json=str(side))
    assert not r2["math"].get("error")
    assert r2["math"]["counts"]["used"] == 2 and r2["content_check"]["identical"] and r2["allowed_changes_check"]["ok"]
    m2 = json.load(open(tmp_path / "out2" / "n_math.json"))
    assert next(f for f in m2["formulas"] if f["latex"] == "x_1")["check"] == ["scripts"]
    assert all(f["rect"][0] == 1 for f in m2["formulas"])            # where each is printed, for its picture
    # LaTeX a person typed and approved is used as typed, even when the page stores other characters
    info["edits"] = {info["formulas"][0]["id"]: "\\frac{q}{7}"}
    side.write_text(json.dumps(info))
    r3 = remediate(pdf, str(tmp_path / "out3"), name="n", ai=False, math_json=str(side))
    assert r3["math"]["counts"]["used"] == 1 and r3["content_check"]["identical"] and r3["allowed_changes_check"]["ok"]
    html = open(r3["outputs"]["html"]).read()
    assert "<mfrac>" in html and 'data-a11y-original="y"' in html and not any("Took back" in n for n in r3["notes"])


def test_switch_off_means_no_math(tmp_path, monkeypatch):
    from pdfa11y.pipeline import remediate
    monkeypatch.setenv("MATH_READER", "none")
    r = remediate(make_math_pdf(str(tmp_path / "n.pdf")), str(tmp_path / "o"), name="n", ai=False)
    assert r["math"] is None and "<math" not in open(r["outputs"]["html"]).read()


@needs_node
def test_reviewer_can_leave_a_formula_as_text():
    html = "Let <em>𝑥</em><sub>1</sub> and <em>𝑥</em><sub>2</sub> be points, then <em>𝑥</em><sub>1</sub> again."
    md = "Let $x_1$ and $x_2$ be points, then $x_1$ again."
    doc = doc_with(html)
    counts = mr.apply(doc, {1: md}, keep_text={"1.0"})
    # the first x_1 stays as printed, and the later formulas still find their own places
    assert counts["used"] == 2 and counts["kept_as_text"] == 1
    assert [f["id"] for f in doc.math.values()] == ["1.1", "1.2"]
    assert doc.blocks[0].html.startswith("Let <em>𝑥</em><sub>1</sub> and ")
    kept = doc.math_unmatched[0]
    assert kept["kept"] and kept["id"] == "1.0" and kept["orig_text"] == "𝑥1"


@needs_node
def test_same_pdf_uploaded_again_reuses_the_saved_reading(tmp_path, fake_reading, monkeypatch):
    from pdfa11y.pipeline import remediate
    monkeypatch.setenv("MATH_CACHE_DIR", str(tmp_path / "cache"))
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    r1 = remediate(pdf, str(tmp_path / "a"), name="n", ai=False)
    assert r1["math"]["counts"]["used"] == 1 and len(list((tmp_path / "cache").glob("*.json"))) == 1
    # a new upload of the same file: arXiv isn't asked again, and the result is the same
    asked = []
    monkeypatch.setattr(fake_reading, "read", lambda front, log: asked.append(1))
    r2 = remediate(pdf, str(tmp_path / "b"), name="n", ai=False)
    assert not asked and not r2["math"].get("error") and r2["math"]["counts"] == r1["math"]["counts"]
    log = json.load(open(tmp_path / "b" / "n_ai_log.json"))["math_reading"]
    assert log["model"] is None and log["arxiv_source"]["steps"][0]["arxiv_lookup"].startswith("reused")
    m = json.load(open(tmp_path / "b" / "n_math.json"))
    assert m["fingerprint"] == json.load(open(tmp_path / "a" / "n_math.json"))["fingerprint"]
    assert open(tmp_path / "b" / "n_math.json").read(300).find('"fingerprint"') >= 0
    # a different file is looked up afresh
    other = tmp_path / "other.pdf"
    other.write_bytes(open(pdf, "rb").read() + b"\n% different\n")
    remediate(str(other), str(tmp_path / "c"), name="n", ai=False)
    assert asked


@needs_node
def test_math_reading_runs_alongside_the_rest(tmp_path, fake_reading, monkeypatch):
    import threading
    from pdfa11y import pipeline
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    go, read = threading.Event(), fake_reading.read
    monkeypatch.setattr(fake_reading, "read", lambda front, log: go.wait(60) and read(front, log))
    h = pipeline.start_math_reading(pdf, str(tmp_path / "o"), None, False)
    assert h["thread"].is_alive() and h["arxiv"] is None      # started, and the caller goes on at once
    go.set()
    h["thread"].join()
    assert h["arxiv"]["pages"] == READING
    r = pipeline.remediate(pdf, str(tmp_path / "out"), name="n", ai=False)
    assert r["math"]["counts"]["used"] == 1


@needs_node
def test_document_read_by_marker_keeps_its_formulas_on_a_rebuild(tmp_path, monkeypatch):
    """Marker, the reader of earlier versions, is gone; a document it read still rebuilds from its saved reading, with
    the same formula ids, so a person's answers stay with their formulas."""
    from pdfa11y.pipeline import remediate
    monkeypatch.setenv("MATH_READER", "free")
    monkeypatch.delenv("MATH_MODEL_GRANITE", raising=False)
    monkeypatch.delenv("MATH_MODEL_CODEFORMULA", raising=False)
    side = tmp_path / "reviewed.math.json"
    side.write_text(json.dumps({"fingerprint": "", "engine": "marker", "pages": READING, "edits": {"1.0": "x_1"},
                                "log": [{"program": "marker_single", "pages": 1, "seconds": 9, "ok": True}]}))
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    r = remediate(pdf, str(tmp_path / "out"), name="n", ai=False, math_json=str(side))
    assert not r["math"].get("error") and r["content_check"]["identical"]
    got = {f["id"]: f["latex"] for f in json.load(open(tmp_path / "out" / "n_math.json"))["formulas"]}
    assert got == {"1.0": "x_1", "1.1": "y"}
    log = json.load(open(tmp_path / "out" / "n_ai_log.json"))["math_reading"]
    assert log["model"].startswith("Marker") and not log["this_run"]     # the record still says what read it


def test_numbered_display_equations_in_markdown():
    md = "Then $$F_t = f_1 f_2, \\quad (1.1)$$ and $$a=b$$ and $$\\Theta = -dt + \\theta, \\tag{2.8}$$."
    assert mr.display_formulas(md) == [("1.1", "F_t = f_1 f_2,"), ("2.8", "\\Theta = -dt + \\theta,")]


@needs_node
def test_display_equation_used_only_when_its_characters_match():
    good = Block("equation", text="Θ = −𝑑𝑡+ 𝜃,", page=3, caption="2.8")
    bad = Block("equation", text="𝐽′′′ 𝛼(0) = 0,", page=3, caption="3.24")
    doc = Document("t", "en", [good, bad], "t.pdf", "born-digital")
    md = "$$\\Theta = -dt + \\theta, \\quad (2.8)$$ $$J''_\\alpha(0) = 0, \\quad (3.24)$$"
    counts = mr.apply_display(doc, {3: md})
    assert counts["used"] == 1 and counts["not_matched"] == 1      # the reader dropped a prime: refused
    assert good.math["speech"] and "<math" in good.math["mathml"] and not getattr(bad, "math", None)
    assert doc.math["d3.2.8"]["display"]


def test_styled_letters_and_page_style_wins():
    assert mr.styled_letter("V", "script") == "𝒱" and mr.styled_letter("B", "script") == "ℬ"
    assert mr.styled_letter("g", "fraktur") == "𝔤" and mr.styled_letter("R", "double-struck") == "ℝ"
    assert [mr.char_style(c) for c in "𝒱𝔤ℝx"] == ["script", "fraktur", "double-struck", None]
    # the page prints a fraktur g; the reader wrote double-struck: the page wins. A plain R can't tell.
    assert mr.style_fix("\\mathbb{g} + \\mathbb{R}", "𝔤 + R") == ("\\mathfrak{g} + \\mathbb{R}", ["g: double-struck -> fraktur"])
    m = mr._compact('<math><mi data-mjx-variant="-tex-calligraphic" mathvariant="script">F</mi>'
                    '<mi mathvariant="double-struck">CP</mi></math>')
    assert m == '<math><mi>ℱ</mi><mi mathvariant="normal">ℂℙ</mi></math>'


def test_list_item_starting_with_formula_keeps_number_allowance():
    # a numbered line that became an <ol> item whose first words are a formula (MathML letters differ
    # from the printed math letters): the number is still the list's own, not "missing from copy"
    from pdfa11y.verify import content_check
    lines = [(1, 10, 20, 800, "1. 𝐺𝑃 is of the form given."), (1, 30, 40, 800, "2. Nothing else holds.")]
    html = ('<html><body><ol><li><span class="imath" data-a11y-original="𝐺𝑃"><math><mi>G</mi><mi>P</mi></math>'
            '</span> is of the form given.</li><li>Nothing else holds.</li></ol></body></html>')
    r = content_check(lines, html)
    assert r["identical"], r["unexplained"]
    assert r["allowed_differences"]["list number → <ol> numbering"] == 2


@needs_node
def test_drawn_accents_scripts_on_the_line_and_lookalike_letters():
    # a wide hat drawn as a line (not stored); a subscript the page keeps on the line; ν read as v
    doc = doc_with("Let <em>𝑋</em><sub><em>𝑡</em></sub> and <em>𝑋</em>𝑡 with <em>𝜈</em><sub>0</sub> and <em>𝑦</em> here.")
    counts = mr.apply(doc, {1: "Let $\\widehat{X}_t$ and $X_t$ with $v_0$ and $\\hat{y}$ here."})
    assert counts["used"] == 3 and counts["not_matched"] == 1      # a small hat on y must be printed
    used = {f["read_latex"]: f for f in doc.math.values()}
    assert "layout" in used["\\widehat{X}_t"]["check"]
    assert "scripts" in used["X_t"]["check"]
    assert used["v_0"]["latex"] == "\\nu _0"                       # corrected to the page's letter
    from pdfa11y import allowed_changes, render
    out = render.render_html(doc, {}, {})
    assert allowed_changes.check(out, [], [], False, None)["ok"]
    # raised on the page but on the line in the formula: refused
    doc2 = doc_with("so <em>𝑥</em><sup>2</sup> holds")
    assert mr.apply(doc2, {1: "so $x2$ holds"})["used"] == 0


@needs_node
def test_display_allows_marks_drawn_not_stored():
    cases = [
        ("\\Omega_t = \\sum_{j=0}^k a_j", "Ω𝑡= 𝑘 𝑗=0 𝑎𝑗", True),               # ∑ drawn
        ("f = \\begin{cases} a, & x>0 \\\\ b, & x\\le 0 \\end{cases}", "𝑓= ⎧⎨⎩ 𝑎, 𝑥> 0 𝑏, 𝑥≤0", True),
        ("(x, y) \\mapsto x + y", "(𝑥, 𝑦) ↦→𝑥+ 𝑦", True),                       # ↦ printed as bar + arrow
        ("\\lambda_2 = \\widetilde{O}(r^2)", "𝜆2 = 𝑂(𝑟2)", True),                  # wide tilde drawn
        ("x = y + 1", "𝑥= 𝑦+ 2", False),                                          # a real difference
        ("x = \\hat{y}", "𝑥= 𝑦", False),                                          # a small hat must be printed
    ]
    got = mr.convert([c[0] for c in cases])
    for (latex, printed, want), c in zip(cases, got):
        assert mr.display_matches(latex, c["mathml"], printed) == want, latex
    # an equation without a number, printed as a paragraph of its own
    doc = doc_with("Then we get", "𝐴𝑖12𝐴𝑗21 · 𝑦3 · (𝑦1𝑑𝑦2 −𝑦2𝑑𝑦1).")
    counts = mr.apply_display(doc, {1: "Then we get $$A_{i12}A_{j21} \\cdot y_3 \\cdot (y_1 dy_2 - y_2 dy_1).$$"})
    assert counts["used"] == 1 and counts["unnumbered"] == 1
    f = next(iter(doc.math.values()))
    assert f["block"] and doc.blocks[1].html == mr.PLACEHOLDER.format(0)
    from pdfa11y import allowed_changes, render, verify
    out = render.render_html(doc, {}, {})
    assert 'display="block"' in out and allowed_changes.check(out, [], [], False, None)["ok"]
    assert "𝐴𝑖12𝐴𝑗21 · 𝑦3 · (𝑦1𝑑𝑦2 −𝑦2𝑑𝑦1)." in verify.remediated_text(out)
    assert mr.DISPLAY_NUM_RE.search("x \\quad (\\text{3.91})").group(1) == "3.91"


@needs_node
def test_long_unnumbered_equation_wraps_in_the_pdf(tmp_path):
    from pdfa11y import render, verify
    line = " = ".join(f"𝐴𝑖{k}𝑦𝛽𝑦𝛾 ∧𝑑𝑥𝑖∧𝑑𝑥𝑗" for k in range(1, 9)) + "."
    latex = " = ".join(f"A_{{i{k}}} y_\\beta y_\\gamma \\wedge dx_i \\wedge dx_j" for k in range(1, 9)) + "."
    doc = doc_with("Then we get", line)
    assert mr.apply_display(doc, {1: f"Then we get $$ {latex} $$"})["unnumbered"] == 1
    pdf_html = render.render_html(doc, {}, {}, for_pdf=True)
    pdf = str(tmp_path / "o.pdf")
    render.render_pdf(pdf_html, pdf, "t")
    r = verify.pdf_matches_html(pdf, pdf_html)
    assert r["identical"], r["differences"][:5]


@needs_node
def test_double_struck_letters_and_longer_formulas_keep_their_place():
    # the blackboard font stores a plain "L"; the italic 𝐿 nearby is another letter
    doc = doc_with("on <em>𝐿</em>, and the bundle L ⊗ <em>𝐿</em><sup>′</sup> here.")
    counts = mr.apply(doc, {1: "on $L$, and the bundle $\\mathbb{L}$ $\\otimes L'$ here."})
    assert counts["used"] == 3
    assert [f["orig_text"] for f in doc.math.values()] == ["𝐿", "L", "⊗ 𝐿′"]
    doc2 = doc_with("only <em>𝐿</em> here")
    assert mr.apply(doc2, {1: "only $\\mathbb{L}$ here"})["used"] == 0
    # a short formula read just before a longer one that holds its characters: the place is the longer one's
    doc3 = doc_with("with <em>𝐺</em><sub><em>𝜆</em></sub>≡ <em>𝑥</em><sup>2</sup> + <em>𝜆</em> for all")
    counts = mr.apply(doc3, {1: "with $x^2$ $G_\\lambda \\equiv x^2 + \\lambda$ for all"})
    assert counts["used"] == 1 and doc3.math[0]["read_latex"] == "G_\\lambda \\equiv x^2 + \\lambda"
    assert "longer formula" in doc3.math_unmatched[0]["why"]


def _line(seq, x0, y0, x1, y1, *spans, block=0):
    import pymupdf
    sp = [{"text": t, "size": size, "bbox": (a, b, c, d), "font": "F", "flags": 0, "color": 0}
          for t, size, (a, b, c, d) in spans]
    return {"seq": seq, "bbox": pymupdf.Rect(x0, y0, x1, y1), "spans": sp, "text": "".join(s["text"] for s in sp),
            "block": block}


def test_stacked_scripts_keep_a_text_line_together():
    from pdfa11y import extract_digital as ed
    # "coordinates {w′₂, ...}": the PDF ends a line with the prime and starts the next with the 2 under it
    body = [_line(0, 40, 100, 300, 110, ("Some words of a sentence to set the body size", 10, (40, 100, 300, 110)))]
    A = _line(1, 40, 120, 266, 132, ("we obtain local coordinates {𝑤", 10, (40, 122, 262, 132)), ("′", 7.3, (262, 120, 266, 127)))
    B = _line(2, 262, 124, 300, 135, ("2", 7.3, (262, 128, 266, 135)), (", in a neighborhood", 10, (266, 124, 300, 134)))
    out = ed._merge_baseline_fragments(body + [A, B], [], 600, False)
    texts = [L["text"] for L in out]
    assert any("{𝑤′" in t and "2, in a neighborhood" in t for t in texts), texts


def test_wide_display_equation_starting_near_the_margin_is_one_equation():
    from pdfa11y import extract_digital as ed
    prose = [_line(k, 40, 20 + 12 * k, 450, 30 + 12 * k, ("Words of an ordinary sentence in the paragraph here", 10,
                                                           (40, 20 + 12 * k, 450, 30 + 12 * k))) for k in range(4)]
    eq = [_line(10, 47, 100, 114, 112, ("−log 𝐶= 1", 10, (47, 100, 114, 112))),
          _line(11, 115, 100, 250, 112, ("𝑛( 1 𝑘− )(𝑇2 −1) +", 10, (115, 100, 250, 112))),
          _line(12, 252, 100, 330, 112, ("log ∥𝑆𝐻∥ + 𝑇−1𝐵𝑇.", 10, (252, 100, 330, 112)))]
    num = _line(13, 420, 101, 449, 111, ("(4.97)", 10, (420, 101, 449, 111)))
    bands = ed._one_column_bands(prose + eq + [num], [num], 10)
    assert [L["seq"] for L in bands[id(num)]] == [10, 11, 12]


def test_a_letter_of_an_italic_word_is_not_a_formula():
    doc = doc_with("the <em>nonlinear</em> case")
    assert mr.apply(doc, {1: "the non$l$inear case"})["used"] == 0
    # an italic letter set right against the next word (no space stored) is still a formula
    doc2 = doc_with("parameters <em>t</em>and <em>T</em>here")
    assert mr.apply(doc2, {1: "parameters $t$ and $T$ here"})["used"] == 2


def test_a_second_reading_fills_only_the_gaps():
    doc = doc_with("Let <em>𝑥</em><sub>1</sub> and <em>𝑦</em><sup>2</sup> be given.")
    first = mr.apply(doc, {1: "Let $x_1$ and $y_2$ be given."}, prefix="a")
    assert first["used"] == 1 and doc.math[0]["id"] == "a1.0"
    second = mr.apply(doc, {1: "Let $x_1$ and $y^2$ be given."}, more=True)
    # x_1 is already placed (nothing matches across it), so only y^2 is new
    assert second["used"] == 1 and [f["id"] for f in doc.math.values()] == ["a1.0", "1.1"]
    assert "\x00MATH:0\x00" in doc.blocks[0].html and "\x00MATH:1\x00" in doc.blocks[0].html


def test_arxiv_author_macros_of_every_common_form():
    from pdfa11y import arxiv_source as ax
    tex = r"""\documentclass{article}
\usepackage{bm,braket}
\newcommand{\la}{\left\langle}
\newcommand{\ra}{\right\rangle}
\newcommand{\dbar}{d\hspace*{-0.08em}\bar{}\hspace*{0.1em}}
\newcommand{\nrm}[2][2]{\|#2\|_{#1}}
\providecommand{\eps}{\varepsilon}
\def\pair#1#2{(#1,#2)}
\let\ph\varphi
\DeclarePairedDelimiter{\abs}{\lvert}{\rvert}
\begin{document}
A $\la x \ra$ b $\dbar Q$ c $\nrm{x}+\nrm[1]{y}$ d $\eps+\ph$ e $\pair{a}{b}$ f $\abs{z}$ g $\bm\Omega$
h $\ket{m}U$ i $\sumint_m$.
\begin{tabular}{ll} a & b\\$x^2$ & c\\[2pt] d & $y$ \end{tabular}
\end{document}"""
    got = [lx for _, lx, _, _ in ax.build(tex)]
    assert got[0] == r"\left\langle x \right\rangle"              # an opening macro isn't closed off in braces
    assert got[1] == r"{d\hspace{-0.08em}\bar{}\hspace{0.1em}} Q"
    assert got[2] == r"\|x\|_{2}+\|y\|_{1}"                        # an optional argument and its default
    assert got[3] == r"{\varepsilon}+{\varphi }" and got[4] == "(a,b)"
    assert got[5] == r"\left\lvert z \right\rvert" and got[6] == r"\boldsymbol{\Omega}"
    assert got[7] == r"\left|m\right\rangle U"                      # not \rangleU
    assert got[8] == "{\u2a0b}_m"
    assert got[9:] == ["x^2", "y"]                                 # a row break before $ or [ starts no formula


def test_arxiv_source_is_read_and_numbered_like_latex():
    from pdfa11y import arxiv_source as ax
    tex = r"""\documentclass{amsart}
\newcommand{\R}{\mathbb{R}}
\DeclareMathOperator{\Ric}{Ric}
\numberwithin{equation}{section}
\begin{document}
\section{Introduction}
Let $x\in\R$ % a comment with $y$
be fixed. Then
\begin{equation}\label{e1} \Ric = 0 \end{equation}
and \begin{align} a &= b \\ c &= d \nonumber \\ e &= f \end{align}
\subsection{On $C^{2,\alpha}$ metrics}
\begin{equation*} z \end{equation*}
\appendix
\section{More}
Some more words before it,
\begin{equation} w \end{equation}
\end{document}"""
    items = ax.build(tex)
    assert [(k, n) for k, _, n, _ in items] == [("inline", None), ("display", "1.1"), ("display", "1.2"),
                                                ("display", "1.3"), ("inline", None), ("display", None),
                                                ("display", "A.1")]
    assert items[0][1] == "x\\in{\\mathbb{R}}" and items[1][1] == "\\operatorname{Ric} = 0"
    assert items[3][1].split() == ["c", "=", "d", "e", "=", "f"] and items[4][1] == "C^{2,\\alpha}"
    # pages: each formula gets the page of the words just before it
    W = "introduction let be fixed then and on metrics more some more words before it".split()
    pages, stats = ax.assign_pages(items, W, [1, 1, 1, 1, 1, 2, 2, 2, 3, 3, 3, 3, 3, 3])
    assert pages[1].startswith("$x\\in") and "\\tag{A.1}" in pages[3]
    # an archive with a main file and an \input file
    import io, tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, body in (("main.tex", r"\documentclass{article}\begin{document}\input{sec1}\end{document}"),
                           ("sec1.tex", r"Hello $q$.")):
            data = body.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    assert "Hello $q$" in ax.main_tex(buf.getvalue())


def test_arxiv_lookup_needs_title_author_and_abstract_to_agree():
    from pdfa11y import arxiv_source as ax
    page = "Complex structure degenerations of Calabi-Yau metrics. Song Sun. Abstract: we make progress on collapsing"
    entry = {"title": "Complex structure degenerations of Calabi-Yau metrics", "authors": ["Song Sun"],
             "summary": "We make progress on collapsing"}
    assert ax._same_article(entry, "Complex structure degenerations of Calabi-Yau metrics", page)
    assert not ax._same_article(entry | {"authors": ["A. Nother"]}, entry["title"], page)
    assert not ax._same_article(entry | {"title": "Something else entirely here"}, entry["title"], page)
    log = []
    assert ax.find_id({"id": "1906.03368", "titles": [], "text": ""}, log) == "1906.03368"
    assert ax.ID_RE.search("Preprint arXiv:1906.03368v3 [math.DG]").group(1) == "1906.03368"


def test_arxiv_search_asks_once_per_title_and_records_every_failed_try(monkeypatch):
    from pdfa11y import arxiv_source as ax
    asked = []

    def busy_then_fine(title, api):
        asked.append(title)
        if len(asked) == 1:
            raise OSError("HTTP Error 429")
        return []
    monkeypatch.setattr(ax, "_search", busy_then_fine)
    monkeypatch.setattr(ax.time, "sleep", lambda s: None)
    front = {"id": "", "titles": ["The Same Long Title", "The same long title"], "text": ""}
    log = []
    assert ax.find_id(front, log) == "" and len(asked) == 2          # one title: a failed try and a good one
    assert log[0]["arxiv_lookup"] == "try failed" and log[0]["error"] == "HTTP Error 429"
    assert ax.settled(log)                                           # arXiv did answer in the end

    def busy(title, api):
        asked.append(title)
        raise OSError("timed out")
    asked.clear()
    monkeypatch.setattr(ax, "_search", busy)
    log = []
    assert ax.find_id(front, log) == "" and len(asked) == 3
    assert [x.get("try") for x in log[:3]] == [1, 2, 3] and not ax.settled(log)


def test_slow_arxiv_is_waited_for_only_when_there_is_much_to_gain(monkeypatch):
    import threading
    from pdfa11y import arxiv_source as ax
    monkeypatch.setattr(ax, "SHORT_WAIT", 0.05)

    def waited(log, equations):
        done = threading.Event()
        t = threading.Thread(target=done.wait, args=(0.5,), daemon=True)
        t.start()
        try:
            return ax.wait_for(t, log, equations), t.is_alive()
        finally:
            done.set()
    assert waited([], 0) == (False, True)                            # few equations: not waited for
    assert waited([{"arxiv_lookup": "try failed"}], ax.FEW_EQUATIONS - 1) == (False, True)
    assert waited([], ax.FEW_EQUATIONS) == (True, False)             # many: waited for to the end
    assert waited([{"arxiv_lookup": "title search", "id": "1234.5678"}], 0) == (True, False)      # found: its download too


def test_a_document_goes_on_without_a_slow_arxiv_and_asks_again_next_time(tmp_path, monkeypatch):
    import time
    from pdfa11y import arxiv_source, pipeline
    for k, v in {"MATH_READER": "free", "MATH_RULES": "1", "MATH_ARXIV": "1",
                 "MATH_CACHE_DIR": str(tmp_path / "cache")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MATH_MODEL_GRANITE", raising=False)
    monkeypatch.delenv("MATH_MODEL_CODEFORMULA", raising=False)
    monkeypatch.setattr(arxiv_source, "SHORT_WAIT", 0.05)
    monkeypatch.setattr(mr, "pages_with_math", lambda path: [1])
    calls = []

    def slow(front, log):
        calls.append(1)
        time.sleep(60)
    monkeypatch.setattr(arxiv_source, "read", slow)
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    for out in ("a", "b"):
        r = pipeline.remediate(pdf, str(tmp_path / out), name="n", ai=False)
        assert r["math"]["counts"]["by_reading"]["rules"]["inline_used"] >= 1      # read from the page instead
        assert "wasn’t waited for" in r["math"]["arxiv"]["log"][-1]["arxiv_lookup"]
        assert r["step_seconds"]["formulas"] < 30
    assert len(calls) == 2


@needs_node
def test_arxiv_reading_first_then_the_pages_own_letters(tmp_path, fake_reading, monkeypatch):
    from pdfa11y import pipeline
    monkeypatch.setenv("MATH_READER", "free")
    monkeypatch.setenv("MATH_RULES", "1")
    monkeypatch.delenv("MATH_MODEL_GRANITE", raising=False)
    monkeypatch.delenv("MATH_MODEL_CODEFORMULA", raising=False)
    seen = {}

    def fake_read(front, log):
        seen["front"] = front                  # read from the PDF before the background work starts
        log.append({"arxiv": "1234.5678", "used": True})
        return {"id": "1234.5678", "pages": {"1": "$x_1$"}}
    monkeypatch.setattr(fake_reading, "read", fake_read)
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    r = pipeline.remediate(pdf, str(tmp_path / "out"), name="n", ai=False)
    by = r["math"]["counts"]["by_reading"]
    assert by["arxiv"] == {"inline_used": 1, "display_used": 0} and by["rules"]["inline_used"] == 1
    assert "words" in seen["front"] and r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    info = json.load(open(tmp_path / "out" / "n_math.json"))
    assert sorted(f["id"][0] for f in info["formulas"]) == ["a", "r"] and info["arxiv"]["id"] == "1234.5678"
    log = json.load(open(tmp_path / "out" / "n_ai_log.json"))["math_reading"]
    assert log["arxiv_source"]["id"] == "1234.5678"


def test_pages_with_math_skip_bullets_and_lone_arrows(tmp_path):
    import pymupdf
    d = pymupdf.open()
    p1 = d.new_page()                                        # a list with Symbol-font bullets: no math
    for k in range(4):
        p1.insert_text((72, 80 + 20 * k), "", fontname="symb")
        p1.insert_text((90, 80 + 20 * k), "Read the chapter before class.", fontname="helv")
    p2 = d.new_page()                                        # an arrow beside an author's name: no math
    p2.insert_text((72, 80), "A. Author ⇑ and B. Author", fontname="helv")
    p3 = d.new_page()                                        # Greek letters from the Symbol font: math
    p3.insert_text((72, 80), "abg", fontname="symb")
    path = str(tmp_path / "m.pdf")
    d.save(path)
    assert mr.pages_with_math(path) == [3]


def test_arxiv_alone(tmp_path, monkeypatch):
    """The admin can tick arXiv without the free reader: only the article's LaTeX is looked up."""
    from pdfa11y import arxiv_source, pipeline
    pdf = make_math_pdf(str(tmp_path / "notes.pdf"))
    monkeypatch.setenv("MATH_READER", "arxiv")
    monkeypatch.setenv("MATH_ARXIV", "1")
    monkeypatch.setenv("MATH_READER_PAGES", "all")
    looked = []
    monkeypatch.setattr(arxiv_source, "read", lambda front, log: looked.append(1) or log.append({"arxiv_lookup": "none"}))
    assert mr.enabled()
    h = pipeline.start_math_reading(pdf, str(tmp_path / "o"), None, False)
    h["thread"].join()
    assert looked and h["arxiv"] == {"id": ""}
    # with arXiv unticked too, nothing is read
    monkeypatch.setenv("MATH_ARXIV", "0")
    assert not mr.enabled() and pipeline.start_math_reading(pdf, str(tmp_path / "o2"), None, False) is None


@needs_node
def test_display_arrows_and_big_glyphs_built_from_pieces():
    """Labelled and long arrows printed as dashes and a head (−−→), hook arrows as ↩→, tall brackets from a font
    that stores them as " and #, and a □ that is the formula's own: all match. A misread still doesn't."""
    cases = [
        (True, r"0 \rightarrow H^2(P) \xrightarrow{p^*} H^2(S) \xrightarrow{\int} H^0(P) \rightarrow 0.",
         "0 →𝐻2(𝑃) 𝑝∗ −−→𝐻2(𝑆) ∫ −→𝐻0(𝑃) →0."),
        (False, r"0 \rightarrow H^2(P) \xrightarrow{P^*} H^2(S) \rightarrow 0.", "0 →𝐻2(𝑃) 𝑝∗ −−→𝐻2(𝑆) →0."),
        (True, r"d E_H : T|_H \longrightarrow D|_H", "𝑑𝐸𝐻: 𝑇|𝐻−→𝐷|𝐻"),
        (True, r"D \hookrightarrow Q \hookrightarrow Q \rightarrow D", "𝐷↩→𝑄↩→𝑄→𝐷"),
        (True, r"(z_1, z_2) \mapsto \left[ \frac{z_1}{z_2} : 1 \right].", "(𝑧1, 𝑧2) ↦→ \" 𝑧1 𝑧2 : 1 # ."),
        (True, r"\square : P \rightarrow P; f \mapsto r^5 f", "□: 𝑃→𝑃; 𝑓↦→𝑟5 𝑓"),
        (False, r"a \rightarrow b", "𝑎−→𝑏"),                      # dashes with no long arrow in the LaTeX
    ]
    conv = mr.convert([c[1] for c in cases])
    for (want, latex, printed), c in zip(cases, conv):
        assert mr.display_matches(latex, c["mathml"], printed) is want, latex


@needs_node
def test_sharp_read_as_hash_or_natural_is_tried_as_sharp_where_the_page_prints_it():
    # the reader writes the page's ♯ as "#" (\#) or as \natural: tried as \sharp, used only where the page shows ♯
    doc = doc_with("is E<sub>t</sub>V <sup>♯</sup> <sub>t+1</sub>, and <em>n</em><sup>♯</sup><sub>t</sub> with "
                   "<em>m</em><sup>♮</sup> here, but <em>k</em><sup>b</sup> there.")
    md = "is $E_t V_{t+1}^\\#$, and $n_t^\\natural$ with $m^\\natural$ here, but $k^\\#$ there."
    counts = mr.apply(doc, {1: md})
    used = {f["read_latex"]: f["latex"] for f in doc.math.values()}
    assert used["E_t V_{t+1}^\\#"] == "E_t V_{t+1}^\\sharp"
    assert used["n_t^\\natural"] == "n_t^\\sharp"
    assert used["m^\\natural"] == "m^\\natural"                    # the page prints ♮: the reading as written
    assert "k^\\#" not in used and counts["not_matched"] == 1      # neither # nor ♯ is printed: refused
    assert mr.lookalike_variants("V_t^\\# + a^\\natural")[0] == "V_t^\\sharp + a^\\sharp"
    assert mr.lookalike_variants("x^\\naturalx") == []             # not a command of its own: left alone
    # display equations: the same variant, also only when the page's marks match it
    good = Block("equation", text="βkπEt ˜V ♯ t+1 = 0.", page=2, caption="20")
    bad = Block("equation", text="βkπEt ˜V t+1 = 0.", page=2, caption="21")
    d = Document("t", "en", [good, bad], "t.pdf", "born-digital")
    c = mr.apply_display(d, {2: "$$\\beta k_\\pi E_t\\tilde{V}_{t+1}^\\# = 0. \\quad (20)$$ "
                                "$$\\beta k_\\pi E_t\\tilde{V}_{t+1}^\\# = 0. \\quad (21)$$"})
    assert c["used"] == 1 and good.math["latex"].endswith("^\\sharp = 0.") and not getattr(bad, "math", None)


@needs_node
def test_accent_stored_before_its_letter_in_plain_text_is_math():
    # a PDF that prints the formula in plain upright letters, with the accent stored as its own character
    # before the letter (˜V, ˆX): the accent is the sign of math, and each accent must still be there
    doc = doc_with("since ˜V and ˆX1t/ ˜X1t are given, but V and X1t/X1t also.")
    md = "since $\\tilde{V}$ and $\\hat{X}_{1t}/\\tilde{X}_{1t}$ are given, but $\\tilde{V}$ and $\\hat{X}_{1t}/\\hat{X}_{1t}$ also."
    counts = mr.apply(doc, {1: md})
    assert counts["used"] == 2 and counts["not_matched"] == 2
    used = [f["orig_text"] for f in doc.math.values()]
    assert used == ["˜V", "ˆX1t/ ˜X1t"]
    # the wrong accent (a hat where the page has a tilde) is still refused
    doc2 = doc_with("since ˜V is given.")
    assert mr.apply(doc2, {1: "since $\\hat{V}$ is given."})["used"] == 0


@needs_node
def test_formulas_in_table_cells_are_read():
    from pdfa11y import render, verify
    t = Block("table", rows=[["Parameter", "Value"], ["𝛽1", "0.96"], ["𝜎2", "1.5"]], page=1)
    doc = Document("t", "en", [Block("para", text="", html="Table 1 lists them.", page=1), t], "t.pdf", "born-digital")
    t.rows[1][0] = "𝛽<sub>1</sub>"
    t.html_cells = True
    t.rows[2][0] = "𝜎<sub>2</sub>"
    counts = mr.apply(doc, {1: "Table 1 lists them. $\\beta_1$ 0.96 $\\sigma_2$ 1.5"})
    assert counts["used"] == 2
    out = render.render_html(doc, {}, {})
    assert out.count('class="imath"') == 2
    assert "Parameter" in verify.remediated_text(out) and "𝛽1" in verify.remediated_text(out).replace(" ", "")


def test_plain_text_table_cells_become_html_when_a_formula_is_placed():
    t = Block("table", rows=[["a < b", "x"]], page=1)
    doc = Document("t", "en", [t], "t.pdf", "born-digital")
    mr.apply(doc, {1: "nothing here"})
    assert not getattr(t, "html_cells", False) and t.rows[0][0] == "a < b"


def make_equations_pdf(path):
    """Two numbered display equations: (1) x² = y + 1 on one line, (2) m = a/b with a drawn fraction bar."""
    import pymupdf
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 80), "Notes on Lines", fontsize=20)
    p.insert_text((72, 120), "The line through the origin has the equation below, which we use in every example.",
                  fontsize=11, fontname="helv")
    p.insert_text((250, 150), "x", fontsize=11, fontname="Times-Italic")
    p.insert_text((256, 145), "2", fontsize=7, fontname="Times-Roman")
    p.insert_text((264, 150), "= ", fontsize=11, fontname="Symbol")
    p.insert_text((276, 150), "y", fontsize=11, fontname="Times-Italic")
    p.insert_text((284, 150), "+ 1", fontsize=11, fontname="Times-Roman")
    p.insert_text((520, 150), "(1)", fontsize=11, fontname="Times-Roman")
    p.insert_text((72, 180), "The slope is a ratio, written as a fraction of two lengths in the next line.",
                  fontsize=11, fontname="helv")
    p.insert_text((250, 212), "m", fontsize=11, fontname="Times-Italic")
    p.insert_text((262, 212), "=", fontsize=11, fontname="Times-Roman")
    p.insert_text((276, 205), "a", fontsize=11, fontname="Times-Italic")
    p.draw_line((274, 208), (284, 208), width=0.5)
    p.insert_text((276, 220), "b", fontsize=11, fontname="Times-Italic")
    p.insert_text((520, 212), "(2)", fontsize=11, fontname="Times-Roman")
    p.insert_text((72, 250), "Both equations hold for every point on the line that we study here.",
                  fontsize=11, fontname="helv")
    d.set_metadata({"title": "Notes on Lines"})
    d.save(path)
    return path


# stands in for the free models' Python: it ignores tools/read_formulas.py and answers by model and picture id
FAKE_MODEL = """import json, sys
model = sys.argv[sys.argv.index("--model") + 1]
items = json.load(sys.stdin)
answers = {"granite": {"1.2": "m = \\\\frac{a}{c} \\\\tag{2}"}, "codeformula": {"1.2": "<loc_0>m=\\\\frac{a}{b}"}}
open(sys.argv[0] + "." + model, "w").write(json.dumps([it["id"] for it in items]))
json.dump({"latex": {it["id"]: answers[model].get(it["id"], "") for it in items}, "seconds": 0}, sys.stdout)
"""


@needs_node
def test_free_reader_rules_then_models_on_whats_left(tmp_path, monkeypatch):
    from pdfa11y import pipeline
    prog = tmp_path / "model_python"
    prog.write_text(f"#!{sys.executable}\n" + FAKE_MODEL)
    prog.chmod(0o755)
    for k, v in {"MATH_READER": "free", "MATH_RULES": "1", "MATH_MODEL_PYTHON": str(prog),
                 "MATH_MODEL_GRANITE": "granite-docling-258M-mlx", "MATH_MODEL_CODEFORMULA": "CodeFormulaV2",
                 "MATH_CACHE_DIR": str(tmp_path / "cache")}.items():
        monkeypatch.setenv(k, v)
    pdf = make_equations_pdf(str(tmp_path / "lines.pdf"))
    r = pipeline.remediate(pdf, str(tmp_path / "out"), name="n", ai=False)
    c = r["math"]["counts"]
    # (1) from the page's own letters; (2) has a drawn bar: Granite misreads b as c, and the page repairs it
    assert c["display"]["used"] == 2 and c["by_reading"]["rules"]["display_used"] == 1
    assert c["by_reading"]["granite"]["display_used"] == 1 and c["by_reading"]["codeformula"]["display_used"] == 0
    assert r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    info = json.load(open(tmp_path / "out" / "n_math.json"))
    got = {f["id"]: f["latex"] for f in info["formulas"]}
    assert got == {"rd1.1": "x^{2}=y+1", "gd1.2": "m = \\frac{a}{b}"}
    # only what the readings before left is sent to each model: CodeFormula gets nothing
    assert json.loads(open(str(prog) + ".granite").read()) == ["1.2"]
    assert not os.path.exists(str(prog) + ".codeformula")
    runs = json.load(open(tmp_path / "out" / "n_ai_log.json"))["math_reading"]["free_models"]["runs"]
    assert [x["model"] for x in runs] == ["IBM Granite-Docling-258M (Apache 2.0)",
                                          "IBM CodeFormulaV2 (CDLA-Permissive 2.0)"]


# a first Granite that can't read equation (2) at all, and a second copy that can
FAKE_TWO_GRANITES = """import json, sys
path = sys.argv[sys.argv.index("--path") + 1]
who = "second" if "second" in path else "first"
items = json.load(sys.stdin)
answers = {"first": {"1.2": "q \\\\, \\\\, q"}, "second": {"1.2": "m=\\\\frac{a}{b}"}}
open(sys.argv[0] + "." + who, "w").write(json.dumps([it["id"] for it in items]))
json.dump({"latex": {it["id"]: answers[who].get(it["id"], "") for it in items}, "seconds": 0}, sys.stdout)
"""


@needs_node
def test_second_granite_reads_only_what_the_first_missed(tmp_path, monkeypatch):
    from pdfa11y import pipeline
    prog = tmp_path / "model_python"
    prog.write_text(f"#!{sys.executable}\n" + FAKE_TWO_GRANITES)
    prog.chmod(0o755)
    for k, v in {"MATH_READER": "free", "MATH_RULES": "1", "MATH_MODEL_PYTHON_GRANITE": str(prog),
                 "MATH_MODEL_GRANITE": "first-mlx", "MATH_MODEL_GRANITE2": "second-mlx",
                 "MATH_CACHE_DIR": str(tmp_path / "cache")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MATH_MODEL_CODEFORMULA", raising=False)
    pdf = make_equations_pdf(str(tmp_path / "lines.pdf"))
    r = pipeline.remediate(pdf, str(tmp_path / "out"), name="n", ai=False)
    c = r["math"]["counts"]
    assert c["display"]["used"] == 2 and c["by_reading"]["granite"]["display_used"] == 0
    assert c["by_reading"]["granite2"]["display_used"] == 1
    assert c["display"]["not_matched"] == 0
    assert r["content_check"]["identical"] and r["allowed_changes_check"]["ok"]
    got = {f["id"]: f["latex"] for f in json.load(open(tmp_path / "out" / "n_math.json"))["formulas"]}
    assert got["hd1.2"] == "m=\\frac{a}{b}"
    # the second copy runs in Granite's own Python and gets only the first one's miss
    assert json.loads(open(str(prog) + ".first").read()) == ["1.2"]
    assert json.loads(open(str(prog) + ".second").read()) == ["1.2"]


@needs_node
def test_rules_names_and_one_step_repairs():
    from pdfa11y import formula_model as fm
    from pdfa11y.math_reader import Stream
    from pdfa11y.math_rules import latex
    st = Stream("log <em>x</em> + Diam<sub>t</sub>")
    assert latex(st, 0, len(st.chars)) == "\\log x+\\mathrm{Diam}_{t}"
    # a hat read as a bar, and one letter read as another: tried from what the page prints
    flat = lambda *a: [c for g in fm.candidates(*a) for c in g]
    assert "\\hat{x}+y" in flat("\\bar{x}+y", "x‾+y", "x^+y")
    assert "a+\\beta " in flat("a+b", "a+b", "a+β")
    # an accent becomes a bar only where the page prints a bar (a bar passes the check with no mark at all)
    assert "\\bar{x}+y" in flat("\\hat{x}+y", "x^+y", "x‾+y")
    assert "\\bar{x}+y" not in flat("\\hat{x}+y", "x^+y", "x+y")
    assert "\\widehat{x}+y" not in flat("\\dot{x}+y", "x˙+y", "x+y")
    # a tall bracket the page draws is no misread set-minus sign
    assert flat("\\left(a+b\\right)_{(c)d}", "(a+b)(c)d", "a+b)(c)\\d") == []
    assert "\\tilde{x}+y" in flat("\\hat{x}+y", "x^+y", "x˜+y")
    assert fm.candidates("a+b", "a+b", "a+b") == []
    # the same letter misread every time it occurs; a sign read as its look-alike
    assert "f_{Z}(Z)" in flat("f_{z}(z)", "fz(z)", "fZ(Z)")
    # which of two integral signs is the other sign: the page's order tells; one bracket too many is taken out
    fixed = fm.repair([(r"\int a \, dx + \int _ { m } b", "∫ a dx + ⨋ m b"),
                       (r"\int _ { m } b + \int a \, dx", "⨋ m b + ∫ a dx"),
                       (r"f ( x ) ) + g ( y )", "f(x) + g(y)"),
                       (r"a + a", "a + b")])                 # which a? the page can tell here too
    assert fixed[0] == r"\int a \, dx + ⨋ _ { m } b" and fixed[1].startswith("⨋")
    assert fixed[2].replace(" ", "") == "f(x)+g(y)"
    assert fixed[3] == "a + b"
    # two places fit the page equally well: left as it failed
    assert fm.repair([("a + a", "+ a b")]) == {}
    # a style written twice by the model: the inner one is kept
    assert fm.clean("\\text{\\mathrm{Tr}} A") == "\\mathrm{Tr} A"
    assert fm.clean("\\text { \\text{peri} }") == "\\text{peri}"


def test_control_codes_from_drawn_pieces_never_break_the_reading():
    from pdfa11y.math_rules import _token
    assert _token("\x13") == "" and _token("x") == "x"
    # MathML the parser refuses (a control code inside) is simply not a match
    assert mr.display_matches("x", "<math><mi>x\x13</mi></math>", "x") is False


def test_apple_chip_copy_found_by_its_path(monkeypatch):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    from read_formulas import use_mlx
    monkeypatch.delenv("MATH_MODEL_BACKEND", raising=False)
    assert use_mlx("/hub/models--ibm-granite--granite-docling-258M-mlx/snapshots/0a1b2c")
    monkeypatch.setenv("MATH_MODEL_BACKEND", "torch")
    assert not use_mlx("/x/granite-docling-258M-mlx")


@needs_node
def test_free_reader_upload_again_reuses_arxiv_and_model_readings(tmp_path, monkeypatch):
    """With the free reader, the arXiv lookup and the models' readings are saved by the PDF's
    fingerprint: an upload of the same file, or a rebuild, asks neither again. A failed lookup isn't saved."""
    from pdfa11y import arxiv_source, pipeline
    prog = tmp_path / "model_python"
    prog.write_text(f"#!{sys.executable}\n" + FAKE_MODEL)
    prog.chmod(0o755)
    for k, v in {"MATH_READER": "free", "MATH_RULES": "1", "MATH_MODEL_PYTHON": str(prog), "MATH_ARXIV": "1",
                 "MATH_MODEL_GRANITE": "granite-docling-258M-mlx", "MATH_CACHE_DIR": str(tmp_path / "cache")}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MATH_MODEL_CODEFORMULA", raising=False)
    calls = []

    def busy(front, log):
        calls.append(1)
        log.append({"arxiv_lookup": "search failed", "error": "429"})
        return None
    monkeypatch.setattr(arxiv_source, "prepare", lambda src: {"id": "", "titles": [], "text": "", "words": [],
                                                               "word_pages": []})
    monkeypatch.setattr(arxiv_source, "read", busy)
    monkeypatch.setattr(mr, "pages_with_math", lambda path: [1])
    pdf = make_equations_pdf(str(tmp_path / "lines.pdf"))
    r1 = pipeline.remediate(pdf, str(tmp_path / "a"), name="n", ai=False)
    assert r1["math"]["counts"]["display"]["used"] == 2 and len(calls) == 1

    def not_there(front, log):
        calls.append(1)
        log.append({"arxiv_lookup": "not on arXiv (or not sure)"})
        return None
    monkeypatch.setattr(arxiv_source, "read", not_there)
    pipeline.remediate(pdf, str(tmp_path / "b"), name="n", ai=False)
    assert len(calls) == 2                       # arXiv was busy the first time: asked again
    # now both are saved: a third upload asks neither arXiv nor the model
    monkeypatch.setattr(arxiv_source, "read", lambda front, log: 1 / 0)
    os.remove(str(prog) + ".granite")
    prog.write_text("#!/bin/sh\nexit 3\n")
    r3 = pipeline.remediate(pdf, str(tmp_path / "c"), name="n", ai=False)
    assert r3["math"]["counts"] == r1["math"]["counts"] and not r3["math"].get("error")
    got = {f["id"]: f["latex"] for f in json.load(open(tmp_path / "c" / "n_math.json"))["formulas"]}
    assert got["gd1.2"] == "m = \\frac{a}{b}"
    assert r3["math"]["arxiv"]["log"][0]["arxiv_lookup"].startswith("reused")
    assert r3["math"]["models"][-1]["reused"] == 1


def test_equations_with_the_same_printed_number_get_names_of_their_own():
    from pdfa11y import pipeline
    blocks = [Block("equation", img_id="eq:1", page=2), Block("equation", img_id="eq:2", page=2),
              Block("equation", img_id="eq:1", page=9), Block("equation", img_id="eq:1", page=9),
              Block("figure", img_id="eq:1", page=9)]
    doc = Document("t", "en", blocks, "t.pdf", "born-digital")
    assert pipeline.unique_equation_keys(doc) == 2
    assert [b.img_id for b in blocks] == ["eq:1", "eq:2", "eq:1-p9-2", "eq:1-p9-3", "eq:1"]
    assert pipeline.unique_equation_keys(doc) == 0          # the same names on every build


def test_an_equation_left_as_text_stays_so_when_its_number_differs_from_the_source():
    # the source numbers it 9.9 and this copy prints 1.2, so it is found by what it shows. "Leave as text" must
    # still mark the equation as settled; left out of the match, the next reader took it up on the rebuild.
    latex = r"\alpha+\beta+\gamma+\delta=x+y+z+w"
    c = mr.convert([latex])[0]
    text = "".join(mr.mathml_chars(c["mathml"])[0][0])
    out = {}
    for keep in (frozenset(), frozenset({"ad1.9.9"})):
        b = Block("equation", img_id="eq:1.2", text=text, page=1, caption="(1.2)")
        doc = Document("t", "en", [b], "t.pdf", "born-digital")
        doc.math, doc.math_unmatched = {}, []
        counts = {"not_matched": 0, "used": 0}
        mr._place_by_content(doc, [b], [], [("ad1.9.9", 1, latex, latex)], {latex: c}, {}, set(keep), counts)
        out[bool(keep)] = (bool(getattr(b, "math", None)), getattr(b, "math_kept", False),
                           [(u["id"], u.get("kept")) for u in doc.math_unmatched])
    assert out[False] == (True, False, [])
    assert out[True] == (False, True, [("ad1.9.9", True)])
