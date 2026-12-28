"""Audit a PDF for WCAG 2.1 AA / PDF/UA machine-checkable failures.

Each check maps to a WCAG success criterion. Checks that need human judgment
(alt-text accuracy, meaningful reading order, etc.) are not "passed" here; they are
listed in the report's manual-review checklist instead.
"""
from __future__ import annotations
import os
import re
from collections import Counter

import pikepdf
import pymupdf
from spellchecker import SpellChecker

from .model import Issue, SEVERITY_ORDER

_SPELL = SpellChecker()

STOPWORDS = {
    "en": "the and of to in is that for it with as was on are be this by not or from at which have an".split(),
    "de": "der die und in den von zu das mit sich des auf für ist im dem nicht ein eine als auch es an werden".split(),
    "fr": "le la les de des et un une est en du que qui dans pour pas sur au par plus".split(),
    "es": "el la de que y en los del se las por un para con una su al lo como más".split(),
}


def guess_language(text: str) -> str | None:
    words = re.findall(r"[a-zäöüßéèàçñáíóú]+", text.lower())
    if len(words) < 50:
        return None
    c = Counter(words)
    scores = {lang: sum(c[w] for w in sw) for lang, sw in STOPWORDS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] > 0.05 * len(words) else None


def ocr_quality(text: str) -> float | None:
    """Share of alphabetic tokens that are real dictionary words (proxy for OCR accuracy)."""
    toks = [t.lower() for t in re.findall(r"[A-Za-z][A-Za-z']+", text) if len(t) > 2]
    if len(toks) < 40:
        return None
    sample = toks[:4000]
    known = _SPELL.known(sample)
    return sum(1 for t in sample if t in known) / len(sample)


