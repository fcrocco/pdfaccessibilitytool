"""Formulas rebuilt from the PDF's own letters, with no AI model (a reading like Marker's or arXiv's).

A typed PDF already holds every character of a formula, with its font, size, and position: the tool's text
already marks math letters (𝑓, 𝜔), raised and lowered characters (<sup>, <sub>), and math signs. This step finds
the runs of math in each paragraph and writes them as LaTeX: x<sub>1</sub> becomes x_{1}, CP<sup>n+1</sup> becomes
CP^{n+1}. The result goes through the same page check as any other reading, so nothing is placed that the page
doesn't print.

What it can't rebuild (left to a model, or left as styled text): fractions and roots drawn with lines, big
operators with limits above and below, matrices, and formulas split over several lines.

On whenever formulas are read at all; MATH_RULES=0 turns it off.
"""
from __future__ import annotations
import html as _html
import os
import re
import unicodedata

from .math_reader import Stream, is_mathy
from .math_page import ext_font, math_font

# signs that make a run math even without a math font
OPERATORS = set("=+<>|∗*′·×÷\\±∓∈∉⊂⊃⊆⊇∩∪≠≈≡≤≥≪≫→←↔⇒⇔↦∞∂∇∑∏∫∧∨¬∀∃∅∼≃≅⊕⊗†‖−⋅∘√")
# punctuation that may sit inside a formula, but not at its edges (unless it is a balanced bracket)
INNER = set(",.;:()[]{}/!⌊⌋⌈⌉⟨⟩〈〉")
OPEN, CLOSE = "([{⌊⌈⟨〈", ")]}⌋⌉⟩〉"
NO_ACCENT = ",.;:!?=+\u2212-()[]{}<>|/\u2261\u2264\u2265\u2248\u223c\u00d7\u00b7\u27e8\u27e9\u3008\u3009"
SCRIPT_SIGNS = "+\u2212-*\u2217\u2032\u2020"
ACCENT_CMD = {"˜": "tilde", "~": "tilde", "¯": "bar", "‾": "bar", "ˆ": "hat", "^": "hat", "˙": "dot", "¨": "ddot",
              "ˇ": "check", "̃": "tilde", "̄": "bar", "̂": "hat", "̇": "dot", "\u20d7": "vec"}
# names of functions and operators set upright inside a formula (log x, max(a, b)): part of the formula when
# math follows them, written with their LaTeX command when there is one
NAMES = {"log", "ln", "lg", "exp", "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "coth", "arcsin",
         "arccos", "arctan", "max", "min", "sup", "inf", "lim", "liminf", "limsup", "det", "dim", "ker", "deg", "gcd",
         "arg", "mod", "Pr", "Var", "Cov", "Corr", "tr", "Tr", "rank", "diag", "sgn", "sign", "supp", "span", "Re",
         "Im", "Hom", "End", "Aut", "Ker", "id", "vol", "Vol", "dist", "diam", "conv", "Pois", "Bin", "Unif", "argmax",
         "argmin", "card", "Spec", "ord", "rk", "erf", "const", "lcm", "sech", "csch", "codim", "coker", "Gal", "Tor",
         "Ext", "Sym", "Lie", "ad", "Ad", "grad", "div", "curl", "rot", "Res", "sinc", "poly", "polylog", "Li", "Ei"}
LATEX_NAMES = {"log", "ln", "lg", "exp", "sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "coth",
               "arcsin", "arccos", "arctan", "max", "min", "sup", "inf", "lim", "liminf", "limsup", "det", "dim", "ker",
               "deg", "gcd", "arg", "Pr", "hom"}
RELATIONS = set("<>=≤≥≠≈≡≪≫∼≃≅−-+×·⋅∈∉⊂⊆/±∓→")
# what a math font's plain capital really is (the text stores a script P as "P")
FONT_STYLES = (("mathbb", r"MSBM|BBM|BBOLD|DSROM|txsyb|ntxsyb|pxsyb"),
               ("mathfrak", r"EUFM|EUFB"),
               ("mathscr", r"RSFS|EUSM|EUSB"),
               ("mathcal", r"CMSY|CMBSY|LMMathSymbols|txsy|pxsy|MTSY|MT2SY|lmsy|ntxsy"),
               ("boldsymbol", r"CMMIB|LMMathItalic\d*-Bold|NewTXBMI|ntxbmi|MT2BMI|rtxbmi"))


EQ_SIGNS = set("=<>≤≥≠≈≡∼≃≅≲≳≪≫∝→←↦⇒⇔∈∉⊂⊆⊃⊇")
BIG_SIGNS = set("∑∏∐∫∬∭∮⋃⋂⋁⋀⨁⨂⨆")


def font_style(g) -> str | None:
    """The LaTeX style command for an ordinary letter printed in a math font of a special alphabet."""
    if g is None or not (g.ch.isascii() and g.ch.isalpha()):
        return None
    for cmd, pat in FONT_STYLES:
        if re.search(pat, g.font, re.I):
            if cmd in ("mathbb", "mathcal", "mathscr") and not g.ch.isupper():
                return None
            return cmd
    return None


def _bold(g) -> bool:
    return g is not None and (bool(g.flags & 16) or bool(re.search(r"Bold|CMBX|Medi|Demi|Black|Heavy", g.font)))


SPECIAL = {"{": r"\{", "}": r"\}", "#": r"\#", "$": r"\$", "%": r"\%", "&": r"\&", "_": r"\_", "\\": r"\backslash "}


def enabled() -> bool:
    return os.environ.get("MATH_RULES", "1").strip() not in ("0", "false", "no", "off")


def _kind(st: Stream, i: int, gl=None, math_fonts: bool = False) -> str:
    """M math sign or math letter, D digit, P punctuation, L plain letter, E styled (italic) plain letter,
    B a bold letter standing alone (a vector or matrix name when math is beside it), X placed formula or
    anything else. gl: the page's glyph for each character, where known (its font says more than the text)."""
    raw, ch = st.raw[i], st.chars[i]
    g = gl[i] if gl else None
    if raw == "\x00":
        return "X"
    if st.level[i]:
        return "M"
    if raw in ACCENT_CMD and raw not in "^~":
        return "M"
    if raw in "⌊⌋⌈⌉⟨⟩〈〉" or ch in "⌊⌋⌈⌉⟨⟩〈〉":
        return "P"
    if is_mathy(raw) or raw in OPERATORS or ch in OPERATORS:
        return "M"
    if ch.isdigit():
        return "D"
    if raw in INNER or ch in INNER:
        return "P"
    if ch.isalpha():
        if g is not None and math_font(g.font):
            return "M"                  # a letter set in a font that only sets math (a script P, an italic r)
        if g is not None and math_fonts and st.mathy[i]:
            return "L"                  # italic text in a document whose math has fonts of its own: a word's letter
        return "E" if st.mathy[i] else "L"
    return "X"


def runs(st: Stream, gl=None, math_fonts: bool = False) -> list[tuple[int, int]]:
    """(start, end) character ranges of the stream that look like formulas."""
    n = len(st.chars)
    kinds = [_kind(st, i, gl, math_fonts) for i in range(n)]
    # a word: characters with no space between them. Plain or italic letters of 2+ in a row with no math
    # letter among them are an ordinary word (text), which ends a formula.
    text = [False] * n
    words = []
    i = 0
    while i < n:
        if kinds[i] in "LE":
            j = i
            while j < n and kinds[j] in "LE" and (j == i or not st.space_before[j]):
                j += 1
            words.append((i, j))
            i = j
        else:
            i += 1
    for i, j in words:
        if j - i >= 2:
            # a short word with raised or lowered characters right after it is math ("CP" in CPⁿ⁺¹)
            touch = j < n and not st.space_before[j] and st.level[j] and j - i <= 4
            if not touch and not _name_in_math(st, kinds, i, j, gl):
                for k in range(i, j):
                    text[k] = True
        elif kinds[i] == "L":
            # a lone plain letter is math only when it touches math (no space): "x" in "2x"
            left = i > 0 and not st.space_before[i] and kinds[i - 1] in "MD"
            right = i + 1 < n and not st.space_before[i + 1] and kinds[i + 1] in "M"
            if not (left or right):
                text[i] = True
    if gl:
        # a bold letter standing alone beside math is a vector or matrix name (M | X, (Z), α, M)
        share = sum(1 for g in gl if _bold(g)) / max(1, sum(1 for g in gl if g is not None))
        if share < 0.3:
            for i, j in words:
                if j - i == 1 and text[i] and _bold(gl[i]) and st.raw[i].isascii() and _beside_math(st, kinds, text, i):
                    text[i] = False
                    kinds[i] = "B"
    out = []
    i = 0
    while i < n:
        if text[i] or kinds[i] in "XP" or kinds[i] == "D":
            i += 1
            continue
        j = i
        while j < n and not text[j] and kinds[j] != "X":
            j += 1
        a, b = i, j
        while True:
            # widen left over digits/brackets that touch the start ("2" in "2𝜋")
            while a > 0 and not text[a - 1] and kinds[a - 1] in "DP" and not st.space_before[a] and st.chars[a - 1] not in ",.;:":
                a -= 1
            # a number before a relation or operator sign belongs to it ("0" in "0 < θ", "1" in "1 − r")
            k = a
            while k > 0 and kinds[k - 1] == "D" and (k == a or not st.space_before[k]):
                k -= 1
            while k < a and k > 0 and st.chars[k - 1] == "." and k > 1 and kinds[k - 2] == "D" and not st.space_before[k] \
                    and not st.space_before[k - 1]:
                k -= 1                                      # a decimal point inside the number
                while k > 0 and kinds[k - 1] == "D" and not st.space_before[k]:
                    k -= 1
            if k < a and st.chars[a] in RELATIONS and not st.level[a] and \
                    not (k > 0 and not st.space_before[k] and (kinds[k - 1] in "LE" or st.chars[k - 1] in ".,")):
                a = k
                continue
            break
        a, b = _trim(st, a, b)
        if b > a and any(kinds[k] in "ME" for k in range(a, b)):
            out.append((a, b))
        i = max(j, i + 1)
    return out


