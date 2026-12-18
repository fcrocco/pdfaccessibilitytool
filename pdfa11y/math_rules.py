"""Formulas rebuilt from the PDF's own letters, with no AI model (a reading like Marker's or arXiv's).

A typed PDF already holds every character of a formula, with its font, size, and position: the tool's text
already marks math letters (𝑓, 𝜔), raised and lowered characters (<sup>, <sub>), and math signs. This step finds
the runs of math in each paragraph and writes them as LaTeX: x<sub>1</sub> becomes x_{1}, CP<sup>n+1</sup> becomes
CP^{n+1}. The result goes through the same page check as any other reading, so nothing is placed that the page
doesn't print.

What it can't rebuild (left to a model, or left as styled text): fractions and roots drawn with lines, big
operators with limits above and below, matrices, and formulas split over several lines.

Turned on with MATH_RULES=1 (a test switch for now).
"""
from __future__ import annotations
import os
import unicodedata

from .math_reader import Stream, is_mathy

# signs that make a run math even without a math font
OPERATORS = set("=+<>|∗*′·×÷\\±∓∈∉⊂⊃⊆⊇∩∪≠≈≡≤≥≪≫→←↔⇒⇔↦∞∂∇∑∏∫∧∨¬∀∃∅∼≃≅⊕⊗†‖−⋅∘√")
# punctuation that may sit inside a formula, but not at its edges (unless it is a balanced bracket)
INNER = set(",.;:()[]{}/!")
OPEN, CLOSE = "([{", ")]}"
ACCENT_CMD = {"˜": "tilde", "~": "tilde", "¯": "bar", "‾": "bar", "ˆ": "hat", "^": "hat", "˙": "dot", "¨": "ddot",
              "ˇ": "check", "̃": "tilde", "̄": "bar", "̂": "hat", "̇": "dot"}
SPECIAL = {"{": r"\{", "}": r"\}", "#": r"\#", "$": r"\$", "%": r"\%", "&": r"\&", "_": r"\_", "\\": r"\backslash "}


def enabled() -> bool:
    return os.environ.get("MATH_RULES", "0").strip() == "1"


def _kind(st: Stream, i: int) -> str:
    """M math sign or math letter, D digit, P punctuation, L plain letter, E styled (italic) plain letter,
    X placed formula or anything else."""
    raw, ch = st.raw[i], st.chars[i]
    if raw == "\x00":
        return "X"
    if st.level[i]:
        return "M"
    if raw in ACCENT_CMD and raw not in "^~":
        return "M"
    if is_mathy(raw) or raw in OPERATORS or ch in OPERATORS:
        return "M"
    if ch.isdigit():
        return "D"
    if raw in INNER or ch in INNER:
        return "P"
    if ch.isalpha():
        return "E" if st.mathy[i] else "L"
    return "X"


def runs(st: Stream) -> list[tuple[int, int]]:
    """(start, end) character ranges of the stream that look like formulas."""
    n = len(st.chars)
    kinds = [_kind(st, i) for i in range(n)]
    # a word: characters with no space between them. Plain or italic letters of 2+ in a row with no math
    # letter among them are an ordinary word (text), which ends a formula.
    text = [False] * n
    i = 0
    while i < n:
        if kinds[i] in "LE":
            j = i
            while j < n and kinds[j] in "LE" and (j == i or not st.space_before[j]):
                j += 1
            if j - i >= 2:
                # a short word with raised or lowered characters right after it is math ("CP" in CPⁿ⁺¹)
                touch = j < n and not st.space_before[j] and st.level[j] and j - i <= 4
                if not touch:
                    for k in range(i, j):
                        text[k] = True
            elif kinds[i] == "L":
                # a lone plain letter is math only when it touches math (no space): "x" in "2x"
                left = i > 0 and not st.space_before[i] and kinds[i - 1] in "MD"
                right = i + 1 < n and not st.space_before[i + 1] and kinds[i + 1] in "M"
                if not (left or right):
                    text[i] = True
            i = j
        else:
            i += 1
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
        # widen left over digits/brackets that touch the start ("2" in "2𝜋")
        while a > 0 and not text[a - 1] and kinds[a - 1] in "DP" and not st.space_before[a] and st.chars[a - 1] not in ",.;:":
            a -= 1
        a, b = _trim(st, a, b)
        if b > a and any(kinds[k] in "ME" for k in range(a, b)):
            out.append((a, b))
        i = max(j, i + 1)
    return out


def _trim(st: Stream, a: int, b: int) -> tuple[int, int]:
    """Drop edge punctuation, and brackets that don't close inside the run."""
    while True:
        changed = False
        while a < b and st.chars[a] in ",.;:!/" or (a < b and st.chars[a] in CLOSE):
            a += 1
            changed = True
        while b > a and (st.chars[b - 1] in ",.;:!/" or st.chars[b - 1] in OPEN and not st.level[b - 1]):
            b -= 1
            changed = True
        seg = st.chars[a:b]
        for o, c in zip(OPEN, CLOSE):
            if b > a and seg[-1] == c and seg.count(o) < seg.count(c):
                b -= 1
                changed = True
                break
            if b > a and seg[0] == o and seg.count(o) > seg.count(c):
                a += 1
                changed = True
                break
        if not changed:
            return a, b


def _token(raw: str) -> str:
    if raw in SPECIAL:
        return r"\setminus " if raw == "\\" else SPECIAL[raw]
    t = unicodedata.normalize("NFKC", raw)
    if t == "−":
        return "-"
    return "".join(SPECIAL.get(c, c) for c in t if not c.isspace())


def latex(st: Stream, a: int, b: int) -> str:
    """The run's characters as LaTeX, with raised and lowered characters as ^{...} and _{...}."""
    items = []                          # (latex token, levels)
    accent = None
    for i in range(a, b):
        raw = st.raw[i]
        if raw in ACCENT_CMD and (raw not in "^~" or (i + 1 < b and st.chars[i + 1].isalpha())):
            accent = ACCENT_CMD[raw]
            continue
        tok = _token(raw)
        if not tok:
            continue
        if accent:
            tok = "\\%s{%s}" % (accent, tok)
            accent = None
        if st.space_before[i] and items and tok[0].isalpha() and items[-1][0][-1:].isalpha():
            tok = " " + tok
        items.append((tok, list(st.level[i])))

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

    return build(items, 0).strip()


def read(doc) -> dict:
    """{page: markdown with $...$ formulas}, in the same reading order the page check uses."""
    pages: dict = {}
    for b in doc.blocks:
        fields = []
        if b.kind in ("para", "heading") and b.html:
            fields = [b.html]
        elif b.kind == "list" and b.items:
            fields = [it for it in b.items if isinstance(it, str)]
        elif b.kind == "table" and getattr(b, "rows", None) and getattr(b, "html_cells", False):
            fields = [c for row in b.rows for c in (row or []) if isinstance(c, str) and c.strip()]
        page = getattr(b, "page", 0) or 0
        for h in fields:
            st = Stream(h)
            for a, e in runs(st):
                t = latex(st, a, e)
                if t:
                    pages.setdefault(page, []).append("$" + t + "$")
    return {p: " ".join(v) for p, v in pages.items()}
