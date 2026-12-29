"""The author's own LaTeX, when the article is on arXiv: the first reading of the formulas.

Many mathematics and physics articles are also posted on arXiv (arxiv.org) with their LaTeX source. That source
holds every formula exactly as the authors typed it, so it is read in seconds, and it
has no misread letters. It is still only a reading: every formula goes through the same page check as every other
(math_reader.apply / apply_display), so a formula the journal changed after the arXiv version simply isn't used,
and the page's own letters and the free models (math_rules.py, formula_model.py) fill the gaps.

Steps:
  prepare(pdf)            the PDF's words, title, and first page (read once, before the rest runs alongside)
  find_id(front)          the arXiv number printed in the PDF, or a title search on arXiv's public API that must
                          also agree on an author's name and the abstract's words
  download(arxiv_id)      the source archive (in memory; only .tex files are read, never written to disk)
  build(tex)              every inline formula and display equation in order, author macros expanded, displays
                          numbered the way LaTeX numbers them
  assign_pages(items, W, P) each formula's page, by lining up the words of the LaTeX prose with the PDF's words
  read(front, log)        all of the above: {"pages": {page: markdown}, "id": ..., "log": [...]} or None

The only thing sent to arXiv is the arXiv number or the article's title (never the PDF or its text). Settings:
  MATH_ARXIV        "1" (default) to look for the source when math reading runs, "0" never to
  ARXIV_URL         https://arxiv.org (the source archives)
  ARXIV_API_URL     https://export.arxiv.org/api/query (the title search)
"""
from __future__ import annotations
import bisect
import difflib
import gzip
import io
import os
import re
import tarfile
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

MAX_ARCHIVE = 60 * 1024 * 1024
MAX_TEX = 8 * 1024 * 1024
SEARCH_WORDS = 14               # of the title, sent to arXiv's search
FEW_EQUATIONS = 10              # a document with fewer numbered equations than this...
SHORT_WAIT = 10                 # ...waits this many seconds more for the search, once the rest of it has been read
AGENT = "pdfa11y-math-reader/1.0 (accessibility remediation; arXiv source lookup)"
ID_RE = re.compile(r"arXiv\s*:\s*(\d{4}\.\d{4,5})(v\d+)?|arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(v\d+)?", re.I)


def enabled() -> bool:
    return os.environ.get("MATH_ARXIV", "1").strip() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------- finding the article on arXiv

def _get(url: str, timeout: float = 30, limit: int = MAX_ARCHIVE) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # noqa: S310 - fixed https hosts
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("arXiv answer too large")
    return data


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z]{2,}", unicodedata.normalize("NFKC", t).lower())


def prepare(pdf_path: str) -> dict:
    """What the rest needs from the PDF, read here once (the PDF library isn't safe to use from two threads, and
    the rest runs alongside the document's other work): the first pages' text, the title (metadata, or the
    largest line on page 1), any arXiv number, and every word with its page."""
    import pymupdf
    W, P = [], []
    with pymupdf.open(pdf_path) as d:
        for i, pg in enumerate(d):
            t = unicodedata.normalize("NFKC", pg.get_text()).lower().replace("-\n", "")
            for w in re.findall(r"[a-z]{2,}", t):
                W.append(w)
                P.append(i + 1)
        meta = (d.metadata or {}).get("title") or ""
        text = "\n".join(d[i].get_text() for i in range(min(2, len(d))))
        lines = []
        for b in d[0].get_text("dict")["blocks"] if len(d) else []:
            for ln in b.get("lines", []):
                t = "".join(s["text"] for s in ln["spans"]).strip()
                if t:
                    lines.append((max(s["size"] for s in ln["spans"]), ln["bbox"][1], t))
    big = max((s for s, _, _ in lines), default=0)
    printed = " ".join(t for s, _, t in sorted((x for x in lines if x[0] >= big - 0.5), key=lambda x: x[1]))
    m = ID_RE.search(text)
    aid = (m.group(1) or m.group(3)) if m else ""
    return {"text": text, "titles": [t for t in (meta.strip(), printed.strip()) if len(_words(t)) >= 3],
            "id": aid, "words": W, "word_pages": P}