def _name_in_math(st: Stream, kinds: list, i: int, j: int, gl) -> bool:
    """The upright word at i..j is a function name with math after it (log n, max(a, b), Pois(θ))."""
    w = "".join(st.raw[i:j])
    n = len(st.chars)
    if any(st.styled[k] for k in range(i, j)):
        return False
    if gl and any(gl[k] is not None and (gl[k].flags & 2) for k in range(i, j)):
        return False
    if j >= n:
        return False
    nxt = kinds[j]
    if w in NAMES:
        if nxt in "MD":
            return True
        if st.chars[j] in OPEN and j + 1 < n and kinds[j + 1] in "MD" and not st.space_before[j + 1]:
            return True
        # log log n: a name before another name that qualifies
        k = j
        while k < n and kinds[k] in "LE" and (k == j or not st.space_before[k]):
            k += 1
        if k > j and "".join(st.raw[j:k]) in NAMES and k - j >= 2:
            return _name_in_math(st, kinds, j, k, gl)
        return False
    # a short name in capitals that is given a value (NIE = β θ)
    if 2 <= j - i <= 4 and w.isupper() and st.chars[j] == "=" and j + 1 < n and kinds[j + 1] in "MD":
        return True
    # an unknown short upright word squeezed between math with no spaces (Z∼Geo(p))
    return (j - i <= 4 and i > 0 and not st.space_before[i] and kinds[i - 1] == "M" and not st.space_before[j]
            and (nxt == "M" or st.chars[j] in OPEN))


def _beside_math(st: Stream, kinds: list, text: list, i: int) -> bool:
    """A lone letter with math right beside it: the next character, or the one before (past one comma, or an
    attached bracket)."""
    n = len(st.chars)

    def mathish(k):
        return 0 <= k < n and not text[k] and kinds[k] in "MBD"
    if mathish(i + 1):
        return True
    if i + 2 < n and st.chars[i + 1] in OPEN and not st.space_before[i + 1] and mathish(i + 2):
        return True                                         # M(x)
    if i + 1 < n and st.chars[i + 1] in CLOSE and not st.space_before[i + 1] and i > 0 and st.chars[i - 1] in OPEN \
            and not st.space_before[i]:
        return i > 1 and (mathish(i - 2) or kinds[i - 2] in "LE" and not text[i - 2])    # g(Z)
    k = i - 1
    if k >= 0 and st.chars[k] == ",":
        k -= 1
    elif k >= 0 and st.chars[k] in OPEN and not st.space_before[i]:
        k -= 1
        return mathish(k) and not st.space_before[k + 1]
    return mathish(k)


def _trim(st: Stream, a: int, b: int) -> tuple[int, int]:
    """Drop edge punctuation, and brackets at the edges that don't close inside the run. A round and a square
    bracket close each other (a half-open interval: (0, 1], [0, ∞))."""
    pair = dict(zip(OPEN, CLOSE))
    while True:
        changed = False
        # "... Ĥ. (2) Reverse circuit": a list or equation number after the sentence's full stop is not math
        k = b - 2
        while k > a and st.chars[k].isdigit() and b - k <= 5:
            k -= 1
        if b - a > 4 and st.chars[b - 1] == ")" and k < b - 2 and st.chars[k] == "(" and st.space_before[k] \
                and st.chars[k - 1] in ".;" and not st.level[k]:
            b = k - 1
            changed = True
        while a < b and (st.chars[a] in ",.;:!/" or st.chars[a] in CLOSE):
            a += 1
            changed = True
        while b > a and (st.chars[b - 1] in ",.;:!/" or st.chars[b - 1] in OPEN and not st.level[b - 1]):
            b -= 1
            changed = True
        stack, lone, bars = [], set(), []
        for k in range(a, b):
            c = st.chars[k]
            if c in OPEN:
                stack.append(k)
            elif c in "|\u2223":
                bars.append(k)
            elif c in CLOSE:
                if stack and (pair[st.chars[stack[-1]]] == c or (st.chars[stack[-1]] in "([" and c in ")]")):
                    stack.pop()
                elif c in "\u27e9\u232a\u3009" and bars and not (stack and stack[-1] > bars[-1]):
                    bars.pop()                  # a quantum state |ψ⟩: the bar opens it
                else:
                    lone.add(k)
        # ⟨ψ| : the bar closes it
        lone |= {k for k in stack if not (st.chars[k] in "\u27e8\u2329\u3008" and any(j > k for j in bars))}
        if b > a and b - 1 in lone:
            b -= 1
            changed = True
        elif b > a and a in lone:
            a += 1
            changed = True
        if not changed:
            return a, b


def _token(raw: str) -> str:
    if raw in SPECIAL:
        return r"\setminus " if raw == "\\" else SPECIAL[raw]
    if unicodedata.category(raw) in ("Cc", "Cf"):
        return ""                       # control codes from a math font's drawn pieces: not characters
    t = unicodedata.normalize("NFKC", raw)
    if t == "−":
        return "-"
    return "".join(SPECIAL.get(c, c) for c in t if not c.isspace())


def latex(st: Stream, a: int, b: int, gl=None, bold_names: bool = False, atoms: dict | None = None,
          drop: int = 0) -> str:
    """The run's characters as LaTeX, with raised and lowered characters as ^{...} and _{...}. gl: the page's
    glyphs, where known: a capital in a script, blackboard, or fraktur font is written in that alphabet.
    bold_names: a bold letter standing alone is a vector or matrix name (the paragraph itself isn't bold).
    atoms: {start: (end, LaTeX[, levels])} for pieces already written (structure: a root, a bar, a fraction).
    drop: how many outer raised/lowered levels to leave out (the inside of such a piece)."""
    items = []                          # (latex token, levels, upright name so far)
    nest = None                         # a part the page sets one level deeper than the text says
    accent = None

    def upright(k):
        return (a <= k < b and st.raw[k].isascii() and st.raw[k].isalpha() and not st.styled[k]
                and not (gl and gl[k] is not None and math_font(gl[k].font)))
    skip_to = a
    for i in range(a, b):
        if i < skip_to:
            continue
        if atoms and i in atoms:
            skip_to, tok, *at = atoms[i]
            lv = list(st.level[i])
            for k in range(i, skip_to):                      # the piece sits at the level its characters share
                kl = st.level[k]
                m = 0
                while m < len(lv) and m < len(kl) and lv[m] == kl[m]:
                    m += 1
                lv = lv[:m]
            if at:                                           # or at the level its place on the page shows
                lv = list(at[0])
            if accent:
                tok, accent = "\\%s{%s}" % (accent, tok), None
            items.append((tok, lv[drop:], False))
            continue
        if i > a and st.tok[i] == st.tok[i - 1]:
            continue                                         # the second half of one printed character (∥, …)
        raw = st.raw[i]
        g = gl[i] if gl else None
        if raw in ACCENT_CMD and (raw not in "^~" or (i + 1 < b and st.chars[i + 1].isalpha())):
            # a combining mark stored after its letter (the text's "r" + arrow above): it sits over that letter
            # when the page shows it there, or, with no page to ask, when no letter follows it
            if unicodedata.combining(raw) and items and i > a and not items[-1][2] and not st.space_before[i] \
                    and items[-1][1] == list(st.level[i])[drop:] and st.chars[i - 1].isalpha():
                pg = gl[i - 1] if gl else None
                # (a mark with no width of its own has no place to ask: the PDF gives where the pen stood, which
                # can be a word space away from the letter the mark is printed over; the text's order stands)
                over = (g.x1 - g.x0 < 0.1 or pg.x0 - 1 <= (g.x0 + g.x1) / 2 <= pg.x1 + 1) \
                    if g is not None and pg is not None \
                    else not (i + 1 < b and st.chars[i + 1].isalpha() and not st.space_before[i + 1]
                              and st.level[i + 1] == st.level[i])
                if over:
                    items[-1] = ("\\%s{%s}" % (ACCENT_CMD[raw], items[-1][0]), items[-1][1], False)
                    continue
            accent = ACCENT_CMD[raw]
            continue
        tok = _token(raw)
        if not tok:
            continue
        lvl = list(st.level[i])[drop:]
        pg = gl[i - 1] if gl and i > a else None
        if g is None or pg is None or st.space_before[i] or not st.level[i - 1] or st.level[i - 1][-1] != "sub":
            nest = None
        elif nest and abs(g.size - nest[1]) < 0.3 and abs(g.oy - nest[2]) < 0.3 and st.level[i] == nest[3]:
            lvl = (list(st.level[i - 1]) + [nest[0]])[drop:]       # the next character of the same small part
        else:
            # a character set smaller than the lowered part it stands in or follows, and lowered or raised on it
            # (the "it" and the "+" of θ with ΔT_it(m)⁺ below): the text keeps one level, the page shows two
            nest = None
            small = g.size <= 0.8 * pg.size
            if small and st.level[i] == st.level[i - 1] and raw.isalnum() \
                    and pg.oy + 0.1 * pg.size < g.oy <= pg.oy + 0.6 * pg.size:
                nest = ("sub", g.size, g.oy, st.level[i])
            elif small and raw in SCRIPT_SIGNS and len(st.level[i]) <= len(st.level[i - 1]) \
                    and pg.oy - 0.6 * pg.size <= g.oy < pg.oy - 0.2 * pg.size:
                nest = ("sup", g.size, g.oy, st.level[i])
            if nest:
                lvl = (list(st.level[i - 1]) + [nest[0]])[drop:]
        if raw in "\u222b\u222e\u2211\u220f" and lvl and lvl[-1] == "sup" and i + 1 < b \
                and list(st.level[i + 1]) == list(st.level[i]):
            # a tall sign the text has raised together with its upper limit ("− ∫x x0" read as −^{∫x}_{x0}):
            # the sign stands on the line and the limit is raised on it
            lvl = lvl[:-1]
        style = font_style(g)
        word = upright(i)
        if style:
            tok, word = "\\%s{%s}" % (style, tok), False
        elif (word and bold_names and _bold(g) and not (upright(i - 1) and not st.space_before[i])
              and not (upright(i + 1) and not st.space_before[i + 1])):
            tok, word = "\\mathbf{%s}" % tok, False
        if accent:
            if raw in NO_ACCENT:
                return None                  # a mark over a comma or an equals sign: its letter isn't in the text
            tok = "\\%s{%s}" % (accent, tok)
            accent = None
            items.append((tok, lvl, False))
            continue
        if (word and items and items[-1][2] and items[-1][1] == lvl and not st.space_before[i]):
            # upright letters printed together are one name (log, Diam, Rm), not a product of variables
            items[-1] = (items[-1][0] + tok, items[-1][1], True)
            continue
        if st.space_before[i] and items and tok[0].isalpha() and items[-1][0][-1:].isalpha():
            tok = " " + tok
        items.append((tok, lvl, word))

    def name(t):
        lead = " " if t[:1] == " " else ""
        t = t.strip()
        if len(t) < 2:
            return lead + t
        if t in LATEX_NAMES:
            return lead + "\\" + t + " "
        return lead + ("\\operatorname{%s}" if t in NAMES else "\\mathrm{%s}") % t
    items = [(name(t) if w else t, lv) for t, lv, w in items]

    def build(seq, d):
        out, k = [], 0
        while k < len(seq):
            tok, lv = seq[k]
            if len(lv) <= d:
                out.append(tok)
                k += 1
                continue
            kind = lv[d]
            j = k
            while j < len(seq) and len(seq[j][1]) > d and seq[j][1][d] == kind:
                j += 1
            inner = build(seq[k:j], d + 1)
            if not out:
                out.append("{}")
            out.append(("_" if kind == "sub" else "^") + "{" + inner + "}")
            k = j
        return "".join(out)

    res = re.sub(r" {2,}", " ", build(items, 0)).strip()
    if not drop and res.startswith("{}"):
        return None      # it starts with a raised or lowered part on nothing: its sign or letter (a ∑ the page
                         # text doesn't hold, the f of f′) is missing, and a listener would not hear it
    return res