def _rel_lum(rgb):
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(fg, bg):
    l1, l2 = sorted((_rel_lum(fg), _rel_lum(bg)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _int_to_rgb(v):
    return ((v >> 16) & 255, (v >> 8) & 255, v & 255)


# --------------------------------------------------------------------------
def _walk_struct(pdf):
    """Return (counts, figures_without_alt, heading_sequence, tables_without_th, pages_with_figs)."""
    root = pdf.Root.get("/StructTreeRoot")
    if root is None:
        return None
    rolemap = {str(k): str(v) for k, v in root.get("/RoleMap", {}).items()}
    counts = Counter()
    fig_no_alt = 0
    headings = []
    tables = []        # list of (has_th)
    seen = set()

    def std(s):
        s = str(s)
        hops = 0
        while s in rolemap and hops < 5:
            s = rolemap[s]; hops += 1
        return s

    def rec(e, ctx):
        if isinstance(e, pikepdf.Array):
            for x in e:
                rec(x, ctx)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            og = e.objgen
            if og != (0, 0):
                if og in seen:
                    return
                seen.add(og)
        except Exception:
            pass
        s = std(e.S)
        counts[s] += 1
        if s in ("/Figure", "/Formula") and "/Alt" not in e and "/ActualText" not in e:
            nonlocal fig_no_alt
            fig_no_alt += 1
        if re.fullmatch(r"/H[1-6]", s):
            headings.append(int(s[2]))
        if s == "/TH" and ctx is not None:
            ctx["th"] = True
        if s == "/Table":
            t = {"th": False}
            tables.append(t)
            if "/K" in e:
                rec(e.K, t)
            return
        if "/K" in e:
            rec(e.K, ctx)

    rec(root.get("/K"), None)
    return counts, fig_no_alt, headings, [t["th"] for t in tables]


def _page_is_scanned(page) -> bool:
    """A single image covers most of the page (a scan, or a full-page figure: see _figure_alt_pages)."""
    return _largest_image_share(page) > 0.6


def _largest_image_share(page) -> float:
    return max(_image_shares(page), default=0.0)


def _image_shares(page) -> list:
    """How much of the page each of its images covers (0 to 1)."""
    area = abs(page.rect) or 1
    return [abs(pymupdf.Rect(info["bbox"]) & page.rect) / area for info in page.get_image_info()]


def _may_be_scanned_text(page, share: float, total: float, words: int) -> bool:
    """A page that is mostly pictures with little typed text on it: it may be a scan with no hidden text behind it
    (mixed.text_scans looks at it). A scan pasted into a document keeps the page's margins, so it can cover less than
    a whole-page scan does; a download stamp or a page number may be typed over a whole-page one."""
    if not (total > 0.4 and words < 20 or share > 0.6 and words < 60):
        return False
    return next(iter(page.widgets() or []), None) is None        # form boxes are kept only by the typed reader


def _figure_alt_pages(pdf) -> set:
    """0-based indexes of pages holding a tagged /Figure that has alt text."""
    root = pdf.Root.get("/StructTreeRoot")
    if root is None:
        return set()
    rolemap = {str(k): str(v) for k, v in root.get("/RoleMap", {}).items()}
    page_index = {}
    for i, pg in enumerate(pdf.pages):
        try:
            page_index[pg.obj.objgen] = i
        except Exception:
            pass
    found, seen = set(), set()

    def std(x):
        x, hops = str(x), 0
        while x in rolemap and hops < 5:
            x = rolemap[x]; hops += 1
        return x

    def pages_of(e, depth=0):
        out = set()
        if depth > 6:
            return out
        if isinstance(e, pikepdf.Array):
            for x in e:
                out |= pages_of(x, depth + 1)
            return out
        if isinstance(e, pikepdf.Dictionary):
            if "/Pg" in e:
                try:
                    k = page_index.get(e.Pg.objgen)
                    if k is not None:
                        out.add(k)
                except Exception:
                    pass
            if "/K" in e:
                out |= pages_of(e.K, depth + 1)
        return out

    def rec(e, inherited_pg=None):
        if isinstance(e, pikepdf.Array):
            for x in e:
                rec(x, inherited_pg)
            return
        if not isinstance(e, pikepdf.Dictionary):
            return
        try:
            og = e.objgen
            if og != (0, 0):
                if og in seen:
                    return
                seen.add(og)
        except Exception:
            pass
        pg = inherited_pg
        if "/Pg" in e:
            try:
                pg = page_index.get(e.Pg.objgen, pg)
            except Exception:
                pass
        if "/S" in e and std(e.S) == "/Figure" and str(e.get("/Alt", "")).strip():
            pgs = pages_of(e) or ({pg} if pg is not None else set())
            found.update(pgs)
        if "/K" in e:
            rec(e.K, pg)

    rec(root.get("/K"))
    return found


def _contrast_failures(page):
    """Text spans whose color fails 4.5:1 (3:1 large) against the fill underneath."""
    fills = []
    try:
        for d in page.get_drawings():
            if d.get("fill") is not None and d.get("rect") is not None:
                r = d["rect"]
                if abs(r) > 20:
                    fills.append((abs(r), r, tuple(int(c * 255) for c in d["fill"][:3])))
    except Exception:
        pass
    fills.sort(key=lambda x: x[0])
    fails = []
    for b in page.get_text("dict")["blocks"]:
        for l in b.get("lines", []):
            for s in l["spans"]:
                t = s["text"].strip()
                if len(t) < 2:
                    continue
                fg = _int_to_rgb(s["color"])
                c = pymupdf.Rect(s["bbox"])
                center = pymupdf.Point((c.x0 + c.x1) / 2, (c.y0 + c.y1) / 2)
                bg = (255, 255, 255)
                for _, r, col in fills:
                    if center in r:
                        bg = col
                        break
                large = s["size"] >= 18 or (s["size"] >= 14 and "Bold" in s["font"])
                need = 3.0 if large else 4.5
                cr = contrast_ratio(fg, bg)
                if cr < need:
                    fails.append((t[:40], round(cr, 2), fg, bg))
    return fails


# --------------------------------------------------------------------------
def audit_pdf(path: str, own_output: bool = False) -> dict:
    # own_output: the tool's finished PDF. Two scans that can find nothing there are skipped (owner's choice,
    # 12-16, to speed up long documents): the hidden-table scan (the tool tags every table it makes) and the
    # contrast scan (the copy uses the tool's own colours on white, checked by axe on the web page)
    issues: list[Issue] = []
    info = {}
    pdf = pikepdf.open(path)
    doc = pymupdf.open(path)
    n = len(doc)
    info["pages"] = n

    # --- Encryption / AT access (PDF/UA 7.16 -> WCAG 4.1.2 / 1.3.1)
    if pdf.is_encrypted and not pdf.allow.accessibility:
        issues.append(Issue("encryption-blocks-at", "1.3.1 Info and Relationships (A)", "critical",
                            "Security settings block assistive technology from reading the text."))

    # --- Text layer, scanned pages, OCR quality
    all_text = []
    scanned_pages, no_text_pages, figure_pages = [], [], []
    landscape_scans, maybe_scans = [], []
    fig_alt = _figure_alt_pages(pdf)
    for i, page in enumerate(doc):
        t = page.get_text()
        all_text.append(t)
        shares = _image_shares(page)
        share = max(shares, default=0.0)
        if _may_be_scanned_text(page, share, sum(shares), len(t.split())):
            maybe_scans.append(i + 1)
        # A full-page image tagged as a Figure with alt text (a cover, a form shown as a picture) is a figure,
        # not a scan: its text alternative is the alt text and description, which a person must check.
        if share > 0.6 and i in fig_alt:
            figure_pages.append(i + 1)
            continue
        if share > 0.6:
            scanned_pages.append(i + 1)
            if page.rect.width > page.rect.height * 1.15:
                landscape_scans.append(i + 1)
        # Little or no text only matters when the page is mostly an image; a reflowed page that ends with a
        # short line ("9. England.") is fine.
        if len(t.strip()) < 20 and share > 0.25:
            no_text_pages.append(i + 1)
    text = "\n".join(all_text)
    # routing in the pipeline counts every page that is mostly one image, as before
    info["scanned_pages"] = len(scanned_pages) + len(figure_pages)
    info["figure_pages"] = figure_pages
    # for reading a file of typed and scanned pages page by page (pdfa11y/mixed.py): which pages are mostly one
    # image (a scan, or a scan tagged as a figure, as JSTOR does), and which carry a real text layer (words on a
    # page that isn't mostly an image)
    info["scan_like_pages"] = sorted(scanned_pages + figure_pages)
    info["text_pages"] = [i + 1 for i, t in enumerate(all_text) if i + 1 not in scanned_pages
                          and i + 1 not in figure_pages and len(t.split()) >= 20]
    info["maybe_scan_pages"] = maybe_scans
    if no_text_pages:
        issues.append(Issue("no-text-layer", "1.1.1 Non-text Content (A)", "critical",
                            "Pages are images with no readable text layer (screen readers hear nothing).",
                            len(no_text_pages), no_text_pages))
    q = ocr_quality(text)
    info["word_validity"] = q
    if scanned_pages and q is not None and q < 0.93:
        issues.append(Issue("poor-ocr", "1.1.1 Non-text Content (A)", "critical",
                            f"Scanned text layer is unreliable: only {q:.0%} of words are real words "
                            "(garbled or duplicated OCR). Screen-reader users get misreadings.",
                            len(scanned_pages), scanned_pages))
    if scanned_pages:
        issues.append(Issue("image-of-text", "1.4.5 Images of Text (AA)", "serious",
                            "Text is presented as a scanned image; it cannot be resized, reflowed, or recolored.",
                            len(scanned_pages), scanned_pages))
    if figure_pages:
        issues.append(Issue("image-of-text-review", "1.4.5 Images of Text (AA)", "minor",
                            "Needs a person: full-page images have alt text. Check that the alt text or "
                            "description includes all the text shown in the image.",
                            len(figure_pages), figure_pages))
    if landscape_scans:
        issues.append(Issue("two-up-spread", "1.3.2 Meaningful Sequence (A)", "serious",
                            "Pages are two-page book spreads; reading order runs across facing pages and "
                            "running heads/page numbers interrupt the text.",
                            len(landscape_scans), landscape_scans))

    # --- Tagging & structure (WCAG 1.3.1)
    marked = bool(pdf.Root.get("/MarkInfo", {}).get("/Marked", False))
    struct = _walk_struct(pdf)
    if not marked or struct is None or sum(struct[0].values()) < 3:
        issues.append(Issue("untagged", "1.3.1 Info and Relationships (A)", "critical",
                            "Document is not tagged, so headings, lists, and tables are invisible to assistive technology."))
        n_img = sum(len(p.get_image_info()) for p in doc)
        if n_img and not scanned_pages:
            issues.append(Issue("figure-alt", "1.1.1 Non-text Content (A)", "critical",
                                "Images and charts have no alternative text.", n_img))
    else:
        counts, fig_no_alt, headings, tables = struct
        info["tags"] = dict(counts.most_common(12))
        if fig_no_alt:
            issues.append(Issue("figure-alt", "1.1.1 Non-text Content (A)", "critical",
                                "Tagged images have no alternative text.", fig_no_alt))
        imgs_placed = sum(len(p.get_image_info()) for p in doc)
        # a picture of an equation is tagged Formula (with its spoken text), which is as good as Figure
        if imgs_placed and counts.get("/Figure", 0) + counts.get("/Formula", 0) == 0 and not scanned_pages:
            issues.append(Issue("image-untagged", "1.1.1 Non-text Content (A)", "serious",
                                "Images are not tagged as figures (no text alternative possible).", imgs_placed))
        if not headings and n > 2:
            issues.append(Issue("no-headings", "1.3.1 Info and Relationships (A)", "serious",
                                "No heading tags; users cannot navigate by section."))
        else:
            skips = sum(1 for a, b in zip(headings, headings[1:]) if b > a + 1)
            if headings and headings[0] != 1:
                skips += 1
            if skips:
                issues.append(Issue("heading-skip", "1.3.1 Info and Relationships (A)", "moderate",
                                    f"Heading levels skip (e.g., H1 straight to H{max(headings)}).", skips))
        if scanned_pages and struct is not None and q is not None and q < 0.93:
            issues.append(Issue("tags-on-bad-text", "1.3.1 Info and Relationships (A)", "serious",
                                "Tags exist but were auto-generated over the bad OCR layer (e.g., body text tagged as H6)."))
        no_th = sum(1 for th in tables if not th)
        if no_th:
            issues.append(Issue("table-headers", "1.3.1 Info and Relationships (A)", "serious",
                                "Tables have no header cells.", no_th))
        # tables drawn but not tagged as tables
        if not scanned_pages and not own_output and counts.get("/Table", 0) == 0:
            tab_pages = _visual_table_pages(path)
            if tab_pages:
                issues.append(Issue("table-untagged", "1.3.1 Info and Relationships (A)", "serious",
                                    "Data tables are tagged as plain paragraphs, so row/column relationships are lost.",
                                    len(tab_pages), tab_pages))

    # --- Title (2.4.2)
    title = (doc.metadata or {}).get("title", "").strip()
    vp = pdf.Root.get("/ViewerPreferences", {})
    if not title:
        issues.append(Issue("doc-title", "2.4.2 Page Titled (A)", "serious", "Document has no title in its metadata."))
    elif re.search(r"[Œ�]", title):
        issues.append(Issue("doc-title", "2.4.2 Page Titled (A)", "moderate",
                            f"Document title contains corrupted characters: “{title}”."))
    if title and not bool(vp.get("/DisplayDocTitle", False)):
        issues.append(Issue("display-doc-title", "2.4.2 Page Titled (A)", "minor",
                            "Viewer shows the file name instead of the document title (DisplayDocTitle not set)."))

    # --- Language (3.1.1)
    lang = str(pdf.Root.get("/Lang", "")).strip()
    detected = guess_language(text)
    info["lang_declared"], info["lang_detected"] = lang, detected
    if not lang:
        issues.append(Issue("doc-lang", "3.1.1 Language of Page (A)", "serious",
                            "Document language is not set; screen readers may use the wrong voice/pronunciation."))
    elif detected and not lang.lower().startswith(detected):
        issues.append(Issue("doc-lang", "3.1.1 Language of Page (A)", "serious",
                            f"Document language is declared as “{lang}” but the text is {detected.upper()}; "
                            "screen readers will mispronounce it."))

    # --- Bookmarks (2.4.5 Multiple Ways)
    if n >= 9 and not doc.get_toc():
        issues.append(Issue("bookmarks", "2.4.5 Multiple Ways (AA)", "moderate",
                            f"{n}-page document has no bookmarks for navigation."))

    # --- Tab order (2.4.3) on pages with annotations
    bad_tabs = [i + 1 for i, p in enumerate(pdf.pages)
                if "/Annots" in p.obj and len(p.obj.Annots) and str(p.obj.get("/Tabs", "")) != "/S"]
    if bad_tabs:
        issues.append(Issue("tab-order", "2.4.3 Focus Order (A)", "minor",
                            "Pages with links don’t specify structure-based tab order.", len(bad_tabs), bad_tabs))

    # --- Fonts without Unicode mapping (1.3.1 / 4.1.1)
    # every font object in the file, read once (page.get_fonts() lists a font again for every drawing that
    # uses it: millions of entries in a PDF with many vector equations)
    bad_fonts = set()
    for xref in range(1, doc.xref_length()):
        try:
            if doc.xref_get_key(xref, "Type")[1] != "/Font":
                continue
        except Exception:                               # noqa: BLE001 - a free or broken entry in the file
            continue
        ftype = doc.xref_get_key(xref, "Subtype")[1].lstrip("/")
        if ftype == "Type3" or (ftype == "Type0" and doc.xref_get_key(xref, "ToUnicode")[0] == "null"):
            bad_fonts.add(doc.xref_get_key(xref, "BaseFont")[1].lstrip("/") or f"font {xref}")
    if bad_fonts:
        issues.append(Issue("font-unicode", "1.3.1 Info and Relationships (A)", "moderate",
                            "Some fonts lack a Unicode map; characters may be read incorrectly.", len(bad_fonts),
                            detail=", ".join(sorted(bad_fonts))[:200]))

    # --- Math/symbol fonts whose glyphs map to the wrong characters; unstructured equations
    from .symbols import audit_symbol_fonts
    known_bad, unknown_bad, sym_pages, unk_names = audit_symbol_fonts(doc)
    if known_bad or unknown_bad:
        issues.append(Issue("symbol-mapping", "1.3.1 Info and Relationships (A)", "serious",
                            "Math and symbol characters are encoded wrongly (e.g., '(' reads as 'ð', '=' as '¼', 'β' as 'b'); "
                            "screen readers and copy/paste get nonsense.", known_bad + unknown_bad, sorted(sym_pages),
                            ("Unrecognized fonts: " + ", ".join(sorted(unk_names))) if unk_names else ""))
    eq_nums = 0
    for p in doc:
        for b in p.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                t = "".join(s_["text"] for s_ in l["spans"]).strip()
                if re.fullmatch(r"[(\u00f0]\d{1,3}[)\u00de]", t) or re.search(r"\s{2,}[(\u00f0]\d{1,3}[)\u00de]$", t):
                    eq_nums += 1
    formula_tags = struct[0].get("/Formula", 0) if struct else 0
    if eq_nums and formula_tags < eq_nums:
        issues.append(Issue("math-unstructured", "1.1.1 Non-text Content (A)", "serious",
                            "Display equations have no math structure (MathML/Formula tag) or text alternative; "
                            "they are read as scattered symbols.", eq_nums))

    # --- Icon glyphs that extract as blanks (emoji/symbol fonts) -> no text alternative (1.1.1)
    blank_icons, bi_pages = 0, set()
    hl_pages = set()
    for i, p in enumerate(doc):
        for b in p.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                for s_ in l["spans"]:
                    if re.search(r"emoji|wingding|webding|zapf", s_["font"], re.I) and not s_["text"].strip():
                        blank_icons += 1; bi_pages.add(i + 1)
        if not scanned_pages:
            for dr in p.get_drawings():
                f = dr.get("fill")
                if f and f[0] > 0.9 and f[1] > 0.85 and f[2] < 0.35 and dr["rect"].height < 25:
                    hl_pages.add(i + 1)
    if blank_icons:
        issues.append(Issue("icon-glyph-blank", "1.1.1 Non-text Content (A)", "serious",
                            "Meaningful icons (emoji/symbol glyphs) are read as blank spaces; their meaning is lost.",
                            blank_icons, sorted(bi_pages)))
    if hl_pages:
        issues.append(Issue("highlight-color", "1.4.1 Use of Color (A)", "moderate",
                            "Highlighting (color only) appears to carry meaning; screen readers do not announce it.",
                            len(hl_pages), sorted(hl_pages)))

    # --- Contrast (1.4.3) – born-digital pages only
    if not scanned_pages and not own_output:
        cfails, cpages = [], []
        for i, p in enumerate(doc):
            f = _contrast_failures(p)
            if f:
                cfails += f
                cpages.append(i + 1)
        if cfails:
            ex = "; ".join(f"“{t}” {cr}:1" for t, cr, *_ in cfails[:3])
            issues.append(Issue("contrast", "1.4.3 Contrast (Minimum) (AA)", "serious",
                                "Text does not meet minimum contrast.", len(cfails), cpages, ex))

    issues.sort(key=lambda x: SEVERITY_ORDER[x.severity])
    return {"issues": [i.to_dict() for i in issues], "info": info}


def page_workers(n_pages: int) -> int:
    """How many processes read a long PDF's pages at once (PDF_PAGE_WORKERS, default up to 4).
    Short documents are read in this process: starting workers would cost more than it saves."""
    try:
        want = int(os.environ.get("PDF_PAGE_WORKERS", "4"))
    except ValueError:
        want = 4
    return max(1, min(want, os.cpu_count() or 1, n_pages // 15))


def map_page_ranges(path: str, fn, n_pages: int) -> list:
    """fn(path, first, last) -> list, run over page ranges [first, last) in parallel processes when the PDF is long.
    The results are joined in page order, so they are exactly what one pass over all pages gives."""
    workers = page_workers(n_pages)
    if workers <= 1:
        return fn(path, 0, n_pages)
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing
    step = -(-n_pages // workers)
    ranges = [(a, min(a + step, n_pages)) for a in range(0, n_pages, step)]
    # "spawn": safe while other threads run in this process (the math reader's background thread)
    try:
        with ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn")) as ex:
            parts = list(ex.map(fn, [path] * len(ranges), [a for a, _ in ranges], [b for _, b in ranges]))
    except Exception:                    # noqa: BLE001 - a worker that can't start: read the pages here instead
        return fn(path, 0, n_pages)
    return [x for part in parts for x in part]


def _visual_table_pages(path):
    import pdfplumber
    with pdfplumber.open(path) as pl:
        n = len(pl.pages)
    return map_page_ranges(path, _visual_table_range, n)


def _visual_table_range(path, first, last):
    import pdfplumber
    pages = []
    with pdfplumber.open(path, pages=list(range(first + 1, last + 1))) as pl:
        for i, p in zip(range(first, last), pl.pages):
            try:
                ts = p.find_tables({"vertical_strategy": "text", "horizontal_strategy": "text",
                                    "min_words_vertical": 4, "min_words_horizontal": 3})
            except Exception:
                continue
            for t in ts:
                rows = t.extract()
                if len(rows) >= 4 and max(len(r) for r in rows) >= 4:
                    cells = [c for r in rows for c in r if c]
                    if len(cells) > 0.6 * len(rows) * max(len(r) for r in rows):
                        pages.append(i + 1)
                        break
    return pages
