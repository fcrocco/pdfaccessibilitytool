"""Math reading: inline formulas become real math (MathML in the HTML, a Formula tag with spoken text in the PDF).

A math-reading program (Marker with its Surya formula model, run as a separate program) reads the pages as LaTeX.
Its reading is used for a formula only when it is proven against the PDF's own text: every letter, digit,
and symbol of the formula, in order, must be the ones printed on the page, nothing added and nothing left out,
and raised and lowered characters must be raised and lowered in the same places. Anything that doesn't pass
stays exactly as it is today (styled text) and is counted, so the word-for-word rule can't be broken by a
misreading. The structure (what is a fraction, a subscript, a square root) and the spoken text come from the
LaTeX; the characters come from the PDF.

Switched on by the admin (it is off by default). Settings, from the environment:
  MATH_READER          "none" (default), "marker" (Marker, plus arXiv when MATH_ARXIV is on), or "arxiv" (the
                       article's own LaTeX from arXiv only, no Marker)
  MATH_READER_CMD      the marker_single program in its own Python environment
  MATH_READER_ARGS     extra arguments for it (e.g. the Apple-chip settings), split like a shell line
  MATH_READER_PAGES    "all" to read every page, not only the pages with math fonts or symbols
"""
from __future__ import annotations
import atexit
import html as _html
import json
import os
import re
import shlex
import subprocess
import time
import unicodedata
from collections import Counter

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
PLACEHOLDER = "\x00MATH:{}\x00"
PLACEHOLDER_RE = re.compile(r"\x00MATH:(\d+)\x00")


def marker_on() -> bool:
    """Marker reads the pages."""
    return os.environ.get("MATH_READER", "none").strip().lower() == "marker"


def enabled() -> bool:
    """Formulas are read at all: by Marker, by the free models (pdfa11y/formula_model.py), or from the article's
    LaTeX on arXiv alone."""
    if marker_on():
        return True
    from . import arxiv_source
    reader = os.environ.get("MATH_READER", "none").strip().lower()
    return reader == "free" or (reader == "arxiv" and arxiv_source.enabled())


# ---------------------------------------------------------------- characters

MATH_RANGES = ((0x1D400, 0x1D7FF), (0x0370, 0x03FF), (0x2200, 0x22FF), (0x2190, 0x21FF), (0x27C0, 0x27EF),
               (0x2980, 0x29FF), (0x2A00, 0x2AFF), (0x2100, 0x214F))
# characters that are the same mark in print, however the PDF or the LaTeX spells them
FOLD = {"ϵ": "ε", "ϕ": "φ", "ϑ": "θ", "ϱ": "ρ", "ϖ": "π", "ς": "σ", "−": "-", "–": "-", "∗": "*", "⋆": "*",
        "′": "'", "’": "'", "∶": ":", "∣": "|", "‖": "||", "∥": "||", "·": "⋅", "∙": "⋅", "…": "...", "⋯": "⋅⋅⋅", "―": "‾", "⁃": "-",
        "˜": "~", "̃": "~", "ˆ": "^", "̂": "^", "¯": "‾", "̄": "‾", "‾": "‾", "˙": "˙", "̇": "˙", "⟨": "〈", "⟩": "〉",
        "∖": "\\", "◦": "∘", "√": "", "ı": "i", "ȷ": "j", "ℏ": "ħ", "∼": "~", "‐": "-", "＝": "=",
        # the increment sign many fonts print for a capital delta; accents stored as combining marks
        "∆": "Δ", "\u0308": "¨", "\u20d7": "→", "\u030c": "ˇ", "\u0306": "˘", "\u030a": "˚", "\u0301": "´",
        "\u0300": "`"}
# marks MathML writes that the page doesn't print as a character
SILENT = set("⁡⁢⁣⁤​  \t\n")


def fold(ch: str) -> str:
    """One printed character -> the comparison form (maybe several characters, maybe none)."""
    if ch in SILENT or "\ufe00" <= ch <= "\ufe0f":       # (a variation selector: which shape of the sign, not a mark)
        return ""
    t = unicodedata.normalize("NFKC", ch)
    return "".join(FOLD.get(c, c) for c in t if not c.isspace())


ACCENTS = set("~^‾˙¨ˇ´`˘˚")
BARS = set("‾")          # over- and underlines: often drawn as a rule, not stored as a character
DOTS3 = re.compile(r"⋅⋅⋅|\.\.\.")


def _dots(t: str) -> str:
    """Three dots, centered or low, are one mark for matching (the same length, so positions don't move)."""
    return DOTS3.sub("...", t)


def is_mathy(ch: str) -> bool:
    o = ord(ch)
    return any(a <= o <= b for a, b in MATH_RANGES)


# ---------------------------------------------------------------- the program's reading

def pages_with_math(pdf_path: str) -> list[int]:
    """1-based pages that print math. MATH_READER_PAGES=all reads every page (for fonts this test doesn't know).
    A page counts when it has any of:
      - 2 or more characters in a font made only for math (TeX's CMMI/CMSY, MathTime's MTMI, STIX Two Math, ...);
        a publisher's text font that shares a name (STIX Two Text) doesn't count
      - 2 or more characters other than everyday signs (= + − × ± < > brackets, bullets, quotes) in a general
        symbol font (TeX_CM_Maths_Symbols, STIXGeneral, Word's Symbol): those fonts also draw bullets and the
        "=" of "n = 9"
      - a Greek letter (other than μ, which is usually "micro") or a math letter (𝑥), in any font
      - 3 or more math signs in the text (arrows alone, such as a "⇑" beside an author's name, aren't math)"""
    import pymupdf
    if os.environ.get("MATH_READER_PAGES", "").strip().lower() == "all":
        with pymupdf.open(pdf_path) as d:
            return list(range(1, len(d) + 1))
    out = []
    with pymupdf.open(pdf_path) as d:
        for i, page in enumerate(d):
            if _page_has_math(page):
                out.append(i + 1)
    return out


MATH_FACE_RE = re.compile(r"StixTwoMath|STIXMath|STIXSize|STIXInt|CMMI|CMSY|CMEX|CMBSY|MSBM|MSAM|EUFM|EUSM|EUEX|RSFS|"
                          r"MTMI|MTSY|MTEX|BLEX|NewTXMI|NewPXMI|txmi|txsy|txex|pxmi|pxsy|TXMI|PXMI|TimesMath|"
                          r"Cambria.?Math|Euclid|MT-?Extra|MnSymbol|LMMath|LatinModernMath|XITS.?Math|Asana", re.I)
SYMBOL_FACE_RE = re.compile(r"Math|STIXGeneral|Symbol", re.I)
# list bullets and arrows Word draws with its Symbol font (private-use codes F0xx), and common bullet characters
BULLETS = set("\uf0b7\uf0a7\uf0d8\uf076\uf0fc\uf0e0\u2022\u00b7\u25aa\u25cf\u25e6\u25cb\u2013\u2014-o ") | \
    {chr(c) for c in list(range(0xF0AB, 0xF0B0)) + list(range(0xF0DB, 0xF0E0))}
EVERYDAY_SIGNS = set("=+−-±×<>≤≥()[]{},.;:|%'\"‘’“”…*∗~˜´`^/") | BULLETS


def _page_has_math(page) -> bool:
    face = symbol = 0
    text = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for sp in ln["spans"]:
                t = "".join(c for c in sp["text"] if not c.isspace())
                text.append(t)
                if MATH_FACE_RE.search(sp["font"]):
                    face += sum(1 for c in t if c not in BULLETS)
                elif SYMBOL_FACE_RE.search(sp["font"]):
                    symbol += sum(1 for c in t if c not in EVERYDAY_SIGNS)
    text = "".join(text)
    letters = sum(1 for c in text if (0x0370 <= ord(c) <= 0x03FF and c != "μ") or 0x1D400 <= ord(c) <= 0x1D7FF)
    signs = sum(1 for c in text if is_mathy(c) and not 0x2190 <= ord(c) <= 0x21FF and c != "μ")
    return face >= 2 or symbol >= 2 or letters >= 1 or signs >= 3


def _ranges(pages: list[int]) -> str:
    """[3,4,5,9] -> '2-4,8' (Marker counts pages from 0)."""
    out, start, prev = [], None, None
    for p in pages + [None]:
        if start is not None and (p is None or p != prev + 1):
            out.append(f"{start - 1}" if start == prev else f"{start - 1}-{prev - 1}")
            start = None
        if p is not None and start is None:
            start = p
        prev = p
    return ",".join(out)


PAGE_SEP = re.compile(r"(?:^|\n)\{(\d+)\}-{20,}\n")


def split_pages(md: str) -> dict:
    """Marker's paginated output -> {1-based page: markdown}; without page marks, everything is page 0."""
    parts = PAGE_SEP.split(md)
    if len(parts) == 1:
        return {0: md}
    out = {}
    for k in range(1, len(parts), 2):
        out[int(parts[k]) + 1] = parts[k + 1]
    return out


_RUNNING: set = set()


@atexit.register
def _stop_running():
    """The document's work ended (or failed) while the math-reading program still ran in the background."""
    for proc in list(_RUNNING):
        try:
            proc.kill()
        except OSError:
            pass


