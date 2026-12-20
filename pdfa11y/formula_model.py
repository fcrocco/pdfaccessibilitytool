"""The tool's own formula reader for display equations, with free models instead of Marker.

After the article's arXiv LaTeX and the rules (pdfa11y/math_rules.py) have read what they can, the numbered
display equations still shown as pictures are cut from the page and read by a free model:

1. Granite-Docling-258M (IBM, Apache 2.0), on an Apple chip its MLX copy (about 0.6 s a formula on the owner's Mac);
2. CodeFormulaV2 (IBM, CDLA-Permissive 2.0) for the ones Granite's reading didn't pass the page check.

Each reading then goes through the same page check as Marker's (math_reader.apply_display): it is used only when
it shows exactly the printed marks. Before that check, a reading that is off by one mark is repaired from the page
itself (see repair): a hat read as a bar, a letter read as its look-alike. Only equations no earlier reading placed
are sent to a model, so pages arXiv or the rules covered cost nothing.

Formulas inside a line of text that the rules hold back (a root, a fraction, something stacked they can't place
for certain) are read by Granite from their pictures too (read_inline), and used only when the reading shows the
printed characters at that very place and says how they are set.

Settings (environment):
  MATH_INLINE_MODEL=0        don't read held formulas inside a line of text from their pictures
  MATH_INLINE_MAX            the most such pictures per document (default 400)
  MATH_READER=free           read formulas this way (the admin's "free models" choice)
  MATH_MODEL_PYTHON          the Python that has the model packages (mlx-vlm, or torch + transformers);
                             default: the tool's own. MATH_MODEL_PYTHON_GRANITE / _CODEFORMULA set one per model
                             (on the owner's Mac Granite runs on mlx-vlm, CodeFormula on the tool's torch)
  MATH_MODEL_GRANITE         Granite's folder (an "...-mlx" folder runs on mlx-vlm)
  MATH_MODEL_GRANITE2        a second Granite (optional), run only on what the first one's reading didn't pass:
                             a copy trained on more data reads whole multi-line equations more often but makes
                             other slips, and the page check keeps whichever reading shows the printed marks.
                             Runs in MATH_MODEL_PYTHON_GRANITE2, else Granite's own Python.
  MATH_MODEL_CODEFORMULA     CodeFormula's folder (optional: without it there is no second reader)
  MATH_MODEL_DPI             picture resolution for the model (default 200)
"""
from __future__ import annotations
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter

READERS = (("granite", "g", "MATH_MODEL_GRANITE"), ("granite2", "h", "MATH_MODEL_GRANITE2"),
           ("codeformula", "c", "MATH_MODEL_CODEFORMULA"))
PREFIXES = tuple(prefix for _, prefix, _ in READERS)
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "read_formulas.py")


def free_on() -> bool:
    return os.environ.get("MATH_READER", "none").strip().lower() == "free"


def readers() -> list[tuple[str, str]]:
    """The free models to run, in order: (name, id prefix). Empty unless MATH_READER=free."""
    if not free_on():
        return []
    return [(name, prefix) for name, prefix, env in READERS if os.environ.get(env, "").strip()]


def _pending(doc) -> list:
    """Numbered display equations still pictures: not placed by an earlier reading, not kept as a picture."""
    return [b for b in doc.blocks if b.kind == "equation" and b.caption and getattr(b, "eq_rect", None)
            and not getattr(b, "math", None) and not getattr(b, "math_kept", False)
            and not getattr(b, "math_off_place", False)]


def crops(src: str, blocks: list, folder: str) -> list[dict]:
    """Each equation cut from the page as a picture."""
    import pymupdf
    dpi = int(os.environ.get("MATH_MODEL_DPI", "200"))
    out = []
    with pymupdf.open(src) as pdf:
        for k, b in enumerate(blocks):
            # the equation's own box already has 2 pt around it; more would take in the neighbouring lines or
            # the equation number (the tests read best with the formula alone)
            r = pymupdf.Rect(b.eq_rect)
            r = pymupdf.Rect(r.x0 - 1, r.y0 - 1, r.x1, r.y1) & pdf[b.page - 1].rect
            fn = os.path.join(folder, f"eq{k}.png")
            pm = pdf[b.page - 1].get_pixmap(clip=r, dpi=dpi, alpha=False)
            nr = getattr(b, "eq_num_rect", None)              # the number, when a line runs past it
            if nr and pymupdf.Rect(nr).intersects(r):
                z = pymupdf.Matrix(dpi / 72, dpi / 72)       # (the picture keeps page coordinates)
                pm.set_rect((pymupdf.Rect(nr) * z).irect & pm.irect, (255, 255, 255))
            pm.save(fn)
            out.append({"id": f"{b.page}.{b.caption}", "png": fn})
    return out


