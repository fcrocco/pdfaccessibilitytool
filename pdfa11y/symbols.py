"""Repair text from symbol/math fonts whose glyphs map to the wrong Unicode characters.

Publisher math fonts (e.g. Elsevier's Adv* / MathematicalPi families, older TeX CMSY/MSAM without
ToUnicode) often encode '(' as 'ð', '=' as '¼', '∑' as 'X', 'β' as 'b'. Screen readers then read
nonsense ("d eth i semicolon j thorn"). Each table below was verified by rendering the glyphs.
Unknown symbol fonts are flagged for review instead of guessed.
"""
from __future__ import annotations
import re

# font-name substring -> {extracted char: correct char}
FONT_MAPS = {
    "AdvP4C4E74": {"ð": "(", "Þ": ")", "¼": "=", "\x02": "−", "2": "∈", "0": "′", "\x03": "°",
                   "\x04": "~", "\x05": "×", "\x06": "±", "\x07": "", "þ": "+"},
    "AdvP4C4E51": {";": ",", ":": "."},
    "AdvP4C4E46": {"X": "∑"},
    "AdvPSMP10": {"b": "β", "h": "θ"},
    "AdvPSSPS-AS": {"@": "=", "A": "–"},
    "AdvPSSym": {"\x01": "©", "\x03": "°"},
    "AdvCORRESAST": {"⇑": "*"},
    "CMEX": {'\x00': '(', '\x01': ')', '\x02': '[', '\x03': ']', '\x04': '⌊', '\x05': '⌋', '\x06': '⌈', '\x07': '⌉', '\x08': '{', '\t': '}', '\n': '⟨', '\x0b': '⟩', '\x0c': '|', '\r': '‖', '\x0e': '/', '\x0f': '\\', '\x10': '(', '\x11': ')', '\x12': '(', '\x13': ')', '\x14': '[', '\x15': ']', '\x16': '⌊', '\x17': '⌋', '\x18': '⌈', '\x19': '⌉', '\x1a': '{', '\x1b': '}', '\x1c': '⟨', '\x1d': '⟩', '\x1e': '/', '\x1f': '\\', ' ': '(', '!': ')', '"': '[', '#': ']', '$': '⌊', '%': '⌋', '&': '⌈', "'": '⌉', '(': '{', ')': '}', '*': '⟨', '+': '⟩', ',': '/', '-': '\\', '.': '/', '/': '\\', '0': '⎛', '1': '⎞', '2': '⎡', '3': '⎤', '4': '⎣', '5': '⎦', '6': '⎢', '7': '⎥', '8': '⎧', '9': '⎫', ':': '⎩', ';': '⎭', '<': '⎨', '=': '⎬', '>': '⎪', '?': '⏐', '@': '⎝', 'A': '⎠', 'B': '⎜', 'C': '⎟', 'D': '⟨', 'E': '⟩', 'F': '⨆', 'G': '⨆', 'H': '∮', 'I': '∮', 'J': '⨀', 'K': '⨀', 'L': '⨁', 'M': '⨁', 'N': '⨂', 'O': '⨂', 'P': '∑', 'Q': '∏', 'R': '∫', 'S': '⋃', 'T': '⋂', 'U': '⨄', 'V': '⋀', 'W': '⋁', 'X': '∑', 'Y': '∏', 'Z': '∫', '[': '⋃', '\\': '⋂', ']': '⨄', '^': '⋀', '_': '⋁', '`': '∐', 'a': '∐', 'b': 'ˆ', 'c': 'ˆ', 'd': 'ˆ', 'e': '˜', 'f': '˜', 'g': '˜', 'h': '[', 'i': ']', 'j': '⌊', 'k': '⌋', 'l': '⌈', 'm': '⌉', 'n': '{', 'o': '}', 'p': '√', 'q': '√', 'r': '√', 's': '√', 't': '√', 'w': '‖', 'x': '↑', 'y': '↓', '~': '⇑', '\x7f': '⇓'},
}

# Computer Modern's extension font with no character table stores each piece under its slot's letter, digit, or
# control code (P for a sum sign, e for a wide tilde). Those can't be real text in this font, so they are safe to
# repair. A slot that reads as ordinary punctuation is left alone: a copy of the font that does carry a
# character table gives a real "(" or "[" there.
OMX_ALL = {k: v for k, v in FONT_MAPS["CMEX"].items() if k != " "}     # (a space may be a real space between pieces)
FONT_MAPS["CMEX"] = {k: v for k, v in FONT_MAPS["CMEX"].items() if k.isalnum() or ord(k) < 32 or ord(k) == 127}

