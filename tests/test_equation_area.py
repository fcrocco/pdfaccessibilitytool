"""The area of a numbered display equation: every row and piece of the formula, and no words of the
sentences around it."""
import pymupdf

from pdfa11y import extract_digital as ed


def _line(seq, x0, y0, x1, y1, text, block=0):
    return {"seq": seq, "bbox": pymupdf.Rect(x0, y0, x1, y1), "text": text, "block": block,
            "spans": [{"text": text, "size": 10, "bbox": (x0, y0, x1, y1), "font": "F", "flags": 0, "color": 0}]}


def _prose(n=4, x0=40, x1=450, top=20):
    return [_line(k, x0, top + 12 * k, x1, top + 10 + 12 * k, "Words of an ordinary sentence in the paragraph here")
            for k in range(n)]


def test_letters_set_as_indices_are_not_words():
    assert ed._word_count("≤LNu,w) = hu(vθ)hw(vθ)bk−u(v, L)bk+d−w(v, L)") == 0
    assert ed._word_count("ns = (2E)3/2") == 0
    assert ed._word_count("1, if subset Sj is selected,") == 4
    assert ed._word_count("which we verify numerically in Fig. 1.", short=False) >= 2
    assert ed._word_count("max sin(x) + log y") == 0


def test_a_row_of_index_letters_belongs_to_the_equation():
    # "E(vK) = hu(vθ)hw(vθ)bk(v, L)bk(v, L) / hk hk . (3.16)": the main row was taken for a line of words
    eq = [_line(10, 175, 97, 216, 113, "EA(vKtot"),
          _line(11, 206, 93, 433, 113, "≤LNu,w) = hu(vθ)hw(vθ)bk−u(v, L)bk+d−w(v, L)"),
          _line(12, 362, 108, 395, 120, "hkhk+d"),
          _line(13, 434, 101, 437, 112, ".")]
    num = _line(14, 420 + 30, 101, 478, 112, "(3.16)")
    bands = ed._one_column_bands(_prose() + eq + [num], [num], 10)
    assert sorted(L["seq"] for L in bands[id(num)]) == [10, 11, 12, 13]


def test_a_wide_equation_starting_at_the_margin_is_whole():
    # "− 1/√π U = −x² ∑ ... (5.12)": the minus sign sits right at the margin; "ns = (2E)^{3/2}" starts
    # less than a paragraph indent in
    eq = [_line(10, 40, 100, 49, 111, "−"),
          _line(11, 60, 97, 150, 113, "ns = (2E)3/2"),
          _line(12, 160, 98, 300, 112, "(1 −2En1), Ks = 1 −2Ek1,")]
    num = _line(13, 422, 100, 450, 111, "(4.29)")
    bands = ed._one_column_bands(_prose() + eq + [num], [num], 10)
    assert sorted(L["seq"] for L in bands[id(num)]) == [10, 11, 12]
    # a section number at the margin beside its title is not a formula's first sign
    head = [_line(20, 40, 130, 66, 141, "3.1.3"), _line(21, 78, 130, 336, 141, "Null-Lagrangians of periodic Voronoi diagrams")]
    bands = ed._one_column_bands(_prose() + eq + [num] + head, [num], 10)
    assert sorted(L["seq"] for L in bands[id(num)]) == [10, 11, 12]


def test_the_start_of_an_upper_row_left_of_the_lower_rows_joins():
    # a two-row equation numbered on its last row: the first row starts further left than the second
    eq = [_line(10, 92, 99, 100, 111, "tr"), _line(11, 103, 97, 108, 109, "{"), _line(12, 109, 95, 164, 119, "ρ ln (ρ)}"),
          _line(13, 168, 96, 252, 111, "= −ln (Z) −β tr"), _line(14, 254, 90, 420, 111, "{ρ H}"),
          _line(15, 168, 120, 260, 140, "= −ln (Z) −βE.")]
    num = _line(16, 422, 139, 450, 151, "(78)")
    bands = ed._one_column_bands(_prose(top=10) + eq + [num], [num], 10)
    assert sorted(L["seq"] for L in bands[id(num)]) == [10, 11, 12, 13, 14, 15]