def run_marker(pdf_path: str, pages: list[int], workdir: str, log: list) -> dict:
    """Run the math-reading program on the pages that have math. Returns {page: markdown}."""
    cmd = os.environ.get("MATH_READER_CMD", "")
    if not cmd:
        raise RuntimeError("no math-reading program is set up (MATH_READER_CMD)")
    args = shlex.split(os.environ.get("MATH_READER_ARGS", ""))
    os.makedirs(workdir, exist_ok=True)
    full = [cmd, pdf_path, "--output_dir", workdir, "--output_format", "markdown", "--paginate_output",
            "--disable_image_extraction"] + (["--page_range", _ranges(pages)] if pages else []) + args
    t0 = time.time()
    # Popen (not run) so the program is ended if the document's work stops early (it may run in the background)
    proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _RUNNING.add(proc)
    try:
        out, err = proc.communicate(timeout=4 * 3600)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
    finally:
        _RUNNING.discard(proc)
    p = subprocess.CompletedProcess(full, proc.returncode, out, err)
    entry = {"program": os.path.basename(cmd), "pages": len(pages), "seconds": round(time.time() - t0, 1),
             "ok": p.returncode == 0}
    if p.returncode != 0:
        entry["error"] = (p.stderr or p.stdout)[-1500:]
        log.append(entry)
        raise RuntimeError("the math-reading program failed: " + (p.stderr or p.stdout)[-300:])
    md_files = [os.path.join(r, f) for r, _, fs in os.walk(workdir) for f in fs if f.endswith(".md")]
    md = open(max(md_files, key=os.path.getmtime), encoding="utf-8").read() if md_files else ""
    log.append(entry)
    return split_pages(md)


# ---------------------------------------------------------------- saved readings (same PDF uploaded again)

CACHE_VERSION = 1


def fingerprint(pdf_path: str, pages: list[int]) -> str:
    """Same file, same pages, same program and settings -> same reading. The file's own bytes are hashed."""
    import hashlib
    h = hashlib.sha256()
    with open(pdf_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    h.update(json.dumps([CACHE_VERSION, pages, os.path.basename(os.environ.get("MATH_READER_CMD", "")),
                         os.environ.get("MATH_READER_ARGS", "")]).encode())
    return h.hexdigest()


def _cache_file(key: str) -> str | None:
    d = os.environ.get("MATH_CACHE_DIR", "").strip()
    if not d or not re.fullmatch(r"[0-9a-f]{64}", key or ""):
        return None
    return os.path.join(d, key + ".json")


def cache_get(key: str, any_entry: bool = False) -> dict | None:
    """An earlier reading of the same PDF: {"pages": {page: markdown}, "seconds": ..., "arxiv": ..., "models": ...},
    or None. Without any_entry, only one that holds Marker's pages."""
    p = _cache_file(key)
    try:
        with open(p, encoding="utf-8") as f:
            got = json.load(f)
        os.utime(p)                    # kept as long as it is used (deleted after the retention period otherwise)
        return got if (got.get("pages") or any_entry and isinstance(got, dict)) else None
    except (OSError, ValueError, TypeError):
        return None


def cache_update(key: str, **fields) -> None:
    """Add to the saved entry of a PDF (its arXiv reading, the free models' readings) without touching the rest."""
    p = _cache_file(key)
    if not p:
        return
    try:
        with open(p, encoding="utf-8") as f:
            entry = json.load(f)
        if not isinstance(entry, dict):
            entry = {}
    except (OSError, ValueError):
        entry = {}
    entry.update(fields)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False)
    os.replace(tmp, p)


def cache_put(key: str, pages_md: dict, seconds: float, arxiv: dict | None = None) -> None:
    """arxiv: the article's own LaTeX reading from arXiv ({"id", "pages"}), kept with Marker's."""
    p = _cache_file(key)
    if not p or not pages_md:
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    entry = {"pages": {str(k): v for k, v in pages_md.items()}, "seconds": seconds}
    if arxiv:
        entry["arxiv"] = arxiv
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(entry, f, ensure_ascii=False)
    os.replace(tmp, p)


INLINE_RE = re.compile(r"(?<![\\$])\$(?!\$)\s*(.+?)\s*(?<![\\$])\$(?!\$)", re.S)


def inline_formulas(md: str) -> list[str]:
    """The inline formulas ($...$) of a page's markdown, in reading order. Display math ($$...$$) is skipped."""
    md = re.sub(r"\$\$.+?\$\$", " ", md, flags=re.S)
    return [m.group(1).strip() for m in INLINE_RE.finditer(md) if m.group(1).strip()]


# ---------------------------------------------------------------- LaTeX -> MathML + speech

def convert(latex_list: list[str]) -> list[dict]:
    """MathJax (MathML) and Speech Rule Engine (spoken text), in one Node process."""
    if not latex_list:
        return []
    p = subprocess.run(["node", os.path.join(TOOLS, "math_speech.js")], input=json.dumps(latex_list),
                       capture_output=True, text=True, timeout=600)
    if p.returncode != 0:
        raise RuntimeError("speech step failed: " + p.stderr[-300:])
    return json.loads(p.stdout)


def mathml_chars(mathml: str) -> list[tuple[list[str], list[str]]]:
    """The printed characters of a MathML formula, in order, each with its position: a list of 'sub'/'sup'
    steps ('?' where the layout doesn't say raised or lowered, such as inside a fraction). Gives two
    readings when stacked scripts (x with both a subscript and a superscript) could be printed either way."""
    from lxml import etree
    root = etree.fromstring(mathml.encode())

    def local(t):
        return t.split("}")[-1] if isinstance(t, str) else ""

    def walk(e, pos, sup_first):
        tag = local(e.tag)
        kids = [k for k in e if isinstance(k.tag, str)]
        if tag in ("mi", "mn", "mo", "mtext", "ms"):
            mv = e.get("mathvariant") if tag == "mi" else None
            return [(c, pos, mv) for c in (e.text or "")]
        if tag in ("msqrt", "mroot"):
            out = []
            if tag == "mroot" and len(kids) == 2:
                return walk(kids[1], pos + ["?"], sup_first) + out + walk(kids[0], pos, sup_first)
            for k in kids:
                out += walk(k, pos, sup_first)
            return out
        if tag in ("msub", "msup", "msubsup") and kids:
            out = walk(kids[0], pos, sup_first)
            scripts = []
            if tag == "msub":
                scripts = [(kids[1], "sub")]
            elif tag == "msup":
                scripts = [(kids[1], "sup")]
            elif len(kids) == 3:
                scripts = [(kids[1], "sub"), (kids[2], "sup")]
                if sup_first:
                    scripts.reverse()
            for k, s in scripts:
                out += walk(k, pos + [s], sup_first)
            return out
        if tag in ("mfrac",):
            return [x for k in kids for x in walk(k, pos + ["?"], sup_first)]
        if tag in ("munder", "mover", "munderover") and kids:
            base = walk(kids[0], pos, sup_first)
            rest = []
            for k in kids[1:]:
                acc = walk(k, pos + ["?"], sup_first)
                rest += acc
            return base + rest
        out = []
        for k in kids:
            out += walk(k, pos, sup_first)
        return out

    readings = [walk(root, [], False)]
    if "msubsup" in mathml:
        readings.append(walk(root, [], True))
    res = []
    for r in readings:
        chars, poss = [], []
        for c, p, mv in r:
            for f in fold(c):
                chars.append(f)
                poss.append(Pos(p, mv or letter_style(c)))
        res.append((chars, poss))
    return res


class Pos(list):
    """A character's position in a formula (its 'sub'/'sup'/'?' steps), plus the style of a letter
    ("double-struck", "fraktur", ...) when the formula sets one."""

    def __init__(self, steps=(), style=None):
        super().__init__(steps)
        self.style = style


def letter_style(ch: str):
    """The alphabet of a styled Unicode letter (𝕃 -> "double-struck"), or None."""
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return None
    for key, style in (("DOUBLE-STRUCK", "double-struck"), ("FRAKTUR", "fraktur"), ("SCRIPT", "script")):
        if key in name:
            return style
    return None


def math_italic(ch: str) -> bool:
    """A letter the page prints in the italic of ordinary variables (𝐿, ℎ)."""
    try:
        return ch == "ℎ" or unicodedata.name(ch).startswith("MATHEMATICAL ITALIC")
    except ValueError:
        return False


# ---------------------------------------------------------------- the page's text

# a placed formula or an inline icon is one token; a stray control code from the PDF itself (a math font's drawn
# piece stored as character 0) is a character on its own, never the start of one
TOKEN_RE = re.compile(r"<[^>]+>|&[#\w]+;|\x00(?:MATH:\d+|ICON:[^\x00]*)\x00|.", re.S)