# The same slots under other names: Latin Modern's extension font (most of today's TeX papers), the TX/PX
# extension fonts (Times- and Palatino-style papers), and a lower-case "cmex10". Each was checked by drawing the
# glyphs. The TX fonts' "...exa" companion has other slots and is left alone.
OMX_FONT = re.compile(r"cmex|LMMathExtension|lmex|(?:n?tx|px)ex(?!a)", re.I)
# Extension fonts of the document being read that are proven to keep TeX's own slots with no character table:
# a piece is stored under a letter or digit (Z for an integral sign), and the slots in use have gaps between
# them. (Some PDF makers renumber a font's glyphs 1, 2, 3, ... in order of use: there slot 8 can be a sum sign,
# not a brace, so such a font is never repaired from the table.) In a proven font the punctuation slots are
# pieces too ("!" is a tall closing parenthesis, "(" a tall opening brace). Set by learn() each time a document
# is opened; without it only the fonts named CMEX get the careful repair, as before.
RAW_OMX: set = set()


def learn(pdf) -> None:
    """Note which extension fonts of this document (an open pymupdf document) keep TeX's slots."""
    try:
        key = (pdf.name, len(pdf), pdf.xref_length())
    except Exception:                                   # noqa: BLE001  not a file on disk: nothing to remember
        key = ("",)
    if key[0] and _LEARNT.get("key") == key:            # the same document again (several steps each open it):
        RAW_OMX.clear(); RAW_OMX.update(_LEARNT["omx"])  # what was learnt holds, no second pass over its pages
        NAMED.clear(); NAMED.update(_LEARNT["named"])
        return
    _LEARNT.clear()
    _learn(pdf)
    _LEARNT.update(key=key, omx=set(RAW_OMX), named=dict(NAMED))


_LEARNT: dict = {}


def _learn(pdf) -> None:
    RAW_OMX.clear()
    try:
        _learn_names(pdf)
    except Exception:                                   # noqa: BLE001  without it the tables below still work
        NAMED.clear()
    slots: dict = {}
    try:
        for page in pdf:
            if not any(OMX_FONT.search(f[3] or "") for f in page.get_fonts()):
                continue
            for b in page.get_text("rawdict")["blocks"]:
                for l in b.get("lines", []):
                    for sp in l["spans"]:
                        base = sp["font"].split("+")[-1]
                        if OMX_FONT.search(base):
                            slots.setdefault(base, set()).update(ord(c["c"]) for c in sp["chars"] if c["c"] != " ")
    except Exception:                                   # noqa: BLE001  without it the careful repair still runs
        return
    for base, used in slots.items():
        low = {c for c in used if c < 128}
        if 31 in low and 33 in low:
            low.add(32)                                 # (spaces were left out above)
        low = sorted(low)
        gaps = any(b - a > 1 for a, b in zip(low, low[1:]))
        if gaps and any(chr(c).isalnum() for c in low):
            RAW_OMX.add(base)


# ---------------------------------------------------------------- signs by their names in the font itself
# A Type 1 font inside a PDF names each of its glyphs ("summationdisplay", "parenleftBig", "integraldisplaydouble").
# Where the PDF gives no character for a glyph, its text is the glyph's slot (X for a big sum sign), whatever the
# font is called: Fourier, Kp, MathDesign, MathTime, Euler. The name says what it is. NAMED holds, for the document
# being read, {font: {the character the PDF gives: the sign the glyph's name says}}; set by learn().
NAMED: dict = {}

