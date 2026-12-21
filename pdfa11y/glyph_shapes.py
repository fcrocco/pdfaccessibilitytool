"""Signs a PDF saved without saying what they are, recognized by their shape.

Macs before about 2010 (Quartz, from PowerPoint or Word) saved the signs of the old Symbol and MathType fonts
in cut-down copies of the font that number their glyphs 1, 2, 3 in the order they were first used, with no
names and no characters: the text reads "!", '"', "#" where the slide shows Δ, −, ∫. Each copy numbers its signs
afresh, so one copy's "!" is Δ and another's is ∫, and a table by font name can't help.

Each such glyph is drawn alone and compared with the signs of the standard Symbol font. A sign is named only
when one candidate matches clearly; otherwise the text stays as the PDF gives it. Where copies of the same font
give one code different signs, the glyph each copy would draw at that spot is compared with the page itself.
"""
from __future__ import annotations

import io
import re

# fonts whose glyphs may carry no meaning: the old Symbol font (not SymbolMT, whose copies keep their
# characters), and MathType's extra font (its letters are signs: "i" is a dot, "!" an arrow)
SHAPE_FONT = re.compile(r"^(?:Symbol|MT-Extra)$")
EXTRA_FONT = re.compile(r"^MT-Extra$")
CANDIDATES = ("Δ−∫→←↔⇒⇐⇔•⋅×±∓≤≥≠≈≡∼∝∞∂∇∑∏√∈∉⊂⊃∪∩∠⊥∴°′″"
              "αβγδεζηθικλμνξπρστυφχψωΓΘΛΞΠΣΦΨΩ()[]{}+=<>/|!")
SAME = {"∑": "Σ", "∏": "Π", "⋅": "•"}     # look-alikes that are one sign for this purpose
_SIZE = 32          # glyphs are compared as 32 x 32 pictures of their ink
_GOOD = 0.72        # share of ink in common needed to name a sign
_MARGIN = 0.10      # ... and by this much more than the next candidate
_FITS = 0.5         # on the page: share of a copy's glyph that the page shows inked at that spot

_DOC: dict = {}     # the document whose fonts were read (learn): {"key", "fonts": {base: [(Font, {code: sign})]}}
_REFS: dict = {}


def _ink(pix) -> "object | None":
    import numpy as np
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, 0] < 128
    ys, xs = np.nonzero(a)
    if not len(xs):
        return None
    return a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _square(a) -> tuple:
    """The ink stretched to a _SIZE x _SIZE picture, and its height/width (compared on its own)."""
    import numpy as np
    from PIL import Image
    h, w = a.shape
    im = Image.fromarray((255 * a).astype(np.uint8)).resize((_SIZE, _SIZE), Image.BILINEAR)
    return np.asarray(im) > 96, h / max(1, w)


class _Outline:
    """A glyph's contours from the font file itself (a renumbered copy's glyphs can't be drawn by character)."""

    def __init__(self, glyphset, name, upm):
        from fontTools.pens.basePen import BasePen
        contours: list = []

        class Pen(BasePen):
            def _moveTo(self, p):
                contours.append([p])

            def _lineTo(self, p):
                contours[-1].append(p)

            def _curveToOne(self, a, b, c):
                p0 = contours[-1][-1]
                for i in range(1, 9):
                    t = i / 8
                    contours[-1].append(tuple((1 - t) ** 3 * p0[k] + 3 * (1 - t) ** 2 * t * a[k]
                                              + 3 * (1 - t) * t * t * b[k] + t ** 3 * c[k] for k in (0, 1)))

            def _qCurveToOne(self, a, b):
                p0 = contours[-1][-1]
                for i in range(1, 7):
                    t = i / 6
                    contours[-1].append(tuple((1 - t) ** 2 * p0[k] + 2 * (1 - t) * t * a[k] + t * t * b[k]
                                              for k in (0, 1)))

            def _closePath(self):
                pass

        glyphset[name].draw(Pen(glyphset))
        self.contours = [c for c in contours if len(c) > 2]
        self.upm = upm

    def mask(self, scale, ox, oy, w, h):
        """The glyph's ink on a w x h grid: its origin at (ox, oy), scale pixels per font unit (y down)."""
        import numpy as np
        from PIL import Image, ImageDraw
        out = np.zeros((h, w), dtype=bool)
        for c in self.contours:
            im = Image.new("1", (w, h), 0)
            ImageDraw.Draw(im).polygon([(ox + x * scale, oy - y * scale) for x, y in c], fill=1)
            out ^= np.asarray(im, dtype=bool)          # holes (the inside of Δ) cancel out
        return out

    def picture(self):
        if not self.contours:
            return None
        xs = [x for c in self.contours for x, _ in c]
        ys = [y for c in self.contours for _, y in c]
        scale = 200 / max(1, max(xs) - min(xs), max(ys) - min(ys))
        w, h = int((max(xs) - min(xs)) * scale) + 4, int((max(ys) - min(ys)) * scale) + 4
        a = self.mask(scale, 2 - min(xs) * scale, 2 + max(ys) * scale, w, h)
        return _square(a) if a.any() else None