# the PDF fingerprint (math_reader.fingerprint) whose saved entry holds this model's earlier readings ("" = none)
CACHE_KEY = ""


def _picture_key(name: str, png: str) -> str:
    """The same model (by its folder's name) reading the same picture gives the same LaTeX."""
    import hashlib
    env_name = dict((n, e) for n, _, e in READERS)[name]
    model = os.path.basename(os.environ.get(env_name, "").strip().rstrip("/"))
    with open(png, "rb") as f:
        return f"{name}|{model}|" + hashlib.sha256(f.read()).hexdigest()


def run_model(name: str, items: list[dict], log: list) -> dict:
    """LaTeX for each picture from one model. Pictures read before for the same PDF (an upload of the same file,
    or a rebuild after review) are taken from its saved entry; only the rest go to the model."""
    from . import math_reader
    saved = (math_reader.cache_get(CACHE_KEY, any_entry=True) or {}).get("models") or {} if CACHE_KEY else {}
    keys = {it["id"]: _picture_key(name, it["png"]) for it in items} if CACHE_KEY else {}
    known = {it["id"]: saved[keys[it["id"]]] for it in items if keys.get(it["id"]) in saved}
    todo = [it for it in items if it["id"] not in known]
    got = _run_model(name, todo, log) if todo else {}
    if not todo:
        log.append({"program": f"free model: {name}", "formulas": 0, "seconds": 0})
    log[-1]["reused"] = len(known)
    if CACHE_KEY and todo:
        new = {keys[it["id"]]: got.get(it["id"], "") for it in todo}
        math_reader.cache_update(CACHE_KEY, models={**saved, **new})
    return {**known, **got}


def _run_model(name: str, items: list[dict], log: list) -> dict:
    """LaTeX for each picture from one model, in its own Python (tools/read_formulas.py)."""
    env_name = dict((n, e) for n, _, e in READERS)[name]
    python = (os.environ.get(f"MATH_MODEL_PYTHON_{name.upper()}", "").strip()
              or (name == "granite2" and os.environ.get("MATH_MODEL_PYTHON_GRANITE", "").strip())
              or os.environ.get("MATH_MODEL_PYTHON", "").strip() or sys.executable)
    cmd = [python, SCRIPT, "--model", "granite" if name == "granite2" else name,
           "--path", os.environ[env_name].strip()]
    t0 = time.time()
    # the tool limits OCR to one thread (OMP_THREAD_LIMIT=1); the model needs all of them
    env = {k: v for k, v in os.environ.items() if k not in ("OMP_THREAD_LIMIT", "OMP_NUM_THREADS")}
    p = subprocess.run(cmd, input=json.dumps(items), capture_output=True, text=True, env=env,
                       timeout=int(os.environ.get("JOB_TIMEOUT_SECONDS", "5400")))
    entry = {"program": f"free model: {name}", "formulas": len(items), "seconds": round(time.time() - t0, 1)}
    if p.returncode != 0:
        entry["error"] = p.stderr[-500:]
        log.append(entry)
        raise RuntimeError(f"{name} failed: " + p.stderr[-300:])
    res = json.loads(p.stdout)
    entry["load_seconds"] = res.get("load_seconds")
    log.append(entry)
    return res.get("latex") or {}


# ---------------------------------------------------------------- repairs from the page

ACCENTS = ("bar", "hat", "tilde", "overline", "widehat", "widetilde", "dot", "check", "breve", "vec")
GREEK = {"α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "epsilon", "ζ": "zeta", "η": "eta",
         "θ": "theta", "ι": "iota", "κ": "kappa", "λ": "lambda", "μ": "mu", "ν": "nu", "ξ": "xi", "π": "pi",
         "ρ": "rho", "σ": "sigma", "τ": "tau", "υ": "upsilon", "φ": "phi", "χ": "chi", "ψ": "psi", "ω": "omega",
         "Γ": "Gamma", "Δ": "Delta", "Θ": "Theta", "Λ": "Lambda", "Ξ": "Xi", "Π": "Pi", "Σ": "Sigma",
         "Υ": "Upsilon", "Φ": "Phi", "Ψ": "Psi", "Ω": "Omega"}