GLYPH_STEMS = {
    "parenleft": "(", "parenright": ")", "bracketleft": "[", "bracketright": "]", "braceleft": "{",
    "braceright": "}", "angbracketleft": "\u27e8", "angbracketright": "\u27e9", "angleleft": "\u27e8",
    "angleright": "\u27e9", "floorleft": "\u230a", "floorright": "\u230b", "ceilingleft": "\u2308",
    "ceilingright": "\u2309", "slash": "/", "backslash": "\\", "vextendsingle": "|", "vextenddouble": "\u2016",
    "barex": "|", "bardblex": "\u2016",
    "parenlefttp": "\u239b", "parenleftbt": "\u239d", "parenleftex": "\u239c", "parenrighttp": "\u239e",
    "parenrightbt": "\u23a0", "parenrightex": "\u239f", "bracketlefttp": "\u23a1", "bracketleftbt": "\u23a3",
    "bracketleftex": "\u23a2", "bracketrighttp": "\u23a4", "bracketrightbt": "\u23a6", "bracketrightex": "\u23a5",
    "bracelefttp": "\u23a7", "braceleftbt": "\u23a9", "braceleftmid": "\u23a8", "bracerighttp": "\u23ab",
    "bracerightbt": "\u23ad", "bracerightmid": "\u23ac", "braceex": "\u23aa",
    "summation": "\u2211", "product": "\u220f", "coproduct": "\u2210", "integral": "\u222b",
    "contintegral": "\u222e", "union": "\u22c3", "intersection": "\u22c2", "unionmulti": "\u2a04",
    "logicaland": "\u22c0", "logicalor": "\u22c1", "circledot": "\u2a00", "circleplus": "\u2a01",
    "circlemultiply": "\u2a02", "unionsq": "\u2a06",
    "integraldisplaydouble": "\u222c", "integraltextdouble": "\u222c", "iinteg": "\u222c",
    "integraldisplaytriple": "\u222d", "integraltexttriple": "\u222d", "iiinteg": "\u222d",
    "hatwide": "\u02c6", "hatwider": "\u02c6", "hatwidest": "\u02c6", "hatmorewidest": "\u02c6",
    "tildewide": "\u02dc", "tildewider": "\u02dc", "tildewidest": "\u02dc", "tildemorewidest": "\u02dc",
    "radical": "\u221a", "radicalbt": "\u221a", "radicalvertex": "\u221a", "radicaltp": "\u221a",
    "radicallow": "\u221a",
    "arrowvertex": "\u23d0", "arrowtp": "\u2191", "arrowbt": "\u2193", "arrowdblvertex": "\u2016",
    "arrowvertexdbl": "\u2016", "arrowdbltp": "\u21d1", "arrowdblbt": "\u21d3",
    # the four tips of a horizontal brace (over- and underbraces are built from them)
    "bracehtipdownleft": "\u23de", "bracehtipdownright": "\u23de", "bracehtipupleft": "\u23de",
    "bracehtipupright": "\u23de",
    "greatermuch": "\u226b", "lessmuch": "\u226a", "similarequal": "\u2243", "simequal": "\u2243",
    "nequal": "\u2260", "nabla": "\u2207", "vector": "\u20d7", "vec": "\u20d7",
    "dotacc": "\u0307", "ddotacc": "\u0308", "negationslash": "\u0338", "latticetop": "\u22a4",
    "epsilon1": "\u03b5", "prime": "\u2032",
    # capital Greek under a numbered name (MathTime's slanted "Delta1", "Sigma1")
    "Gamma": "\u0393", "Delta": "\u0394", "Theta": "\u0398", "Lambda": "\u039b", "Xi": "\u039e", "Pi": "\u03a0",
    "Sigma": "\u03a3", "Upsilon": "\u03a5", "Phi": "\u03a6", "Psi": "\u03a8", "Omega": "\u03a9",
}
_GLYPH_SUFFIX = re.compile(r"(?:[.]?(?:bigg|Bigg|big|Big|BBig|bbig)x?\d?|display|text|[.]disp|[.]dsp|[.]alt|[.]var"
                           r"|[.]s\d|[.]size\d|[.]sup|[.]tex|[.]x|[.]\d|\d)+$")
_UNI_NAME = re.compile(r"(?:uni([0-9A-F]{4})|u([0-9A-F]{4,6}))(?:[.].*)?$")


def glyph_char(name: str):
    """The sign a glyph name of a math font stands for, or None when the name doesn't say (then nothing is
    repaired). Sizes of one sign share its name's stem: parenleftbig, parenleftBigg."""
    if name in GLYPH_STEMS:
        return GLYPH_STEMS[name]
    m = _UNI_NAME.match(name)
    if m:
        cp = int(m.group(1) or m.group(2), 16)
        return chr(cp) if 0x20 <= cp < 0x110000 and not 0xD800 <= cp <= 0xDFFF else None
    stem = _GLYPH_SUFFIX.sub("", name)
    if stem != name and stem in GLYPH_STEMS:
        return GLYPH_STEMS[stem]
    return None


def _agl(name: str):
    """What a PDF reader itself makes of a glyph name it knows (the standard list), or None."""
    try:
        from fontTools import agl
    except Exception:                                   # noqa: BLE001
        return None
    u = agl.AGL2UV.get(name)
    if u is not None:
        return chr(u)
    m = re.fullmatch(r"uni([0-9A-F]{4})|u([0-9A-F]{4,6})", name)
    return chr(int(m.group(1) or m.group(2), 16)) if m else None


_HEX = re.compile(rb"<([0-9A-Fa-f]+)>")


