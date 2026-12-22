"""What the tool's own accessible PDF carries for a later upload of it (the owner's choice, 12-21): when someone
uploads the copy again and its original is no longer in their account (deleted after the retention period, or
uploaded by someone else), the tool reuses what the first reading knew instead of reading the copy afresh.

  formulas   each formula's LaTeX, in reading order (the PDF keeps only their spoken words)
  pictures   each picture's alt text, by a small fingerprint of how it looks (the copy re-saves the pictures, so
             their bytes change)
  notice     whether the copy starts with the tool's cover page (dropped on a re-upload; added again if asked)

A small compressed stream in the PDF's catalog under READING_KEY, not an attachment: readers and students never
see it. The form boxes need nothing here: the copy's own fields keep their spoken names."""
from __future__ import annotations

import io
import json
import re
import zlib

READING_KEY = "/PDFA11yReading"
VERSION = 1


def picture_hash(png: bytes) -> int | None:
    """A 64-bit difference hash of the picture (grey 9x8): the same picture re-saved or re-encoded gets the same
    hash, or one a few bits away."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("L").resize((9, 8))
    except Exception:                                    # noqa: BLE001
        return None
    px = im.tobytes()
    h = 0
    for y in range(8):
        for x in range(8):
            h = (h << 1) | (px[y * 9 + x] > px[y * 9 + x + 1])
    return h


def build(doc, alts: dict, images: dict, notice: bool) -> dict:
    """The reading to carry: formulas in reading order, pictures with their alt text."""
    from .math_reader import PLACEHOLDER_RE
    formulas = []
    math = getattr(doc, "math", None) or {}

    def walk(v):
        if isinstance(v, str):
            for m in PLACEHOLDER_RE.finditer(v):
                f = math.get(int(m.group(1)))
                if f and f.get("latex"):
                    e = {"latex": f["latex"], "display": bool(f.get("display"))}
                    if f.get("near") and not f.get("display"):
                        e["near"] = f["near"]           # the words around it: where it goes in the copy's text
                    formulas.append(e)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
    for b in doc.blocks:
        bm = getattr(b, "math", None)
        if b.kind == "equation":
            # a numbered display equation: its LaTeX when it was read as math; either way its number, so a later
            # reading of the copy (where the equation is a drawing beside its number) can put it back
            e = {"display": True, "num": str(b.caption or "")}
            h = picture_hash(getattr(b, "img_bytes", None) or b"")
            if h is not None:
                e["hash"] = f"{h:016x}"
            if isinstance(bm, dict) and bm.get("latex"):
                e["latex"] = bm["latex"]
            # what a screen reader said for it when it was not read as math (its spoken text), and whether a
            # person approved that
            a = (alts or {}).get(b.img_id) or {}
            speech = a.get("alt") or b.text or ""
            if speech and not e.get("latex"):
                e["speech"] = speech
                if a.get("approved") or a.get("source") in ("reviewer", "carried") and not a.get("needs_review"):
                    e["approved"] = True
            formulas.append(e)
            continue
        if isinstance(bm, dict) and bm.get("latex"):
            formulas.append({"latex": bm["latex"], "display": True})
        for k in ("html", "items", "rows", "cells", "caption"):
            walk(getattr(b, k, None))
    pictures = []
    for key, a in (alts or {}).items():
        h = picture_hash(images.get(key) or b"")
        if h is None or not (a.get("alt") or a.get("decorative")):
            continue
        p = {"hash": f"{h:016x}", "alt": a.get("alt", ""), "decorative": bool(a.get("decorative"))}
        for k in ("description", "latex"):
            if a.get(k):
                p[k] = a[k]
        if a.get("approved") or a.get("source") in ("reviewer", "carried") and not a.get("needs_review"):
            p["approved"] = True
        pictures.append(p)
    return {"v": VERSION, "notice": bool(notice), "formulas": formulas, "pictures": pictures}


def write(pdf, reading: dict) -> None:
    """Into an open pikepdf.Pdf (saved by the caller)."""
    import pikepdf
    data = zlib.compress(json.dumps(reading, ensure_ascii=False, separators=(",", ":")).encode(), 9)
    s = pikepdf.Stream(pdf, data)
    s.Filter = pikepdf.Name("/FlateDecode")
    pdf.Root[READING_KEY] = pdf.make_indirect(s)


def read(path: str) -> dict | None:
    """The reading a PDF made by this tool carries, or None."""
    import pikepdf
    try:
        with pikepdf.open(path) as pdf:
            s = pdf.Root.get(READING_KEY)
            if s is None:
                return None
            r = json.loads(s.read_bytes().decode())
    except Exception:                                    # noqa: BLE001
        return None
    return r if isinstance(r, dict) and r.get("v") == VERSION else None


def picture(reading: dict | None, png: bytes, near: int = 5) -> dict | None:
    """The carried alt text of a picture that looks the same (hash within `near` bits; the closest one, and only
    when no other carried picture is as close)."""
    if not reading or not reading.get("pictures"):
        return None
    h = picture_hash(png)
    if h is None:
        return None
    scored = sorted(((bin(h ^ int(p["hash"], 16)).count("1"), i) for i, p in enumerate(reading["pictures"])))
    if not scored or scored[0][0] > near:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0] \
            and reading["pictures"][scored[1][1]].get("alt") != reading["pictures"][scored[0][1]].get("alt"):
        return None                                      # two different pictures look alike: no guess
    return reading["pictures"][scored[0][1]]


def math_pages(reading: dict | None) -> dict:
    """The carried formulas as one page of markdown (page 0: matched across the whole document, in order)."""
    if not reading or not reading.get("formulas"):
        return {}
    parts = []
    for f in reading["formulas"]:
        if not f.get("latex"):
            continue
        if f.get("display"):
            parts.append("$$" + f["latex"] + (f" \\tag{{{f['num']}}}" if f.get("num") else "") + "$$")
        else:
            parts.append("$" + f["latex"] + "$")
    return {0: "\n\n".join(parts)}


def made_here(path: str) -> bool:
    """The PDF names WeasyPrint, the tool's PDF maker, as its producer."""
    import pymupdf
    try:
        with pymupdf.open(path) as d:
            return str((d.metadata or {}).get("producer", "")).startswith("WeasyPrint")
    except Exception:                                    # noqa: BLE001
        return False