def _drawn(font, ch: str):
    """The glyph a font draws for one character, alone, as (picture, height/width), or None."""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    tw = pymupdf.TextWriter(page.rect)
    try:
        tw.append((50, 200), ch, font=font, fontsize=150)
    except Exception:                                   # noqa: BLE001  no glyph
        return None
    tw.write_text(page)
    a = _ink(page.get_pixmap(colorspace=pymupdf.csGRAY))
    return None if a is None else _square(a)


def _refs() -> dict:
    if not _REFS:
        import pymupdf
        sym = pymupdf.Font("symb")
        for ch in CANDIDATES:
            if sym.has_glyph(ord(ch)):
                r = _drawn(sym, ch)
                if r is not None:
                    _REFS[ch] = r
    return _REFS


def _score(a, b) -> float:
    (pa, ra), (pb, rb) = a, b
    if max(ra, rb) / max(1e-3, min(ra, rb)) > 1.8:          # a bar is no dot, a tall sign no flat one
        return 0.0
    pa, pb = _thick(pa), _thick(pb)          # thin strokes (an arrow's shaft) drawn a little bolder
    both, either = (pa & pb).sum(), (pa | pb).sum()
    return float(both) / max(1, either)


def _thick(a):
    import numpy as np
    out = a.copy()
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        out |= np.roll(np.roll(a, dy, 0), dx, 1)
    return out


def classify(g) -> str | None:
    """The sign a glyph's picture shows, when one candidate matches clearly."""
    if g is None:
        return None
    scores = sorted(((_score(g, r), c) for c, r in _refs().items()), reverse=True)
    best = scores[0][1] if scores else None
    rival = next((sc for sc, c in scores[1:] if SAME.get(c, c) != SAME.get(best, best)), 0.0)
    # arrows differ most between fonts (a vector's long thin shaft and small head): a lower bar, when the
    # glyph is a wide one and no other sign comes close
    need = 0.55 if best in "→←↔" and g[1] < 0.5 else _GOOD
    if not scores or scores[0][0] < need or scores[0][0] - rival < _MARGIN:
        return None
    return scores[0][1]


def _copy(buf: bytes) -> tuple[bool, dict]:
    """(whether the copy's glyphs have no names, {code: outline}) for a TrueType copy of a font."""
    from fontTools.ttLib import TTFont
    t = TTFont(io.BytesIO(buf))
    codes = {}
    for cm in t["cmap"].tables:
        codes.update(cm.cmap)
    names = [n for n in t.getGlyphOrder() if n != ".notdef"]
    bare = bool(names) and all(n.startswith(".notdef") or re.fullmatch(r"(?:glyph|g)\d+", n) for n in names)
    gs, upm = t.getGlyphSet(), t["head"].unitsPerEm
    return bare, {code: _Outline(gs, n, upm) for code, n in codes.items() if code != 32}


def learn(pdf) -> None:
    """Read this document's copies of the old Symbol and MathType fonts and name their glyphs by shape."""
    try:
        key = (pdf.name, len(pdf), pdf.xref_length())
    except Exception:                                   # noqa: BLE001
        key = ("",)
    if key[0] and _DOC.get("key") == key:
        return
    _DOC.clear()
    _DOC["key"] = key
    fonts: dict = {}
    seen: set = set()
    try:
        for page in pdf:
            for f in page.get_fonts(full=True):
                xref, ext, kind, base = f[0], f[1], f[2], (f[3] or "").split("+")[-1][:24]
                if xref in seen or not xref or not SHAPE_FONT.match(base):
                    continue
                seen.add(xref)
                if kind != "TrueType" or ext != "ttf":
                    continue
                buf = pdf.extract_font(xref)[3]
                if not buf:
                    continue
                bare, outlines = _copy(buf)
                signs = {}
                for code, o in outlines.items():
                    ch = chr(code)
                    if bare or EXTRA_FONT.match(base):
                        s = classify(o.picture())
                        if s == "→" and EXTRA_FONT.match(base):
                            s = "\u20d7"                # MathType's arrow over a letter: a vector
                        elif s == "•" and EXTRA_FONT.match(base):
                            s = "\u22c5"                # ... and its dot, the dot of a product
                        signs[ch] = (s, o)              # (None: not recognized, left as the PDF gives it)
                    else:
                        signs[ch] = (ch, o)             # a copy that keeps its characters
                fonts.setdefault(base, []).append(signs)
    except Exception:                                   # noqa: BLE001  without it the text stays as given
        fonts = {}
    _DOC["fonts"] = {b: v for b, v in fonts.items() if any(s != c for m in v for c, (s, _) in m.items() if s)}