def _to_unicode(pdf, obj: str) -> dict:
    """{code: text} from a font's character table (its ToUnicode stream), for one-byte codes."""
    m = re.search(r"/ToUnicode\s+(\d+)\s+0\s+R", obj)
    if not m:
        return {}
    try:
        data = pdf.xref_stream(int(m.group(1))) or b""
    except Exception:                                   # noqa: BLE001
        return {}
    out: dict = {}

    def text(h):
        try:
            return bytes.fromhex(h.decode()).decode("utf-16-be", "replace")
        except Exception:                               # noqa: BLE001
            return ""
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        hx = _HEX.findall(block)
        for a, b in zip(hx[::2], hx[1::2]):
            out[int(a, 16)] = text(b)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for a, b, rest in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(\[[^\]]*\]|<[0-9A-Fa-f]+>)", block):
            lo, hi = int(a, 16), int(b, 16)
            if hi - lo > 255:
                continue
            if rest.startswith(b"["):
                for k, h in enumerate(_HEX.findall(rest)):
                    out[lo + k] = text(h)
            else:
                t = text(rest[1:-1])
                for k in range(hi - lo + 1):
                    out[lo + k] = t[:-1] + chr(ord(t[-1]) + k) if t else ""
    return out


def _glyph_names(pdf, xref: int, obj: str, kind: str) -> tuple[dict, bool]:
    """({code: glyph name}, the PDF sets the font's encoding itself) for a simple font."""
    names: dict = {}
    own = False
    enc = re.search(r"/Encoding\s*(/\w+|<<.*?>>|(\d+)\s+0\s+R)", obj, re.S)
    if kind == "Type1":
        try:
            buf = pdf.extract_font(xref)[3] or b""
        except Exception:                               # noqa: BLE001
            buf = b""
        for code, n in re.findall(rb"dup\s+(\d+)\s*/([A-Za-z0-9_.]+)\s+put", buf[:200000]):
            names[int(code)] = n.decode("latin-1")
    if enc:
        e = enc.group(1)
        if enc.group(2):
            try:
                e = pdf.xref_object(int(enc.group(2)), compressed=True)
            except Exception:                           # noqa: BLE001
                e = ""
        if e.startswith("/") or "/BaseEncoding" in e:
            own = True                                  # a standard encoding names the ordinary slots itself
            names = {c: n for c, n in names.items() if c < 32}
        d = re.search(r"/Differences\s*\[(.*?)\]", e, re.S)
        if d:
            code = None
            for tok in re.findall(r"\d+|/[^\s/\[\]]+", d.group(1)):
                if tok[0] == "/":
                    if code is not None:
                        names[code] = tok[1:]
                        code += 1
                else:
                    code = int(tok)
    return names, own


def _learn_names(pdf) -> None:
    """Fill NAMED for this document: see above. A character is repaired only when the PDF gives none for that
    glyph (so its text is the bare slot), the glyph's name says what it is, and no other glyph of the font
    gives that same character."""
    NAMED.clear()
    seen: set = set()
    fixes: dict = {}                 # font name -> [{code: sign}] for each font of that name
    given: dict = {}                 # font name -> every character its fonts give for a glyph that isn't repaired
    unknown: set = set()             # font names with a font whose characters can't be listed
    for page in pdf:
        for f in page.get_fonts(full=True):
            # (a page's text names a font by at most its first 24 characters)
            xref, kind, base = f[0], f[2], (f[3] or "").split("+")[-1][:24]
            if xref in seen or not xref:
                continue
            seen.add(xref)
            names, table = {}, {}
            if kind in ("Type1", "Type1C", "MMType1", "Type3"):
                obj = pdf.xref_object(xref, compressed=True)
                names, _ = _glyph_names(pdf, xref, obj, kind)
                table = _to_unicode(pdf, obj)
            if not names:
                unknown.add(base)
                continue
            fix = {}
            for code, n in names.items():
                reader = table.get(code) or _agl(n)
                want = glyph_char(n)
                if want and not reader and want != chr(code) and code != 32:    # (a space may be a real space)
                    fix[code] = want
                else:
                    given.setdefault(base, set()).update(reader or chr(code))
            given.setdefault(base, set()).update(t for c, t in table.items() if c not in fix for t in t)
            if fix:
                fixes.setdefault(base, []).append(fix)
    for base, maps in fixes.items():
        m: dict = {}
        for fix in maps:
            for code, want in fix.items():
                key = chr(code)
                # the same character from another glyph, of this font or of another font of the same name (a
                # text font and its math companion can share one): it can't be told apart, so it is left alone
                if key in given.get(base, ()) or (base in unknown and code >= 32) or m.get(key, want) != want:
                    m[key] = None
                else:
                    m[key] = want
        m = {k: v for k, v in m.items() if v is not None}
        if m:
            NAMED[base] = m