class Stream:
    """A block's inline HTML as tokens, plus the printed characters (folded) with their token and level."""

    def __init__(self, h: str):
        self.tokens = TOKEN_RE.findall(h)
        self.chars, self.tok, self.level, self.mathy = [], [], [], []
        self.raw = []                      # the printed character each folded one comes from
        self.styled = []                   # set in italic (<em>, <i>)
        self.space_before = []
        stack = []
        pending_space = False
        for i, t in enumerate(self.tokens):
            if t.startswith("<"):
                name = re.match(r"</?\s*([a-zA-Z0-9]+)", t)
                name = name.group(1).lower() if name else ""
                if t.startswith("</"):
                    for j in range(len(stack) - 1, -1, -1):
                        if stack[j] == name:
                            del stack[j]
                            break
                elif not t.endswith("/>") and name not in ("br", "img", "wbr"):
                    stack.append(name)
                elif name == "br":
                    pending_space = True
                continue
            if t == "\x00":
                continue                   # a stray control code: not a printed character
            if t.startswith("\x00"):
                # a formula already placed: nothing is matched across it (a second reading can't take
                # characters from both sides of it)
                self.chars.append("\x00")
                self.raw.append("\x00")
                self.styled.append(False)
                self.tok.append(i)
                self.level.append([])
                self.mathy.append(False)
                self.space_before.append(True)
                pending_space = True
                continue
            ch = _html.unescape(t)
            if ch.isspace():
                pending_space = True
                continue
            levels = [s for s in stack if s in ("sub", "sup")]
            styled = any(s in ("em", "i") for s in stack)
            for f in fold(ch):
                self.chars.append(f)
                self.raw.append(ch)
                self.styled.append(styled)
                self.tok.append(i)
                self.level.append(levels)
                self.mathy.append(is_mathy(ch) or styled or bool(levels))
                self.space_before.append(pending_space)
                pending_space = False
        self.text = "".join(self.chars)
        # accents (a tilde, a hat) are stored before, after, or a few characters away from their letter,
        # depending on the PDF: letters are matched without them, and the accents are counted around them
        self.idx = [i for i, c in enumerate(self.chars) if c not in ACCENTS]
        self.plain = "".join(self.chars[i] for i in self.idx)

    def open_tags(self, upto: int) -> list[str]:
        """Tags (the whole opening tag text) still open just before token index upto."""
        stack = []
        for t in self.tokens[:upto]:
            if t.startswith("</"):
                name = re.match(r"</\s*([a-zA-Z0-9]+)", t).group(1).lower()
                for j in range(len(stack) - 1, -1, -1):
                    if stack[j][0] == name:
                        del stack[j]
                        break
            elif t.startswith("<") and not t.startswith("<!"):
                m = re.match(r"<\s*([a-zA-Z0-9]+)", t)
                if m and not t.endswith("/>") and m.group(1).lower() not in ("br", "img", "wbr"):
                    stack.append((m.group(1).lower(), t))
        return stack


def _levels_agree(page_levels: list, formula_pos: list):
    """Raised and lowered characters on the page must be raised and lowered the same way in the formula (the
    outermost level: the page's text doesn't show a script inside a script). Positions inside fractions, roots,
    and accents ('?') can't be compared and are accepted. Returns True, False, or "unmarked" when the page's
    text keeps a script of the formula on the line (some PDFs store a subscript as an ordinary character), so
    it can't say; a person may check those ("scripts")."""
    if any(fp and "?" not in fp for fp in formula_pos) and not any(page_levels):
        return "unmarked"
    partly = False
    for pl, fp in zip(page_levels, formula_pos):
        if "?" in fp:
            continue
        if pl and not fp:                            # raised or lowered on the page, on the line in the formula
            return False
        if fp and not pl:                            # some PDFs store one script on the line: can't say
            partly = True
            continue
        if pl and fp and pl[0] != fp[0]:            # the page can't show a script inside a script
            return False
    return "unmarked" if partly else True


WORD_RE = re.compile(r"[A-Za-z]")
BOARD_STYLES = {"double-struck"}


WIDE_ACCENT_RE = re.compile(r"\\wide(?:hat|tilde)(?![a-zA-Z])|\\(?:hat|tilde)\s*\{\s*(?:\\math[a-z]+\s*\{\s*)?"
                            r"(?=[A-Z]|\\(?:Gamma|Delta|Theta|Lambda|Xi|Pi|Sigma|Upsilon|Phi|Psi|Omega)(?![a-zA-Z]))")


def drawn_accents(latex: str) -> int:
    """Hats and tildes the page may draw as a line instead of storing a character: wide ones (\\widehat),
    and those over a capital letter. A small hat over a small letter must be printed as a character."""
    return len(WIDE_ACCENT_RE.findall(latex))


def find(stream: Stream, chars: list[str], poss: list, start: int, strict: bool = True, drawn: int = 0,
         known_math: bool = False):
    """First place at or after printed character `start` where the formula's characters are printed.
    Returns (begin, end, notes) in stream.chars, or None. notes lists what couldn't be compared ("scripts").
    strict=False skips the raised/lowered and accent checks (only to explain a mismatch). drawn: how many of
    the formula's hats and tildes the page may draw instead of storing (drawn_accents). known_math: the reading
    saw on the page itself that these characters are math (their font), so the text needn't show it."""
    keep = [k for k, c in enumerate(chars) if c not in ACCENTS]
    key = _dots("".join(chars[k] for k in keep))
    kposs = [poss[k] for k in keep]
    accents = sorted(c for c in chars if c in ACCENTS and c not in BARS)
    if not key:
        return None
    plain = _dots(stream.plain)
    p0 = next((n for n, i in enumerate(stream.idx) if i >= start), len(stream.idx))
    n = plain.find(key, p0)
    while n >= 0:
        i, j = stream.idx[n], stream.idx[n + len(key) - 1] + 1
        allowed = set(accents) | BARS
        while i > 0 and stream.chars[i - 1] in allowed:
            i -= 1
        while j < len(stream.chars) and stream.chars[j] in allowed:
            j += 1
        inner = [k for k in range(i, j) if stream.chars[k] not in ACCENTS]
        notes = []
        styled = [(k, getattr(kp, "style", None)) for k, kp in zip(inner, kposs)]
        # a double-struck letter (the page's blackboard font stores a plain "L") is math even without other
        # signs; the italic 𝐿 of an ordinary variable is a different letter than 𝕃
        # an accent the page stores as a character of its own beside its letter (˜V, ˆX) is a sign of math too:
        # some PDFs print the rest of such a formula in plain upright letters, with nothing else to tell it apart
        stored_accent = any(stream.chars[k] in accents and not stream.raw[k].isalnum() for k in range(i, j))
        ok = (known_math or any(stream.mathy[i:j]) or stored_accent
              or any(st_ in BOARD_STYLES and stream.raw[k].isascii()
                     and stream.raw[k].isupper() for k, st_ in styled)) \
            and not any(st_ == "double-struck" and math_italic(stream.raw[k]) for k, st_ in styled)
        if strict:
            page_acc = Counter(c for c in stream.chars[i:j] if c in ACCENTS and c not in BARS)
            missing = Counter(accents) - page_acc
            ok = ok and not (page_acc - Counter(accents)) and sum(missing.values()) <= drawn \
                and set(missing) <= {"^", "~"}                 # a wide hat or tilde drawn, not stored
            if ok and missing:
                notes.append("layout")
            lv = _levels_agree([stream.level[k] for k in inner], kposs)
            if lv == "unmarked":
                notes.append("scripts")
            ok = ok and bool(lv)
        # don't take part of an ordinary word: a plain letter at either edge must not run on into another one.
        # Italic counts as plain here when both letters are ordinary ASCII ones on the same line level (the
        # "l" of an italic "nonlinear" is not the formula l)
        def joined(a, b):
            """Letters a and b run on into one word: both plain, or both ordinary ASCII letters in the same
            italic piece of text (no tag between them: "<em>t</em>and" is a letter t, then a word)."""
            if not stream.mathy[a] and not stream.mathy[b]:
                return True
            return all(stream.raw[k].isascii() and not stream.level[k] for k in (a, b)) and \
                not any(t.startswith("<") for t in stream.tokens[stream.tok[a] + 1:stream.tok[b]])
        if ok and i > 0 and not stream.space_before[i] and WORD_RE.match(stream.chars[i]) and \
                WORD_RE.match(stream.chars[i - 1]) and joined(i - 1, i):
            ok = False
        if ok and j < len(stream.chars) and not stream.space_before[j] and WORD_RE.match(stream.chars[j - 1]) and \
                WORD_RE.match(stream.chars[j]) and joined(j - 1, j):
            ok = False
        # every plain (unstyled) letter inside must belong to a short name (CP, log, Diam), not a word
        if ok:
            run = 0
            for k in range(i, j):
                if WORD_RE.match(stream.chars[k]) and not stream.mathy[k]:
                    run = 0 if stream.space_before[k] else run
                    run += 1
                    if run > 4:
                        ok = False
                        break
                else:
                    run = 0
        if ok:
            return i, j, notes
        n = plain.find(key, n + 1)
    return None


