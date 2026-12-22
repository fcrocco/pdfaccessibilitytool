"""Where each character of a paragraph is printed on the page, and in which font.

The tool's text (a block's inline HTML) keeps the characters but not their place on the page. The formula steps
need the place for three things: the font tells a math letter from a letter of a word (a script P, an italic
"Ir" that is a product), the drawings around a formula tell what the characters alone can't (a root sign's bar,
an overline, a fraction bar), and a picture of the formula can be cut out for a model to read.

PageMap lines a block's characters up with the page's own (PyMuPDF), in order. A character that can't be lined
up has no entry: the formula steps then know nothing more about it than before.
"""
from __future__ import annotations
import re
import unicodedata
from dataclasses import dataclass

try:
    from cydifflib import SequenceMatcher
except ImportError:                                   # pragma: no cover
    from difflib import SequenceMatcher

from .math_reader import Stream, fold
from .symbols import MAPSTO_FONT, fix_text, font_named, named_sign


@dataclass
class Glyph:
    page: int               # 1-based
    x0: float
    y0: float
    x1: float
    y1: float
    oy: float               # baseline
    size: float
    font: str
    flags: int
    ch: str
    turned: bool = False    # set sideways on the page (a table turned to fit): its place is given along its line
    at: tuple = ()          # (for a sideways one) its box as the page has it

    @property
    def rect(self):
        return (self.x0, self.y0, self.x1, self.y1)


# fonts that only set mathematics (TeX's and the common journal ones): a letter in one of them is a math letter
# even when the text stores it as an ordinary A-Z
MATH_FONT_RE = re.compile(
    r"(?:^|[+\-_ ])(?:"
    r"CMMI|CMMIB|CMSY|CMBSY|CMEX|MSAM|MSBM|EUFM|EUFB|EUSM|EUSB|EURM|EURB|EUEX|RSFS|rsfs|BBM|bbm|BBOLD|bbold|DSROM|dsrom|"
    r"LCMSS|WASY|STMARY|stmary|ESINT|esint|CMBX?SY|"
    r"NewTXMI|ntxmi|NewTXBMI|ntxbmi|txmi|txsy|txex|txmia|txsya|txsyb|txsyc|ntxsy|ntxexx?|NewPXMI|npxmi|pxmi|pxsy|pxex|"
    r"zplmi|zptmcm7[mtyv]|zpplcm|rtxmi|rtxb?mi|RTXMI|rpxmi|rpsyr|"
    r"LMMath[A-Za-z]*|lmmi|lmsy|lmex|LatinModernMath|"
    r"MTMI|MTSY|MTEX|MT2MI|MT2SY|MT2BMI|MT2EX|MTMS|MathTime|"
    r"Mathematica[A-Za-z0-9]*|MathematicalPi[A-Za-z0-9\-]*|Lucida(?:New)?Math[A-Za-z\-]*|"
    r"STIXMath[A-Za-z\-]*|STIXTwoMath[A-Za-z\-]*|XITSMath[A-Za-z\-]*|CambriaMath|Cambria Math|AsanaMath|TeXGyre[A-Za-z]*Math|"
    r"Libertinus ?Math|LibertinusMath|FiraMath|GFSNeohellenicMath|"
    r"MnSymbol[A-Za-z0-9]*|fdsymbol|cmmi|cmsy|cmex|msbm|msam|eufm"
    r")", re.I)


def math_font(name: str) -> bool:
    return bool(MATH_FONT_RE.search(name or ""))


# a math extension font draws pieces, not letters: big signs (∑, ∫), tall brackets, root signs, wide hats and
# tildes. A PDF without a full character table stores them as stray letters (P for ∑, e for a wide tilde).
EXT_FONT_RE = re.compile(r"CMEX|LMMathExtension|lmex|txex|pxex|ntxex|MTEX|MT2EX|EUEX|esint|zptmcm7v|zplmr7v|rtxmx|"
                         r"MathematicalPi-?(?:Five|Six)|Mathematica[1-7]|#ext$|#wide$", re.I)