def name_unknowns(page, d: dict) -> dict:
    """A page's text (page.get_text("rawdict")) with the characters the PDF gives none for (U+FFFD) named from
    their glyphs, where the font's glyph names tell (NAMED): a slanted Δ a publisher's font has no character
    for. The page is read a second time, for the glyphs' slots, only when it has such a character.
    Lines a PDF wrote in scattered pieces (regather_scattered) are put back together first."""
    return _name_unknowns(page, regather_scattered(d))


PLACEHOLDERS_MIN = 5          # placeholder spaces on a page before its lines are put back together
CLOSERS = ")]}.,;:!?\u2019\u201d\x27\""     # closing marks that touch the word before them


def placeholder_spaces(d: dict, enough: int = PLACEHOLDERS_MIN) -> int:
    """Spaces covered by a letter of the same size on the same baseline that the PDF wrote as a separate piece of
    text: Mac OS X Quartz (PowerPoint and Word for Mac, 2005-2008) writes narrow letters (l, i, f, j, /) apart,
    out of order, and leaves a space where each one goes. Counting stops at enough."""
    from collections import defaultdict
    ink, spaces = defaultdict(list), []
    for b in d.get("blocks", []):
        for l in b.get("lines", []):
            if abs(l.get("dir", (1, 0))[1]) > 0.01:
                continue
            lid = id(l)
            for sp in l["spans"]:
                size = round(sp.get("size", 0) * 4)
                for c in sp.get("chars", []):
                    k = (size, round(c.get("origin", c["bbox"][2:])[1] * 2))
                    if c["c"] == " ":
                        spaces.append((lid, c, k))
                    elif c["c"].strip():
                        ink[k].append((c["bbox"][0], c["bbox"][2], lid))
    n = 0
    for lid, c, k in spaces:
        x0, x1 = c["bbox"][0], c["bbox"][2]
        if x1 <= x0 or k not in ink:
            continue
        over = sum(min(x1, b1) - max(x0, b0) for b0, b1, l2 in ink[k] if l2 != lid and b0 < x1 and b1 > x0)
        if over > 0.5 * (x1 - x0):
            n += 1
            if n >= enough:
                break
    return n