def cut(stream: Stream, a: int, b: int, mid: int):
    """Replace printed characters a..b-1 by a placeholder. Returns (new html, the original html of that piece),
    both with balanced tags, or None when the piece is inside part of a link."""
    t0 = min(stream.tok[a:b])
    t1 = max(stream.tok[a:b]) + 1
    open_a = stream.open_tags(t0)
    open_b = stream.open_tags(t1)
    if any(n == "a" for n, _ in open_a + open_b):
        return None
    before = "".join(stream.tokens[:t0])
    piece = "".join(stream.tokens[t0:t1])
    after = "".join(stream.tokens[t1:])
    closes = lambda st: "".join(f"</{n}>" for n, _ in reversed(st))
    opens = lambda st: "".join(t for _, t in st)
    # a word space at either edge of the formula stays outside it (the text keeps exactly its spaces)
    pv = _html.unescape(re.sub(r"<[^>]+>", "", piece))
    lead = " " if pv[:1].isspace() else ""
    trail = " " if pv[-1:].isspace() else ""
    m = re.match(r"((?:<[^>]+>)*)(\s+)", piece)
    if m:
        piece = m.group(1) + piece[m.end():]
    m = re.search(r"(\s+)((?:<[^>]+>)*)$", piece)
    if m:
        piece = piece[:m.start()] + m.group(2)
    new = before + closes(open_a) + lead + PLACEHOLDER.format(mid) + trail + opens(open_b) + after
    orig = opens(open_a) + piece + closes(open_b)
    empty = re.compile(r"<(em|strong|sub|sup|i|b|mark)>(\s*)</\1>")
    for _ in range(4):                   # (tags left empty inside each other: <sub><em></em></sub>)
        new, orig = empty.sub(r"\2", new), empty.sub(r"\2", orig)
    return new, orig


# ---------------------------------------------------------------- the step

def _compact(mathml: str) -> str:
    """One line, and only presentation: no links, styles, classes, or event attributes (LaTeX can be typed
    by a reviewer). Styled letters become the matching Unicode letters, because browsers draw a
    mathvariant such as "script" or "double-struck" as plain letters."""
    m = re.sub(r">\s+<", "><", mathml).strip()
    m = re.sub(r'\s(?:href|style|class|id|on\w+|xlink:href|src|data-mjx-[\w-]+)="[^"]*"', "", m)
    return re.sub(r'<mi mathvariant="([a-z-]+)">([^<]+)</mi>', _styled_mi, m)


# mathvariant -> the words Unicode uses in the names of styled letters
VARIANT_NAME = {"bold": "BOLD", "double-struck": "DOUBLE-STRUCK", "script": "SCRIPT", "bold-script": "BOLD SCRIPT",
                "fraktur": "FRAKTUR", "bold-fraktur": "BOLD FRAKTUR", "sans-serif": "SANS-SERIF",
                "bold-sans-serif": "SANS-SERIF BOLD", "monospace": "MONOSPACE"}
# letters that Unicode had before the math block, under other names
LETTERLIKE = {"SCRIPT": "SCRIPT", "FRAKTUR": "BLACK-LETTER", "DOUBLE-STRUCK": "DOUBLE-STRUCK"}


def styled_letter(ch: str, variant: str) -> str | None:
    """'V', 'script' -> '𝒱' (None when Unicode has no such letter)."""
    v = VARIANT_NAME.get(variant)
    if not v:
        return None
    try:
        n = unicodedata.name(ch)
    except ValueError:
        return None
    m = re.fullmatch(r"(?:LATIN|GREEK) (CAPITAL|SMALL) LETTER (\w+)|DIGIT (\w+)", n)
    if not m:
        return None
    tail = f"DIGIT {m.group(3)}" if m.group(3) else f"{m.group(1)} {m.group(2)}"
    for name in (f"MATHEMATICAL {v} {tail}", f"{LETTERLIKE.get(v, '-')} {tail}"):
        try:
            return unicodedata.lookup(name)
        except KeyError:
            pass
    return None


def _styled_mi(m) -> str:
    variant, text = m.group(1), _html.unescape(m.group(2))
    if variant in ("normal", "italic"):
        return m.group(0)
    out = [styled_letter(c, variant) for c in text]
    if not all(out):
        return m.group(0)
    return f'<mi mathvariant="normal">{"".join(out)}</mi>' if len(text) > 1 else f"<mi>{''.join(out)}</mi>"


def char_style(ch: str) -> str | None:
    """The letter style a page character shows: 'script', 'fraktur', 'double-struck', 'bold', ... or None
    (a plain or italic letter, whose style the text can't tell: double-struck letters are often stored plain)."""
    try:
        n = unicodedata.name(ch)
    except ValueError:
        return None
    for variant, v in sorted(VARIANT_NAME.items(), key=lambda kv: -len(kv[1])):
        if n.startswith(f"MATHEMATICAL {v} ") or n.startswith(f"{LETTERLIKE.get(v, '-')} "):
            return variant
    return None


STYLE_CMD = {"double-struck": "mathbb", "fraktur": "mathfrak", "script": "mathcal", "bold": "mathbf"}
CMD_STYLE = {"mathbb": "double-struck", "mathfrak": "fraktur", "mathcal": "script", "mathscr": "script",
             "mathbf": "bold", "boldsymbol": "bold", "bm": "bold"}


def style_fix(latex: str, printed: str) -> tuple[str, list[str]]:
    """Where the reader wrote a letter in one style (\\mathbb{g}) and the page prints that letter only in another
    (𝔤, fraktur), the page wins: the LaTeX is rewritten. Returns (LaTeX, what changed)."""
    page = {}
    for ch in printed:
        st = char_style(ch)
        base = unicodedata.normalize("NFKC", ch)
        if st and len(base) == 1:
            page.setdefault(base, set()).add(st)
    changes = []

    def sub(m):
        cmd, letters = m.group(1), m.group(2)
        have = CMD_STYLE[cmd]
        want = {next(iter(page[c])) for c in letters if len(page.get(c, ())) == 1}
        if len(want) == 1 and (w := want.pop()) != have and w in STYLE_CMD and \
                all(page.get(c) == {w} for c in letters):
            changes.append(f"{letters}: {have} -> {w}")
            return f"\\{STYLE_CMD[w]}{{{letters}}}"
        return m.group(0)
    new = re.sub(r"\\(mathbb|mathfrak|mathcal|mathscr|mathbf|boldsymbol|bm)\s*\{\s*([A-Za-z0-9]+)\s*\}", sub, latex)
    return new, changes


# letters the reader confuses with a look-alike: (plain letter, LaTeX command). The page decides.
LOOKALIKES = (("v", "nu"), ("Y", "Upsilon"))


def lookalike_variants(latex: str) -> list[str]:
    """The reader's LaTeX with look-alike letters swapped (v for \\nu, or the other way; Y and \\Upsilon),
    one kind at a time and all together, outside words set in text (\\text{dvol}): tried only when the
    reading as written doesn't match the page, and used only if a swapped version does."""
    words = re.compile(r"(\\(?:text|mathrm|operatorname)\s*\{[^}]*\})")

    def swap(t, letter, cmd):
        plain = re.compile(r"(?<![\\a-zA-Z])" + letter + r"(?![a-zA-Z])")
        named = re.compile(r"\\" + cmd + r"(?![a-zA-Z])")
        parts = words.split(t)
        one = "".join(p if k % 2 else plain.sub(lambda m: "\\" + cmd + " ", p) for k, p in enumerate(parts))
        other = "".join(p if k % 2 else named.sub(letter, p) for k, p in enumerate(parts))
        return [x for x in (one, other) if x != t]
    out = []
    for letter, cmd in LOOKALIKES:
        out += swap(latex, letter, cmd)
    both = [latex]
    for letter, cmd in LOOKALIKES:
        both = [y for x in both for y in ([x] + swap(x, letter, cmd))]
    out += both
    # the music signs: the reader writes a printed ♯ as "#" (\#) or as \natural; tried as \sharp, the page decides
    sharp = re.sub(r"\\sharp(?=[a-zA-Z])", r"\\sharp ", SHARP_LIKE_RE.sub(r"\\sharp", latex))
    if sharp != latex:
        out = [sharp] + [v for v in out if v != sharp]
    return [v for v in dict.fromkeys(out) if v != latex][:8]


SHARP_LIKE_RE = re.compile(r"\\#|\\natural(?![a-zA-Z])")