# a glyph of another font that its name in the font shows to be such a piece (symbols.NAMED) is marked with one
# of these: a wide hat or tilde, or any other piece
EXT_MARK, WIDE_MARK = "#ext", "#wide"


WIDE_ACCENTS = "ˆ˜"


def ext_font(name: str) -> bool:
    return bool(EXT_FONT_RE.search(name or ""))


def page_glyphs(page, number: int) -> list[Glyph]:
    out, slots = [], []
    for b in page.get_text("rawdict", flags=0)["blocks"]:
        for line in b.get("lines", []):
            # a line set sideways (a table turned to fit the page): each character's place is given in the
            # line's own direction, so raised and lowered parts read as they do in upright text
            cx, cy = line.get("dir", (1, 0))
            turned = abs(cx - 1) > 1e-3 or abs(cy) > 1e-3
            for sp in line["spans"]:
                skip = False              # TeX's \mapsto is two pieces: a short bar, then the arrow
                for k, c in enumerate(sp["chars"]):
                    if skip:
                        skip = False
                        continue
                    ch, font = c["c"], sp["font"]
                    if not ch.strip():
                        continue
                    x0, y0, x1, y1 = c["bbox"]
                    nxt = sp["chars"][k + 1] if k + 1 < len(sp["chars"]) else None
                    if MAPSTO_FONT.search(sp["font"]) and nxt and nxt["c"] == "\u2192" and \
                            (ch == "7" or (ch == "\ufffd" and x1 - x0 < 0.5)):
                        ch, skip, x1 = "\u21a6", True, nxt["bbox"][2]
                    elif ch == "\ufffd" and not ext_font(font) and font_named(font):
                        # no character is given for it: its glyph's name may tell (found by its place on the page)
                        slots.append((len(out), round(x0, 1), round(c["origin"][1], 1)))
                    else:
                        fixed = fix_text(sp["font"], ch) or ch
                        if fixed != ch and fixed in WIDE_ACCENTS and ext_font(font):
                            pass                  # stays the stray character until its place is checked (below)
                        elif fixed != ch and fixed in WIDE_ACCENTS and named_sign(font, ch):
                            ch, font = fixed, font + WIDE_MARK
                        else:
                            ch = fixed
                    if turned:
                        us = [x * cx + y * cy for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
                        vs = [y * cx - x * cy for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
                        ox, oy_ = c["origin"]
                        out.append(Glyph(number, min(us), min(vs), max(us), max(vs), oy_ * cx - ox * cy, sp["size"],
                                         font, sp["flags"], ch, True, (x0, y0, x1, y1)))
                        continue
                    out.append(Glyph(number, x0, y0, x1, y1, c["origin"][1], sp["size"], font, sp["flags"], ch))
    if slots:
        # the same page once more, with each such glyph's slot in place of the missing character
        import pymupdf
        at = {}
        for b in page.get_text("rawdict", flags=pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE)["blocks"]:
            for line in b.get("lines", []):
                for sp in line["spans"]:
                    for c in sp["chars"]:
                        at[(round(c["bbox"][0], 1), round(c["origin"][1], 1), sp["font"])] = c["c"]
        for i, px, py in slots:
            g = out[i]
            sign = named_sign(g.font, at.get((px, py, g.font), ""))
            if sign and sign.isalnum():
                g.ch = sign                       # a letter, like any other of its font
            elif sign and sign in WIDE_ACCENTS:
                # a wide hat or tilde can span several characters: it is the text's accent only where its place
                # shows it sits over one character alone (PageMap.glyphs)
                g.ch, g.font = sign, g.font + WIDE_MARK
            elif sign or g.x1 - g.x0 >= 0.5:
                # (a printed piece the text doesn't hold; a glyph with no width, such as the bar of ↦, prints
                # nothing of its own)
                g.ch, g.font = sign or g.ch, g.font + EXT_MARK
    return out


def _key(ch: str) -> str:
    """One comparison character per printed one (ligatures and look-alikes folded the same on both sides)."""
    t = unicodedata.normalize("NFKC", ch)
    return "".join(fold(c) for c in t) or ch


class PageMap:
    """The page's characters for the blocks of a document: PageMap(pdf path).glyphs(block, html) gives, for each
    character of Stream(html), its Glyph or None."""

    def __init__(self, src: str):
        import pymupdf
        self.pdf = pymupdf.open(src)
        from . import symbols
        symbols.learn(self.pdf)
        self._pages: dict = {}
        self._drawings: dict = {}
        self._bars: dict = {}
        self._special: dict = {}

    def close(self):
        self.pdf.close()

    def page(self, n: int) -> list[Glyph]:
        if n not in self._pages:
            self._pages[n] = page_glyphs(self.pdf[n - 1], n) if 1 <= n <= len(self.pdf) else []
        return self._pages[n]

    def drawings(self, n: int) -> list[tuple]:
        """Thin drawn lines of a page as (x0, y0, x1, y1), horizontal ones first: root bars, overlines,
        fraction bars (filled thin rectangles count)."""
        if n not in self._drawings:
            out = []
            if 1 <= n <= len(self.pdf):
                for d in self.pdf[n - 1].get_drawings():
                    r = d.get("rect")
                    if r is None:
                        continue
                    for it in d.get("items", []):
                        if it[0] == "l":
                            p, q = it[1], it[2]
                            out.append((min(p.x, q.x), min(p.y, q.y), max(p.x, q.x), max(p.y, q.y)))
                        elif it[0] in ("re", "qu"):
                            rr = it[1].rect if it[0] == "qu" else it[1]
                            out.append((rr.x0, rr.y0, rr.x1, rr.y1))
                        else:
                            out.append((r.x0, r.y0, r.x1, r.y1))
            self._drawings[n] = out
        return self._drawings[n]

    def special(self, n: int) -> list[Glyph]:
        """The page's root signs and extension-font pieces (big signs, tall brackets, wide accents)."""
        if n not in self._special:
            self._special[n] = [g for g in self.page(n) if g.ch in "√∛∜" or ext_font(g.font)]
        return self._special[n]

    def bars(self, n: int, y0: float, y1: float) -> list[tuple]:
        """The thin horizontal lines of a page between heights y0 and y1 (root bars, overlines, underlines,
        fraction bars): (x0, y0, x1, y1), kept sorted by height so each formula looks at its own few."""
        import bisect
        if n not in self._bars:
            lines = sorted((d for d in self.drawings(n) if d[3] - d[1] <= 1.5 and d[2] - d[0] >= 1.5),
                           key=lambda d: (d[1] + d[3]) / 2)
            self._bars[n] = (lines, [(d[1] + d[3]) / 2 for d in lines])
        lines, ys = self._bars[n]
        return lines[bisect.bisect_left(ys, y0):bisect.bisect_right(ys, y1)]

    def glyphs(self, block, streams: list[Stream]) -> list[list]:
        """For each stream (a block's html, or its list items or cells in order): a list with one Glyph or None
        per character."""
        seq_a, owner = [], []
        for si, st in enumerate(streams):
            for i, raw in enumerate(st.raw):
                if raw == "\x00":
                    continue
                seq_a.append(st.chars[i])
                owner.append((si, i))
        res = [[None] * len(st.chars) for st in streams]
        if not seq_a:
            return res
        page = getattr(block, "page", 0) or 0
        rect = getattr(block, "rect", None)
        cands = self.page(page)
        if rect is not None:
            x0, y0, x1, y1 = rect[0] - 3, rect[1] - 3, rect[2] + 3, rect[3] + 3
            inside = [g for g in cands if x0 <= (g.x0 + g.x1) / 2 <= x1 and y0 <= (g.y0 + g.y1) / 2 <= y1]
            if len(inside) >= 0.5 * len(seq_a):
                cands = inside
        # inside the block's own box a short agreement is enough to go by; on a whole page it isn't
        boxed = rect is not None and len(cands) <= 1.5 * len(seq_a) + 12
        got = self._match(seq_a, cands, boxed=boxed)
        # the rest of a paragraph that runs on (the next column or page): its longest stretch still without a
        # place, lined up with what is left of this page and with the next one; the better fit is taken, and only
        # when most of the stretch falls into place
        for _ in range(2):
            run, best = [], []
            for k in [k for k in range(len(seq_a)) if k not in got] + [None]:
                if run and (k is None or k != run[-1] + 1):
                    best = run if len(run) > len(best) else best
                    run = []
                if k is not None:
                    run.append(k)
            if len(best) < 12:
                break
            used = {id(g) for g in got.values()}
            tries = []
            for extra in (page, page + 1):
                pool = [g for g in self.page(extra) if id(g) not in used]
                m = self._match([seq_a[k] for k in best], pool, small_ok=False) if pool else {}
                tries.append(m)
            m = max(tries, key=len)
            if len(m) < 0.6 * len(best):
                break
            for k, g in m.items():
                got[best[k]] = g
        self._by_place(seq_a, got)
        for k, g in got.items():
            si, i = owner[k]
            res[si][i] = g
            # a wide hat or tilde of an extension font, which the page stores under no character of its own: it is
            # the accent the text has there when it sits over the next character alone
            raw = streams[si].raw[i]
            if raw in WIDE_ACCENTS and ext_font(g.font) and (g.ch != raw or g.font.endswith(WIDE_MARK)):
                base, after = got.get(k + 1), got.get(k + 2)
                # (the glyph's own box is wider than a narrow letter; what tells a wide accent is a second
                # character of the same row under it)
                second = after is not None and after.page == g.page and abs(after.oy - base.oy) < 0.5 \
                    and after.size >= 0.9 * base.size and g.x0 <= (after.x0 + after.x1) / 2 <= g.x1 \
                    if base is not None else False
                if base is not None and base.page == g.page and base.x0 - 1 <= (g.x0 + g.x1) / 2 <= base.x1 + 1 \
                        and g.x1 - g.x0 <= 2 * (base.x1 - base.x0) + 1 and not second \
                        and abs(g.oy - base.oy) <= base.size:
                    g.ch = raw
                else:
                    g.ch = "\ufffd"          # over more than one character (or not placed): not that accent
        return res

    def _by_place(self, seq_a, got: dict) -> None:
        """Characters the page stores under another code (a symbol font's "b" for β, "@" for =): a few characters
        with no place between two that have one on the same text line take the unused glyphs standing between
        those two, when there are exactly as many."""
        used = {id(g) for g in got.values()}
        k = 0
        while k < len(seq_a):
            if k in got:
                k += 1
                continue
            e = k
            while e < len(seq_a) and e not in got:
                e += 1
            p, q = got.get(k - 1), got.get(e)
            if p is not None and q is not None and e - k <= 4 and p.page == q.page:
                size = max(p.size, q.size)
                if abs(p.oy - q.oy) <= 0.6 * size and q.x0 >= p.x1 - 0.5 and q.x0 - p.x1 <= (e - k) * 1.5 * size + size:
                    pool = [g for g in self.page(p.page) if id(g) not in used and not g.ch.isspace()
                            and p.x1 - 0.5 <= (g.x0 + g.x1) / 2 <= q.x0 + 0.5
                            and abs(g.oy - p.oy) <= (3 if ext_font(g.font) else 0.8) * size]   # a big sign hangs low
                    if len(pool) == e - k:
                        for j, g in enumerate(sorted(pool, key=lambda g: g.x0)):
                            got[k + j] = g
                            used.add(id(g))
            if k not in got and e - k <= 4:
                # at the start or the end of a text line: the unused glyphs standing right before the next
                # character with a place, or right after the last one, in an unbroken row
                for ref, side in ((q, -1), (p, 1)):
                    if ref is None:
                        continue
                    row = sorted((g for g in self.page(ref.page) if id(g) not in used and not g.ch.isspace()
                                  and abs(g.oy - ref.oy) <= 0.8 * ref.size
                                  and (g.x1 <= ref.x0 + 0.5 if side < 0 else g.x0 >= ref.x1 - 0.5)),
                                 key=lambda g: -g.x0 if side < 0 else g.x0)
                    chain, edge = [], ref
                    for g in row:
                        if (edge.x0 - g.x1 if side < 0 else g.x0 - edge.x1) > 1.2 * max(g.size, ref.size):
                            break
                        chain.append(g)
                        edge = g
                    if len(chain) == e - k:
                        for j, g in enumerate(sorted(chain, key=lambda g: g.x0)):
                            got[k + j] = g
                            used.add(id(g))
                        break
            k = e

    @staticmethod
    def _match(seq_a, cands, small_ok=True, boxed=False) -> dict:
        """Line the characters up with the candidate glyphs: {index in seq_a: glyph}. Long stretches that agree
        are trusted. Between two of them, the page often stores the same characters in another order (a raised
        2 after the lowered index the text has first): there each character takes the nearest unused one of its
        kind, close by on the page."""
        seq_b, back = [], []
        for g in cands:
            for f in _key(g.ch):
                seq_b.append(f)
                back.append(g)
        got = {}
        if seq_b:
            sm = SequenceMatcher(None, seq_a, seq_b, autojunk=False)
            blocks = [m for m in sm.get_matching_blocks() if m[2]]
            anchors = [m for m in blocks if m[2] >= (3 if boxed else 5)]
            if small_ok and len(seq_a) <= 12 and len(seq_b) <= 3 * len(seq_a) + 12:
                anchors = blocks
            used = set()
            for a, b, n in anchors:
                for k in range(n):
                    got[a + k] = b + k
                    used.add(b + k)
            # the stretches between anchors
            edges = [(-1, -1)] + [(a + n - 1, b + n - 1) for a, b, n in anchors]
            starts = [(a, b) for a, b, n in anchors] + [(len(seq_a), len(seq_b))]
            where = {}
            for k, c in enumerate(seq_b):
                where.setdefault(c, []).append(k)
            for (ea, eb), (sa, sb) in zip(edges, starts):
                gap = [k for k in range(ea + 1, sa) if k not in got]
                if not gap:
                    continue
                slack = 2 * len(gap) + 8
                lo, hi = (eb + 1 - 8 if anchors else 0), (sb + 8 if anchors else len(seq_b))
                if not anchors and len(seq_a) > 12 and not boxed:
                    continue
                if ea < 0 and anchors:
                    lo = max(lo, sb - (sa - ea) - slack)
                if sa >= len(seq_a) and anchors:
                    hi = min(hi, eb + 1 + (sa - ea) + slack)
                last = eb

                def near(g, r):
                    """On the same or the neighbouring text line, a few characters apart at most."""
                    size = max(g.size, r.size)
                    return (g.page == r.page and abs(g.oy - r.oy) <= 1.3 * size
                            and g.x0 - r.x1 <= 8 * size and r.x0 - g.x1 <= 8 * size)
                refs = [back[x] for x in (sb if sb < len(seq_b) else None, eb if eb >= 0 else None) if x is not None]
                for k in gap:
                    best = None
                    if got.get(k - 1) is not None:
                        refs.append(back[got[k - 1]])
                    for q in where.get(seq_a[k], ()):
                        if lo <= q < hi and q not in used and (not refs or any(near(back[q], r) for r in refs)) and \
                                (best is None or abs(q - last - 1) < abs(best - last - 1)):
                            best = q
                    if best is not None:
                        got[k] = best
                        used.add(best)
                        last = best
        return {k: back[q] for k, q in got.items()}