def regather_scattered(d: dict) -> dict:
    """On a page whose PDF wrote letters apart (placeholder_spaces), the pieces of text on one baseline that
    overlap or touch become one line again, characters left to right, without the placeholder spaces: "prob ems"
    + "l" -> "problems". Every reader of the page's text (the tool's copy and the checks of it) goes through
    here, so all read the original the same way. Other pages are returned unchanged."""
    if placeholder_spaces(d) < PLACEHOLDERS_MIN:
        return d
    # a piece can run over two baselines ("ial" ending one line, "ci" starting the next): one line per baseline
    for b in d.get("blocks", []):
        if b.get("type", 0) != 0:
            continue
        split = []
        for l in b.get("lines", []):
            parts = []
            for sp in l["spans"]:
                for c in sp.get("chars", []):
                    y = c["origin"][1]
                    if not parts or abs(parts[-1][0] - y) > 0.8 * sp["size"]:     # a new line, not a script
                        parts.append((y, []))
                    parts[-1][1].append((c, sp))
            if len(parts) < 2 or abs(l.get("dir", (1, 0))[1]) > 0.01:
                split.append(l)
                continue
            for _, cs in parts:
                spans = []
                for c, sp in cs:
                    if spans and spans[-1]["_src"] is sp:
                        spans[-1]["chars"].append(c)
                    else:
                        spans.append({**{k: v for k, v in sp.items() if k != "chars"}, "chars": [c], "_src": sp})
                for sp in spans:
                    del sp["_src"]
                    sp["bbox"] = (min(c["bbox"][0] for c in sp["chars"]), min(c["bbox"][1] for c in sp["chars"]),
                                  max(c["bbox"][2] for c in sp["chars"]), max(c["bbox"][3] for c in sp["chars"]))
                    sp["origin"] = sp["chars"][0]["origin"]
                    sp["text"] = "".join(c["c"] for c in sp["chars"])
                split.append({**l, "spans": spans,
                              "bbox": (min(sp["bbox"][0] for sp in spans), min(sp["bbox"][1] for sp in spans),
                                       max(sp["bbox"][2] for sp in spans), max(sp["bbox"][3] for sp in spans))})
        b["lines"] = split
    items = []
    for bi, b in enumerate(d.get("blocks", [])):
        if b.get("type", 0) != 0:
            continue
        for li, l in enumerate(b.get("lines", [])):
            chars = [(c, sp["size"]) for sp in l["spans"] for c in sp.get("chars", [])]
            if abs(l.get("dir", (1, 0))[1]) > 0.01 or not chars:
                continue
            size = max(sp["size"] for sp in l["spans"])
            # the baseline of the line's largest letters (a bullet symbol may sit on another)
            y = max(((c["origin"][1], sz) for c, sz in chars if c["c"].strip()), key=lambda t: t[1],
                    default=(chars[0][0]["origin"][1], 0))[0]
            items.append((bi, li, y, size, min(c["bbox"][0] for c, _ in chars), max(c["bbox"][2] for c, _ in chars)))
    items.sort(key=lambda t: (round(t[2]), t[4]))
    rows = []
    for it in items:
        for row in rows:
            if abs(row[0][2] - it[2]) < 0.25 * it[3] and abs(row[0][3] - it[3]) < 0.15 * it[3]:
                row.append(it)
                break
        else:
            rows.append([it])

    def letters(t):
        return sum(1 for sp in d["blocks"][t[0]]["lines"][t[1]]["spans"] for c in sp.get("chars", []) if c["c"].strip())
    # a raised or lowered piece of one or two characters set alone (the "B" of "XB" in "[XAlnXA+XBlnXB]"), lying
    # under or over a piece of a line, belongs to that line
    for row in [r for r in rows if len(r) == 1 and letters(r[0]) <= 2]:
        it = row[0]
        for other in rows:
            if other is not row and any(o[4] - 0.1 * o[3] <= it[4] and it[5] <= o[5] + 0.1 * o[3]
                                        and abs(o[2] - it[2]) < 0.6 * o[3] and it[3] <= o[3] for o in other):
                other.append(it)
                row.clear()
                break
    rows = [r for r in rows if r]

    def letters(t):
        return sum(1 for sp in d["blocks"][t[0]]["lines"][t[1]]["spans"] for c in sp.get("chars", []) if c["c"].strip())
    drop = set()
    for row in rows:
        if len(row) < 2:
            continue
        # pieces whose letters overlap ("l" inside "prob ems"), or that touch mid-word, letter to letter with no
        # gap ("Bl" | "ast", "spec" | "ial ci" | "rcumstances"), are one line. Measured on the letters, not on the
        # spaces after them, so cells of a table, columns of slides, and the signs of an equation stay apart
        def ink(t):
            cs = [c for sp in d["blocks"][t[0]]["lines"][t[1]]["spans"] for c in sp.get("chars", []) if c["c"].strip()]
            if not cs:
                return None
            first, last = min(cs, key=lambda c: c["bbox"][0]), max(cs, key=lambda c: c["bbox"][2])
            return first["bbox"][0], last["bbox"][2], first["c"], last["c"]
        inked = sorted(((ink(t), t) for t in row if ink(t)), key=lambda e: e[0][0])
        groups = []
        for (x0, x1, first, last), t in inked:
            if groups and (x0 < groups[-1][0] - 0.05 * t[3]                      # inside or over the line
                           or x0 < groups[-1][0] + (0.3 if groups[-1][2].isalpha() and first.isalpha()
                                                     else 0.05 if first in CLOSERS
                                                     else -0.05) * t[3]):  # or touching it, mid-word
                # (a sign set just after a letter, "ΔS" | ">", is a cell or a formula piece of its own)
                groups[-1][1].append(t)
                if x1 > groups[-1][0]:
                    groups[-1][0], groups[-1][2] = x1, last
            else:
                groups.append([x1, [t], last])
        clusters = {}
        for _, members, _ in groups:
            host = max(members, key=lambda t: letters(t))
            clusters[id(host)] = [host] + [t for t in members if t is not host]
        for cl in clusters.values():
            if len(cl) < 2:
                continue
            host = cl[0]
            chars = sorted(((c, sp) for bi, li, *_ in cl for sp in d["blocks"][bi]["lines"][li]["spans"]
                            for c in sp.get("chars", [])), key=lambda t: t[0]["origin"][0])
            ink = [c["bbox"] for c, _ in chars if c["c"].strip()]

            def placeholder(c):
                # a space with letters drawn over it: mostly covered, or a letter starts inside it
                x0, x1 = c["bbox"][0], c["bbox"][2]
                w = x1 - x0
                return w > 0 and (sum(max(0, min(x1, b[2]) - max(x0, b[0])) for b in ink) > 0.5 * w
                                  or any(x0 - 0.05 * w <= b[0] < x1 - 0.1 * w for b in ink))
            # a space with another piece's letters drawn over it (not merely its own line's wide letter)
            own = {id(c): (bi, li) for bi, li, *_ in cl for sp in d["blocks"][bi]["lines"][li]["spans"]
                   for c in sp.get("chars", [])}
            held = [c for c, _ in chars if not c["c"].strip() and any(
                own[id(o)] != own[id(c)] and o["bbox"][0] < c["bbox"][2] and o["bbox"][2] > c["bbox"][0]
                for o, _ in chars if o["c"].strip())]
            if not held and sum(letters(t) for t in cl) < 4:
                continue        # a sign beside a letter ("Δ" over "S", then ">"): a formula's or a cell's pieces
            spans = []
            for c, sp in chars:
                if not c["c"].strip() and placeholder(c):
                    continue
                style = (sp["font"], sp["size"], sp.get("color"), sp.get("flags"))
                if spans and spans[-1][0] == style:
                    spans[-1][1]["chars"].append(c)
                else:
                    spans.append((style, {**{k: v for k, v in sp.items() if k != "chars"}, "chars": [c]}))
            new = []
            for _, sp in spans:
                cs = sp["chars"]
                sp["bbox"] = (min(c["bbox"][0] for c in cs), min(c["bbox"][1] for c in cs),
                              max(c["bbox"][2] for c in cs), max(c["bbox"][3] for c in cs))
                sp["origin"] = cs[0]["origin"]
                sp["text"] = "".join(c["c"] for c in cs)
                new.append(sp)
            line = d["blocks"][host[0]]["lines"][host[1]]
            line["spans"] = new
            line["bbox"] = (min(sp["bbox"][0] for sp in new), min(sp["bbox"][1] for sp in new),
                            max(sp["bbox"][2] for sp in new), max(sp["bbox"][3] for sp in new))
            drop.update((t[0], t[1]) for t in cl if t is not host)
    if drop:
        for bi, b in enumerate(d["blocks"]):
            if b.get("type", 0) == 0:
                b["lines"] = [l for li, l in enumerate(b["lines"]) if (bi, li) not in drop]
        d["blocks"] = [b for b in d["blocks"] if b.get("type", 0) != 0 or b["lines"]]
    return d


