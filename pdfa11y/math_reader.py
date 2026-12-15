"""Math reading: inline formulas become real math (MathML in the HTML, a Formula tag with spoken text in the PDF).

A math-reading program (Marker with its Surya formula model, run as a separate program) reads the pages as LaTeX.
Its reading is used for a formula only when it is proven against the PDF's own text: every letter, digit,
and symbol of the formula, in order, must be the ones printed on the page, nothing added and nothing left out,
and raised and lowered characters must be raised and lowered in the same places. Anything that doesn't pass
stays exactly as it is today (styled text) and is counted, so the word-for-word rule can't be broken by a
misreading. The structure (what is a fraction, a subscript, a square root) and the spoken text come from the
LaTeX; the characters come from the PDF.

Switched on by the admin (it is off by default). Settings, from the environment:
  MATH_READER          "none" (default) or "marker"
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


def enabled() -> bool:
    return os.environ.get("MATH_READER", "none").strip().lower() == "marker"


# ---------------------------------------------------------------- characters

MATH_RANGES = ((0x1D400, 0x1D7FF), (0x0370, 0x03FF), (0x2200, 0x22FF), (0x2190, 0x21FF), (0x27C0, 0x27EF),
               (0x2980, 0x29FF), (0x2A00, 0x2AFF), (0x2100, 0x214F))
# characters that are the same mark in print, however the PDF or the LaTeX spells them
FOLD = {"ϵ": "ε", "ϕ": "φ", "ϑ": "θ", "ϱ": "ρ", "ϖ": "π", "ς": "σ", "−": "-", "–": "-", "∗": "*", "⋆": "*",
        "′": "'", "’": "'", "∶": ":", "∣": "|", "‖": "||", "∥": "||", "·": "⋅", "∙": "⋅", "…": "...", "⋯": "⋅⋅⋅", "―": "‾", "⁃": "-",
        "˜": "~", "̃": "~", "ˆ": "^", "̂": "^", "¯": "‾", "̄": "‾", "‾": "‾", "˙": "˙", "̇": "˙", "⟨": "〈", "⟩": "〉",
        "∖": "\\", "√": "", "ı": "i", "ȷ": "j", "ℏ": "ħ", "∼": "~", "‐": "-", "＝": "="}
# marks MathML writes that the page doesn't print as a character
SILENT = set("⁡⁢⁣⁤​  \t\n")


def fold(ch: str) -> str:
    """One printed character -> the comparison form (maybe several characters, maybe none)."""
    if ch in SILENT:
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
    """1-based pages that print math: math fonts, or math letters and symbols in the text.
    MATH_READER_PAGES=all reads every page (for fonts this test doesn't know)."""
    import pymupdf
    out = []
    if os.environ.get("MATH_READER_PAGES", "").strip().lower() == "all":
        with pymupdf.open(pdf_path) as d:
            return list(range(1, len(d) + 1))
    font_re = re.compile(r"CMMI|CMSY|CMEX|MSBM|MSAM|Math|STIX|Cambria|Symbol|rsfs|eufm|LMMono|MnSymbol|TXMI|PXMI", re.I)
    with pymupdf.open(pdf_path) as d:
        for i, page in enumerate(d):
            fonts = " ".join(f[3] for f in page.get_fonts())
            text = page.get_text()
            if font_re.search(fonts) or sum(1 for c in text if is_mathy(c)) >= 3:
                out.append(i + 1)
    return out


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


def cache_get(key: str) -> dict | None:
    """An earlier reading of the same PDF: {"pages": {page: markdown}, "seconds": ...}, or None."""
    p = _cache_file(key)
    try:
        with open(p, encoding="utf-8") as f:
            got = json.load(f)
        os.utime(p)                    # kept as long as it is used (deleted after the retention period otherwise)
        return got if got.get("pages") else None
    except (OSError, ValueError, TypeError):
        return None


def cache_put(key: str, pages_md: dict, seconds: float) -> None:
    p = _cache_file(key)
    if not p or not pages_md:
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"pages": {str(k): v for k, v in pages_md.items()}, "seconds": seconds}, f, ensure_ascii=False)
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
            return [(c, pos) for c in (e.text or "") for c in [c]]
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
        for c, p in r:
            for f in fold(c):
                chars.append(f)
                poss.append(p)
        res.append((chars, poss))
    return res