def active() -> bool:
    return bool(_DOC.get("fonts"))


def name_by_shape(page, d: dict) -> dict:
    """The page's text with the signs of such fonts named (see above)."""
    fonts = _DOC.get("fonts")
    if not fonts:
        return d
    pix = None
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            for sp in l["spans"]:
                copies = fonts.get(sp["font"][:24])
                if not copies:
                    continue
                for c in sp.get("chars", []):
                    ch = c["c"]
                    had = [m[ch] for m in copies if ch in m]
                    signs = {s for s, _ in had}
                    if not had or signs == {ch}:
                        continue
                    if len(signs) == 1:
                        s = signs.pop()
                    else:
                        if pix is None:
                            pix = _PageInk(page)
                        s = pix.which(c, sp["size"], ch, had)
                    if s and s != ch:
                        c["c"] = s
    return _marks_onto_letters(d)


def _marks_onto_letters(d: dict) -> dict:
    """A vector's arrow (MathType draws it as a glyph of its own above the letter) goes right after the letter
    it is over, as a combining mark: "F" + arrow above -> "F⃗"."""
    marks = [(b, l, sp, c) for b in d.get("blocks", []) for l in b.get("lines", []) for sp in l["spans"]
             for c in sp.get("chars", []) if c["c"] == "\u20d7"]
    if not marks:
        return d
    letters = [(sp, c) for b in d.get("blocks", []) for l in b.get("lines", []) for sp in l["spans"]
               for c in sp.get("chars", []) if c["c"].isalpha()]
    moved = False
    for b, l, sp, m in marks:
        mx = (m["bbox"][0] + m["bbox"][2]) / 2
        size = sp.get("size", 10)
        under = [(abs((c["bbox"][0] + c["bbox"][2]) / 2 - mx), lsp, c) for lsp, c in letters
                 if c["bbox"][0] - 0.15 * size <= mx <= c["bbox"][2] + 0.15 * size
                 and 0 <= c["origin"][1] - m["origin"][1] <= 1.2 * size]
        if not under:
            continue
        _, lsp, letter = min(under, key=lambda t: t[0])
        sp["chars"].remove(m)
        i = lsp["chars"].index(letter)
        lsp["chars"].insert(i + 1, {**m, "bbox": (letter["bbox"][2], letter["bbox"][1], letter["bbox"][2],
                                                  letter["bbox"][3]), "origin": (letter["bbox"][2], letter["origin"][1])})
        moved = True
    if moved:
        for b in d.get("blocks", []):
            if b.get("type", 0) == 0:
                for l in b["lines"]:
                    l["spans"] = [sp for sp in l["spans"] if sp.get("chars")]
                b["lines"] = [l for l in b["lines"] if l["spans"]]
        d["blocks"] = [b for b in d["blocks"] if b.get("type", 0) != 0 or b["lines"]]
    return d


class _PageInk:
    """The page drawn once, to see which copy's glyph is printed at a spot."""
    ZOOM = 4

    def __init__(self, page):
        import pymupdf
        self.page = page
        self.pix = page.get_pixmap(matrix=pymupdf.Matrix(self.ZOOM, self.ZOOM), colorspace=pymupdf.csGRAY)

    def which(self, c, size, ch, had):
        import numpy as np
        Z = self.ZOOM
        W, H = self.pix.width, self.pix.height
        page_ink = np.frombuffer(self.pix.samples, dtype=np.uint8).reshape(H, W) < 160
        x0, y0, x1, y1 = c["bbox"]
        cx0, cy0 = max(0, int((x0 - size) * Z)), max(0, int((y0 - size) * Z))
        cx1, cy1 = min(W, int((x1 + size) * Z)), min(H, int((y1 + size) * Z))
        pi = page_ink[cy0:cy1, cx0:cx1]
        best = []
        for s, o in had:
            gi = o.mask(size * Z / o.upm, c["origin"][0] * Z - cx0, c["origin"][1] * Z - cy0, cx1 - cx0, cy1 - cy0)
            if gi.sum():
                best.append((float((gi & pi).sum()) / gi.sum(), s or ch))
        best.sort(reverse=True)
        if not best:
            return None
        rival = max((f for f, s in best if s != best[0][1]), default=0.0)
        # (drawn by hand here, the glyph sits a little off the page's own: half its ink on the page's is
        # plenty when every other copy's sign fits less than half as well)
        if best[0][0] >= _FITS and best[0][0] >= 1.8 * rival:
            return best[0][1]
        return None