def _name_unknowns(page, d: dict) -> dict:
    want = [(sp["font"], c) for b in d.get("blocks", []) for l in b.get("lines", []) for sp in l["spans"]
            if font_named(sp["font"]) for c in sp.get("chars", []) if c["c"] == "\ufffd"]
    if not want:
        return d
    import pymupdf
    at = {}
    for b in page.get_text("rawdict", flags=pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE)["blocks"]:
        for l in b.get("lines", []):
            for sp in l["spans"]:
                if font_named(sp["font"]):
                    for c in sp["chars"]:
                        at[(round(c["bbox"][0], 1), round(c["origin"][1], 1), sp["font"])] = c["c"]
    for font, c in want:
        sign = named_sign(font, at.get((round(c["bbox"][0], 1), round(c["origin"][1], 1), font), ""))
        if sign:
            c["c"] = sign
    return d


TXEX_ALL = dict(OMX_ALL, **{"\u00cd": "\u2211"})
# TX/PX symbol fonts set an arrow, a dot, or two dots over the next letter with these slots (\vec, \dot, \ddot);
# as combining marks they join that letter (extract_digital._accents_onto_letters)
TXSY_FONT = re.compile(r"(?:n?tx|px)sy", re.I)
TXSY_MAP = {"\u00ae": "\u20d7", "\u00a4": "\u0307", "\u00a5": "\u0308"}
# the esint package's integral sign
FONT_MAPS["esint"] = {"\u02c6": "\u222b"}

SUSPECT_FONT = re.compile(r"AdvP4C4E|AdvPS(?:Sym|MP|SPS)|MathematicalPi|MTSY|MTEX|CMSY|CMEX|MSAM|MSBM|Symbol(?!MT)|Wingding", re.I)


def named_sign(font: str, ch: str):
    """The sign a character of this font stands for by its glyph's name in the font, or None."""
    return (NAMED.get(font.split("+")[-1][:24]) or {}).get(ch)


def font_named(font: str) -> bool:
    """Whether some characters of this font are known only by their glyphs' names."""
    return font.split("+")[-1][:24] in NAMED


def font_map(font: str):
    base = font.split("+")[-1]
    m = _table_map(base)
    named = NAMED.get(base[:24])
    if named:
        return dict(m, **named) if m else named
    return m