# ---------------------------------------------------------------- the page's text

TOKEN_RE = re.compile(r"<[^>]+>|&[#\w]+;|\x00[^\x00]*\x00|.", re.S)


class Stream:
    """A block's inline HTML as tokens, plus the printed characters (folded) with their token and level."""

    def __init__(self, h: str):
        self.tokens = TOKEN_RE.findall(h)
        self.chars, self.tok, self.level, self.mathy = [], [], [], []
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
            if t.startswith("\x00"):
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
    """Raised and lowered characters on the page must be raised and lowered in the formula, and the other way
    round (the outermost level: the page's text doesn't show a script inside a script). Positions inside
    fractions, roots, and accents ('?') can't be compared and are accepted. Returns True, False, or
    "unmarked" when the page's text marks nothing as raised or lowered here (some PDFs store a subscript as
    an ordinary character), so it can't say."""
    if any(fp and "?" not in fp for fp in formula_pos) and not any(page_levels):
        return "unmarked"
    for pl, fp in zip(page_levels, formula_pos):
        if "?" in fp:
            continue
        if bool(pl) != bool(fp):
            return False
        if pl and fp and pl[0] != fp[0]:            # the page can't show a script inside a script
            return False
    return True


WORD_RE = re.compile(r"[A-Za-z]")


def find(stream: Stream, chars: list[str], poss: list, start: int, strict: bool = True):
    """First place at or after printed character `start` where the formula's characters are printed.
    Returns (begin, end, notes) in stream.chars, or None. notes lists what couldn't be compared ("scripts").
    strict=False skips the raised/lowered and accent checks (only to explain a mismatch)."""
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
        ok = any(stream.mathy[i:j])
        if strict:
            ok = ok and sorted(c for c in stream.chars[i:j] if c in ACCENTS and c not in BARS) == accents
            lv = _levels_agree([stream.level[k] for k in inner], kposs)
            if lv == "unmarked":
                notes.append("scripts")
            ok = ok and bool(lv)
        # don't take part of an ordinary word: a plain letter at either edge must not run on into another one
        if ok and i > 0 and not stream.space_before[i] and WORD_RE.match(stream.chars[i]) and \
                WORD_RE.match(stream.chars[i - 1]) and not stream.mathy[i] and not stream.mathy[i - 1]:
            ok = False
        if ok and j < len(stream.chars) and not stream.space_before[j] and WORD_RE.match(stream.chars[j - 1]) and \
                WORD_RE.match(stream.chars[j]) and not stream.mathy[j - 1] and not stream.mathy[j]:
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
    new = re.sub(r"<(em|strong|sub|sup|i|b|mark)>(\s*)</\1>", r"\2", new)
    orig = re.sub(r"<(em|strong|sub|sup|i|b|mark)>(\s*)</\1>", r"\2", orig)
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