EQ_NUM = re.compile(r"\(\s*([A-Z]?\.?\d{1,3}(?:\.\d{1,3}){0,2}[a-z]?)\s*\)")


def _equation_rect(page, num: str, near_y=None):
    """Where the copy draws a display equation: the drawing left of its number "(num)" (the copy sets the
    equation's typeset picture as vector paths, with no text), grown up and down while drawings touch."""
    import pymupdf
    lines = []
    for b in page.get_text("dict")["blocks"]:
        for L in b.get("lines", []):
            lines.append((pymupdf.Rect(L["bbox"]), "".join(s["text"] for s in L["spans"]).strip()))
    # the number's own line (read from the lines, not searched for: a search can miss it where the copy set it
    # in pieces). The copy sets an equation's number at the right edge; a number at the left starts a table row
    hits = [lr for lr, t in lines if re.sub(r"\s+", "", t) == f"({num})" and lr.x0 > page.rect.width * 0.6]
    if not hits:
        return None
    if near_y is not None:
        hits.sort(key=lambda r: abs(r.y0 - near_y))
    n = hits[0]
    words = [lr for lr, t in lines if t and not lr.intersects(n)]
    draws = [pymupdf.Rect(d["rect"]) for d in page.get_drawings()]
    draws = [d for d in draws if d.x1 <= n.x0 + 1 and not d.is_empty and d.width < page.rect.width * 0.95
             and not any((d & w).get_area() > 0.5 * d.get_area() for w in words if d.get_area() > 0)]
    box = pymupdf.Rect(n.x0, n.y0, n.x0, n.y1)
    band = pymupdf.Rect(0, n.y0 - 2, n.x0, n.y1 + 2)
    got = [d for d in draws if d.y1 >= band.y0 and d.y0 <= band.y1]
    if not got:
        return None
    for d in got:
        box |= d
    grew = True
    while grew:
        grew = False
        for d in draws:
            if d not in got and d.y1 >= box.y0 - 6 and d.y0 <= box.y1 + 6:
                got.append(d)
                box |= d
                grew = True
    box.x1 = max(d.x1 for d in got)
    if any((lr & box).get_area() > 0.5 * lr.get_area() for lr in words if lr.get_area() > 0):
        return None                                  # words inside: a table or a figure, not an equation drawing
    return box


def _words(t: str) -> list[str]:
    return re.findall(r"\w+", re.sub(r"<[^>]+>", " ", t or "").lower())


# (allowed_changes.LAYOUT_DISPOSITIONS lists it)
CAT_ADDED = "added by the tool to its own copy, and added again (not read twice)"