def apply(doc, pages_md: dict, edits: dict | None = None, keep_text=None, prefix: str = "",
          more: bool = False, hold: dict | None = None, where: dict | None = None, lines=(),
          layout=None, layout_ok=(), near: dict | None = None) -> dict:
    """Put proven formulas into the document's paragraphs, list items, and headings.
    pages_md: {page: markdown} from the program (page 0 = unknown page, matched across the whole document).
    edits: {formula id: LaTeX} typed and approved by a reviewer: used as typed, in the place where the tool's own
    reading stood, even when its characters aren't the ones the page's text holds (that is often why it was asked).
    keep_text: formula ids a reviewer chose to leave as styled text (found, so later formulas stay in step,
    but not replaced).
    prefix: put before each formula id (a second reading's ids stay apart from the first's: "a3.12").
    more: a second reading after a first one: formulas already placed stay, and only what's still styled text
    is looked at.
    hold: {formula id: reason} for formulas this reading knows it can't write right (a root sign or a bar the
    characters don't show): found, so later formulas stay in step, but left as styled text.
    where: {formula id: (block index, key, start, end)} when the reading knows where each formula stands (the
    rules read it from that very place): it is checked there and nowhere else.
    lines: ids (among those in where) of equations set on lines of their own inside a paragraph, read from their
    picture: checked like a display equation (the same marks, the same number of times), since the text can't say
    where each character sits in a layout of several rows.
    layout: the document's math_layout.Review, when the layout check is on: a formula whose parts don't sit on
    the page as its reading says is found, so later formulas stay in step, but left as styled text (listed with
    "layout": True). layout_ok: formula ids a reviewer chose to use as math all the same.
    near: {formula id: "words before | words after"} for formulas carried in the tool's own copy (carried.py):
    the copy prints them in plain letters, so a place is taken only where the same words stand around it.
    Sets doc.math = {id: {...}}. Returns counts for the report."""
    edits = edits or {}
    keep_text = set(keep_text or ())
    hold = hold or {}
    formulas = []                     # (page, n, latex)
    for page in sorted(pages_md):
        for n, latex in enumerate(inline_formulas(pages_md[page])):
            formulas.append((page, n, latex))
    read_latex = {f"{prefix}{p}.{n}": latex for p, n, latex in formulas}
    latex_for = {f"{prefix}{p}.{n}": edits.get(f"{prefix}{p}.{n}", latex) for p, n, latex in formulas}
    variants = {fid: lookalike_variants(latex) for fid, latex in latex_for.items() if fid not in edits}
    uniq = sorted(set(latex_for.values()) | {v for vs in variants.values() for v in vs}
                  | {read_latex[fid] for fid in latex_for if fid in edits})
    conv = dict(zip(uniq, convert(uniq)))

    # where text lives: (block, field index) pairs, in reading order, per page
    slots = []
    for b in doc.blocks:
        if b.kind in ("para", "heading") and b.html:
            slots.append((b, None))
        elif b.kind == "list" and b.items:
            for k, it in enumerate(b.items):
                if isinstance(it, str):
                    slots.append((b, k))
        elif b.kind == "table" and getattr(b, "rows", None):
            # table cells, read row by row (a formula in a table of parameters or results)
            for ri, row in enumerate(b.rows):
                for ci, cell in enumerate(row or []):
                    if isinstance(cell, str) and cell.strip():
                        slots.append((b, (ri, ci)))

    def get(slot):
        b, k = slot
        if isinstance(k, tuple):
            v = b.rows[k[0]][k[1]] or ""
            return v if getattr(b, "html_cells", False) else _html.escape(v)
        return b.html if k is None else b.items[k]

    def put(slot, v):
        b, k = slot
        if isinstance(k, tuple):
            if not getattr(b, "html_cells", False):        # the table's cells become html, as printed
                b.rows = [[_html.escape(c) if isinstance(c, str) else c for c in row] if row else row for row in b.rows]
                b.html_cells = True
            b.rows[k[0]][k[1]] = v
        elif k is None:
            b.html = v
        else:
            b.items[k] = v

    if not more or getattr(doc, "math", None) is None:
        doc.math = {}
    counts = {"read": len(formulas), "used": 0, "not_matched": 0, "not_converted": 0, "too_simple": 0}
    unmatched = list(getattr(doc, "math_unmatched", None) or []) if more else []
    cursor = {}                        # page -> (slot index, char position)
    streams = {}
    mid = max([k for k in doc.math if isinstance(k, int)] + [-1]) + 1

    def later_takes(k, page, i, a, b, start):
        """A longer formula read just after this one whose own place holds these characters (the reader's
        "1/2r", then "G = 1/2r + λ"): the place is the longer formula's, so this one isn't put there."""
        st = streams[i]
        for page2, n2, _ in formulas[k + 1:k + 5]:
            if page2 != page:
                break
            c2 = conv.get(latex_for[f"{prefix}{page2}.{n2}"]) or {}
            if "mathml" not in c2:
                continue
            for chs2, poss2 in mathml_chars(c2["mathml"]):
                r2 = find(st, chs2, poss2, start, drawn=drawn_accents(latex_for[f"{prefix}{page2}.{n2}"]))
                if r2 and r2[0] <= a and r2[1] >= b and r2[1] - r2[0] > b - a:
                    return f"{prefix}{page2}.{n2}"
        return None

    where = where or {}
    near_of = near or {}
    layout_ok = set(layout_ok or ())
    glyph_map = {}                     # slot -> the page glyph of each character of its text as it stands now
    slot_of = {(id(b), k): i for i, (b, k) in enumerate(slots)}
    shift = {}                         # slot -> characters taken out so far by formulas placed in it

    def glyphs(i):
        if i not in glyph_map:
            glyph_map[i] = layout.stream_glyphs(slots[i][0], slots[i][1], streams[i]) if layout is not None else None
        return glyph_map[i]

    def spot(i, a, b):
        """{"rect": where the characters a to b of a text are printed}, for a picture of them, or {}."""
        gl = glyphs(i)
        return {"rect": printed_at(gl, a, b)} if gl and printed_at(gl, a, b) else {}

    for k_f, (page, n, _) in enumerate(formulas):
        fid = f"{prefix}{page}.{n}"
        latex = latex_for[fid]
        tied = None
        if fid in where:
            bi, key, wa, wb = where[fid]
            ti = slot_of.get((id(doc.blocks[bi]), key)) if 0 <= bi < len(doc.blocks) else None
            if ti is not None:
                tied = (ti, wa - shift.get(ti, 0), wb - shift.get(ti, 0))
        c = conv.get(latex) or {}
        guess = {"mathml": _compact(c["mathml"]), "speech": c.get("speech", "")} if "mathml" in c else {}
        at = {}                            # where a formula with a known place is printed
        if tied:
            if tied[0] not in streams:
                streams[tied[0]] = Stream(get(slots[tied[0]]))
            at = spot(*tied)
        if "mathml" not in c:
            counts["not_converted"] += 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "could not be read as LaTeX"} | at)
            continue
        readings = mathml_chars(c["mathml"])
        chars = readings[0][0]
        if not any(is_mathy(ch) or ch.isalpha() for ch in chars) or len(chars) < 1:
            counts["too_simple"] += 1
            continue
        if len(chars) == 1 and not is_mathy(chars[0]) and not chars[0].isalpha():
            counts["too_simple"] += 1
            continue
        cand = [i for i, (b, _) in enumerate(slots) if page == 0 or b.page == page]
        si, pos = cursor.get(page, (cand[0] if cand else 0, 0))
        order = [i for i in cand if i >= si] + [i for i in cand if i <= si]
        if page:
            # a paragraph that starts on the page before (or runs on to the next one) belongs to that page
            order += [i for i, (b, _) in enumerate(slots) if b.page in (page - 1, page + 1)]
        def search(readings, latex):
            if tied:
                i, ta, tb = tied
                if i not in streams:
                    streams[i] = Stream(get(slots[i]))
                if fid in lines:
                    st = streams[i]
                    printed = "".join(st.raw[x] for x in range(ta, tb) if x == ta or st.tok[x] != st.tok[x - 1])
                    cm = (conv.get(latex) or {}).get("mathml")
                    ok = cm and 0 <= ta < tb <= len(st.chars) and display_matches(latex, cm, printed)
                    return (i, (ta, tb, ["layout"])) if ok else None
                for chs, poss in readings:
                    r = find(streams[i], chs, poss, ta, drawn=drawn_accents(latex), known_math=True)
                    if r and r[0] == ta and r[1] == tb:
                        return i, r
                return None
            for k_try, i in enumerate(order):
                if i not in streams:
                    streams[i] = Stream(get(slots[i]))
                st = streams[i]
                start = pos if i == si and k_try == 0 else 0
                for chs, poss in readings:
                    if fid in near_of:
                        r = find(st, chs, poss, start, drawn=drawn_accents(latex), known_math=True)
                        tries = 0
                        while r and not _near_ok(st, r[0], r[1], near_of[fid]) and tries < 50:
                            r = find(st, chs, poss, r[0] + 1, drawn=drawn_accents(latex), known_math=True)
                            tries += 1
                        if r and tries < 50:
                            return i, r
                        continue
                    r = find(st, chs, poss, start, drawn=drawn_accents(latex))
                    if r:
                        return i, r
            return None
        hit = search(readings, latex)
        if not hit:
            # a look-alike letter misread (v for ν): the page's letter is used when that makes it match
            for v in variants.get(fid, ()):
                cv = conv.get(v) or {}
                if "mathml" in cv:
                    hit = search(mathml_chars(cv["mathml"]), v)
                    if hit:
                        latex, c, readings = v, cv, mathml_chars(cv["mathml"])
                        break
        if not hit and fid in edits:
            # a person's LaTeX goes where the tool's reading stood
            if tied and 0 <= tied[1] < tied[2] <= len(streams[tied[0]].chars):
                hit = tied[0], (tied[1], tied[2], ["layout"])
            elif not tied and "mathml" in (conv.get(read_latex[fid]) or {}):
                hit = search(mathml_chars(conv[read_latex[fid]]["mathml"]), read_latex[fid])
        if not hit:
            counts["not_matched"] += 1
            loose = any(find(streams[i], chs, poss, 0, strict=False) for i in order if i in streams
                        for chs, poss in readings)
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "its accents, or which characters are raised or lowered, differ from the page"
                              if loose else "its characters differ from the page"} | guess | at)
            continue
        i, (a, bnd, notes) = hit
        st = streams[i]
        longer = None if tied else later_takes(k_f, page, i, a, bnd, pos if i == si else 0)
        if longer:
            counts["not_matched"] += 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": f"its characters are part of a longer formula read after it ({longer})"} | guess | spot(i, a, bnd))
            continue
        res = cut(st, a, bnd, mid)
        off_place = None
        at = at or spot(i, a, bnd)
        if layout is not None and fid not in hold and fid not in edits and fid not in keep_text and fid not in layout_ok:
            if glyphs(i) is not None:
                off_place = layout.inline(glyph_map[i][a:bnd], c["mathml"])
        if (fid in hold or off_place) and fid not in edits and fid not in keep_text:
            ahead = sum(len(streams[x].chars) for x in order[:order.index(i)]) if i != si and not tied else 0
            if ahead < 2500 and not tied:
                cursor[page] = (i, bnd)
            counts["held"] = counts.get("held", 0) + 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": hold.get(fid) or off_place, "held": True,
                              "orig_text": _html.unescape(re.sub(r"<[^>]+>", "", res[1])) if res else "",
                              "near": _near(res[0], mid) if res else ""}
                             | guess | at | ({"layout": True} if fid not in hold else {}))
            if fid not in hold:
                counts["layout"] = counts.get("layout", 0) + 1
            continue
        if fid in keep_text:
            ahead = sum(len(streams[x].chars) for x in order[:order.index(i)]) if i != si and not tied else 0
            if ahead < 2500 and not tied:
                cursor[page] = (i, bnd)
            counts["kept_as_text"] = counts.get("kept_as_text", 0) + 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "you chose to leave it as styled text", "kept": True,
                              "orig_text": _html.unescape(re.sub(r"<[^>]+>", "", res[1])) if res else ""}
                             | ({"held": True} if fid in hold else {}) | guess | at)
            continue
        if not res:
            counts["not_matched"] += 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "it is part of a link"} | guess | at)
            continue
        new_html, orig_html = res
        put(slots[i], new_html)
        streams[i] = Stream(new_html)
        if glyph_map.get(i) is not None:
            glyph_map[i] = glyph_map[i][:a] + [None] + glyph_map[i][bnd:]
            if len(glyph_map[i]) != len(streams[i].chars):
                del glyph_map[i]                 # lined up afresh when the next formula of this text is checked
        shift[i] = shift.get(i, 0) + (bnd - a) - 1
        # continue after the placeholder: count characters before it
        ph = PLACEHOLDER.format(mid)
        # move on from here, unless this was far ahead (a short formula whose own place wasn't found):
        # then the next formulas are still looked for from where we were
        ahead = sum(len(streams[x].chars) for x in order[:order.index(i)]) if i != si and not tied else 0
        if ahead < 2500 and not tied:
            cursor[page] = (i, len(Stream(new_html.split(ph)[0]).chars))
        doc.math[mid] = {"id": fid, "page": page, "latex": latex, "mathml": _compact(c["mathml"]),
                         "speech": c.get("speech", ""), "orig_html": orig_html,
                         "orig_text": _html.unescape(re.sub(r"<[^>]+>", "", orig_html)),
                         "near": _near(new_html, mid),
                         "edited": fid in edits, "read_latex": read_latex[fid],
                         "check": unchecked(c["mathml"]) + [n for n in notes if n not in unchecked(c["mathml"])]} | at
        counts["used"] += 1
        mid += 1
    doc.math_unmatched = unmatched
    return counts