def apply(doc, pages_md: dict, edits: dict | None = None, keep_text=None) -> dict:
    """Put proven formulas into the document's paragraphs, list items, and headings.
    pages_md: {page: markdown} from the program (page 0 = unknown page, matched across the whole document).
    edits: {formula id: LaTeX} typed by a reviewer (checked the same way).
    keep_text: formula ids a reviewer chose to leave as styled text (found, so later formulas stay in step,
    but not replaced).
    Sets doc.math = {id: {...}}. Returns counts for the report."""
    edits = edits or {}
    keep_text = set(keep_text or ())
    formulas = []                     # (page, n, latex)
    for page in sorted(pages_md):
        for n, latex in enumerate(inline_formulas(pages_md[page])):
            formulas.append((page, n, latex))
    read_latex = {f"{p}.{n}": latex for p, n, latex in formulas}
    latex_for = {f"{p}.{n}": edits.get(f"{p}.{n}", latex) for p, n, latex in formulas}
    uniq = sorted(set(latex_for.values()))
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

    def get(slot):
        b, k = slot
        return b.html if k is None else b.items[k]

    def put(slot, v):
        b, k = slot
        if k is None:
            b.html = v
        else:
            b.items[k] = v

    doc.math = {}
    counts = {"read": len(formulas), "used": 0, "not_matched": 0, "not_converted": 0, "too_simple": 0}
    unmatched = []
    cursor = {}                        # page -> (slot index, char position)
    streams = {}
    mid = 0
    for page, n, _ in formulas:
        fid = f"{page}.{n}"
        latex = latex_for[fid]
        c = conv.get(latex) or {}
        if "mathml" not in c:
            counts["not_converted"] += 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "could not be read as LaTeX"})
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
        hit = None
        for k_try, i in enumerate(order):
            if i not in streams:
                streams[i] = Stream(get(slots[i]))
            st = streams[i]
            start = pos if i == si and k_try == 0 else 0
            for chs, poss in readings:
                r = find(st, chs, poss, start)
                if r:
                    hit = (i, r)
                    break
            if hit:
                break
        if not hit:
            counts["not_matched"] += 1
            loose = any(find(streams[i], chs, poss, 0, strict=False) for i in order for chs, poss in readings)
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "its accents, or which characters are raised or lowered, differ from the page"
                              if loose else "its characters differ from the page"})
            continue
        i, (a, bnd, notes) = hit
        st = streams[i]
        res = cut(st, a, bnd, mid)
        if fid in keep_text:
            ahead = sum(len(streams[x].chars) for x in order[:order.index(i)]) if i != si else 0
            if ahead < 2500:
                cursor[page] = (i, bnd)
            counts["kept_as_text"] = counts.get("kept_as_text", 0) + 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "you chose to leave it as styled text", "kept": True,
                              "orig_text": _html.unescape(re.sub(r"<[^>]+>", "", res[1])) if res else ""})
            continue
        if not res:
            counts["not_matched"] += 1
            unmatched.append({"id": fid, "page": page, "latex": latex, "read_latex": read_latex[fid],
                              "why": "it is part of a link"})
            continue
        new_html, orig_html = res
        put(slots[i], new_html)
        streams[i] = Stream(new_html)
        # continue after the placeholder: count characters before it
        ph = PLACEHOLDER.format(mid)
        # move on from here, unless this was far ahead (a short formula whose own place wasn't found):
        # then the next formulas are still looked for from where we were
        ahead = sum(len(streams[x].chars) for x in order[:order.index(i)]) if i != si else 0
        if ahead < 2500:
            cursor[page] = (i, len(Stream(new_html.split(ph)[0]).chars))
        doc.math[mid] = {"id": fid, "page": page, "latex": latex, "mathml": _compact(c["mathml"]),
                         "speech": c.get("speech", ""), "orig_html": orig_html,
                         "orig_text": _html.unescape(re.sub(r"<[^>]+>", "", orig_html)),
                         "edited": fid in edits, "read_latex": read_latex[fid],
                         "check": unchecked(c["mathml"]) + [n for n in notes if n not in unchecked(c["mathml"])]}
        counts["used"] += 1
        mid += 1
    doc.math_unmatched = unmatched
    return counts


