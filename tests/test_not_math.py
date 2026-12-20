"""Raised and lowered text that is not math stays as the page's text (chemistry, ordinals, degrees, note marks),
and Word's fraction bars taken for underlined indexes are held."""
import pytest

from pdfa11y.math_rules import _underlined_index, not_math

CHEMISTRY = ["H_{2}O", r"H_{2}\mathrm{SO}_{4}", r"+\mathrm{OH}^{-}", r"+\mathrm{SO}_{4}^{2-}", r"\mathrm{CH}_{4}",
             "+2O_{2}", r"(\mathrm{NH}_{4})_{3}\mathrm{PO}_{4}", r"\mathrm{Fe}^{3+}", r"(\mathrm{NH}_{3})_{4}]^{2+}",
             "(C=O)", "N≡N", "{}^{235}U", r"C_{9}H_{18}\mathrm{NO}_{2}", r"\mathrm{Na}^{+}", "H_{2}O (l,100",
             ">C=N", r"1\mathbf{s}^{2}2\mathbf{s}^{2}2\mathbf{p}^{6}"]
MATH = ["C_{n}", "V_{A}", r"K_{w}=1.0×10^{-14}", "x^{2}", "β_{0}", "N^{′}", "R_{g}", "d=m/V", "m^{3}", "T_{1}",
        "H_{2}", "P_{1}", "S_{2}", "x_{2}+y_{2}", "CP^{n+1}", "{}^{n}C_{k}", "{}^{2}", "e^{-}", "O(n^{2})", "X^{+}",
        "S^{-}", "C^{+}", "H_{1}+H_{2}", "B_{1}B_{2}", "P=NP", "A_{1}=B", "H^{+}", r"\mathrm{lnV}^{2}", r"\exp^{2}"]


@pytest.mark.parametrize("t", CHEMISTRY)
def test_chemistry_is_not_math(t):
    assert not_math(t) == "chemistry"


@pytest.mark.parametrize("t", MATH)
def test_algebra_stays_math(t):
    assert not_math(t) is None


def test_lone_ion_is_chemistry_only_in_a_chemistry_text():
    assert not_math("H^{+}") is None
    assert not_math("H^{+}", chem_doc=True) == "chemistry"


def test_italic_letters_are_algebra():
    assert not_math("H_{2}O", upright=False) is None


@pytest.mark.parametrize("t,why", [(r"3^{\mathrm{rd}}", "ordinal"), (r"k^{\mathrm{th}}", "ordinal"),
                                   ("61.7^{o}", "degrees"), ("{}^{a,}*^{,1}", "mark"), ("{}^{c}", None),
                                   (r"\mathrm{data}^{4}", "mark"), (r"\mathrm{is}^{4}_{2}", "word"),
                                   (r"{}^{\mathrm{In} \mathrm{all} \mathrm{cases},\mathrm{we}\mathrm{find}}", "words")])
def test_other_text(t, why):
    assert not_math(t) == why


def test_underlined_index():
    assert _underlined_index(r"X_{A}=n^{\underline{A}}")
    assert _underlined_index(r"-ΔH_{\underline{\mathrm{fus}}}")
    assert not _underlined_index(r"\underline{x}^{2}")


def test_lone_letter_mark_only_on_the_first_page():
    assert not_math("{}^{c}", first_page=True) == "mark"
    assert not_math("{}^{k}") is None
    assert not_math("{}_{2t}") is None
    assert not_math("a_{1}+a_{2}=1") is None