def drop_added(doc) -> int:
    """In a reading of the tool's own copy: what the tool itself made of that copy, and makes again in the new
    one, is not read in twice: its contents list becomes a contents list again (and gets no second one), and a
    table's name taken from the heading above it or from its title row is left out. Returns how many blocks."""
    blocks, out, gone, i = doc.blocks, [], 0, 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind == "heading" and _words(b.text) in (["contents"], ["table", "of", "contents"]):
            # the copy's contents list (its own, or the printed one it linked), read back as paragraphs of the
            # document's headings one after another: a contents list again, not a second one beside a new one
            later = [h for h in blocks if h.kind == "heading" and _words(h.text) and h is not b]
            j, text, end = i + 1, "", None
            # (its first entry can be read as a heading of its own)
            while end is None and j < len(blocks) and blocks[j].kind in ("para", "list", "heading") and j - i <= 3:
                b2 = blocks[j]
                text += " " + (b2.text if b2.kind != "list" else " ".join(re.sub(r"<[^>]+>", " ", str(x))
                                                                         for x in b2.items))
                j += 1
                items, at = [], 0
                for h in later:
                    m = re.compile(r"\W*" + r"\W+".join(map(re.escape, _words(h.text))) + r"\b\W*?",
                                   re.I).match(text, at)
                    if m:
                        items.append(m.group(0).strip())
                        at = m.end()
                if len(items) >= 3 and not text[at:].strip():
                    end = j
            if end is not None:
                from .model import Block
                out += [b, Block("toc", items=items, page=blocks[i + 1].page)]
                gone += end - i - 1
                i = end
                continue
        if b.kind in ("heading", "para") and i + 1 < len(blocks) and blocks[i + 1].kind == "table":
            # a table's name the copy took from the last heading before it ("Grading and assignments"),
            # or from the table's own title row ("Armor")
            prev = next((h for h in reversed(out) if h.kind == "heading"), None)
            first = [c for c in (blocks[i + 1].rows or [[]])[0] if _words(c)]
            if _words(b.text) and (prev is not None and _words(b.text) == _words(prev.text) or
                                   len(first) == 1 and _words(b.text) == _words(first[0])):
                doc.dispositions.append({"category": CAT_ADDED, "text": b.text})
                gone += 1
                i += 1
                continue
        out.append(b)
        i += 1
    doc.blocks[:] = out
    return gone


def restore_equations(doc, reading: dict | None, path: str) -> int:
    """In a reading of the tool’s own copy: each paragraph that is a display equation’s number, "(18)" (alone, or
    followed by the words after the equation, "(18) where ..."),
    where the copy had that numbered equation, becomes that equation again, with its picture cut from the copy
    (the carried reading's LaTeX is placed by the math step). Returns how many."""
    import pymupdf
    from .model import Block
    from .extract_digital import equation_image, _light_png
    eqs = [f for f in (reading or {}).get("formulas") or [] if f.get("display") and f.get("num")]
    if not eqs:
        return 0
    k, n, out = 0, 0, {}
    with pymupdf.open(path) as pdf:
        for i, b in enumerate(doc.blocks):
            if b.kind != "para" or k >= len(eqs) or not b.page:
                continue
            text = (b.text or "").strip()
            m = EQ_NUM.fullmatch(text)
            rest = None
            if not m:
                # the number read together with the words after the equation, "(13) where E_t denotes ..."
                m = EQ_NUM.match(text)
                if not m or not text[m.end():m.end() + 1].isspace():
                    continue
                h = re.match(r"(\s*(?:<[^>]+>\s*)*)\(\s*" + re.escape(m.group(1)) + r"\s*\)\s+", b.html or "")
                if not h:
                    continue
                rest = (text[m.end():].strip(), h.group(1) + (b.html or "")[h.end():])
            j = next((j for j in range(k, len(eqs)) if eqs[j]["num"] == m.group(1)), None)
            if j is None:
                continue
            page = pdf[b.page - 1]
            rect = _equation_rect(page, m.group(1), getattr(b, "y", None))
            if rect is None:
                continue
            k = j + 1
            nb = Block("equation", img_bytes=equation_image(page, rect), img_id=f"eq:{m.group(1)}", text="",
                       page=b.page, caption=m.group(1))
            nb.preview_png = _light_png(page, rect, ())
            nb.y = getattr(b, "y", rect.y0)
            nb.carried = True
            nb.carried_eq = eqs[j]
            if rest is None:
                out[i] = [nb]
            else:
                b.text, b.html = rest
                out[i] = [nb, b]
            n += 1
    if out:
        doc.blocks[:] = [x for i, b in enumerate(doc.blocks) for x in out.get(i, [b])]
        # another block read as an equation with the same number (a numbered table row, "(5)") gets a name of its
        # own, so it never shares the put-back equation's spoken text
        mine = {b.img_id for b in doc.blocks if getattr(b, "carried_eq", None)}
        for b in doc.blocks:
            if b.kind == "equation" and b.img_id in mine and not getattr(b, "carried_eq", None):
                b.img_id = f"{b.img_id}-{b.page}-{len(mine)}"
                mine.add(b.img_id)
    return n