def printed_at(glyphs: list, a: int, b: int) -> list | None:
    """[page, x0, y0, x1, y1] of the characters a to b of a text, from the page glyph of each one. When some have no
    known place, the characters just before and after them are taken in too, so the formula is still in the picture."""
    known = lambda i: 0 <= i < len(glyphs) and glyphs[i] is not None
    idx = [i for i in range(a, b) if known(i)]
    if len(idx) < b - a:
        idx += [i for i in (next((i for i in range(a - 1, a - 13, -1) if known(i)), None),
                            next((i for i in range(b, b + 12) if known(i)), None)) if i is not None]
    if not idx:
        return None
    # a character can be lined up with its look-alike elsewhere on the page: the text around says which place is right
    near = [glyphs[i] for i in {*idx, *range(max(0, a - 12), min(len(glyphs), b + 12))} if glyphs[i] is not None]
    box = lambda g: g.at if g.turned and g.at else g.rect
    beside = lambda g: sum(h.page == g.page and abs(box(h)[1] - box(g)[1]) < 40 for h in near)
    most = max(beside(glyphs[i]) for i in idx)
    gs = [glyphs[i] for i in idx if beside(glyphs[i]) * 3 > most]
    page = min(g.page for g in gs)
    boxes = [box(g) for g in gs if g.page == page]
    return [page, *(round(f(r[k] for r in boxes), 1) for k, f in enumerate((min, min, max, max)))]


def _near_ok(st, a: int, b: int, near: str) -> bool:
    """The words just before or just after printed characters a..b of a stream are the formula's own nearby
    words ("before | after", as _near writes them)."""
    from . import remembered
    def text(rng):
        return "".join((" " if st.space_before[k] else "") + st.raw[k] for k in rng)
    got = remembered.near_words(text(range(0, a)) + " ", " " + text(range(b, len(st.chars))))
    want_b, _, want_a = (near or "").partition("|")
    got_b, _, got_a = got.partition("|")
    if not (want_b.strip() or want_a.strip()):
        return False
    return (want_b.strip() and got_b.strip() == want_b.strip()) or (want_a.strip() and got_a.strip() == want_a.strip())


def _near(html: str, mid: int) -> str:
    """The words just before and after a formula's place (remembered fixes tell look-alike formulas apart by them)."""
    ph = PLACEHOLDER.format(mid)
    if ph not in html:
        return ""
    from . import remembered
    def text(h):
        return _html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"\x00MATH:\d+\x00", " ", h)))
    before, after = html.split(ph, 1)
    return remembered.near_words(text(before), text(after))


