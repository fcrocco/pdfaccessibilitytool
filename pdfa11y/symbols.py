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
    RAW_OMX.clear()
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


TXEX_ALL = dict(OMX_ALL, **{"\u00cd": "\u2211"})
# TX/PX symbol fonts set an arrow, a dot, or two dots over the next letter with these slots (\vec, \dot, \ddot);
# as combining marks they join that letter (extract_digital._accents_onto_letters)
TXSY_FONT = re.compile(r"(?:n?tx|px)sy", re.I)
TXSY_MAP = {"\u00ae": "\u20d7", "\u00a4": "\u0307", "\u00a5": "\u0308"}
# the esint package's integral sign
FONT_MAPS["esint"] = {"\u02c6": "\u222b"}

SUSPECT_FONT = re.compile(r"AdvP4C4E|AdvPS(?:Sym|MP|SPS)|MathematicalPi|MTSY|MTEX|CMSY|CMEX|MSAM|MSBM|Symbol(?!MT)|Wingding", re.I)


def font_map(font: str):
    base = font.split("+")[-1]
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


def fix_text(font: str, text: str) -> str:
    if "CMSY" in font and "7\u2192" in text:
        text = text.replace("7\u2192", "\u21a6")      # TeX's \mapsto: a short bar (stored as "7") before an arrow
    m = font_map(font)
    if m:
        text = "".join(m.get(c, c) for c in text)
    if any(c in PUA_BULLETS for c in text):
        text = "".join(PUA_BULLETS.get(c, c) for c in text)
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