def structure(pm, st: Stream, gl: list, a: int, b: int, bold_names: bool = False):
    """The roots, overlines, underlines, and fractions of a formula, from the lines drawn at its characters.
    Returns (atoms for latex(), None) when every drawn part is one of those, plainly ({} when nothing is drawn),
    or (None, reason) when the formula has parts the rules can't read from its characters: see HOLD_WHY."""
    chars = [i for i in range(a, b) if i == a or st.tok[i] != st.tok[i - 1]]
    if any(gl[i] is None for i in chars):
        return None, "place"
    turned = [gl[i].at for i in chars if gl[i].turned]
    if turned and pm is not None:
        # set sideways: a line drawn among its characters (a fraction's bar) can't be placed along the line
        X0, Y0 = min(r[0] for r in turned) - 1, min(r[1] for r in turned) - 1
        X1, Y1 = max(r[2] for r in turned) + 1, max(r[3] for r in turned) + 1
        # (a rule of the table running on past the formula, along its edge, is not one of its lines)
        if any(d[0] < X1 and d[2] > X0 and d[1] < Y1 and d[3] > Y0 and d[0] >= X0 - 2 and d[2] <= X1 + 2
               and d[1] >= Y0 - 2 and d[3] <= Y1 + 2 for d in pm.drawings(gl[chars[0]].page)):
            return None, "turned"
    idx = list(chars)
    main = max(gl[i].size for i in idx)
    mine = {id(gl[i]) for i in idx}
    if any(ext_font(gl[i].font) and (gl[i].ch != st.raw[i] if st.raw[i] in ACCENT_CMD else st.raw[i].isalnum())
           for i in idx):
        return None, "ext"                       # a stray letter, or a wide accent over more than one character
    why = drawn_parts(pm, [gl[i] for i in idx], [st.raw[i] for i in idx])
    if why == "stacked":
        return None, why
    pieces = []                                  # (first, end, latex)
    radicals = set()
    for page in sorted({gl[i].page for i in idx}):
        on = [i for i in idx if gl[i].page == page]
        lo_y, hi_y = min(gl[i].oy for i in on) - 1.5 * main, max(gl[i].oy for i in on) + 0.8 * main
        for x0, y0, x1, y1 in pm.bars(page, lo_y, hi_y):
            if x1 < min(gl[i].x0 for i in on) - 1 or x0 > max(gl[i].x1 for i in on) + 1:
                continue
            y = (y0 + y1) / 2
            radical = next((g for g in pm.special(page) if abs(g.x1 - x0) < 1.5 and g.y0 - 1 <= y <= g.y1 + 1), None)
            # characters on the line's own text line: standing on it or above (a numerator, underlined ones), or
            # under it (a root's inside, overlined ones, a denominator), never the next text line. A root's bar
            # may sit higher (a tall inside).
            deep = 1.45 if radical is not None else 0.95
            hit = {id(g) for g in _covered([gl[i] for i in on], x0, x1, y, main, deep)}
            cov = [i for i in on if id(gl[i]) in hit]
            if not cov:
                continue
            row = [i for i in on if -0.75 * main <= gl[i].oy - y <= deep * main]
            X0, X1 = min(gl[i].x0 for i in row), max(gl[i].x1 for i in row)
            if x0 < X0 - 2 or x1 > X1 + 2:
                # the line goes on past the formula's characters. With characters of the page both on it and under
                # it, it is a fraction's bar, and under a root sign a root's: this formula is a part of something
                # the rules can't read. Otherwise it is a long underline or a table's rule, nothing of the formula's
                others = [g for g in pm.page(page) if id(g) not in mine and x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5]
                above = any(-0.75 * main <= g.oy - y <= 0.1 for g in others + [gl[i] for i in cov])
                below = any(0.1 < g.oy - y <= 0.95 * main for g in others + [gl[i] for i in cov])
                if radical is not None or (above and below) or max(X0 - x0, x1 - X1) <= 1.5 * main:
                    return None, "bar"
                continue
            lo, hi = min(cov), max(cov) + 1
            # every character between must be under (or over) the line too
            if any(i not in cov for i in chars if lo <= i < hi):
                return None, "bar"
            over = [i for i in cov if gl[i].oy <= y + 0.1]          # characters standing above the line
            under = [i for i in cov if gl[i].oy > y + 0.1]
            if over and under and radical is None:
                if any(max(over) < i < min(under) for i in chars) or max(over) > min(under):
                    return None, "bar"           # the page stores the denominator first, or mixes the two
                # a character of the formula under or over the bar that wasn't taken as part of the fraction (a
                # lowered index of the denominator, set deeper than the rest): the fraction isn't these two rows
                if any(i not in cov and x0 - 0.5 <= (gl[i].x0 + gl[i].x1) / 2 <= x1 + 0.5
                       and -main <= gl[i].oy - y <= 1.25 * main for i in on):
                    return None, "bar"
                if not (_level_rows(st, gl, over, main) and _level_rows(st, gl, under, main)):
                    return None, "bar"
                # a fraction's bar is as wide as its wider part
                wide = max(max(gl[i].x1 for i in part) - min(gl[i].x0 for i in part) for part in (over, under))
                if wide < 0.7 * (x1 - x0):
                    return None, "bar"
                top = latex(st, min(over), max(over) + 1, gl, bold_names, drop=_shared(st, over))
                bot = latex(st, min(under), max(under) + 1, gl, bold_names, drop=_shared(st, under))
                if not top or not bot or top.startswith("{}") or bot.startswith("{}"):
                    return None, "bar"           # (an index with nothing to stand on: the text has its levels wrong)
                at = _script_level(st, gl, on, cov, over, under, y, main)
                if at is False:
                    return None, "bar"
                pieces.append((lo, hi, "\\frac{%s}{%s}" % (top, bot)) + ((at,) if at is not None else ()))
                continue
            if over and under:
                return None, "bar"
            inside = latex(st, lo, hi, gl, bold_names, drop=_shared(st, cov))
            if not inside or not _level_rows(st, gl, cov, main):
                return None, "bar"
            if _other_part(pm.page(page), mine, x0, x1, y, main, above=bool(under)):
                return None, "bar"               # the other half of a fraction, in another piece of the text
            if under:
                if y > min(gl[i].oy for i in cov) - 0.35 * min(gl[i].size for i in cov):
                    return None, "bar"           # a line through the characters: struck out, or something else
                if radical is not None:
                    radicals.add(id(radical))
                pieces.append((lo, hi, ("\\sqrt{%s}" if radical is not None else "\\overline{%s}") % inside))
            else:
                if y > max(gl[i].y1 for i in cov) + 2.5:
                    return None, "bar"
                pieces.append((lo, hi, "\\underline{%s}" % inside))
    # pieces of an extension font, or a root sign, among the formula's characters that the text doesn't hold (a wide
    # tilde, a big sign) or that no line above explained (a root sign with no bar found)
    for page in sorted({gl[i].page for i in idx}):
        on = [gl[i] for i in idx if gl[i].page == page]
        base = [g.oy for g in on if g.size >= 0.9 * main and not ext_font(g.font)]
        lines: dict = {}
        for g in on:
            lines.setdefault(round(g.oy / (0.6 * main)), []).append(g)
        for g in pm.special(page):
            if id(g) in mine or id(g) in radicals:
                continue
            cx, cy = (g.x0 + g.x1) / 2, (g.y0 + g.y1) / 2
            for row in lines.values():
                top, bottom = min(q.y0 for q in row), max(q.y1 for q in row)
                if min(q.x0 for q in row) - 1 <= cx <= max(q.x1 for q in row) + 1 and \
                        top - 0.3 * main <= cy <= bottom + 0.3 * main and \
                        min(g.y1, bottom) - max(g.y0, top) >= 0.5 * min(g.y1 - g.y0, bottom - top):
                    # (a tall bracket of the text line below or above, centred under this formula's main line or
                    # over its letters, is not one of its pieces: a formula's own bracket is centred on its line)
                    if g.ch in "[](){}⟨⟩" and base and not min(base) - main <= cy <= max(base) + 0.1 * main:
                        continue
                    return None, "root" if g.ch in "√∛∜" else "ext"
    # a character of the page among the formula's that the text doesn't hold (a sum sign left out of the text):
    # the reading would say something else than the page shows
    known = {id(gl[i]) for i in range(a, b) if gl[i] is not None}
    for page in sorted({gl[i].page for i in idx}):
        on = [gl[i] for i in idx if gl[i].page == page]
        lines = {}
        for g in on:
            lines.setdefault(round(g.oy / (0.6 * main)), []).append(g)
        boxes = [(min(q.x0 for q in row), min(q.y0 for q in row), max(q.x1 for q in row), max(q.y1 for q in row), row)
                 for row in lines.values()]
        for g in pm.page(page):
            if id(g) in known or not (g.ch in BIG_SIGNS or g.size >= 1.2 * main) or ext_font(g.font):
                continue
            cx, cy = (g.x0 + g.x1) / 2, (g.y0 + g.y1) / 2
            for X0, Y0, X1, Y1, row in boxes:
                if X0 < cx < X1 and Y0 - 0.3 * main < cy < Y1 + 0.3 * main:
                    return None, "missing"
    # limits with nothing to stand on ("l = 1" below and "m" above, after a fraction or a sign): their sum or
    # product sign isn't in the text
    atom_end = {p[1] for p in pieces}
    inside = {i for p in pieces for i in range(p[0], p[1])}
    seq = [i for i in chars if i not in inside]
    k = 0
    while k < len(seq):
        i = seq[k]
        prev = seq[k - 1] if k else None
        base = list(st.level[prev]) if prev is not None and i not in atom_end else \
            (list(st.level[i])[:-1] if st.level[i] else None)
        if i in atom_end and prev is not None:
            base = [] if base is None else base
        lv = list(st.level[i])
        if base is None or len(lv) <= len(base) or lv[:len(base)] != base:
            k += 1
            continue
        j = k
        while j < len(seq) and len(st.level[seq[j]]) > len(base) and list(st.level[seq[j]])[:len(base)] == base:
            j += 1
        group = seq[k:j]
        kinds = {st.level[q][len(base)] for q in group}
        bare = prev is None or i in atom_end or st.raw[prev] in "=+−-·×(,[<>≤≥"
        if kinds == {"sub", "sup"} and bare and \
                any(st.raw[q] in EQ_SIGNS for q in group if st.level[q][len(base)] == "sub"):
            return None, "missing"
        k = j
    if not pieces:
        return ({}, None) if not why else (None, why)
    pieces.sort()
    for p1, p2 in zip(pieces, pieces[1:]):
        if p2[0] < p1[1]:
            return None, "bar"                   # one line inside another (a fraction under a root): not read
    return {p[0]: p[1:] for p in pieces}, None