DISPLAY_RE = re.compile(r"\$\$(.+?)\$\$", re.S)
DISPLAY_NUM_RE = re.compile(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*(?:\\tag\*?\{\s*\(?|\(\s*(?:\\(?:text|mathrm)\s*\{)?)"
                            r"([A-Z]?\.?\d{1,3}(?:\.\d{1,3}){0,2}[a-z]?)\s*\}?\s*\)?\s*\}?\s*\.?\s*$")


def unnumbered_displays(md: str) -> list[str]:
    """Display equations ($$...$$) of a page's markdown that carry no equation number."""
    return [m.group(1).strip() for m in DISPLAY_RE.finditer(md) if not DISPLAY_NUM_RE.search(m.group(1).strip())]


def display_formulas(md: str) -> list[tuple[str, str]]:
    """The numbered display equations ($$...$$) of a page's markdown: (equation number, LaTeX without it)."""
    out = []
    for m in DISPLAY_RE.finditer(md):
        latex = m.group(1).strip()
        n = DISPLAY_NUM_RE.search(latex)
        if n:
            out.append((n.group(1), latex[:n.start()].strip()))
    return out


def _marks(text: str) -> Counter:
    return Counter(f for ch in text for f in fold(ch))


BIG_OPS = {"∑": r"\\sum", "∏": r"\\prod", "∐": r"\\coprod", "∫": r"\\int", "∬": r"\\iint", "∭": r"\\iiint",
           "∮": r"\\oint", "⋃": r"\\bigcup", "⋂": r"\\bigcap", "⨁": r"\\bigoplus", "⨂": r"\\bigotimes"}
DRAWN_PIECES = {chr(c) for c in range(0x239B, 0x23B4)} | {"⎪"}     # pieces of tall brackets and braces
QED = set("□∎")


def _count(pattern: str, latex: str) -> int:
    return len(re.findall(pattern + r"(?![a-zA-Z])", latex))


# arrows a page builds from pieces: a long or labelled arrow as dashes and an arrowhead (−−→), a hook arrow as a
# hook and an arrow (↩→). Only as many as the LaTeX has such arrows, and only these exact runs.
ARROW_RUNS = ((r"\\(?:xrightarrow|longrightarrow)", re.compile(r"-+→"), "→"),
              (r"\\(?:xleftarrow|longleftarrow)", re.compile(r"←-+"), "←"),
              (r"\\(?:implies|Longrightarrow)", re.compile(r"=+⇒"), "⟹"),
              (r"\\(?:impliedby|Longleftarrow)", re.compile(r"⇐=+"), "⟸"),
              (r"\\(?:iff|Longleftrightarrow)", re.compile(r"⇐=*⇒"), "⟺"),
              (r"\\longleftrightarrow", re.compile(r"←-*→"), "⟷"),
              (r"\\cong", re.compile(r"~="), "≅"),          # (set as a tilde over an equals sign)
              (r"\\hookrightarrow", re.compile(r"↩→"), "↪"),
              (r"\\hookleftarrow", re.compile(r"←↪"), "↩"))
# a big-delimiter font whose glyphs come out as plain ASCII: tall [ ] as " #, a big ∏ as !
BIG_FONT_GLYPHS = ((r"\\left\s*\[", '"', "["), (r"\\right\s*\]", "#", "]"), (r"\\prod", "!", "∏"))


def _drawn_arrows(latex: str, printed: str) -> str:
    for cmd, run, arrow in ARROW_RUNS:
        n = _count(cmd, latex)
        if n:
            printed = run.sub(arrow, printed, count=n)
    for cmd, glyph, ch in BIG_FONT_GLYPHS:
        n = len(re.findall(cmd, latex))
        if n and printed.count(glyph) <= n and ch not in printed:
            printed = printed.replace(glyph, ch)
    return printed


def _struck(m) -> str:
    one = unicodedata.normalize("NFC", m.group(1) + "\u0338")
    return one if len(one) == 1 else m.group(0)


def _whole_signs(printed: str) -> str:
    """Signs a page builds from pieces, as the one sign they print: a tall bar set as three or more short bars
    in a row, and a struck-through sign set as a slash and then the sign (TeX's \\not: ≠ as "̸" and "=")."""
    printed = re.sub(r"\|{3,}", "|", printed)
    printed = re.sub("[\u2016\u2225]{2,}", "\u2016", printed)      # (a tall double bar, in pieces too)
    if "\u0338" in printed:
        printed = re.sub("(\\S)\u0338", _struck, printed)
        printed = re.sub("\u0338\\s*(\\S)", _struck, printed)
    return printed


def display_matches(latex: str, mathml: str, printed_text: str) -> bool:
    """A display equation's reading shows exactly the printed marks (the same marks, the same number of times),
    allowing only for marks a PDF draws as lines or pictures instead of storing them as characters: over- and
    underlines, wide hats and tildes, big operators (∑, ∫), and stretched brackets and braces (which the page
    may store as pieces, or not at all). Every other printed character must be in the formula, and nothing else."""
    try:
        shown_t = _dots(_whole_signs("".join(mathml_chars(mathml)[0][0]))).replace("◻", "□")
    except Exception:                                  # noqa: BLE001  MathML the parser refuses never matches
        return False
    whole = _whole_signs(printed_text)
    # a bar one size up is set as two short bars in a row: such a pair may be one bar
    pairs2 = len(re.findall(r"(?<!\|)\|\|(?!\|)", whole)) if re.search(r"\\left|\\right|\\middle|\\[bB]igg?", latex) else 0
    printed_t = _dots("".join(fold(ch) for ch in whole)).replace("◻", "□")
    printed_t = _drawn_arrows(latex, printed_t)
    if not re.search(r"\\(square|Box)(?![a-zA-Z])", latex):
        printed_t = "".join(ch for ch in printed_t if ch not in QED)    # an end-of-proof box, not the formula's
    shown_t = shown_t.replace("⟶", "→").replace("⟵", "←")
    shown, printed = Counter(shown_t), Counter(printed_t)
    tall = re.search(r"\\left|\\[bB]igg?|\\begin\{[a-zA-Z]*(?:cases|matrix)\}", latex)
    if tall:
        for ch in DRAWN_PIECES:
            printed.pop(ch, None)
    for _ in range(_count(r"\\mapsto", latex)):          # ↦ printed as a bar and an arrow
        if printed["→"] > shown["→"]:
            printed["→"] -= 1
    if re.search(r"\\(?:under|over)brace(?![a-zA-Z])", latex):
        for ch in "⏞⏟⎴⎵":                             # a horizontal brace: drawn, or stored as its tips
            printed.pop(ch, None)
            shown.pop(ch, None)
    printed = +printed
    extra = shown - printed
    if "‾" in extra and re.search(r"\\(underline|overline|bar|widehat|widetilde|hat)(?![a-zA-Z])", latex):
        del extra["‾"]
    wide = WIDE_ACCENT_RE.findall(latex)               # hats and tildes that may be drawn (see drawn_accents)
    allow = {"^": sum(1 for w in wide if "hat" in w), "~": sum(1 for w in wide if "tilde" in w)}
    allow.update({op: _count(cmd, latex) for op, cmd in BIG_OPS.items()})
    for ch, n in allow.items():
        if ch in extra and extra[ch] <= n:
            del extra[ch]
    stretch = 2 * _count(r"\\left", latex) + 2 * _count(r"\\[bB]igg?[lr]?", latex) \
        + _count(r"\\begin\{[a-z]*cases\}", latex) + 2 * _count(r"\\begin\{[pbvBV]matrix\}", latex) \
        + (_count(r"\\mid", latex) + _count(r"\\middle", latex) if "\\left" in latex else 0)
    brackets = sum(n for ch, n in extra.items() if ch in "()[]{}|")
    pairs = extra["("] == extra[")"] and extra["("] <= 2 and brackets == 2 * extra["("]   # plain ( ) drawn tall
    if brackets and (brackets <= stretch or pairs):
        extra = Counter({ch: n for ch, n in extra.items() if ch not in "()[]{}|"})
    left = printed - shown
    if left and set(left) == {"|"} and left["|"] <= pairs2:
        left = Counter()
    return not extra and not left


def _letters(text: str) -> str:
    return "".join(sorted(c for ch in text for c in fold(ch) if c.isalnum()))


def _place_by_content(doc, eqs, found, unnum, conv, edits, keep_text, counts, layout=None, layout_ok=()) -> None:
    """The article's own LaTeX, for equations whose number in this copy differs from the source's (a journal
    renumbers, an appendix counts on, a later version adds an equation): an equation still shown as a picture
    takes the one formula of the source that shows exactly its printed marks. Only when a single formula of
    the whole source does, on a nearby page, and the equation is long enough for that to be no coincidence."""
    used = {f.get("id") for f in doc.math.values()}
    # (a person's LaTeX goes where the source's own formula matches)
    pool = [(fid, page, read if fid in edits else latex) for fid, page, _, read, latex in found
            if fid not in used and fid not in keep_text]
    pool += [(fid, page, read if fid in edits else latex) for fid, page, read, latex in unnum if fid not in keep_text]
    left = [b for b in eqs if not getattr(b, "math", None) and not getattr(b, "math_kept", False) and b.text]
    if not pool or not left:
        return
    shown = {}
    for fid, page, latex in pool:
        c = conv.get(latex) or {}
        if "mathml" not in c or latex in shown:
            continue
        try:
            shown[latex] = _letters("".join(mathml_chars(c["mathml"])[0][0]))
        except Exception:                               # noqa: BLE001
            continue
    for b in left:
        key = _letters(b.text)
        if len(key) < 8:
            continue
        hits = [(fid, page, latex) for fid, page, latex in pool
                if shown.get(latex) == key and display_matches(latex, conv[latex]["mathml"], b.text)]
        if not hits or len({h[2] for h in hits}) != 1:
            continue
        fid, page, latex = min(hits, key=lambda h: abs((h[1] or 0) - (b.page or 0)))
        if page and abs(page - (b.page or 0)) > 2:
            continue
        pool = [h for h in pool if h[0] != fid]
        read, latex = latex, edits.get(fid, latex)
        c = conv.get(latex) or {}
        if "mathml" not in c:
            continue
        off_place = layout.display(b, c["mathml"]) if layout is not None and fid not in edits \
            and fid not in layout_ok else None
        if off_place:
            counts["layout"] = counts.get("layout", 0) + 1
            doc.math_unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read, "display": True,
                                       "why": off_place, "layout": True, "orig_text": b.text,
                                       "mathml": _compact(c["mathml"]), "speech": c.get("speech", "")})
            b.math_off_place = fid
            continue
        for u in [u for u in doc.math_unmatched if u.get("id") == fid and not u.get("kept")]:
            doc.math_unmatched.remove(u)                # it was tried under its number first, and missed
            counts["not_matched"] = max(0, counts["not_matched"] - 1)
        f = {"id": fid, "page": page, "latex": latex, "read_latex": read, "display": True,
             "mathml": _compact(c["mathml"]), "speech": c.get("speech", ""), "orig_html": "", "orig_text": b.text,
             "edited": fid in edits, "by_content": True,
             "check": sorted(set(unchecked(c["mathml"]) + ["layout"]))}
        if getattr(b, "eq_rect", None) and b.page:
            f["rect"] = [b.page, *(round(float(v), 1) for v in b.eq_rect)]
        doc.math[fid] = f
        b.math = f
        counts["used"] += 1
        counts["by_content"] = counts.get("by_content", 0) + 1


def apply_display(doc, pages_md: dict, edits: dict | None = None, keep_text=None, prefix: str = "",
                  by_content: bool = False, layout=None, layout_ok=()) -> dict:
    """Numbered display equations: the reader's version replaces the picture of the equation when it shows
    exactly the printed characters (the same marks, the same number of times; the page's text layer can't
    say where each one sits in a 2-D layout, so a person may still check it). Matched by equation number.
    Adds the formulas to doc.math (ids "d<page>.<number>", after prefix) and sets block.math for the renderer.
    An equation a first reading already placed (or a person kept as a picture) is left alone.
    layout, layout_ok: as in apply; an equation whose reading doesn't sit as it is printed stays a picture."""
    edits, keep_text = edits or {}, set(keep_text or ())
    layout_ok = set(layout_ok or ())
    eqs = [b for b in doc.blocks if b.kind == "equation" and b.caption]
    found = []
    for page in sorted(pages_md):
        for num, latex in display_formulas(pages_md[page]):
            fid = f"{prefix}d{page}.{num}"
            found.append((fid, page, num, latex, edits.get(fid, latex)))
    counts = {"read": len(found), "used": 0, "not_matched": 0, "not_converted": 0}
    unnum = []
    for page in sorted(pages_md):
        for k, latex in enumerate(unnumbered_displays(pages_md[page])):
            fid = f"{prefix}u{page}.{k}"
            unnum.append((fid, page, latex, edits.get(fid, latex)))
    uniq = sorted({x[4] for x in found} | {x[3] for x in unnum} | {x[-2] for x in found + unnum if x[0] in edits})
    uniq = sorted(set(uniq) | {v for u in uniq for v in lookalike_variants(u)})
    conv = dict(zip(uniq, convert(uniq))) if uniq else {}
    if not hasattr(doc, "math") or doc.math is None:
        doc.math = {}
    if not hasattr(doc, "math_unmatched") or doc.math_unmatched is None:
        doc.math_unmatched = []
    taken = set()
    for fid, page, num, read, latex in found:
        cands = [b for b in eqs if b.caption == num and id(b) not in taken and not getattr(b, "math", None)
                 and not getattr(b, "math_kept", False)]
        b = min(cands, key=lambda x: abs((x.page or 0) - page), default=None) if cands else None
        if b is None or (page and abs((b.page or 0) - page) > 1):
            continue                                  # no picture of this equation in the copy: nothing to replace
        taken.add(id(b))
        entry = {"id": fid, "page": page, "latex": latex, "read_latex": read, "display": True}
        if getattr(b, "eq_rect", None) and b.page:
            entry["rect"] = [b.page, *(round(float(v), 1) for v in b.eq_rect)]
        c = conv.get(latex) or {}
        if "mathml" not in c:
            counts["not_converted"] += 1
            doc.math_unmatched.append(entry | {"why": "could not be read as LaTeX"})
            continue
        # an equation put back in a reading of the tool's own copy (carried.restore_equations): the copy prints it
        # only as a picture, and this LaTeX is the one its first reading proved against the original's page
        ok = bool(getattr(b, "carried", False) and prefix == "k") or display_matches(latex, c["mathml"], b.text or "")
        if not ok and fid not in edits:
            # a look-alike letter misread (v for ν): the page's letter is used when that makes it match
            for v in lookalike_variants(latex):
                if "mathml" in (conv.get(v) or {}) and display_matches(v, conv[v]["mathml"], b.text or ""):
                    latex, c, ok = v, conv[v], True
                    entry["latex"] = v
                    break
        if not ok and fid not in edits:                # (a person's LaTeX is used as typed)
            counts["not_matched"] += 1
            doc.math_unmatched.append(entry | {"why": "its characters differ from the page", "orig_text": b.text or "",
                                               "mathml": _compact(c["mathml"]), "speech": c.get("speech", "")})
            continue
        if fid in keep_text:
            counts["kept_as_text"] = counts.get("kept_as_text", 0) + 1
            doc.math_unmatched.append(entry | {"why": "you chose to leave it as styled text", "kept": True,
                                               "orig_text": b.text})
            b.math_kept = True
            continue
        off_place = layout.display(b, c["mathml"]) if layout is not None and fid not in edits \
            and fid not in layout_ok else None
        if off_place:
            counts["not_matched"] += 1
            counts["layout"] = counts.get("layout", 0) + 1
            doc.math_unmatched.append(entry | {"why": off_place, "layout": True, "orig_text": b.text,
                                               "mathml": _compact(c["mathml"]), "speech": c.get("speech", "")})
            # the picture stays. A rules reading may still take it; the models are not asked to read it again
            # (that would add their time to the document)
            b.math_off_place = fid
            continue
        f = entry | {"mathml": _compact(c["mathml"]), "speech": c.get("speech", ""), "orig_html": "",
                     "orig_text": b.text, "edited": fid in edits,
                     "check": sorted(set(unchecked(c["mathml"]) + ["layout"]))}
        doc.math[fid] = f
        b.math = f
        counts["used"] += 1
    if by_content:
        _place_by_content(doc, eqs, found, unnum, conv, edits, keep_text, counts, layout, layout_ok)
    # Display equations without a number: printed as a paragraph of their own (the tool doesn't cut them out).
    # The reading is used when it shows exactly that paragraph's marks (same allowances as above); the
    # paragraph's text is kept as the original for the word-for-word check.
    paras = [b for b in doc.blocks if b.kind == "para" and b.html and not PLACEHOLDER_RE.search(b.html)]
    next_mid = max([k for k in doc.math if isinstance(k, int)] + [-1]) + 1
    for fid, page, read, latex in unnum:
        c = conv.get(latex) or {}
        if "mathml" not in c:
            continue
        tries = [(latex, c)] + ([(v, conv[v]) for v in lookalike_variants(latex) if "mathml" in (conv.get(v) or {})]
                                if fid not in edits else [])
        hit = None
        for b in paras:
            if page and abs((b.page or 0) - page) > 1:
                continue
            text = _html.unescape(re.sub(r"<[^>]+>", "", b.html)).strip()
            if not text or sum(1 for ch in text if is_mathy(ch)) < 2:
                continue
            for lx, cv in tries:
                # (a person's LaTeX goes where the tool's own reading matched)
                shown = (read, conv.get(read) or {}) if fid in edits else (lx, cv)
                if "mathml" in shown[1] and display_matches(shown[0], shown[1]["mathml"], text):
                    hit = (b, text, lx, cv)
                    break
            if hit:
                break
        if not hit:
            continue
        b, text, lx, cv = hit
        paras.remove(b)
        if fid in keep_text:
            counts["kept_as_text"] = counts.get("kept_as_text", 0) + 1
            doc.math_unmatched.append({"id": fid, "page": page, "latex": lx, "read_latex": read, "display": True,
                                       "why": "you chose to leave it as styled text", "kept": True, "orig_text": text})
            continue
        doc.math[next_mid] = {"id": fid, "page": page, "latex": lx, "read_latex": read, "display": True,
                              "block": True, "mathml": _compact(cv["mathml"]), "speech": cv.get("speech", ""),
                              "orig_html": b.html, "orig_text": text, "edited": fid in edits,
                              "check": sorted(set(unchecked(cv["mathml"]) + ["layout"]))}
        gl = layout.stream_glyphs(b, None, Stream(b.html)) if layout is not None else None
        if gl and printed_at(gl, 0, len(gl)):
            doc.math[next_mid]["rect"] = printed_at(gl, 0, len(gl))
        b.html = PLACEHOLDER.format(next_mid)
        next_mid += 1
        counts["used"] += 1
        counts["unnumbered"] = counts.get("unnumbered", 0) + 1
    return counts


def fix_styles(doc) -> int:
    """After both readings: letters the reader set in the wrong style (double-struck for a fraktur letter that
    the page prints as 𝔤) are corrected from the page. A person's own edit is left alone. Returns how many
    formulas changed."""
    todo = {}
    for f in (getattr(doc, "math", None) or {}).values():
        if f.get("edited"):
            continue
        new, changes = style_fix(f["latex"], f.get("orig_text", ""))
        if changes:
            todo[id(f)] = (f, new, changes)
    if not todo:
        return 0
    uniq = sorted({new for _, new, _ in todo.values()})
    conv = dict(zip(uniq, convert(uniq)))
    n = 0
    for f, new, changes in todo.values():
        c = conv.get(new) or {}
        if "mathml" not in c or Counter(mathml_chars(c["mathml"])[0][0]) != Counter(mathml_chars(f["mathml"])[0][0]):
            continue                                   # the same characters, only their style may change
        f.update(latex=new, mathml=_compact(c["mathml"]), speech=c.get("speech", f.get("speech", "")),
                 style_fixed=changes)
        n += 1
    return n


def unchecked(mathml: str) -> list[str]:
    """What the letter-by-letter match can't prove for a formula, so a person may want to look:
    'style' (script, double-struck, bold, or fraktur letters: the PDF's text doesn't say) and
    'layout' (where accents, fraction parts, and roots sit). find() can add 'scripts' (the page's text
    doesn't mark which characters are raised or lowered)."""
    out = []
    if re.search(r'mathvariant="(?!normal|italic)[^"]+"', mathml):
        out.append("style")
    if re.search(r"<m(?:over|under|underover|frac|sqrt|root)\b", mathml):
        out.append("layout")
    return out


def render_inline(h: str, math: dict, for_pdf: bool) -> str:
    """Placeholders -> the formula. HTML: MathML (with the original text kept for the word-for-word check).
    PDF: the original printed characters, tagged as a Formula whose Alt is the spoken text."""
    def sub(m):
        f = math.get(int(m.group(1)))
        if not f:
            return ""
        cls = "imath imath-block" if f.get("block") else "imath"
        if f.get("scanned"):
            cls += " imath-scan"                         # read from a scanned page's picture (allowed_changes)
        if f.get("edited"):
            cls += " imath-reviewed"                     # its LaTeX was typed and approved by a person
        if len(f.get("orig_text") or "") > 60:
            cls += " imath-long"                         # may wrap: kept on one line it can run off the page
        if for_pdf:
            return (f'<span class="{cls}" data-formula-alt="{_html.escape(f["speech"])}">{f["orig_html"]}</span>')
        mm = f["mathml"].replace("<math ", f'<math alttext="{_html.escape(f["speech"])}" ', 1)
        if f.get("block") and 'display="block"' not in mm:
            mm = mm.replace("<math ", '<math display="block" ', 1)
        focus = ' tabindex="0"' if f.get("block") else ""     # a wide one scrolls sideways: reachable by Tab
        return f'<span class="{cls}"{focus} data-a11y-original="{_html.escape(f["orig_text"])}">{mm}</span>'
    return PLACEHOLDER_RE.sub(sub, h)