def math_near(reading: dict | None) -> dict:
    """The words around each carried inline formula, by the id the math step gives it ("k0.<n>")."""
    out, n = {}, 0
    for f in (reading or {}).get("formulas") or []:
        if not f.get("latex") or f.get("display"):
            continue
        if f.get("near"):
            out[f"k0.{n}"] = f["near"]
        n += 1
    return out


def cover_pages(path: str) -> list[int]:
    """The pages (0-based) of the tool's own cover page at the start of its copy: the heading "About this
    accessible copy" and the approved notice, up to the page where the document itself starts."""
    import pymupdf
    from .allowed_changes import NOTICE_HEADING, fair_use_notice
    first = fair_use_notice()[0]
    out = []
    with pymupdf.open(path) as d:
        for i in range(min(len(d), 2)):
            t = " ".join(d[i].get_text().split())
            if i == 0 and not (t.startswith(NOTICE_HEADING) and first in t):
                break
            if i > 0 and (NOTICE_HEADING in t or first in t):
                break                                    # (never two covers)
            if i == 0:
                out.append(0)
    return out


def _page_words(doc, i: int) -> list[tuple]:
    """A page's words, lowercase, each with its place on the page measured within the box all its words fill
    (so a copy printed smaller, with wider margins, still places them alike)."""
    ws = [(w[4].lower(), w[0], w[1]) for w in doc[i].get_text("words") if w[4].strip()]
    if not ws:
        return []
    x0, x1 = min(w[1] for w in ws), max(w[1] for w in ws)
    y0, y1 = min(w[2] for w in ws), max(w[2] for w in ws)
    return [(t, (x - x0) / ((x1 - x0) or 1), (y - y0) / ((y1 - y0) or 1)) for t, x, y in ws]


def printed_copy(data: bytes) -> bool:
    """Whether a PDF is the tool's own accessible copy after it went through Print or Save as PDF: another PDF maker
    wrote it (so it carries none of the tool's stamp, tags, or reading), and its first page is the tool's cover
    page. Reading it again would lose the form boxes, formulas, and structure the first reading had."""
    import pymupdf
    from .allowed_changes import NOTICE_HEADING, fair_use_notice
    from .render import stamped_source
    if stamped_source(data)[1]:
        return False                                 # the tool's own file as it was downloaded
    try:
        with pymupdf.open(stream=data, filetype="pdf") as d:
            t = " ".join(d[0].get_text().split()) if len(d) else ""
    except Exception:
        return False
    # (the approved first sentence, or an older cover's wording: its heading and the fair use law it cites)
    return NOTICE_HEADING in t and (fair_use_notice()[0] in t or "17 U.S.C." in t)


def same_pages(data: bytes, path: str) -> bool:
    """Whether an uploaded PDF prints the same pages as the tool's copy at path: the same number of pages, and
    nearly every page holding the same words in the same places. The tool lays its copy out anew, so the original
    it was made from (or another copy of that original) places its words elsewhere and doesn't match."""
    import pymupdf
    try:
        with pymupdf.open(stream=data, filetype="pdf") as a, pymupdf.open(path) as b:
            if len(a) != len(b) or not len(a):
                return False
            alike = pages = 0
            for i in range(len(a)):
                wa, wb = _page_words(a, i), _page_words(b, i)
                if not wa and not wb:
                    continue
                pages += 1
                if min(len(wa), len(wb)) < 0.9 * max(len(wa), len(wb)):
                    continue
                same = sum(1 for p, q in zip(wa, wb) if p[0] == q[0] and abs(p[1] - q[1]) <= 0.02
                           and abs(p[2] - q[2]) <= 0.02)
                if same >= 0.9 * min(len(wa), len(wb)):
                    alike += 1
            return pages > 0 and alike >= 0.8 * pages
    except Exception:
        return False