def test_a_case_that_reads_as_words_stays_in_its_formula():
    # x = { 1, if the subset is selected, / 0, otherwise.   (1)
    num = _line(9, 524, 665, 538, 677, "(1)")
    band = [_line(0, 251, 649, 260, 659, "⎧"), _line(1, 224, 664, 247, 678, "xj ="), _line(2, 260, 676, 269, 688, "0,"),
            _line(3, 305, 676, 355, 688, "otherwise."), _line(4, 251, 682, 260, 692, "⎩")]
    row = _line(5, 260, 655, 385, 669, "1, if subset Sj is selected,")
    brace = _line(6, 251, 661, 260, 671, "⎨")
    below = _line(7, 87, 705, 538, 717, "The relationship between the elements of the universal set is shown")
    other = _line(8, 262, 660, 300, 670, "taken")
    out = ed._inside_lines(list(band), num, band + [row, brace, below, other, num], {id(other)})
    assert {L["seq"] for L in out} == {0, 1, 2, 3, 4, 5, 6}


def test_two_column_equation_leaves_out_the_sentences_around_it():
    page = pymupdf.open().new_page(width=612, height=792)
    left = [_line(k, 54, 600 + 12 * k, 299, 610 + 12 * k, "propulsion axis are invariant under redefinitions of the", block=1)
            for k in range(8)]
    right = [_line(20 + k, 317, 612 + 12 * k, 562, 622 + 12 * k, "shifted Jeffery equation has the analytic half-turn period", block=2)
             for k in range(2)]
    eq = [_line(30, 445, 643, 456, 653, "2π", block=3), _line(31, 400, 650, 422, 662, "Tπ =", block=3),
          _line(32, 426, 658, 479, 668, "|Γ| √ 1 −Λ2 ,", block=3)]
    num = _line(33, 549, 650, 562, 660, "(7)", block=4)
    after = _line(34, 317, 679, 481, 689, "which we verify numerically in Fig. 1.", block=5)      # short last line
    lead = _line(35, 327, 691, 426, 701, "Noise-Limited Sorting.", block=6)                         # first words of a line
    rest = _line(36, 436, 691, 562, 701, "With translational and rota-", block=6)
    items, used, _ = ed._find_equations(page, left + right + eq + [num, after, lead, rest], 10)
    assert len(items) == 1 and items[0].data["num"] == "7"
    assert items[0].data["text"] == "2π Tπ = |Γ| √ 1 −Λ2 ,"
    assert id(after) not in used and id(lead) not in used


def test_a_footnote_below_an_equation_is_not_part_of_it():
    # "5Specifically, z† it = zit − z0 ..." printed right under equation (90), split into pieces at each index
    eq = [_line(10, 251, 86, 262, 100, "n†"), _line(11, 258, 86, 354, 103, "1,t+1 = −n♯† t+1 −n♮†")]
    num = _line(12, 422, 88, 450, 100, "(90)")
    note = [_line(13, 53, 112, 123, 125, "5Specifically, z†"), _line(14, 118, 113, 177, 128, "it = zit −z0"),
            _line(15, 173, 112, 315, 127, "i for zit = n1t, ˜Vt, ¯nt, πt, h0t, n♯")]
    bands = ed._one_column_bands(_prose() + eq + [num] + note, [num], 10)
    assert sorted(L["seq"] for L in bands[id(num)]) == [10, 11]


def _two_equations(last_row_start):
    # "U(X) = 1/ρ + U_reg(X), (3.33)" and under it a two-row equation numbered on its last row, whose tall
    # first row (a sum with limits) lies nearer the number above
    upper = [_line(10, 118, 384, 230, 403, "U(X) = 1 ρ + Ureg(X),")]
    n1 = _line(11, 513, 391, 541, 402, "(3.33)")
    first = [_line(20, 106, 405, 219, 434, "Ureg(x, z) = −erf(√πρ)"), _line(21, 223, 421, 231, 432, "+"),
             _line(22, 243, 418, 259, 429, "∑")]
    limits = [_line(23, 234, 437, 268, 445, "p∈△"), _line(24, 271, 405, 366, 424, "erfc(√π|X −(p, 0)|)")]
    last = [_line(30, 165, 454, 174, 465, last_row_start), _line(31, 217, 454, 326, 467, "cos(2πk · x) K(z) −2,")]
    n2 = _line(32, 513, 454, 541, 465, "(3.34)")
    bands = ed._one_column_bands(_prose(top=300) + upper + [n1] + first + limits + last + [n2], [n1, n2], 10)
    return [sorted(L["seq"] for L in bands[id(n)]) for n in (n1, n2)]


def test_an_unnumbered_first_row_goes_to_the_number_below():
    assert _two_equations("+") == [[10], [20, 21, 22, 23, 24, 30, 31]]


def test_a_row_above_a_whole_equation_is_not_taken_for_its_first_row():
    # the lower number's line is an equation of its own ("N = χ H"): nothing above it moves
    upper, lower = _two_equations("N =")
    assert 20 in upper and 20 not in lower