def _table_map(base: str):
    if base in RAW_OMX:
        return TXEX_ALL if re.search(r"(?:tx|px)ex", base, re.I) else OMX_ALL
    for k, m in FONT_MAPS.items():
        if k in base:
            return m
    if TXSY_FONT.search(base):
        return TXSY_MAP
    return None


# Private-use code points that Word's Symbol/Wingdings bullets extract as. The page shows a bullet, but a
# screen reader announces nothing (or "private use character") and list detection can't see it.
PUA_BULLETS = {"\uf0b7": "•", "\uf0a7": "▪"}

# Wingdings bullets PowerPoint uses (filled circle, square, arrowheads), as the private-use code points they
# extract as. Only in a Wingdings font: the same code points are other signs in Symbol (0xDC is a double arrow).
# No font the copy is printed with has them, so they would print as a box; they are list bullets.
WINGDINGS_BULLETS = {"\uf06c": "•", "\uf06e": "■", "\uf0d8": "•", "\uf0dc": "•"}
WINGDINGS_FONT = re.compile(r"wingding", re.I)

# Adobe Symbol's private-use pieces of tall brackets, parentheses, and braces (a matrix's big brackets are
# built from them): the Unicode bracket pieces print the same and every font and reader knows them
PUA_DELIMS = {
    "\uf8eb": "\u239b", "\uf8ec": "\u239c", "\uf8ed": "\u239d",
    "\uf8ee": "\u23a1", "\uf8ef": "\u23a2", "\uf8f0": "\u23a3",
    "\uf8f1": "\u23a7", "\uf8f2": "\u23a8", "\uf8f3": "\u23a9", "\uf8f4": "\u23aa", "\uf8f5": "\u23ae",
    "\uf8f6": "\u239e", "\uf8f7": "\u239f", "\uf8f8": "\u23a0",
    "\uf8f9": "\u23a4", "\uf8fa": "\u23a5", "\uf8fb": "\u23a6",
    "\uf8fc": "\u23ab", "\uf8fd": "\u23ac", "\uf8fe": "\u23ad",
}

LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}


# TeX symbol fonts (Computer Modern, Latin Modern): they hold no digits, and their slot "7" is the short bar that
# starts \mapsto
MAPSTO_FONT = re.compile(r"CMSY|CMBSY|LMMathSymbols|lmsy", re.I)


def fix_text(font: str, text: str) -> str:
    if "7\u2192" in text and MAPSTO_FONT.search(font):
        text = text.replace("7\u2192", "\u21a6")      # TeX's \mapsto: a short bar (stored as "7") before an arrow
    m = font_map(font)
    if m:
        text = "".join(m.get(c, c) for c in text)
    if any(c in PUA_BULLETS for c in text):
        text = "".join(PUA_BULLETS.get(c, c) for c in text)
    if WINGDINGS_FONT.search(font) and any(c in WINGDINGS_BULLETS for c in text):
        text = "".join(WINGDINGS_BULLETS.get(c, c) for c in text)
    if any("\uf8eb" <= c <= "\uf8fe" for c in text):
        text = "".join(PUA_DELIMS.get(c, c) for c in text)
    if any(c in LIGATURES for c in text):
        text = "".join(LIGATURES.get(c, c) for c in text)   # ligature glyphs break search, copy and some readers
    return text


def audit_symbol_fonts(doc) -> tuple[int, int, set, set]:
    """Return (glyphs repaired by known maps, suspicious glyphs in unknown fonts, pages, unknown font names)."""
    known, unknown, pages, names = 0, 0, set(), set()
    for p in doc:
        for b in p.get_text("rawdict")["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    if not SUSPECT_FONT.search(s["font"]):
                        continue
                    m = font_map(s["font"])
                    for c in s["chars"]:
                        ch = c["c"]
                        if m is not None:
                            if ch in m and m[ch] != ch:
                                known += 1; pages.add(p.number + 1)
                        elif ch.strip() and (ord(ch) < 32 or ch in "ðÞ¼þ@"):
                            unknown += 1; pages.add(p.number + 1); names.add(s["font"].split("+")[-1])
    return known, unknown, pages, names


def span_text_with_spaces(span) -> str:
    """Rebuild a span's text from glyph positions, inserting spaces where the PDF omits them
    (tight-kerned captions often have no space characters at all)."""
    chars = span.get("chars")
    if not chars:
        return span.get("text", "")
    size = span["size"]
    out, prev = [], None
    for c in chars:
        ch = c["c"]
        if prev is not None and ch != " " and out and out[-1] != " ":
            gap = c["bbox"][0] - prev["bbox"][2]
            if gap > 0.12 * size:
                out.append(" ")
        out.append(ch)
        prev = c
    return "".join(out)