def _plain(ch: str) -> str:
    """A page character as the LaTeX for it (letters, digits, Greek)."""
    import unicodedata
    c = unicodedata.normalize("NFKC", ch)
    if len(c) == 1 and c.isascii() and c.isalnum():
        return c
    return "\\" + GREEK[c] + " " if c in GREEK else ""


def _token_spots(latex: str, ch: str) -> list[tuple[int, int]]:
    """Where the LaTeX writes the character ch as a single token (a letter outside command names, or a Greek
    command), as (start, end) spans."""
    spots = []
    if ch.isascii() and ch.isalnum():
        for m in re.finditer(re.escape(ch), latex):
            i = m.start()
            j = i
            while j > 0 and latex[j - 1].isalpha():
                j -= 1
            if j > 0 and latex[j - 1] == "\\":
                continue                                   # part of a command name
            if (ch.isalpha() and ((i > 0 and latex[i - 1].isalpha()) or
                                  (i + 1 < len(latex) and latex[i + 1].isalpha()))):
                # inside a run of letters (\mathrm{dim}, \text{...}): only plain runs outside commands count
                k = i
                while k > 0 and latex[k - 1].isalpha():
                    k -= 1
                if k > 0 and latex[k - 1] == "\\":
                    continue
            spots.append((i, i + 1))
    elif ch in GREEK:
        for m in re.finditer(r"\\" + GREEK[ch] + r"(?![a-zA-Z])", latex):
            spots.append((m.start(), m.end()))
    return spots


# signs a model mistakes for one another, as the LaTeX that writes each
SIGNS = {"\u222b": r"\int", "\u222e": r"\oint", "\u2a0b": "\u2a0b", "\u2211": r"\sum", "\u220f": r"\prod",
         "\u27e8": r"\langle", "\u27e9": r"\rangle", "<": "<", ">": ">", "=": "=", "\u2261": r"\equiv",
         "\u00d7": r"\times", "\u2216": r"\setminus", "\\": r"\backslash", "\u2205": r"\emptyset|\varnothing",
         "\u25b3": r"\triangle|\bigtriangleup", "\u2223": r"\mid"}
BRACKETS = "()[]"


def _plain_any(ch: str) -> str:
    rep = _plain(ch)
    if rep or ch not in SIGNS:
        return rep
    w = SIGNS[ch].split("|")[0]
    return w + " " if w.startswith("\\") else w


def _spots_any(latex: str, ch: str) -> list[tuple[int, int, str]]:
    """Where the LaTeX writes ch as one token: (start, end, what to put there to take it out)."""
    if ch in BRACKETS or ch in "<>=":
        out = []
        for m in re.finditer(re.escape(ch), latex):
            i = m.start()
            if i > 0 and latex[i - 1] == "\\":
                continue
            sized = re.search(r"\\(?:left|right)\s*$", latex[:i])
            out.append((i, i + 1, "." if sized else ""))    # a sized bracket leaves its (unseen) partner slot
        return out
    if ch in SIGNS and SIGNS[ch].startswith("\\"):
        return [(m.start(), m.end(), "") for w in SIGNS[ch].split("|")
                for m in re.finditer(re.escape(w) + r"(?![a-zA-Z])", latex)]
    if ch in SIGNS:
        return [(m.start(), m.end(), "") for m in re.finditer(re.escape(ch), latex)]
    return [(i, j, "") for i, j in _token_spots(latex, ch)]