def _level_rows(st: Stream, gl: list, part: list, main: float) -> bool:
    """The characters of one part of a fraction (or under one bar) that stand at different heights on the page are
    at different levels in the text too. When they aren't, the text lost a raised or lowered index there."""
    seq = [i for i in part if st.raw[i] not in ACCENT_CMD and st.raw[i] not in "′″‴'∗*†‡°"]   # (set high as drawn)
    for i, j in zip(seq, seq[1:]):
        if abs(gl[i].oy - gl[j].oy) > 0.18 * main and st.level[i] == st.level[j]:
            return False
    return True


def _script_level(st: Stream, gl: list, on: list, cov: list, over: list, under: list, y: float, main: float):
    """A small fraction set as a raised index (e to the minus one half) whose denominator the text has back on the
    line: the levels the fraction belongs at, from where its bar is drawn. None: where the text has it; False:
    the page and the text disagree in a way the rules can't settle."""
    if max(gl[i].size for i in cov) >= 0.85 * main:
        return None
    full = [gl[i] for i in on if gl[i].size >= 0.85 * main and abs(gl[i].oy - y) < 1.2 * main
            and st.raw[i] not in ACCENT_CMD]
    if not full:
        return None
    mid = (min(gl[i].x0 for i in cov) + max(gl[i].x1 for i in cov)) / 2
    base = min(full, key=lambda g: abs((g.x0 + g.x1) / 2 - mid)).oy
    rise = base - y
    shared = list(st.level[cov[0]])[:_shared(st, cov)]
    top = list(st.level[over[0]])[:_shared(st, over)]
    bot = list(st.level[under[0]])[:_shared(st, under)]
    if rise >= 0.45 * main and len(top) > len(shared) and top[len(shared)] == "sup":
        return top[:len(shared) + 1] if len(bot) == len(shared) else False
    if rise <= 0.05 * main and len(bot) > len(shared) and bot[len(shared)] == "sub":
        return bot[:len(shared) + 1] if len(top) == len(shared) else False
    return None


