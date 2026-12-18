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
    return os.environ.get("MATH_RULES", "1").strip() not in ("0", "false", "no", "off")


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
    if unicodedata.category(raw) in ("Cc", "Cf"):
        return ""                       # control codes from a math font's drawn pieces: not characters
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
            items.append((tok, list(st.level[i]), False))
            continue
        word = raw.isascii() and raw.isalpha() and not st.styled[i]
        if (word and items and items[-1][2] and items[-1][1] == list(st.level[i]) and not st.space_before[i]):
            # upright letters printed together are one name (log, Diam, Rm), not a product of variables
            items[-1] = (items[-1][0] + tok, items[-1][1], True)
            continue
        if st.space_before[i] and items and tok[0].isalpha() and items[-1][0][-1:].isalpha():
            tok = " " + tok
        items.append((tok, list(st.level[i]), word))
    items = [(("\\mathrm{%s}" % t) if w and len(t) > 1 else t, lv) for t, lv, w in items]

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
    chars = []
    for b in page.get_text("rawdict", clip=R)["blocks"]:
        for L in b.get("lines", []):
            for sp in L["spans"]:
                for c in sp["chars"]:
                    cb = pymupdf.Rect(c["bbox"])
                    mid = ((cb.x0 + cb.x1) / 2, (cb.y0 + cb.y1) / 2)
                    if c["c"].strip() and R.contains(pymupdf.Point(*mid)):
                        chars.append((cb.x0, cb.x1, c["origin"][1], sp["size"], c["c"], bool(sp["flags"] & 2)))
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
                small = a[3] < 0.85 * main and b[3] < 0.85 * main
                if not small or (a[4].isdigit() and b[4].isdigit()):
                    return None
    for m in marks:                                       # an accent goes just before the letter under it
        mid = (m[0] + m[1]) / 2
        k = min(range(len(chars)), key=lambda j: abs((chars[j][0] + chars[j][1]) / 2 - mid))
        chars.insert(k, m)
    out, cur, last_x1 = [], None, None
    for x0, x1, oy, size, ch, italic in chars:
        if ch in ACCENT_CMD and ch not in "^~":
            out.append(ch)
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


def read(doc, src: str | None = None) -> dict:
    """{page: markdown with $...$ formulas}, in the same reading order the page check uses, plus the one-line
    display equations ($$...$$) when the PDF is given."""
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
    for page, eqs in read_displays(doc, src).items():
        pages.setdefault(page, []).extend(eqs)
    return {p: " ".join(v) for p, v in pages.items()}