def candidates(latex: str, shown: str, printed: str) -> list[list[str]]:
    """LaTeX one repair away from latex, guided by what the reading shows and the page prints, in groups: within
    a group the repairs differ only in WHERE they change the reading, so a group gives a repair only when the
    page tells which place is meant (repair()). The repairs: an accent read as another accent; one character or
    sign read as another, once or every time it occurs; one bracket or sign too many."""
    from .math_reader import fold
    groups: list[list[str]] = []
    used = [a for a in ACCENTS if re.search(r"\\" + a + r"(?![a-zA-Z])", latex)]
    # a bar, a wide hat, or a wide tilde passes the page check without a printed mark (it may be drawn), so any
    # accent the page lacks could be "repaired" to one of them: an accent is repaired only to one the page prints
    seen = {f for c in printed for f in fold(c)}
    marks = {"bar": "\u203e\u02c9\u0305\u00af\u0304", "overline": "\u203e\u02c9\u0305\u00af\u0304", "hat": "^\u02c6\u0302",
             "widehat": "^\u02c6\u0302", "tilde": "~\u02dc\u0303", "widetilde": "~\u02dc\u0303", "dot": "\u02d9\u0307",
             "check": "\u02c7\u030c", "breve": "\u02d8\u0306", "vec": "\u20d7\u2192"}
    for a in used:
        for b in ACCENTS:
            if b != a and seen & set(marks[b]):
                groups.append([re.sub(r"\\" + a + r"(?![a-zA-Z])", lambda m: "\\" + b, latex, count=1)])
                groups.append([re.sub(r"\\" + a + r"(?![a-zA-Z])", lambda m: "\\" + b, latex)])
    s = Counter(f for c in shown if not c.isspace() for f in fold(c))
    p = Counter(f for c in printed if not c.isspace() for f in fold(c))
    extra, missing = s - p, p - s
    if len(extra) == 1 and len(missing) <= 1:
        bad, n = next(iter(extra.items()))
        good, rep = None, None
        if missing:
            good, m = next(iter(missing.items()))
            rep = _plain_any(good) if m == n else None
            # a bracket the page lacks may be a drawn one, and the sign the page has may simply be missing from
            # the reading (a set-minus "\\"): a bracket becomes another bracket, never another kind of sign
            if bad in "()[]{}|" and good not in "()[]{}|\u27e8\u27e9":
                rep = None
        elif bad in BRACKETS or bad in SIGNS:
            rep = ""                                        # one too many: take it out
        if rep is not None and (rep or not missing):
            spots = _spots_any(latex, bad)
            if rep and len(spots) == n:                     # every one of them was misread the same way
                out = latex
                for i, j, _ in sorted(spots, reverse=True):
                    out = out[:i] + rep + out[j:]
                groups.append([out])
            elif n == 1:
                groups.append([latex[:i] + (rep or gone) + latex[j:] for i, j, gone in spots])
    seen, uniq = {latex}, []
    for g in groups:
        g = [c for c in dict.fromkeys(g) if c not in seen]
        seen.update(g)
        if g:
            uniq.append(g[:12])
    return uniq[:40]


def _order(mathml: str, printed: str) -> float:
    """How well the order of the characters a reading shows agrees with the order the page prints them."""
    import difflib
    from . import math_reader as mr
    a = [f for c in "".join(mr.mathml_chars(mathml)[0][0]) if not c.isspace() for f in mr.fold(c)]
    b = [f for c in printed if not c.isspace() for f in mr.fold(c)]
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _pick(ok: list[str], cconv: dict, printed: str):
    """Of repairs of one kind that pass the page check, the one to use: the only one, or the one whose order of
    characters agrees best with the page's; None when the page doesn't single one out."""
    ok = list({cconv[c]["mathml"]: c for c in reversed(ok)}.values())[::-1]     # the same formula once
    if len(ok) <= 1:
        return ok[0] if ok else None
    ranked = sorted(((_order(cconv[c]["mathml"], printed), c) for c in ok), reverse=True)
    return ranked[0][1] if ranked[0][0] - ranked[1][0] > 1e-9 else None


def repair(readings: list[tuple[str, str]]) -> dict:
    """For (latex, printed text) pairs whose reading doesn't pass the page check, a one-step repair that does:
    {index: repaired latex}. Where a repair could be made at several places (which of two integral signs is the
    other sign, which bracket is the one too many), the page's order of characters must single one out;
    otherwise the reading is left as it failed."""
    from . import math_reader as mr
    conv = dict(zip([l for l, _ in readings], mr.convert([l for l, _ in readings]))) if readings else {}
    tries, fixed = [], {}
    for k, (latex, printed) in enumerate(readings):
        c = conv.get(latex) or {}
        if "mathml" not in c:
            continue
        if mr.display_matches(latex, c["mathml"], printed):
            continue
        shown = "".join(mr.mathml_chars(c["mathml"])[0][0])
        for group in candidates(latex, shown, printed):
            tries.append((k, group, printed))
    if not tries:
        return fixed
    uniq = list(dict.fromkeys(c for t in tries for c in t[1]))
    cconv = dict(zip(uniq, mr.convert(uniq)))
    for k, group, printed in tries:
        if k in fixed:
            continue
        got = _pick([c for c in group if "mathml" in (cconv.get(c) or {})
                     and mr.display_matches(c, cconv[c]["mathml"], printed)], cconv, printed)
        if got:
            fixed[k] = got
    return fixed