def _search(title: str, api: str) -> list[dict]:
    words = " ".join(_words(title)[:SEARCH_WORDS])
    q = urllib.parse.urlencode({"search_query": f'ti:"{words}"', "max_results": 5})
    xml = _get(f"{api}?{q}", timeout=30, limit=2 * 1024 * 1024)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(xml).findall("a:entry", ns):
        link = (e.findtext("a:id", "", ns) or "").rsplit("/abs/", 1)[-1]
        out.append({"id": re.sub(r"v\d+$", "", link), "title": e.findtext("a:title", "", ns),
                    "summary": e.findtext("a:summary", "", ns),
                    "authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)]})
    return out


def _same_article(entry: dict, title: str, page_text: str) -> bool:
    """The title, an author's surname, and most of the abstract's words must all agree with the PDF."""
    t1, t2 = " ".join(_words(entry["title"])), " ".join(_words(title))
    if difflib.SequenceMatcher(None, t1, t2).ratio() < 0.9:
        return False
    page = set(_words(page_text))
    if not any(_words(a)[-1:] and _words(a)[-1] in page for a in entry["authors"]):
        return False
    abstract = _words(entry["summary"])
    return not abstract or sum(w in page for w in abstract) >= 0.6 * len(abstract)


def find_id(front: dict, log: list) -> str:
    """The article's arXiv number, or "" when it can't be found for sure. front: from prepare()."""
    if front["id"]:
        log.append({"arxiv_lookup": "printed in the PDF", "id": front["id"]})
        return front["id"]
    api = os.environ.get("ARXIV_API_URL", "https://export.arxiv.org/api/query")
    asked = set()
    for title in front["titles"]:
        key = tuple(_words(title)[:SEARCH_WORDS])
        if key in asked:                             # the stored title and the printed one are often the same
            continue
        asked.add(key)
        for attempt in range(3):                     # arXiv asks for a few seconds between requests
            t0 = time.time()
            try:
                found = _search(title, api)
                break
            except Exception as e:                   # noqa: BLE001
                err = str(e)
                log.append({"arxiv_lookup": "try failed", "try": attempt + 1, "error": err[:200],
                            "seconds": round(time.time() - t0, 1)})
                if attempt < 2:
                    time.sleep(3 * (attempt + 1))
        else:
            log.append({"arxiv_lookup": "search failed", "error": err[:200]})
            continue
        for entry in found:
            if _same_article(entry, title, front["text"]):
                log.append({"arxiv_lookup": "title search", "id": entry["id"]})
                return entry["id"]
    log.append({"arxiv_lookup": "not on arXiv (or not sure)"})
    return ""


# ---------------------------------------------------------------- the source

def download(arxiv_id: str) -> str:
    """The article's LaTeX: the main .tex file with its \\input files put in. Read in memory only."""
    base = os.environ.get("ARXIV_URL", "https://arxiv.org").rstrip("/")
    data = _get(f"{base}/e-print/{arxiv_id}", timeout=60)
    return main_tex(data)


def main_tex(data: bytes) -> str:
    files = {}
    if data[:2] == b"\x1f\x8b":
        data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_ARCHIVE + 1)
        if len(data) > MAX_ARCHIVE:
            raise ValueError("arXiv source too large")
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for m in tar.getmembers():
                if m.isfile() and m.name.lower().endswith(".tex") and m.size <= MAX_TEX:
                    files[os.path.normpath(m.name)] = tar.extractfile(m).read().decode("utf-8", "replace")
    except tarfile.ReadError:
        files["main.tex"] = data[:MAX_TEX].decode("utf-8", "replace")    # a single .tex file, gzipped
    mains = [n for n, t in files.items() if r"\begin{document}" in t and r"\documentclass" in t]
    if not mains:
        raise ValueError("no main LaTeX file in the arXiv source")
    main = max(mains, key=lambda n: len(files[n]))

    def put_in(t, depth=0):
        if depth > 5:
            return t

        def sub(m):
            name = os.path.normpath(m.group(1).strip())
            for n in (name, name + ".tex"):
                if n in files:
                    return put_in(files[n], depth + 1)
            return ""
        return re.sub(r"\\(?:input|include)\s*\{([^}]+)\}", sub, _no_comments(t))
    return put_in(files[main])


def _no_comments(t: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", t)


# ---------------------------------------------------------------- reading the formulas

def _grab(s: str, i: int):
    """Balanced {...} starting at s[i] == '{'. Returns (content, end index)."""
    d = 0
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
            if d == 0:
                return s[i + 1:j], j + 1
        j += 1
    return s[i + 1:], len(s)


# packages MathJax doesn't load by name, spelled the way MathJax knows them
PACKAGE_MACROS = {"bm": (1, r"\boldsymbol{#1}"), "mathds": (1, r"\mathbb{#1}"), "bbm": (1, r"\mathbb{#1}"),
                  "mathbbm": (1, r"\mathbb{#1}"), "eqref": (1, r"(\ref{#1})")}


# macros of common packages that authors use without defining them, used only when the source loads the package
# (or, for a sign with one meaning everywhere, always); an author's own definition wins
LOADED_MACROS = {
    "braket": {"ket": (1, r"\left|#1\right\rangle"), "bra": (1, r"\left\langle #1\right|")},
    "physics": {"ket": (1, r"\left|#1\right\rangle"), "bra": (1, r"\left\langle #1\right|"),
                "abs": (1, r"\left|#1\right|"), "norm": (1, r"\left\|#1\right\|")},
}
PACKAGE_MACROS["sumint"] = (0, "\u2a0b")


def _braces(tex: str, i: int):
    """The {...} group at or after tex[i] (spaces skipped): (content, end), or (None, i) when there is none."""
    while i < len(tex) and tex[i] in " \t\n":
        i += 1
    if i < len(tex) and tex[i] == "{":
        return _grab(tex, i)
    return None, i


def macros_of(tex: str) -> dict:
    """Author macros: name -> (number of arguments, body[, default of an optional first argument]).
    \\newcommand, \\renewcommand, \\providecommand, \\DeclareRobustCommand, \\def (also with #1#2 arguments),
    \\let, \\DeclareMathOperator (becomes \\operatorname), and \\DeclarePairedDelimiter."""
    macros = dict(PACKAGE_MACROS)
    for pkgs in re.findall(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", tex):
        for pkg in pkgs.split(","):
            macros.update(LOADED_MACROS.get(pkg.strip(), {}))
    for m in re.finditer(r"\\(?:(?:re)?newcommand|providecommand|DeclareRobustCommand)\*?\s*\{?\s*\\([a-zA-Z]+)\s*\}?"
                         r"\s*(?:\[(\d)\])?\s*(\[)?", tex):
        j, default = m.end(), None
        if m.group(3):                                   # [default] of an optional first argument
            k = tex.find("]", j)
            if k < 0:
                continue
            default, j = tex[j:k], k + 1
        b, _ = _braces(tex, j)
        if b is None:
            continue
        n = int(m.group(2) or 0)
        macros[m.group(1)] = (n, b) if default is None else (n, b, default)
    for m in re.finditer(r"\\DeclareMathOperator(\*?)\s*\{\\([a-zA-Z]+)\}\s*\{", tex):
        b, _ = _grab(tex, m.end() - 1)
        macros[m.group(2)] = (0, r"\operatorname" + m.group(1) + "{" + b + "}")
    for m in re.finditer(r"\\DeclarePairedDelimiter\s*\{?\s*\\([a-zA-Z]+)\s*\}?", tex):
        left, j = _braces(tex, m.end())
        right, j = _braces(tex, j) if left is not None else (None, j)
        if right is not None:
            macros[m.group(1)] = (1, r"\left" + left.strip() + " #1 " + r"\right" + right.strip())
    for m in re.finditer(r"\\[gex]?def\s*\\([a-zA-Z]+)\s*((?:#\d)*)\s*\{", tex):
        b, _ = _grab(tex, m.end() - 1)
        n = len(m.group(2)) // 2
        if m.group(2) == "".join("#%d" % (k + 1) for k in range(n)):      # plain #1#2 arguments only
            macros[m.group(1)] = (n, b)
    for m in re.finditer(r"\\let\s*\\([a-zA-Z]+)\s*=?\s*\\([a-zA-Z]+)(?![a-zA-Z])", tex):
        if m.group(1) != m.group(2):
            macros[m.group(1)] = macros.get(m.group(2), (0, "\\" + m.group(2) + " "))
    return {k: v for k, v in macros.items() if "@" not in k and not k.startswith(("toc", "l@"))}


def _open(r: str) -> bool:
    """Whether a macro's body opens or closes something it doesn't finish (\\left with its \\right elsewhere)."""
    return len(re.findall(r"\\left(?![a-zA-Z])", r)) != len(re.findall(r"\\right(?![a-zA-Z])", r)) or \
        len(re.findall(r"\\begin(?![a-zA-Z])", r)) != len(re.findall(r"\\end(?![a-zA-Z])", r))


def expand(s: str, macros: dict, depth: int = 0) -> str:
    if depth > 8 or not macros:
        return s
    pat = re.compile(r"\\(" + "|".join(map(re.escape, sorted(macros, key=len, reverse=True))) + r")(?![a-zA-Z])")
    out, i, changed = [], 0, False
    for m in pat.finditer(s):
        if m.start() < i:
            continue
        n, body, *default = macros[m.group(1)]
        out.append(s[i:m.start()])
        j = m.end()
        args = []
        for k in range(n):
            while j < len(s) and s[j] == " ":
                j += 1
            if k == 0 and default:
                if j < len(s) and s[j] == "[" and "]" in s[j:]:
                    e = s.index("]", j)
                    a, j = s[j + 1:e], e + 1
                else:
                    a = default[0]
            elif j < len(s) and s[j] == "{":
                a, j = _grab(s, j)
            elif j < len(s) and s[j] == "\\":            # a command is one argument: \bm\Omega
                w = re.match(r"\\(?:[a-zA-Z]+|.)", s[j:])
                a, j = (w.group(0), j + w.end()) if w else (s[j:j + 1], j + 1)
            else:
                a, j = s[j:j + 1], j + 1
            args.append(a)
        r = body
        for k, a in enumerate(args):
            r = r.replace("#" + str(k + 1), a)
        r = "{" + r + "}" if n == 0 and not r.startswith("\\operatorname") and not _open(r) else r
        if re.search(r"\\[a-zA-Z]+$", r) and s[j:j + 1].isalpha():
            r += " "                                     # \rangle then a letter: not one command name
        out.append(r)
        i, changed = j, True
    out.append(s[i:])
    s = "".join(out)
    return expand(s, macros, depth + 1) if changed else s


DISPLAY_ENVS = r"equation|align|gather|multline|eqnarray|flalign|alignat"
SKIP_ENVS = r"tikzpicture|figure|xy|thebibliography|verbatim|comment|lstlisting"
NONUM = re.compile(r"\\(nonumber|notag)\b")
TAG = re.compile(r"\\tag\*?\s*\{([^}]*)\}")


def _split_lines(m: str) -> list[str]:
    """Top-level \\\\ splits (not inside {} or a nested \\begin..\\end)."""
    lines, d, env, cur, i = [], 0, 0, [], 0
    while i < len(m):
        if m.startswith(r"\begin{", i):
            env += 1
        elif m.startswith(r"\end{", i):
            env -= 1
        c = m[i]
        if c == "\\" and i + 1 < len(m) and m[i + 1] in "{}":
            cur.append(m[i:i + 2])
            i += 2
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
        if m.startswith("\\\\", i) and d == 0 and env == 0:
            lines.append("".join(cur))
            cur = []
            i += 2
            if i < len(m) and m[i] == "[":                       # \\[2pt]
                k = m.find("]", i)
                i = k + 1 if k > 0 else i
            continue
        cur.append(c)
        i += 1
    lines.append("".join(cur))
    return [x for x in lines if x.strip()]


def _clean(m: str) -> str:
    return re.sub(r"\\label\s*\{[^}]*\}", "", m).strip()


def _for_mathjax(lx: str) -> str:
    """Spacing commands MathJax doesn't know, spelled the way it does."""
    lx = re.sub(r"\\([hv])space\*", r"\\\1space", lx)
    lx = re.sub(r"\\vspace\s*\{[^}]*\}|\\(?:allowbreak|nobreak|displaybreak|pagebreak)(?![a-zA-Z])(?:\[\d\])?", " ", lx)
    return lx


def build(tex: str) -> list[tuple]:
    """Every formula in reading order: (kind "inline" | "display", LaTeX with macros expanded, equation number or
    None, the prose just before it). Display numbers follow LaTeX: per section when the source says
    \\numberwithin{equation}{section} (or uses amsart-style section numbering), else 1, 2, 3; \\appendix sections
    are A, B, C; \\tag{..} wins."""
    tex = _no_comments(tex)
    macros = macros_of(tex)
    _, _, body = tex.partition(r"\begin{document}")
    body = body.split(r"\end{document}")[0]
    by_section = bool(re.search(r"\\numberwithin\s*\{equation\}\s*\{section\}", tex)) or \
        bool(re.search(r"\\renewcommand\s*\{?\\theequation\}?\s*\{\s*\\thesection", tex))
    # a row break (\\\\) right before $ is not an escaped dollar
    body = re.sub(r"(?<!\\)((?:\\\\)+)(?=\$)", r"\1 ", body)
    body = re.sub(r"\\begin\{(" + SKIP_ENVS + r")(\*?)\}.*?\\end\{\1\2\}", " ", body, flags=re.S)
    tok = re.compile(r"\\(sub)*section\*?\s*(?:\[[^\]]*\])?\s*\{|\\appendix\b|\\begin\{(" + DISPLAY_ENVS +
                     r")(\*?)\}|\$\$|\\\[|\\\(|(?<!\\)\$")
    sec, eq, appendix = 0, 0, False
    items = []
    pos = last = 0

    def number():
        nonlocal eq
        eq += 1
        if not by_section:
            return str(eq)
        s = chr(ord("A") + sec - 1) if appendix else str(sec)
        return f"{s}.{eq}"

    while True:
        m = tok.search(body, pos)
        if not m:
            break
        if m.group(0) in (r"\[", r"\(") and m.start() and body[m.start() - 1] == "\\":
            pos = m.end()                    # a row break with its spacing (\\\\[2pt]) starts no formula
            continue
        prose = body[last:m.start()]
        t = m.group(0)
        if "section" in t and t.startswith("\\") and not t.startswith(r"\begin"):
            title, e = _grab(body, m.end() - 1)
            if m.group(1) is None and "*" not in t:           # \section (not \subsection, not \section*)
                sec += 1
                eq = 0
            # formulas in a heading are formulas too (the printed heading has them); the heading's words are
            # prose for lining up pages
            last = m.start()
            for mm in re.finditer(r"(?<!\\)\$(.+?)(?<!\\)\$", title):
                items.append(("inline", _clean(mm.group(1)), None, body[last:m.end() + mm.start()]))
                last = m.end() + mm.end()
            pos = e
            continue
        if t == r"\appendix":
            appendix, sec, eq = True, 0, 0
            pos = last = m.end()
            continue
        if t.startswith(r"\begin"):
            env, star = m.group(2), m.group(3)
            end_tag = r"\end{" + env + star + "}"
            e = body.find(end_tag, m.end())
            e = len(body) if e < 0 else e
            inner = _clean(body[m.end():e])
            pos = last = e + len(end_tag)
            if env in ("equation", "multline"):
                tag = TAG.search(inner)
                inner_ = TAG.sub("", inner)
                if tag:
                    items.append(("display", NONUM.sub("", inner_), tag.group(1).strip(), prose))
                elif star or NONUM.search(inner):
                    items.append(("display", NONUM.sub("", inner_), None, prose))
                else:
                    items.append(("display", inner_, number(), prose))
                continue
            if env == "alignat":
                inner = re.sub(r"^\s*\{\d+\}", "", inner)
            # one entry per numbered line; unnumbered lines before it are joined to it
            pend = []
            for line in _split_lines(inner):
                tag = TAG.search(line)
                num = tag.group(1).strip() if tag else (None if star or NONUM.search(line) else number())
                pend.append(TAG.sub("", NONUM.sub("", line)).replace("&", " "))
                if num:
                    items.append(("display", " ".join(pend), num, prose))
                    pend, prose = [], ""
            if pend:
                items.append(("display", " ".join(pend), None, prose))
            continue
        close = {"$$": "$$", r"\[": r"\]", r"\(": r"\)", "$": "$"}[t]
        e = m.end()
        while True:
            e = body.find(close, e)
            if e < 0 or body[e - 1] != "\\":
                break
            e += 1
        e = len(body) if e < 0 else e
        inner = _clean(body[m.end():e])
        pos = last = e + len(close)
        if t in ("$$", r"\["):
            tag = TAG.search(inner)
            items.append(("display", TAG.sub("", NONUM.sub("", inner)), tag.group(1).strip() if tag else None, prose))
        else:
            items.append(("inline", inner, None, prose))
    out = []
    for kind, latex, num, prose in items:
        lx = " ".join(_for_mathjax(expand(latex, macros)).split())
        lx = re.sub(r"(\\(?:begin|end)\{[^}]*\})(?=[A-Za-z\\{])", r"\1 ", lx)   # \begin{cases}d -> \begin{cases} d
        if lx:
            out.append((kind, lx, num, " ".join(prose.split())[-400:]))
    return out


# ---------------------------------------------------------------- pages

OPS = "log|exp|sin|cos|tan|det|dim|ker|max|min|sup|inf|lim|deg|arg|mod|liminf|limsup"


def _prose_words(s: str) -> list[str]:
    s = re.sub(r"\\(ref|eqref|cite|label|textcolor|color|begin|end|url|href)\s*\{[^}]*\}", " ", s)
    s = re.sub(r"(?<!\\)\$.*?(?<!\\)\$", " ", s)
    s = re.sub(r"\\[a-zA-Z]+", " ", s)
    return _words(s)


def _math_words(lx: str) -> list[str]:
    out = []
    for m in re.finditer(r"\\(?:operatorname\*?|mathrm|text|textrm|rm|textup|mbox)\s*\{([^{}]*)\}|\\(" + OPS +
                         r")(?![a-zA-Z])", lx):
        out += _words(m.group(1) or m.group(2))
    return out


def assign_pages(items: list[tuple], W: list[str], P: list[int]) -> tuple[dict, dict]:
    """{page: [formula markdown, ...]} by lining up the LaTeX prose words with the PDF's words (one alignment of
    the whole document, so a repeated phrase can't send everything after it to the wrong page). A formula gets
    the page of the PDF word matched just before it. W, P: the PDF's words and their pages (prepare()).
    Returns (pages, stats)."""
    T, at = [], []
    for kind, latex, num, prose in items:
        T += _prose_words(prose)
        at.append(len(T))
        T += _math_words(latex)
    blocks = [b for b in difflib.SequenceMatcher(None, T, W, autojunk=False).get_matching_blocks() if b.size >= 3]
    starts = [b.a for b in blocks]
    pages, near = {}, 0
    for (kind, latex, num, prose), k in zip(items, at):
        i = bisect.bisect_right(starts, k - 1) - 1
        page = 1
        if i >= 0:
            b = blocks[i]
            a = min(k - 1, b.a + b.size - 1)
            page = P[b.b + (a - b.a)]
            near += (k - 1) < b.a + b.size
        if kind == "inline":
            s = f"${latex}$"
        else:
            s = f"$${latex} \\tag{{{num}}}$$" if num else f"$${latex}$$"
        pages.setdefault(page, []).append(s)
    stats = {"tex_words": len(T), "pdf_words": len(W), "matched_words": sum(b.size for b in blocks),
             "formulas": len(items), "right_after_a_match": near}
    return {p: "\n\n".join(v) for p, v in pages.items()}, stats


def settled(log: list) -> bool:
    """The lookup reached an answer (found and read, or not on arXiv), rather than failing on the way (arXiv busy,
    no network): only a settled answer is saved for the next upload of the same PDF."""
    return not any(x.get("arxiv_lookup") == "search failed" or x.get("arxiv") == "failed" for x in log)


def wait_for(thread, log: list, equations: int) -> bool:
    """Wait for the lookup running in the background; False when it isn't worth waiting for any longer.
    arXiv answers in about a second, but on a bad day the search's three tries take minutes. A paper full of
    equations gains the most from arXiv's reading, so it waits to the end; so does any article arXiv has found (only
    its download is left). Other documents wait SHORT_WAIT seconds: their formulas are read from the page instead."""
    if equations < FEW_EQUATIONS:
        thread.join(SHORT_WAIT)
        if thread.is_alive() and not any(x.get("id") for x in list(log)):
            return False
    thread.join()
    return True


def read(front: dict, log: list) -> dict | None:
    """The arXiv reading of a PDF ({"id", "pages"}), or None when it isn't on arXiv or can't be read.
    front: prepare(pdf). Never raises: a failure is logged and the other readings are used alone."""
    t0 = time.time()
    try:
        aid = find_id(front, log)
        if not aid:
            return None
        tex = download(aid)
        items = build(tex)
        pages, stats = assign_pages(items, front["words"], front["word_pages"])
        # too few words line up: a different paper (or a very different version); don't use it
        if stats["tex_words"] and stats["matched_words"] < 0.5 * stats["tex_words"]:
            log.append({"arxiv": aid, "used": False, "why": "its words don’t line up with the PDF", **stats})
            return None
        entry = {"arxiv": aid, "used": True, "seconds": round(time.time() - t0, 1), **stats}
        log.append(entry)
        return {"id": aid, "pages": {str(k): v for k, v in pages.items()}}
    except Exception as e:                           # noqa: BLE001 - the document still goes on without it
        log.append({"arxiv": "failed", "error": str(e)[:300], "seconds": round(time.time() - t0, 1)})
        return None