DISPLAY_RE = re.compile(r"\$\$(.+?)\$\$", re.S)
DISPLAY_NUM_RE = re.compile(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*(?:\\tag\*?\{\s*\(?|\(\s*)"
                            r"(\d{1,3}(?:\.\d{1,3}){0,2}[a-z]?)\s*\)?\s*\}?\s*\.?\s*$")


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


def apply_display(doc, pages_md: dict, edits: dict | None = None, keep_text=None) -> dict:
    """Numbered display equations: the reader's version replaces the picture of the equation when it shows
    exactly the printed characters (the same marks, the same number of times; the page's text layer can't
    say where each one sits in a 2-D layout, so a person may still check it). Matched by equation number.
    Adds the formulas to doc.math (ids "d<page>.<number>") and sets block.math for the renderer."""
    edits, keep_text = edits or {}, set(keep_text or ())
    eqs = [b for b in doc.blocks if b.kind == "equation" and b.caption]
    found = []
    for page in sorted(pages_md):
        for num, latex in display_formulas(pages_md[page]):
            fid = f"d{page}.{num}"
            found.append((fid, page, num, latex, edits.get(fid, latex)))
    counts = {"read": len(found), "used": 0, "not_matched": 0, "not_converted": 0}
    uniq = sorted({x[4] for x in found})
    conv = dict(zip(uniq, convert(uniq))) if uniq else {}
    if not hasattr(doc, "math") or doc.math is None:
        doc.math = {}
    if not hasattr(doc, "math_unmatched") or doc.math_unmatched is None:
        doc.math_unmatched = []
    taken = set()
    for fid, page, num, read, latex in found:
        cands = [b for b in eqs if b.caption == num and id(b) not in taken]
        b = min(cands, key=lambda x: abs((x.page or 0) - page), default=None) if cands else None
        if b is None or (page and abs((b.page or 0) - page) > 1):
            continue                                  # no picture of this equation in the copy: nothing to replace
        taken.add(id(b))
        entry = {"id": fid, "page": page, "latex": latex, "read_latex": read, "display": True}
        c = conv.get(latex) or {}
        if "mathml" not in c:
            counts["not_converted"] += 1
            doc.math_unmatched.append(entry | {"why": "could not be read as LaTeX"})
            continue
        shown = Counter()
        for ch in mathml_chars(c["mathml"])[0][0]:
            shown[ch] += 1
        printed = _marks(b.text or "")
        extra = shown - printed
        # Marks a PDF draws as lines rather than letters: over- and underlines, wide hats, and stretched
        # brackets (\left( ... \right), the brace of "cases"). The page's text can't show them; the person
        # checking sees "layout". Every printed character must still be in the formula, and nothing else.
        stretch = 2 * len(re.findall(r"\\left\b", latex)) + 2 * len(re.findall(r"\\[bB]igg?[lr]?\b", latex)) \
            + len(re.findall(r"\\begin\{[a-z]*cases\}", latex)) + 2 * len(re.findall(r"\\begin\{[pbvBV]matrix\}", latex))
        for ch in BARS | {"^"}:
            if ch in extra and re.search(r"\\(underline|overline|bar|widehat|widetilde|hat)\b", latex):
                del extra[ch]
        brackets = sum(n for ch, n in extra.items() if ch in "()[]{}|")
        if brackets and brackets <= stretch:
            extra = Counter({ch: n for ch, n in extra.items() if ch not in "()[]{}|"})
        if extra or (printed - shown):
            counts["not_matched"] += 1
            doc.math_unmatched.append(entry | {"why": "its characters differ from the page"})
            continue
        if fid in keep_text:
            counts["kept_as_text"] = counts.get("kept_as_text", 0) + 1
            doc.math_unmatched.append(entry | {"why": "you chose to leave it as styled text", "kept": True,
                                               "orig_text": b.text})
            continue
        f = entry | {"mathml": _compact(c["mathml"]), "speech": c.get("speech", ""), "orig_html": "",
                     "orig_text": b.text, "edited": fid in edits,
                     "check": sorted(set(unchecked(c["mathml"]) + ["layout"]))}
        doc.math[fid] = f
        b.math = f
        counts["used"] += 1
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
        if for_pdf:
            return (f'<span class="imath" data-formula-alt="{_html.escape(f["speech"])}">{f["orig_html"]}</span>')
        mm = f["mathml"].replace("<math ", f'<math alttext="{_html.escape(f["speech"])}" ', 1)
        return f'<span class="imath" data-a11y-original="{_html.escape(f["orig_text"])}">{mm}</span>'
    return PLACEHOLDER_RE.sub(sub, h)