def clean(txt: str) -> str:
    """A model's answer without wrapping tags or position tokens (tools/read_formulas.py cleans them too)."""
    t = re.sub(r"</?(formula|code|loc_\d+)[^>]*>", " ", txt or "")
    t = re.sub(r"^\s*(?:\d+>\s*)+", "", t).replace("<end_of_utterance>", " ")
    t = re.sub(r"\s+", " ", t).strip()
    # a style written twice ("\text{\mathrm{Tr}}", "\text{\text{peri}}"): the inner one is what is printed
    t = re.sub(r"\\text\s*\{\s*(\\(?:text|mathrm|operatorname|textrm|mathit)\s*\{[^{}]*\})\s*\}", r"\1", t)
    # rows and alignment marks with no environment around them (the model sometimes leaves it out)
    if re.search(r"(?<!\\)&|\\\\", t) and not re.search(r"\\begin\{", t):
        t = "\\begin{aligned} " + t + " \\end{aligned}"
    return t


def read(doc, src: str, name: str, log: list, workdir: str | None = None) -> dict:
    """One free model's reading of the equations still shown as pictures, as page markdown
    ({page: "$$latex \\tag{N}$$ ..."}) for math_reader.apply_display."""
    blocks = _pending(doc)
    if not blocks:
        log.append({"program": f"free model: {name}", "formulas": 0, "seconds": 0})
        return {}
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        items = crops(src, blocks, tmp)
        got = run_model(name, items, log)
    texts = [(clean(got.get(f"{b.page}.{b.caption}", "")), b.text or "") for b in blocks]
    # the model may write the equation number too: it is known, so it is dropped from the reading
    texts = [(re.sub(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*\\tag\*?\{[^}]*\}\s*$", "", t).strip(), p) for t, p in texts]
    texts = [(re.sub(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*\(\s*" + re.escape(b.caption) + r"\s*\)\s*\.?\s*$", "", t)
              .strip(), p) for (t, p), b in zip(texts, blocks)]
    fixed = repair([(t, p) for t, p in texts if t])
    nonempty = [k for k, (t, _) in enumerate(texts) if t]
    repaired = 0
    pages: dict = {}
    for idx, k in enumerate(nonempty):
        latex = fixed.get(idx, texts[k][0])
        repaired += idx in fixed
        b = blocks[k]
        pages.setdefault(b.page, []).append(f"$${latex} \\tag{{{b.caption}}}$$")
    log[-1]["repaired_from_page"] = repaired
    return {p: "\n\n".join(v) for p, v in pages.items()}


# ---------------------------------------------------------------- formulas inside a line of text

STRUCTURE_RE = re.compile(r"<(?:mfrac|msqrt|mroot|munder|mover|munderover|mtable)[ >]")


def inline_on() -> bool:
    """Formulas inside a line of text that the rules hold back (a root, a fraction, an overline they can't place)
    are read from their pictures too: on with Granite, unless MATH_INLINE_MODEL=0."""
    return ("granite" in [n for n, _ in readers()]
            and os.environ.get("MATH_INLINE_MODEL", "1").strip().lower() not in ("0", "off", "no"))


def _fits(st, latex: str, mathml: str, a: int, b: int) -> bool:
    """The reading shows exactly the printed characters a..b-1 of the text, raised and lowered as printed."""
    from . import math_reader as mr
    for chs, poss in mr.mathml_chars(mathml):
        r = mr.find(st, chs, poss, a, drawn=mr.drawn_accents(latex), known_math=True)
        if r and r[0] == a and r[1] == b:
            return True
    return False


BAR_RE = re.compile(r"\\(?:[dtc]?frac|overline|underline|sqrt|over(?![a-zA-Z]))")
EMPTY_RE = re.compile(r"(?:\\[a-zA-Z]+|\})\s*\{\s*\}")


def _sound(it: dict, latex: str) -> bool:
    """A reading of a picture that the page's characters can't contradict but its drawn lines can: no fraction,
    root, or bar with an empty part (the picture showed half of something), and as many fractions, roots,
    overlines, and underlines as lines are drawn in the picture (a short bar accent may be drawn as a line)."""
    if EMPTY_RE.search(latex):
        return False
    if "bars" not in it:
        return True
    n = len(BAR_RE.findall(latex))
    return it["bars"] in (n, n + len(re.findall(r"\\bar(?![a-zA-Z])", latex)))


def _printed(it: dict) -> str:
    st = it["stream"]
    return "".join(st.raw[i] for i in range(it["start"], it["end"]) if i == it["start"] or st.tok[i] != st.tok[i - 1])


def read_inline(src: str, items: list[dict], log: list, workdir: str | None = None) -> dict:
    """Granite's reading of formulas inside a line of text that the rules held back (math_rules.read's
    picture_reader): {key: LaTeX}, only for readings that show exactly the characters printed at that place
    (after a one-step repair from the page, as for display equations) and that say how they are set (a fraction,
    a root, something over or under something): the rules' own flat reading is what was held back."""
    import pymupdf
    from . import math_reader as mr
    limit = int(os.environ.get("MATH_INLINE_MAX", "400"))
    entry = {"program": "free model: granite", "inline": True, "formulas": 0, "seconds": 0, "used": 0}
    if len(items) > limit:
        entry["left_out"] = len(items) - limit
        items = items[:limit]
    dpi = int(os.environ.get("MATH_MODEL_DPI", "200"))
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        pics = []
        with pymupdf.open(src) as pdf:
            for k, it in enumerate(items):
                page = pdf[it["page"] - 1]
                fn = os.path.join(tmp, f"in{k}.png")
                page.get_pixmap(clip=pymupdf.Rect(it["rect"]) & page.rect, dpi=dpi, alpha=False).save(fn)
                pics.append({"id": str(k), "png": fn})
        keep = os.environ.get("MATH_INLINE_KEEP", "").strip()      # tests: a folder to keep the pictures in
        if keep:
            import shutil
            os.makedirs(keep, exist_ok=True)
            for p in pics:
                shutil.copy(p["png"], keep)
        got = run_model("granite", pics, log)
    log[-1].update(inline=True, used=0)
    texts = [re.sub(r"\s*[.,;:]\s*$", "", clean(got.get(str(k), ""))) for k in range(len(items))]
    conv = dict(zip(texts, mr.convert(texts))) if texts else {}
    out, tries = {}, []
    for k, (it, t) in enumerate(zip(items, texts)):
        c = conv.get(t) or {}
        if not t or "mathml" not in c:
            continue
        if it.get("group"):
            # an equation on lines of its own: checked like a display equation (the same marks, the same number
            # of times; the text can't say where each sits in the layout)
            if mr.display_matches(t, c["mathml"], _printed(it)) and STRUCTURE_RE.search(c["mathml"]):
                if _sound(it, t):
                    out[it["key"]] = t
                continue
        elif _fits(it["stream"], t, c["mathml"], it["start"], it["end"]):
            if STRUCTURE_RE.search(c["mathml"]) and _sound(it, t):
                out[it["key"]] = t
            continue
        shown = "".join(mr.mathml_chars(c["mathml"])[0][0])
        tries += [(k, group) for group in candidates(t, shown, _printed(it))]
    uniq = list(dict.fromkeys(c for _, g in tries for c in g))
    cconv = dict(zip(uniq, mr.convert(uniq))) if uniq else {}
    repaired = 0
    for k, group in tries:
        it = items[k]
        if it["key"] in out:
            continue
        sound = [c for c in group if "mathml" in (cconv.get(c) or {}) and STRUCTURE_RE.search(cconv[c]["mathml"])
                 and _sound(it, c)]
        if it.get("group"):
            cand = _pick([c for c in sound if mr.display_matches(c, cconv[c]["mathml"], _printed(it))],
                         cconv, _printed(it))
        else:                                  # checked character by character, in order: the place is told
            cand = next((c for c in sound if _fits(it["stream"], c, cconv[c]["mathml"], it["start"], it["end"])),
                        None)
        if cand:
            out[it["key"]] = cand
            repaired += 1
    log[-1].update(used=len(out), repaired_from_page=repaired)
    if os.environ.get("MATH_INLINE_DEBUG"):
        json.dump([{"key": it["key"], "why": it["why"], "read": t, "used": out.get(it["key"]),
                    "printed": _printed(it)}
                   for it, t in zip(items, texts)], open(os.environ["MATH_INLINE_DEBUG"], "w"), ensure_ascii=False)
    return out