def _other_part(glyphs: list, mine: set, x0: float, x1: float, y: float, main: float, above: bool) -> bool:
    """Characters that aren't the formula's stand on the other side of a line drawn at its characters, and only
    there, within the line's width: a fraction's other half. The neighbouring text line has characters there too,
    but it goes on past the line's ends."""
    lo, hi = (-0.75 * main, 0.1) if above else (0.1, 0.9 * main)
    others = [g for g in glyphs if id(g) not in mine and not g.ch.isspace()
              and x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5 and lo < g.oy - y <= hi]
    if not others:
        return False
    base = sorted(g.oy for g in others)[len(others) // 2]
    return not any(id(g) not in mine and not g.ch.isspace() and abs(g.oy - base) < 0.2 * main
                   and (x0 - main <= g.x1 <= x0 - 0.2 or x1 + 0.2 <= g.x0 <= x1 + main) for g in glyphs)


def _covered(glyphs: list, x0: float, x1: float, y: float, main: float, deep: float) -> list:
    """The glyphs a drawn line at height y from x0 to x1 belongs to: those under it (a root's inside, overlined
    characters, a denominator), and those standing on it: close above (underlined ones), or, when there are
    characters under it too, a numerator. A line well below characters with nothing of theirs under it is the
    next text line's (its root's bar, its overline)."""
    inside = [g for g in glyphs if x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5]
    under = [g for g in inside if 0.1 < g.oy - y <= deep * main]
    reach = 0.75 if under else 0.3
    return under + [g for g in inside if -reach * main <= g.oy - y <= 0.1]


def _shared(st: Stream, idx: list) -> int:
    """How many outer raised/lowered levels all these characters share."""
    lv = list(st.level[idx[0]])
    for k in idx[1:]:
        kl = st.level[k]
        m = 0
        while m < len(lv) and m < len(kl) and lv[m] == kl[m]:
            m += 1
        lv = lv[:m]
    return len(lv)


def drawn_parts(pm, glyphs: list, raws: list) -> str | None:
    """What the characters of a formula alone can't say: "root" (a root sign), "bar" (a line drawn over, under,
    or between its characters: a root's bar, an overline, a fraction bar), or "stacked" (characters set one above
    another). None when the formula is all in its characters."""
    if any(r == "√" for r in raws):
        return "root"
    gs = [g for g in glyphs if g is not None]
    if not gs:
        return None
    main = max(g.size for g in gs)
    lines: list = []                     # [page, baseline, glyphs]
    for g in sorted((g for g in gs if g.size >= 0.85 * main), key=lambda g: (g.page, g.oy)):
        if lines and lines[-1][0] == g.page and abs(lines[-1][1] - g.oy) < 0.5 * main:
            lines[-1][2].append(g)
        else:
            lines.append([g.page, g.oy, [g]])
    for g in gs:
        if g.size < 0.85 * main:
            same = [L for L in lines if L[0] == g.page]
            if same:
                min(same, key=lambda L: abs(L[1] - g.oy))[2].append(g)
    # a short row of characters right over or under another row with no line between them (a binomial, a limit
    # under its sign, a fraction whose bar isn't drawn). A formula that goes on to the next text line has its rows
    # side by side instead: the first at the line's end, the second at the next line's start
    for (p1, b1, r1), (p2, b2, r2) in zip(lines, lines[1:]):
        if p1 != p2 or not 0.5 * main <= b2 - b1 <= 2.2 * main:
            continue
        a0, a1 = min(g.x0 for g in r1), max(g.x1 for g in r1)
        c0, c1 = min(g.x0 for g in r2), max(g.x1 for g in r2)
        (n0, n1), (w0, w1) = sorted(((a0, a1), (c0, c1)), key=lambda t: t[1] - t[0])
        if any(x0 < n1 and x1 > n0 for x0, y0, x1, y1 in pm.bars(p1, b1 - 0.6 * main, b2)):
            continue                         # a line between the rows: a fraction, read from its bar below
        if n1 - n0 <= 6 * main and w0 - 0.5 <= (n0 + n1) / 2 <= w1 + 0.5 and \
                not all(ext_font(g.font) for g in (r1 if (a0, a1) == (n0, n1) else r2) if g.size >= 0.85 * main):
            return "stacked"                 # (a tall sign of an extension font hangs below the line by itself)
    for page, base, row in lines:
        X0, X1 = min(g.x0 for g in row), max(g.x1 for g in row)
        Y0, Y1 = min(g.y0 for g in row), max(g.y1 for g in row)
        for x0, y0, x1, y1 in pm.bars(page, Y0 - 1.5 * main, Y1 + main):
            if x1 > X0 and x0 < X1 and x1 - x0 <= 2.5 * (X1 - X0) and \
                    _covered(row, x0, x1, (y0 + y1) / 2, main, 1.45):
                return "bar"
        marks = [g for g in row if g.ch not in ACCENT_CMD or g.ch in "^~"]
        marks.sort(key=lambda g: g.x0)
        for i, p in enumerate(marks):
            for q in marks[i + 1:i + 6]:
                over = min(p.x1, q.x1) - max(p.x0, q.x0)
                if over <= 0.5 * min(p.x1 - p.x0, q.x1 - q.x0) or abs(p.oy - q.oy) <= 0.25 * main:
                    continue
                if "/" in (p.ch, q.ch):
                    continue                    # a slanted fraction's digits lean over its slash: 1/2 all the same
                small = p.size < 0.85 * main and q.size < 0.85 * main
                if small and (p.oy - base) * (q.oy - base) < 0:
                    # a raised and a lowered index of the same letter (x with i and 2): the letter stands just
                    # before the indexes. Two small rows with no letter before them are something else (2m over m)
                    left = min(p.x0, q.x0)
                    bases = [g for g in row if g.size >= 0.85 * main and g.x1 <= left + 0.5]
                    if bases:
                        bx = max(g.x1 for g in bases)
                        first = min((g.x0 for g in row if g.size < 0.85 * main and g.x0 >= bx - 0.5), default=left)
                        if first - bx <= 0.35 * main:
                            continue
                return "stacked"
    return None


def _drawn(page, rect) -> bool:
    """The equation has parts drawn as lines or shapes (fraction bars, root signs, tall brackets): the rules
    can't tell what they cover, so a model reads it."""
    import pymupdf
    grow = pymupdf.Rect(rect) + (-1, -1, 1, 1)
    for d in page.get_drawings():
        r = d.get("rect")
        if r is not None and grow.intersects(r) and (r.width > 2 or r.height > 2):
            return True
    return False


def _display_html(page, rect) -> str | None:
    """A one-line equation's characters as inline HTML: smaller characters set above or below the main line
    become <sup> or <sub>. None when it isn't one line (stacked or split equations go to a model)."""
    import pymupdf
    R = pymupdf.Rect(rect)
    from .symbols import MAPSTO_FONT, fix_text, name_unknowns, named_sign
    chars, wide, next_of, waiting = [], [], {}, None
    for b in name_unknowns(page, page.get_text("rawdict", clip=R))["blocks"]:
        for L in b.get("lines", []):
            for sp in L["spans"]:
                for c in sp["chars"]:
                    cb = pymupdf.Rect(c["bbox"])
                    mid = ((cb.x0 + cb.x1) / 2, (cb.y0 + cb.y1) / 2)
                    if c["c"].strip() and R.contains(pymupdf.Point(*mid)):
                        ch = fix_text(sp["font"], c["c"]) or c["c"]     # an old math font's slot letters
                        if MAPSTO_FONT.search(sp["font"]) and ch == "\u2192" and chars and chars[-1][4] == "7" \
                                and abs(chars[-1][1] - cb.x0) < 1:
                            x0 = chars.pop()[0]                        # TeX's \mapsto: a short bar, then the arrow
                            chars.append((x0, cb.x1, c["origin"][1], sp["size"], "\u21a6", False))
                            continue
                        if ext_font(sp["font"]) or (ch in "ˆ˜" and named_sign(sp["font"], c["c"])):
                            if ch not in "ˆ˜":
                                return None               # a big sign or bracket: its layout is left to a model
                            wide.append((cb.x0, cb.x1))
                        chars.append((cb.x0, cb.x1, c["origin"][1], sp["size"], ch, bool(sp["flags"] & 2)))
                        # a mark with no width of its own (a publisher's hat) is stored right before its letter;
                        # the place the PDF gives for it can be a word space away from where it is printed
                        if waiting is not None and not (ch in ACCENT_CMD and ch not in "^~"):
                            next_of[id(waiting)] = chars[-1]
                        if cb.x1 - cb.x0 < 0.1 and not unicodedata.combining(ch[:1]):
                            return None                   # a letter printed with no width (a second copy laid
                                                          # over the first): not a row the rules can trust
                        waiting = chars[-1] if cb.x1 - cb.x0 < 0.1 else None
    for x0, x1 in wide:                                   # a wide hat or tilde over more than one character
        under = [c for c in chars if c[4] not in ACCENT_CMD and x0 - 0.5 <= (c[0] + c[1]) / 2 <= x1 + 0.5]
        if len(under) != 1:
            return None
    if not chars or any(unicodedata.category(c[4][:1] or " ") in ("Cc", "Cf") for c in chars):
        return None                       # pieces drawn with control codes (tall brackets): left to a model
    sizes = {}
    for c in chars:
        sizes[round(c[3], 1)] = sizes.get(round(c[3], 1), 0) + 1
    main = max(sizes, key=sizes.get)
    base = sorted(c[2] for c in chars if abs(c[3] - main) < 0.3)
    if not base or base[-1] - base[0] > 0.5 * main:
        return None                                      # more than one line of full-size characters
    y = base[len(base) // 2]
    is_mark = lambda c: c[4] in ACCENT_CMD and c[4] not in "^~"     # ASCII ^ and ~ may be signs of their own
    marks = [c for c in chars if is_mark(c)]
    chars = sorted((c for c in chars if not is_mark(c)), key=lambda c: c[0])
    for i, a in enumerate(chars):                         # one character above another: a stacked layout
        for b in chars[i + 1:i + 4]:
            over = min(a[1], b[1]) - max(a[0], b[0])
            if over > 0.5 * min(a[1] - a[0], b[1] - b[0]) and abs(a[2] - b[2]) > 0.3 * main:
                # a raised mark over a lowered index (J′ over α) is two scripts of one letter; anything else
                # stacked (1 over 2, a fraction whose bar isn't drawn) is a layout the rules can't read
                # (both raised, or both lowered: a small fraction inside an index)
                small = a[3] < 0.85 * main and b[3] < 0.85 * main
                if not small or (a[4].isdigit() and b[4].isdigit()) or (a[2] - y) * (b[2] - y) > 0:
                    return None
    for m in marks:                                       # an accent goes just before the letter under it
        mid = (m[0] + m[1]) / 2
        k = min(range(len(chars)), key=lambda j: abs((chars[j][0] + chars[j][1]) / 2 - mid))
        t = next_of.get(id(m))
        if t is not None:
            k = next(j for j, c in enumerate(chars) if c is t)
        chars.insert(k, m)
    out, cur, last_x1, mark = [], None, None, ""
    for x0, x1, oy, size, ch, italic in chars:
        if ch in ACCENT_CMD and ch not in "^~":
            mark += ch                                    # (written right before its letter, after any space)
            continue
        if size < 0.85 * main and oy < y - 0.12 * main:
            lv = "sup"
        elif size < 0.85 * main and oy > y + 0.08 * main:
            lv = "sub"
        elif abs(size - main) < 0.3 or size >= main:
            lv = None
        else:
            return None                                   # small but on the line: not a layout the rules know
        if lv != cur:
            if cur:
                out.append(f"</{cur}>")
            if lv:
                out.append(f"<{lv}>")
            cur = lv
        if last_x1 is not None and x0 - last_x1 > 0.25 * main:
            out.append(" ")
        out.append(mark)
        mark = ""
        out.append(f"<em>{ch}</em>" if italic and ch.isascii() and ch.isalpha() else _html_escape(ch))
        last_x1 = x1
    if cur:
        out.append(f"</{cur}>")
    return "".join(out)


def _html_escape(ch: str) -> str:
    return {"<": "&lt;", ">": "&gt;", "&": "&amp;"}.get(ch, ch)


def read_displays(doc, src: str) -> dict:
    """{page: [$$latex \\tag{N}$$, ...]} for the numbered display equations printed on one line with no drawn
    parts (x = y^{2} + 1), rebuilt from the page's own characters like the inline ones."""
    import pymupdf
    out: dict = {}
    todo = [b for b in doc.blocks if b.kind == "equation" and b.caption and getattr(b, "eq_rect", None)
            and not getattr(b, "math", None) and not getattr(b, "math_kept", False)]
    if not todo or not src:
        return out
    with pymupdf.open(src) as pdf:
        from . import symbols
        symbols.learn(pdf)
        for b in todo:
            page = pdf[b.page - 1]
            if _drawn(page, b.eq_rect):
                continue
            h = _display_html(page, b.eq_rect)
            if not h:
                continue
            st = Stream(h)
            t = latex(st, 0, len(st.chars))
            if t:
                out.setdefault(b.page, []).append("$$" + t + " \\tag{" + b.caption + "}$$")
    return out


def _comma_parts(st: Stream, a: int, b: int) -> list[tuple[int, int]]:
    """A run cut at its commas that are followed by a space and stand outside brackets ("d = n − 2k, f(x) = 1"):
    each part trimmed, kept when it has a math sign or letter of its own."""
    cuts, depth = [a], 0
    for k in range(a, b):
        c = st.chars[k]
        if c in OPEN:
            depth += 1
        elif c in CLOSE:
            depth = max(0, depth - 1)
        elif c == "," and depth == 0 and not st.level[k] and k + 1 < b and st.space_before[k + 1]:
            cuts.append(k + 1)
    if len(cuts) == 1:
        return []
    out = []
    for x, y in zip(cuts, cuts[1:] + [b]):
        x, y = _trim(st, x, y)
        if y > x and any(st.mathy[i] or is_mathy(st.raw[i]) or st.raw[i] in OPERATORS for i in range(x, y)):
            out.append((x, y))
    return out


def own_lines(pm, st: Stream, gl: list, placed: list) -> list[dict]:
    """Equations set on text lines of their own inside a paragraph (the paragraph's text runs straight through
    them), each with at least one held formula: {"keys": the formulas it was read as, in order, "start", "end",
    "page", "rect"}. Everything on those lines is formula (or the commas and periods between its parts), and the
    lines hold nothing else of the paragraph."""
    out, seen = [], set()
    in_run = {}
    for a, e, k, why in placed:
        for i in range(a, e):
            in_run[i] = k
    sizes = sorted(g.size for g in gl if g is not None)
    body = sizes[len(sizes) // 2] if sizes else 0
    for a, e, k, why in placed:
        if not why or why == "place" or k in seen:
            continue
        idx = [i for i in range(a, e) if gl[i] is not None]
        if not idx or len({gl[i].page for i in idx}) != 1:
            continue
        page, main = gl[idx[0]].page, max(gl[i].size for i in idx)
        y0, y1 = min(gl[i].y0 for i in idx), max(gl[i].y1 for i in idx)
        region = set(idx)
        for _ in range(4):                   # everything of the paragraph on the same lines
            more = {i for i, g in enumerate(gl) if g is not None and g.page == page
                    and y0 < (g.y0 + g.y1) / 2 < y1}
            if more <= region:
                break
            region |= more
            y0, y1 = min(gl[i].y0 for i in region), max(gl[i].y1 for i in region)
        A, E = min(region), max(region) + 1
        if y1 - y0 > 9 * main or any(gl[i] is None and st.raw[i] != "\x00" for i in range(A, E)) \
                or any(i not in region for i in range(A, E) if gl[i] is not None):
            continue
        if any(i not in in_run and st.raw[i] not in ",.;:" for i in range(A, E)):
            continue                         # words on those lines too: a formula inside a line of text
        while E > A and E - 1 not in in_run:
            E -= 1                           # the comma or period after the equation stays text
        E0 = E
        # the equation's number at the line's end, "(12)", stays text too
        tail = re.search(r"[.,;]?\(\d{1,3}(?:\.\d{1,3})?[a-z]?\)$", "".join(st.raw[A:E]))
        if tail and tail.start() > 0:
            first = A + tail.start()
            paren = A + tail.group().index("(") + tail.start()
            before = [gl[i] for i in range(A, paren) if gl[i] is not None]
            if gl[paren] is not None and before and gl[paren].x0 - max(g.x1 for g in before) > 1.5 * main:
                E = first
                while E > A and E - 1 not in in_run:
                    E -= 1
        while A < E and A not in in_run:
            A += 1
        keys = list(dict.fromkeys(in_run[i] for i in range(A, E) if i in in_run))
        # whole formulas only: none that begins before these lines or goes on after them
        if any((ra < A or re_ > E0) for ra, re_, rk, _ in placed if rk in keys):
            continue
        gs = [gl[i] for i in range(A, E) if gl[i] is not None]
        if not _whole_equation(pm, gs, body):
            continue
        box = [min(g.x0 for g in gs), min(g.y0 for g in gs), max(g.x1 for g in gs), max(g.y1 for g in gs)]
        for x0, by0, x1, by1 in pm.bars(page, box[1] - 0.5 * main, box[3] + 0.5 * main):
            if x1 > box[0] and x0 < box[2]:
                box = [min(box[0], x0), min(box[1], by0), max(box[2], x1), max(box[3], by1)]
        for g in pm.special(page):
            if box[0] - 1.5 * main <= (g.x0 + g.x1) / 2 <= box[2] + 1.5 * main and \
                    box[1] - 0.3 * main <= (g.y0 + g.y1) / 2 <= box[3] + 0.3 * main:
                box = [min(box[0], g.x0), min(box[1], g.y0), max(box[2], g.x1), max(box[3], g.y1)]
        mine = {id(g) for g in gs}
        others = [g for g in pm.page(page) if id(g) not in mine and not g.ch.isspace()
                  and not ext_font(g.font) and g.ch not in "√∛∜"]
        if any(box[0] < (g.x0 + g.x1) / 2 < box[2] and box[1] < (g.y0 + g.y1) / 2 < box[3] for g in others):
            continue                         # characters of another piece of text inside: not the whole equation
        cut = False
        for x0, by0, x1, by1 in pm.bars(page, box[1] - 0.5 * main, box[3] + 0.5 * main):
            if x1 <= box[0] or x0 >= box[2]:
                continue
            y = (by0 + by1) / 2
            span = [g for g in gs if x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5]
            for lo, hi in ((-0.9 * main, 0.1), (0.1, 1.3 * main)):
                # characters of another piece of text right over (or under) a line of the equation, with none of
                # the equation's own on that side: the other half of a fraction. (This was once let through when
                # the other characters' line went on past the line's ends, as a neighbouring text line does: but
                # so does the numerator of the next fraction of a row of them.)
                if any(x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5 and lo < g.oy - y <= hi for g in others) and \
                        not any(lo < g.oy - y <= hi for g in span):
                    cut = True
        if cut:
            continue
        seen.update(keys)
        out.append({"keys": keys, "start": A, "end": E, "page": page,
                    "rect": (box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2)})
    return out


def _whole_equation(pm, gs: list, body: float) -> bool:
    """The characters on lines of their own look like an equation by themselves, not a piece of something larger
    that the paragraph's text holds in parts (a column of a matrix, the limits under a sum): they have a relation
    sign at the text's size, and rows that stand one over another with no line between them (the lines of an
    aligned equation) are each as wide as a line of an equation, not as a column."""
    main = max(g.size for g in gs)
    if not any(g.ch in EQ_SIGNS and g.size >= 0.85 * max(main, body) for g in gs):
        return False
    rows = _rows(gs, main)
    page = gs[0].page
    for (b1, r1), (b2, r2) in zip(rows, rows[1:]):
        a0, a1 = min(g.x0 for g in r1), max(g.x1 for g in r1)
        c0, c1 = min(g.x0 for g in r2), max(g.x1 for g in r2)
        if a0 < c1 and c0 < a1 and \
                not any(x0 < min(a1, c1) and x1 > max(a0, c0) for x0, y0, x1, y1 in pm.bars(page, b1 - main, b2)):
            if min(a1 - a0, c1 - c0) < 6 * main:
                return False
    return True


def _rows(gs: list, main: float) -> list:
    """The glyphs at the formula's full size, as text rows from the top: [baseline, glyphs]."""
    rows: list = []
    for g in sorted((g for g in gs if g.size >= 0.85 * main and not ext_font(g.font)
                     and g.ch not in ACCENT_CMD), key=lambda g: g.oy):
        if rows and abs(rows[-1][0] - g.oy) < 0.5 * main:
            rows[-1][1].append(g)
        else:
            rows.append([g.oy, [g]])
    return rows


def bar_count(pm, page: int, rect) -> int:
    """How many lines are drawn inside a formula's picture (a line drawn in pieces, or twice, counts once): a
    reading of the picture must show as many fractions, roots, overlines, and underlines."""
    X0, Y0, X1, Y1 = rect
    seen: list = []
    for x0, y0, x1, y1 in sorted(pm.bars(page, Y0, Y1), key=lambda d: ((d[1] + d[3]) / 2, d[0])):
        if min(x1, X1) - max(x0, X0) < 0.5 * (x1 - x0):
            continue
        y = (y0 + y1) / 2
        if seen and abs(seen[-1][0] - y) < 0.8 and x0 <= seen[-1][2] + 1:
            seen[-1][2] = max(seen[-1][2], x1)
        else:
            seen.append([y, x0, x1])
    return len(seen)


def _column(pm, gs: list, box) -> bool:
    """Characters set one above another with no line between and no bracket around the pair: a column of a matrix
    or of an aligned group, a piece of something larger. (A binomial has its two tall brackets.)"""
    main = max(g.size for g in gs)
    rows = _rows(gs, main)
    page = gs[0].page
    for (b1, r1), (b2, r2) in zip(rows, rows[1:]):
        a0, a1 = min(g.x0 for g in r1), max(g.x1 for g in r1)
        c0, c1 = min(g.x0 for g in r2), max(g.x1 for g in r2)
        if a0 < c1 and c0 < a1 and \
                not any(x0 < min(a1, c1) and x1 > max(a0, c0) for x0, y0, x1, y1 in pm.bars(page, b1 - main, b2)):
            lo, hi = min(a0, c0), max(a1, c1)
            tall = [g for g in pm.special(page) if g.y0 < b1 and g.y1 > b2 - 0.5 * main]
            if not (any(lo - 1.5 * main <= g.x1 <= lo + 1 for g in tall)
                    and any(hi - 1 <= g.x0 <= hi + 1.5 * main for g in tall)):
                return True
    return False


def picture_rect(pm, st: Stream, gl: list, a: int, b: int):
    """(page, (x0, y0, x1, y1)) of a held formula on the page, with its drawn lines and root signs, for a model
    that reads pictures (formula_model.read_inline); None when it isn't one piece of one text line: a character
    with no known place, a run that goes on to the next line, or a line that runs on past the formula (it is a
    part of something larger)."""
    idx = [i for i in range(a, b) if i == a or st.tok[i] != st.tok[i - 1]]
    if not idx or any(gl[i] is None or gl[i].turned for i in idx) or len({gl[i].page for i in idx}) != 1:
        return None                      # (set sideways: no upright picture of it to cut)
    gs = [gl[i] for i in idx]
    page, main = gs[0].page, max(g.size for g in gs)
    mine = {id(g) for g in gs}
    X0, Y0 = min(g.x0 for g in gs), min(g.y0 for g in gs)
    X1, Y1 = max(g.x1 for g in gs), max(g.y1 for g in gs)
    near = pm.bars(page, Y0 - 1.5 * main, Y1 + main)
    big = [g for g in gs if g.size >= 0.85 * main]
    for p, q in zip(big, big[1:]):
        if q.oy > p.oy + 0.9 * main and q.x0 < p.x0 - 3 * main and \
                not any(p.oy - main < (y0 + y1) / 2 < q.oy and x0 < p.x1 and x1 > q.x0 for x0, y0, x1, y1 in near):
            return None                      # the text line ends inside the formula
    box = [X0, Y0, X1, Y1]
    for x0, y0, x1, y1 in near:
        if x1 <= X0 or x0 >= X1 or not _covered(gs, x0, x1, (y0 + y1) / 2, main, 1.45):
            continue
        if x0 < X0 - 0.6 * main or x1 > X1 + 2:
            return None
        y = (y0 + y1) / 2
        if any(x0 - 0.5 <= (g.x0 + g.x1) / 2 <= x1 + 0.5 and -0.75 * main <= g.oy - y <= 1.45 * main
               for g in pm.page(page) if id(g) not in mine):
            return None                      # the line has other characters on or under it: the rest of a fraction
        box = [min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1)]
    for g in pm.special(page):               # a root sign, a wide accent, a big bracket beside the characters
        cx, cy = (g.x0 + g.x1) / 2, (g.y0 + g.y1) / 2
        if box[0] - 1.2 * main <= cx <= box[2] + 0.5 * main and box[1] - 0.3 * main <= cy <= box[3] + 0.3 * main:
            box = [min(box[0], g.x0), min(box[1], g.y0), max(box[2], g.x1), max(box[3], g.y1)]
    if box[3] - box[1] > 4.5 * main:
        return None
    if any(box[0] < (g.x0 + g.x1) / 2 < box[2] and box[1] < (g.y0 + g.y1) / 2 < box[3]
           for g in pm.page(page) if id(g) not in mine and not g.ch.isspace() and not ext_font(g.font)
           and g.ch not in "√∛∜"):
        return None                          # other characters stand inside the picture: it isn't this formula alone
    if _column(pm, gs, box):
        return None
    return page, (box[0] - 1.5, box[1] - 1.5, box[2] + 1.5, box[3] + 1.5)


# the held formulas a picture shows whole (an extension font's stray letters are in the picture too, but the page
# check can't compare them)
PICTURE_WHY = ("root", "bar", "stacked")
HOLD_WHY = {"root": "it has a root sign, which the characters alone can’t place",
            "bar": "it has a line drawn over, under, or between its characters (a root, an overline, or a fraction)",
            "stacked": "it has characters set one above another",
            "ext": "it has a large sign or a wide accent that the text stores as a stray letter",
            "place": "its place on the page couldn’t be found, so its drawn parts can’t be checked",
            "missing": "the page shows a sign among its characters that the text doesn’t hold",
            "turned": "it is printed sideways with a line drawn among its characters (a fraction bar)"}


# ---------------------------------------------------------------- runs that are not math
# Raised and lowered characters are not always math: chemistry (H2O, SO4 2-), ordinals (3rd), degrees typed as a
# raised "o", and author or footnote marks. Read as math they are spoken with the wrong meaning ("H sub 2 of O",
# "C equals O" for a double bond, "3 raised to the r d power"), so they stay as the page's styled text.
ELEMENTS = set("""H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr
Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os
Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc
Lv Ts Og D""".split())
# words a formula never stands on (an index set beside the word before a symbol: "is ⁴₂He")
_WORDS = {"is", "the", "of", "and", "an", "to", "in", "on", "at", "by", "for", "or", "as", "with", "from",
          "are", "was", "be", "its", "this", "that", "we", "it"}
_GROUP = re.compile(r"[\^_]?\{[^{}]*\}|\\mathrm\{[^{}]*\}")
_CHARGE = r"(?:\d*[+\-−])"
_STATE = r"(?:\((?:aq|s|l|g)\))"
_SPECIES = re.compile(r"^(?:\d*)(?:(?:[A-Z][a-z]?|[()\[\]])(?:_\{\d+\})?)+(?:\^\{%s\})?(?:_\{\d+\})?%s?$" % (_CHARGE, _STATE))


def _flat(t: str) -> str:
    """LaTeX with \\mathrm{..} unwrapped and spaces gone, for the shape tests below."""
    t = re.sub(r"\\mathrm\{([^{}]*)\}", r"\1", t)
    return re.sub(r"\s+", "", t).replace("−", "-")


def _chemistry(t: str, chem_doc: bool = False) -> bool:
    """A chemical formula, ion, isotope, or reaction piece: element symbols with counts and charges, bonds (=, ≡),
    reaction signs (+, →, ⇌), and nothing a formula of algebra would show."""
    f = _flat(t)
    if re.search(r"\\(?!rightarrow|rightleftharpoons|to\b)[a-zA-Z]", f):
        return False
    f = f.replace("\\rightarrow", "→").replace("\\to", "→").replace("\\rightleftharpoons", "⇌")
    f = re.sub(r"^[+→⇌⟶]+", "", f)                         # the sign before a species in a reaction
    # an isotope or nuclide: masses and numbers set before the symbol ({}^{235}U, {}^{4}_{2}He)
    f = re.sub(r"\((?:aq|s|l|g)(?:,[^()]*)?\)?$", "", f)        # a state cut off by the run's end: H2O (l, 100
    f = re.sub(r"^>(?=[A-Z][a-z]?[=≡])", "", f)                    # >C=N (a carbon's two other bonds)
    nuclide = bool(re.search(r"\{\}(?:[\^_]\{\d+\})+(?=[A-Z])", f))
    f = re.sub(r"\{\}(?:[\^_]\{\d+\})+(?=[A-Z])", "", f)
    if not f:
        return False
    # split at the reaction's signs, not at a charge's (H^{+})
    parts = [p for p in re.split(r"[=≡+→⇌⟶](?![^{]*\})", f) if p]
    if not parts or any(not _SPECIES.match(p) for p in parts):
        return False
    symbols = re.findall(r"[A-Z][a-z]?", f)
    if not symbols or any(s not in ELEMENTS for s in symbols):
        return False
    if nuclide:
        return True
    if re.search(r"_\{1\}", f):
        return False                                     # chemistry never writes a count of one (A_{1}B_{2})
    charged = bool(re.search(r"\^\{%s\}" % _CHARGE, f))
    if charged and len(symbols) == 1 and not chem_doc and not re.search(r"\^\{\d", f) and \
            len(symbols[0]) == 1 and "_{" not in f:
        charged = False                                  # C^{+}, S^{-}: as likely algebra, unless the text is chemistry
    # one symbol with one count (P_{1}, S_{2}, H_{2}) is as likely an index of algebra: only the gases written so
    counted = len(symbols) > 1 and bool(re.search(r"[A-Za-z)\]]_\{\d+\}", f)) or \
        bool(re.fullmatch(r"\d*(?:O|N|Cl|F|Br|I)_\{2\}", parts[0]) and len(parts) == 1)
    bond = bool(re.fullmatch(r"\(?[A-Z][a-z]?[=≡][A-Z][a-z]?\)?", f) or "≡" in f)
    return charged or counted or bond


_CHEM_TEXT = re.compile(r"(?:[A-Z][a-z]?(?:<sub>(?:[2-9]|\d\d)</sub>)?){2,}")


def chemistry_text(doc) -> bool:
    """The document writes chemical formulas (H<sub>2</sub>O, SO<sub>4</sub>) in its text: two or more."""
    n = 0
    for b in doc.blocks:
        for m in _CHEM_TEXT.finditer(getattr(b, "html", "") or ""):
            sy = re.findall(r"[A-Z][a-z]?", re.sub(r"<[^>]+>", "", m.group(0)))
            if "<sub>" in m.group(0) and all(x in ELEMENTS for x in sy):
                n += 1
                if n >= 2:
                    return True
    return False


def _underlined_index(t: str) -> bool:
    """An \\underline inside a raised or lowered part: Word draws a fraction's bar under its numerator, and the
    rules take it for an underlined index (n^{\\underline{A}} for n_A / n)."""
    depth, script = 0, []
    i = 0
    while i < len(t):
        c = t[i]
        if c in "^_" and t[i + 1:i + 2] == "{":
            script.append(depth + 1)
            depth += 1
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if script and script[-1] == depth:
                script.pop()
            depth -= 1
        elif script and t.startswith("\\underline", i):
            return True
        i += 1
    return False


def not_math(t: str, upright: bool = True, chem_doc: bool = False, first_page: bool = False) -> str | None:
    """Why a run read as LaTeX t is not math and stays as the page's text, or None: "chemistry", "ordinal",
    "degrees", "mark" (an author's or note's mark), "word" (an index set beside an ordinary word).
    upright: no letter of the run is set in a math italic (chemistry is upright; 𝐻₂ is algebra). chem_doc: the
    text holds plain chemical formulas elsewhere, so a lone ion (H⁺) is chemistry too. first_page: the run is on
    the first page, where the authors' marks stand."""
    f = _flat(t)
    if re.fullmatch(r"[\dA-Za-z]+\^\{(?:st|nd|rd|th)\}", f):
        return "ordinal"
    if re.search(r"\d\^\{[o°]\}", f):
        return "degrees"
    if re.fullmatch(r"(?:\d[spdf](?:\\mathbf\{[spdf]\})?\^\{\d+\})+", f) or \
            re.fullmatch(r"(?:\d\\mathbf\{[spdf]\}\^\{\d+\})+", f):
        return "chemistry"                                  # an electron configuration (1s² 2s² 2p⁶)
    bare = re.sub(r"\^\{[^{}]*\}", "", f).replace("{}", "")
    marks = re.findall(r"\^\{([^{}]*)\}", f)
    if f.startswith("{}^") and re.fullmatch(r"[*∗†‡§,]*", bare) and \
            all(re.fullmatch(r"[a-z\d,*∗†‡§]*", g) for g in marks) and not re.fullmatch(r"\{\}\^\{\d+\}", f) and \
            (first_page or any(re.search(r"[,*∗†‡§]", g) for g in marks + [bare])):
        return "mark"                                       # an author's marks (ᵃ'*'¹); a lone ᶜ only by the authors
    m = re.fullmatch(r"\\mathrm\{([A-Za-z]{4,})\}\^\{[\d,]+\}", t.strip())
    if m and m.group(1) not in NAMES:
        return "mark"                                       # a note's number on a word (data⁴)
    words = [w for w in re.findall(r"\\mathrm\{([a-z]{2,})\}", t) if w not in NAMES]
    if len(words) >= 3:
        return "words"                                      # a sentence taken for a formula
    m = re.match(r"([a-z]+)[\^_]\{", f)
    if m and m.group(1) in _WORDS:
        return "word"
    if upright and _chemistry(t, chem_doc):
        return "chemistry"
    return None


def fields_of(b) -> list[tuple]:
    """(key, inline HTML) for the texts of a block that formulas are looked for in, in the page check's order.
    key: None (the block's own html), a list item's index, or a table cell's (row, column)."""
    if b.kind in ("para", "heading") and b.html:
        return [(None, b.html)]
    if b.kind == "list" and b.items:
        return [(k, it) for k, it in enumerate(b.items) if isinstance(it, str)]
    if b.kind == "table" and getattr(b, "rows", None):
        plain = not getattr(b, "html_cells", False)      # cells kept as plain text until a formula is placed
        return [((ri, ci), _html.escape(c) if plain else c) for ri, row in enumerate(b.rows)
                for ci, c in enumerate(row or []) if isinstance(c, str) and c.strip()]
    return []


def read(doc, src: str | None = None, notes: dict | None = None, picture_reader=None, lined=None) -> dict:
    """{page: markdown with $...$ formulas}, in the same reading order the page check uses, plus the one-line
    display equations ($$...$$) when the PDF is given. With the PDF, each character's font and place on the page
    are used too (pdfa11y/math_page.py). notes, when given, is filled with
      "where": {(page, n): (block index, key, start, end)}   where formula n of the page stands in the text, and
      "holds": {(page, n): reason}   the formulas whose drawn or stacked parts the rules can't read: the page
                                      check finds them, but they aren't put in as math (HOLD_WHY).
    picture_reader, when given, is asked to read the held formulas that stand whole on one text line from their
    pictures: called with [{"key": (page, n), "page", "rect", "stream", "start", "end", "why"}], it returns
    {key: LaTeX} for the ones it read and checked against the page; those are no longer held, and are listed in
    notes["pictures"].
    lined: the document's math_layout.Review, when there is one: the text was lined up with the page for it already,
    and that line-up is used here too (its page map stays open for the layout check)."""
    pm = None
    if src and os.path.exists(src) and os.environ.get("MATH_RULES_FONTS", "1").strip() not in ("0", "off", "no"):
        from .math_page import PageMap
        try:
            pm = lined.pm if lined is not None else PageMap(src)
        except Exception:                # noqa: BLE001  without the page, the text alone is read as before
            pm = None
    todo, wanted = [], []
    known = total = 0
    for bi, b in enumerate(doc.blocks):
        fields = fields_of(b)
        if not fields:
            continue
        sts = [Stream(h) for _, h in fields]
        if pm and lined is not None:
            gls = lined.block_glyphs(b, [k for k, _ in fields], sts)
        else:
            gls = pm.glyphs(b, sts) if pm else [None] * len(sts)
        if pm:
            known += sum(1 for gl in gls for g in gl if g is not None)
            total += sum(len(gl) for gl in gls)
        todo.append((getattr(b, "page", 0) or 0, bi, [k for k, _ in fields], sts, gls))
    if pm and known < 0.9 * total:
        # the text doesn't line up with the page (an unusual PDF): read from the text alone, as before
        if lined is None:
            pm.close()
        pm = None
        todo = [(page, bi, keys, sts, [None] * len(sts)) for page, bi, keys, sts, _ in todo]
    math_fonts = pm is not None and sum(1 for *_, gls in todo for gl in gls for g in gl or ()
                                        if g is not None and g.ch.isalpha() and math_font(g.font)) >= 20
    pages: dict = {}
    chem_doc = chemistry_text(doc)
    for page, bi, keys, sts, gls in todo:
        for key, st, gl in zip(keys, sts, gls):
            bold_names = bool(gl) and sum(1 for g in gl if _bold(g)) < 0.3 * max(1, sum(1 for g in gl if g is not None))
            found = []
            for a, e in runs(st, gl, math_fonts):
                atoms, why = structure(pm, st, gl, a, e, bold_names) if gl else ({}, None)
                parts = _comma_parts(st, a, e) if why else []
                if len(parts) > 1:
                    # one part can't be read: the others, each a formula of its own, still can
                    for pa, pe in parts:
                        p_atoms, p_why = structure(pm, st, gl, pa, pe, bold_names)
                        found.append((pa, pe, p_atoms, p_why))
                else:
                    found.append((a, e, atoms, why))
            plain_cell = isinstance(key, tuple) and (not getattr(doc.blocks[bi], "html_cells", False)
                                                     or getattr(doc.blocks[bi], "script_cells", False))
            placed = []                      # (start, end, key, reason) of this text's formulas
            for a, e, atoms, why in found:
                if plain_cell and not any(st.raw[i].isalpha() for i in range(a, e)):
                    continue                 # a table's numbers (−0.5) stay as its text
                t = latex(st, a, e, gl, bold_names, atoms or None)
                upright = not gl or not any(
                    g is not None and st.raw[i].isalpha() and (is_mathy(st.raw[i]) and not st.raw[i].isascii()
                                                                or re.search(r"Ital|CMMI|-It\b|Oblique", g.font or ""))
                    for i, g in zip(range(a, e), gl[a:e]))
                why_not = not_math(t, upright, chem_doc, page <= 1) if t else None
                if t and not why_not and upright:
                    # the letters the run stands next to, with no space between (C + H₃, HC + ≡ + CH, > + C=N)
                    a2, e2 = a, e
                    while a2 > 0 and (st.raw[a2 - 1].isascii() and (st.raw[a2 - 1].isalnum() or st.raw[a2 - 1] in "()[]>")):
                        a2 -= 1
                    while e2 < len(st.raw) and st.raw[e2].isascii() and (st.raw[e2].isalnum() or st.raw[e2] in "()[]"):
                        e2 += 1
                    if (a2, e2) != (a, e) and _chemistry(latex(st, a2, e2, gl, bold_names) or "", chem_doc):
                        why_not = "chemistry"
                if why_not:
                    if notes is not None:
                        notes.setdefault("not_math", {})[why_not] = notes.get("not_math", {}).get(why_not, 0) + 1
                    continue                 # chemistry, an ordinal, degrees, a mark: the page's text stays
                if t and why is None and _underlined_index(t):
                    why = "bar"              # a fraction's bar (Word's equations) taken for an underlined index
                if t and why is None and re.search(r"[+\-−×][=<>≤≥]_\{", t):
                    why = "stacked"          # a sign right before a relation: pieces of a fraction set in a row
                if t:
                    if notes is not None:
                        n = len(pages.get(page, []))
                        notes.setdefault("where", {})[(page, n)] = (bi, key, a, e)
                        placed.append((a, e, (page, n), why))
                        if why:
                            notes.setdefault("holds", {})[(page, n)] = why
                    pages.setdefault(page, []).append("$" + t + "$")
            if picture_reader and gl and notes is not None and key is None:
                # an equation set on lines of its own inside the paragraph: read whole, as one picture
                taken = set()
                for at in own_lines(pm, st, gl, placed):
                    wanted.append({"key": at["keys"][0], "group": at["keys"], "page": at["page"], "rect": at["rect"],
                                   "bars": bar_count(pm, at["page"], at["rect"]),
                                   "stream": st, "start": at["start"], "end": at["end"], "why": "lines",
                                   "at": (bi, key)})
                    taken.update(at["keys"])
                for a, e, k, why in placed:
                    at = picture_rect(pm, st, gl, a, e) if why in PICTURE_WHY and k not in taken else None
                    if at:
                        wanted.append({"key": k, "page": at[0], "rect": at[1], "stream": st,
                                       "bars": bar_count(pm, at[0], at[1]),
                                       "start": a, "end": e, "why": why})
    if pm and lined is None:
        pm.close()
    if wanted:
        by_key = {it["key"]: it for it in wanted}
        for k, t in (picture_reader(wanted) or {}).items():
            it = by_key.get(k)
            if not it or not t or "$" in t:
                continue
            if it.get("group"):
                # the whole equation takes the place of the formulas it was read as in pieces
                for other in it["group"]:
                    pages[other[0]][other[1]] = "$\\,$"
                    notes["holds"].pop(other, None)
                notes["where"][k] = (*it["at"], it["start"], it["end"])
                notes.setdefault("lines", []).append(k)
            elif k not in notes.get("holds", {}):
                continue
            pages[k[0]][k[1]] = "$" + t + "$"
            notes["holds"].pop(k, None)
            notes.setdefault("pictures", []).append(k)
    for page, eqs in read_displays(doc, src).items():
        pages.setdefault(page, []).extend(eqs)
    return {p: " ".join(v) for p, v in pages.items()}
