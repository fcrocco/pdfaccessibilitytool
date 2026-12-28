"""Independent verification of remediated outputs."""
from __future__ import annotations
import json
import os
import re
import subprocess
from collections import Counter
try:
    # the same algorithm as Python's difflib, compiled (MIT): identical results, about 6x faster on long texts
    from cydifflib import SequenceMatcher
except ImportError:                          # pragma: no cover - plain difflib still works, only slower
    from difflib import SequenceMatcher

import pymupdf

from . import symbols

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")


def axe_html(html_path: str, out_json: str, shot: str | None = None) -> dict:
    cmd = ["node", os.path.join(TOOLS, "axe_check.js"), os.path.abspath(html_path), os.path.abspath(out_json)] + \
          ([os.path.abspath(shot)] if shot else [])
    r = subprocess.run(cmd, cwd=TOOLS, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        return {"error": r.stderr[-800:]}
    with open(out_json) as f:
        return json.load(f)


def pdf_structure_check(pdf_path: str) -> dict:
    """Tag-level checks on the output PDF beyond the generic audit, including what YuJa Panorama reports:
    empty tags, a first heading that isn't H1 or a skipped level, and reading order that jumps back up a page."""
    import pikepdf
    from .render import _drop_empty_marked_content
    pdf = pikepdf.open(pdf_path)
    unpainted = _drop_empty_marked_content(pdf, apply=False)
    counts = Counter()
    fig_alt, fig_total, th, empty = 0, 0, 0, 0
    headings, nested_links = [], []
    seen = set()
    pdf_page_no = {p.objgen: i + 1 for i, p in enumerate(pdf.pages)}

    def rec(e, pg=None):
        """Returns True if e points at something drawn on a page."""
        nonlocal fig_alt, fig_total, th, empty
        if isinstance(e, pikepdf.Array):
            return any([rec(x, pg) for x in e])
        if isinstance(e, int):
            return pg is None or (pg.objgen, int(e)) not in unpainted
        if not isinstance(e, pikepdf.Dictionary):
            return False
        if "/S" not in e:
            if str(e.get("/Type", "")) == "/MCR":
                mpg = e.get("/Pg", pg)
                return mpg is None or (mpg.objgen, int(e.MCID)) not in unpainted
            return True                 # OBJR: a link annotation
        try:
            if e.objgen in seen:
                return True
            seen.add(e.objgen)
        except Exception:
            pass
        s = str(e.S)
        pg = e.get("/Pg", pg)
        counts[s] += 1
        if re.fullmatch(r"/H[1-6]", s):
            headings.append(int(s[2]))
        if s == "/Link" and "/K" in e and any(isinstance(x, pikepdf.Dictionary) and "/S" in x
                                               for x in (e.K if isinstance(e.K, pikepdf.Array) else [e.K])):
            nested_links.append(pdf_page_no.get(pg.objgen) if pg is not None else None)
        if s == "/Figure":
            fig_total += 1
            if "/Alt" in e and str(e.Alt).strip():
                fig_alt += 1
        content = rec(e.K, pg) if "/K" in e else False
        kids = (list(e.K) if isinstance(e.K, pikepdf.Array) else [e.K]) if "/K" in e else []
        # a grouping tag around one other tag and nothing else (WeasyPrint's wrapper around a picture)
        wrapper = s in ("/NonStruct", "/Span", "/Div") and len(kids) == 1 and _wraps_only_image(kids[0])
        # a heading whose only content is another tag holding one piece of text: YuJa Panorama reports it as
        # empty (this matched every Panorama report we have); the heading should hold its text itself
        lone = s in ("/H1", "/H2", "/H3", "/H4", "/H5", "/H6") and not any(isinstance(x, int) for x in kids) \
            and _mcid_count(e) == 1
        if (not content or wrapper or lone) and s not in ("/TD", "/TH", "/TR") and "/Alt" not in e \
                and "/ActualText" not in e:
            empty += 1                  # what YuJa Panorama reports as "The tag is empty"
        return content

    if "/K" in pdf.Root.StructTreeRoot:
        rec(pdf.Root.StructTreeRoot.K)
    skips = sum(1 for a, b in zip(headings, headings[1:]) if b > a + 1) + (1 if headings and headings[0] != 1 else 0)
    meta = pdf.open_metadata()
    # fill-in boxes of a fillable form, read from the built PDF: each one needs a spoken name (TU), its own Form
    # tag (StructParent), and pages with boxes need tab order by structure (/Tabs /S)
    fields, unnamed, untagged, tab_pages = 0, 0, 0, []
    for i, p in enumerate(pdf.pages):
        widgets = [a for a in p.obj.get("/Annots", []) if str(a.get("/Subtype", "")) == "/Widget"]
        if not widgets:
            continue
        if str(p.obj.get("/Tabs", "")) != "/S":
            tab_pages.append(i + 1)
        for a in widgets:
            fields += 1
            par = a.get("/Parent", a)
            if not str(a.get("/TU", "") or par.get("/TU", "")).strip():
                unnamed += 1
            if "/StructParent" not in a:
                untagged += 1
    return {"tags": dict(counts.most_common(14)), "figures": fig_total, "figures_with_alt": fig_alt,
            "form_fields": {"count": fields, "unnamed": unnamed, "untagged": untagged, "tab_order_pages": tab_pages},
            "empty_tags": empty, "heading_order_problems": skips,
            "reading_order_jumps": reading_order_jumps(pdf_path),
            "mcid_order_pages": mcid_order_pages(pdf),
            # a link whose text sits in another tag inside it (WeasyPrint does this for raised or lowered
            # text, e.g. "UO₂²⁺" in a reference): YuJa Panorama reports "Check reading order" for it
            "nested_link_pages": sorted({p for p in nested_links if p}),
            "pdfua_identifier": "pdfuaid:part" in str(meta) or "pdfuaid" in pdf.Root.Metadata.read_bytes().decode("latin1"),
            "lang": str(pdf.Root.get("/Lang", "")), "display_doc_title": bool(pdf.Root.get("/ViewerPreferences", {}).get("/DisplayDocTitle", False)),
            "title": str(pdf.docinfo.get("/Title", "")), "bookmarks": len(pymupdf.open(pdf_path).get_toc())}


def mcid_order_pages(pdf) -> list:
    """Pages whose marked-content numbers don't go up in tag order. YuJa Panorama reports these as
    "Check reading order" (it compares the numbers with the tag order, not the positions on the page)."""
    from .render import tag_order_mcids
    order = tag_order_mcids(pdf)
    return [i + 1 for i, p in enumerate(pdf.pages) if order.get(p.objgen, []) != sorted(order.get(p.objgen, []))]


def _mcid_count(e) -> int:
    import pikepdf
    if isinstance(e, int):
        return 1
    if isinstance(e, pikepdf.Array):
        return sum(_mcid_count(x) for x in e)
    if isinstance(e, pikepdf.Dictionary):
        if "/S" in e:
            return _mcid_count(e.K) if "/K" in e else 0
        return 1 if str(e.get("/Type", "")) == "/MCR" else 0
    return 0


def _wraps_only_image(e) -> bool:
    """e is a Figure or Formula, or a plain grouping tag around one (and nothing else)."""
    import pikepdf
    if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
        return False
    if str(e.S) in ("/Figure", "/Formula"):
        return True
    if str(e.S) in ("/NonStruct", "/Span", "/Div") and "/K" in e:
        kids = list(e.K) if isinstance(e.K, pikepdf.Array) else [e.K]
        return len(kids) == 1 and _wraps_only_image(kids[0])
    return False


def reading_order_jumps(pdf_path: str) -> list:
    """Places where the reading order jumps back up the page (WCAG 1.3.2): going through each page's marked
    content in tag order, a piece of text that sits wholly above the piece read just before it. Header cells (TH)
    are not counted. A jump between two cells of one table row ("in_table") is the right order (a row is read
    across). Test copies showed YuJa Panorama does not use this rule; its "Check reading order" comes from
    content numbering (mcid_order_pages) and from links with tags nested inside them (nested_link_pages).
    Returns [{"page", "text", "after", "in_table"}]."""
    import pikepdf
    pdf = pikepdf.open(pdf_path)
    root = pdf.Root.get("/StructTreeRoot")
    if root is None:
        return []
    page_no = {p.objgen: i for i, p in enumerate(pdf.pages)}
    order = []          # (page index, mcid, header cell?, table row)
    seen = set()

    def walk(e, pg, th, row):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x, pg, th, row)
            return
        if isinstance(e, int):
            if pg is not None:
                order.append((page_no.get(pg.objgen), int(e), th, row))
            return
        if not isinstance(e, pikepdf.Dictionary):
            return
        if "/S" not in e:
            if str(e.get("/Type", "")) == "/MCR":
                mpg = e.get("/Pg", pg)
                if mpg is not None:
                    order.append((page_no.get(mpg.objgen), int(e.MCID), th, row))
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        s = str(e.S)
        if s == "/TR":
            row = e.objgen
        if "/K" in e:
            walk(e.K, e.get("/Pg", pg), th or s == "/TH", row)

    if "/K" in root:
        walk(root.K, None, False, None)
    boxes, text = {}, {}
    from .audit import map_page_ranges
    for key, box, t in map_page_ranges(pdf_path, _mcid_boxes, len(pdf.pages)):
        boxes[key], text[key] = box, t
    jumps, prev = [], None
    for pg, m, th, row in order:
        b = boxes.get((pg, m))
        if not b:
            continue
        # (a raised piece of a formula read after the piece below it, an exponent after a stacked denominator,
        # sits a little above it on the same line: short pieces a few points apart are not a jump)
        short = prev and len(text[(pg, m)].strip()) <= 3 and len(text[prev[2]].strip()) <= 3 \
            and b[1] >= prev[1][0] - 4
        if prev and prev[0] == pg and b[1] < prev[1][0] - 2 and not th and not short:
            jumps.append({"page": pg + 1, "text": text[(pg, m)][:60], "after": text[prev[2]][:60],
                          "in_table": row is not None and row == prev[3]})
        prev = (pg, b, (pg, m), row)
    return jumps


def _mcid_boxes(pdf_path, first, last):
    """For pages [first, last): [((page index, mcid), [top, bottom], text)] of each piece of marked content."""
    import pdfplumber
    boxes, text = {}, {}
    with pdfplumber.open(pdf_path, pages=list(range(first + 1, last + 1))) as pl:
        for i, p in zip(range(first, last), pl.pages):
            for c in p.chars:
                m = c.get("mcid")
                if m is None or not c["text"].strip():
                    continue
                b = boxes.get((i, m))
                boxes[(i, m)] = [c["top"], c["bottom"]] if b is None else [min(b[0], c["top"]), max(b[1], c["bottom"])]
                text[(i, m)] = text.get((i, m), "") + c["text"]
    return [(k, boxes[k], text[k]) for k in boxes]


def _words(t):
    return re.findall(r"[a-z0-9]+", t.lower().replace("’", "'"))


def fidelity(source_pdf: str, html_text: str, drop_lines: set | None = None) -> dict:
    """How much of the source's text survives, in order. Source headers/footers excluded."""
    from .symbols import fix_text, span_text_with_spaces
    doc = pymupdf.open(source_pdf)
    symbols.learn(doc)
    npages = len(doc)
    pages = []
    zone_count = Counter()
    norm = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t).strip().lower())
    for page in doc:
        H = page.rect.height
        lines, seen = [], set()
        for b in symbols.name_unknowns(page, page.get_text("rawdict"))["blocks"]:
            for l in b.get("lines", []):
                t = " ".join(fix_text(s["font"], span_text_with_spaces(s)) for s in l["spans"])
                y0, y1 = l["bbox"][1], l["bbox"][3]
                inzone = y1 < 0.09 * H or y0 > 0.85 * H
                edge = y1 < 0.07 * H or y0 > 0.92 * H
                lines.append((t, inzone, edge, l["bbox"][1]))
                if inzone:
                    seen.add(norm(t))
        zone_count.update(seen)
        pages.append(lines)
    repeated = {k for k, v in zone_count.items() if v >= max(2, 0.4 * npages)}
    num_y = Counter()
    for lines in pages:
        for t, inzone, edge, y0 in lines:
            if inzone and re.fullmatch(r"(page\s*)?#+(\s*of\s*#+)?", norm(t)) and \
                    not any(abs(y0 - y2) < 3 and t2 is not t for t2, _, _, y2 in lines):
                num_y[round(y0 / 4)] += 1
    folio_y = {y for y, c in num_y.items() if c >= max(2, 0.4 * npages)}
    src = []
    for lines in pages:
        for t, inzone, edge, y0 in lines:
            nl = norm(t)
            if inzone and re.fullmatch(r"[#\s]+", nl) and round(y0 / 4) in folio_y:
                continue
            # running headers/footers and page numbers are intentionally artifacted, same rule as extraction
            if inzone and ((nl in repeated and (edge or not re.fullmatch(r"[#\s]+", nl))) or
                           (edge and re.fullmatch(r"(page\s*)?#+(\s*of\s*#+)?", nl))):
                continue
            src.append(t)
    from .audit import _SPELL
    joined = "\n".join(src)
    # line-end hyphenation: "deter- mined" -> "determined" (compounds like "self- assembly" keep the hyphen)
    vocab = set(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]*[A-Za-z]", joined))

    def _hy(m):
        a, b = m.group(1), m.group(2)
        j = (a + b).lower()
        if f"{a}-{b}".lower() in vocab and j not in vocab:
            return a + "-" + b
        if j in _SPELL or j in vocab:
            return a + b
        return a + "-" + b if (a.lower() in _SPELL and b.lower() in _SPELL and len(a) > 2 and len(b) > 2) else a + b
    joined = re.sub(r"([A-Za-z]+)-\s*\n\s*([a-z]+)", _hy, joined)          # only hyphens at line ends
    sw, ow = _words(joined), _words(html_text)
    sc, oc = Counter(sw), Counter(ow)
    covered = sum(min(sc[w], oc[w]) for w in sc)
    sm = SequenceMatcher(None, sw, ow, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    missing = [w for w in sc if oc[w] == 0][:25]
    return {"source_words": len(sw), "output_words": len(ow),
            "word_coverage": covered / max(1, len(sw)), "in_order": matched / max(1, len(sw)),
            "missing_sample": missing}


def html_visible_text(html_str: str) -> str:
    t = re.sub(r"<style.*?</style>", " ", html_str, flags=re.S)
    t = re.sub(r"<footer.*?</footer>", " ", t, flags=re.S)
    t = re.sub(r'<span class="sr-only">.*?</span>', " ", t)
    t = re.sub(r'<p class="margin-note"><span class="label">Margin note:</span>', " ", t)
    t = re.sub(r"<[^>]+>", " ", t)
    import html as h
    return h.unescape(t)


def lms_checks(html_str: str) -> list:
    """Rules that LMS accessibility checkers (YuJa Panorama, Anthology Ally) apply beyond axe-core.
    No length rule: a reading's length can't change without changing the author's text."""
    import html as H
    issues = []
    body = re.sub(r"<style.*?</style>", "", html_str, flags=re.S)
    tables = re.findall(r"<table\b.*?</table>", body, flags=re.S)
    nocap = sum(1 for t in tables if "<caption" not in t)
    if nocap:
        issues.append({"rule": "table-caption", "severity": "major", "count": nocap, "message": "Table does not have a caption"})
    links = re.findall(r'<a href="([^"]*)"[^>]*>(.*?)</a>', body, flags=re.S)
    url_text = [u for u, t in links if re.match(r"\s*(https?://|www\.)", re.sub("<[^>]+>", "", t), re.I)]
    if url_text:
        issues.append({"rule": "link-text-url", "severity": "major", "count": len(url_text),
                       "message": "Link text is a raw URL; it should describe the destination", "sample": url_text[:3]})
    vague = [t for u, t in links if re.sub("<[^>]+>", "", t).strip().lower() in ("here", "click here", "link", "this link", "more", "read more")]
    if vague:
        issues.append({"rule": "link-text-vague", "severity": "major", "count": len(vague), "message": "Link text is not descriptive"})
    # consecutive links (in reading order) to the same URL with little or no text between them
    adj = []
    seq = list(re.finditer(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S))
    for a, b in zip(seq, seq[1:]):
        between = H.unescape(re.sub(r"<[^>]+>", " ", body[a.end():b.start()])).strip()
        if a.group(1) == b.group(1) and not a.group(1).startswith("#") and len(between) <= 30:
            adj.append(a.group(1))
    if adj:
        issues.append({"rule": "adjacent-same-url", "severity": "minor", "count": len(adj), "message": "Adjacent links contain the same URL"})
    bad_mail = [u for u, _ in links if u.lower().startswith("mailto:") and "@" not in u]
    if bad_mail:
        issues.append({"rule": "invalid-mailto", "severity": "review", "count": len(bad_mail),
                       "message": "Email link has no valid address (carried over from the source)", "sample": bad_mail[:3]})
    empty = [u for u, t in links if not re.sub("<[^>]+>", "", t).strip() and "alt=" not in t]
    if empty:
        issues.append({"rule": "link-empty", "severity": "severe", "count": len(empty), "message": "Link has no text"})
    long_alt = [a for a in re.findall(r'<img[^>]*\salt="([^"]*)"', body) if len(H.unescape(a)) > 120]
    if long_alt:
        issues.append({"rule": "alt-too-long", "severity": "minor", "count": len(long_alt),
                       "message": "Alternative description longer than 120 characters"})
    ths = re.findall(r"<th\b([^>]*)>(.*?)</th>", body, flags=re.S)
    noscope = [t for a, t in ths if "scope=" not in a and H.unescape(re.sub("<[^>]+>", "", t)).strip()]
    if noscope:
        issues.append({"rule": "th-no-scope", "severity": "minor", "count": len(noscope),
                       "message": "Table header does not have a scope"})
    uneven = uneven_tables(body)
    if uneven:
        issues.append({"rule": "table-uneven-rows", "severity": "severe", "count": len(uneven),
                       "message": "Table rows have different numbers of columns (PDF/UA checkers fail this)",
                       "sample": uneven[:3]})
    long_th = [t for a, t in ths if len(H.unescape(re.sub("<[^>]+>", "", t)).strip()) > 120]
    if long_th:
        issues.append({"rule": "th-too-long", "severity": "minor", "count": len(long_th),
                       "message": "Table header is longer than 120 characters"})
    return issues


def html_counts(html_str: str) -> dict:
    """How many tables, links, and so on the page has, so the report can tell a passed check from one that had
    nothing to look at."""
    body = re.sub(r"<style.*?</style>", "", html_str, flags=re.S)
    return {"tables": len(re.findall(r"<table\b", body)), "links": len(re.findall(r"<a\b[^>]*href=", body)),
            "emails": len(re.findall(r'<a\b[^>]*href="mailto:', body, flags=re.I)),
            "images": len(re.findall(r'<img\b[^>]*\salt="[^"]', body)), "headers": len(re.findall(r"<th\b", body))}


def uneven_tables(body: str) -> list:
    """Tables whose rows don't all cover the same number of columns (counting colspan and rowspan): PDF/UA
    checkers such as veraPDF (rule 7.2-43) fail such a table, and a screen reader can't line its cells up.
    Returns the first cell text of each such table."""
    import html as H
    out = []
    for t in re.findall(r"<table\b.*?</table>", body, flags=re.S):
        widths, carry = [], []                     # carry: rows still covered by a cell above, per column
        for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", t, flags=re.S):
            width, col = 0, 0
            carry = [c - 1 for c in carry]
            for a in re.findall(r"<t[hd]\b([^>]*)>", tr):
                cs = int((re.search(r'colspan="?(\d+)', a) or [0, 1])[1])
                rs = int((re.search(r'rowspan="?(\d+)', a) or [0, 1])[1])
                while col < len(carry) and carry[col] > 0:
                    col += 1
                for k in range(col, col + cs):
                    while len(carry) <= k:
                        carry.append(0)
                    carry[k] = rs
                col += cs
            width = sum(1 for c in carry if c > 0)
            widths.append(width)
        if len(set(widths)) > 1:
            first = re.search(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", t, flags=re.S)
            out.append(H.unescape(re.sub("<[^>]+>", "", first.group(1) if first else "")).strip()[:60])
    return out


# ---------------------------------------------------------------------------------------------
# Content-fidelity check: the remediated copy must carry the original's text unchanged, except for
# changes that accessibility requires. Additions are marked in the HTML (data-a11y="added"); text that
# had to be replaced keeps its original in data-a11y-original. Everything else must match the original.
# ---------------------------------------------------------------------------------------------
# Chinese, Japanese, and Korean characters are one token each: the text has no spaces between words, so a line
# may break after any character, and the HTML and the PDF break their lines in different places
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af"
TOKEN_RE = re.compile(rf"[{_CJK}]|[^\W{_CJK}]+|[^\w\s]", re.U)
BULLETS = "•▪●◦‣∙■□➢✓✔❖►–-*"


def tokens(t: str) -> list:
    import unicodedata
    t = unicodedata.normalize("NFC", t).replace("­", "")
    return TOKEN_RE.findall(t)


def _visible_text(soup) -> str:
    """Text as a reader meets it: inline markup (sub, sup, em, a) adds no space; block boundaries do."""
    from bs4 import NavigableString
    BLOCK = {"p", "div", "li", "td", "th", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "caption", "figcaption",
             "dt", "dd", "br", "section", "article", "nav", "table", "ul", "ol", "dl", "figure", "details",
             "summary", "aside", "header", "footer", "main", "blockquote", "pre"}
    for el in soup.find_all(BLOCK):
        el.insert_before(NavigableString("\n"))
        el.append(NavigableString("\n"))
    return soup.get_text("")


def remediated_text(html_str: str) -> str:
    """Visible text of a remediated page with accessibility additions taken out and replaced text
    put back to its original wording."""
    from bs4 import BeautifulSoup, NavigableString
    soup = BeautifulSoup(html_str, "lxml")
    for t in soup(["style", "script", "head", "title"]):
        t.decompose()
    for t in soup.select('[data-a11y="added"]'):
        t.decompose()
    for t in soup.select("[data-a11y-original]"):
        t.replace_with(NavigableString(t["data-a11y-original"]))
    return _visible_text(soup)


def original_pdf_lines(path: str) -> list:
    """Every text line of a born-digital PDF, in page order, with the glyph-encoding repairs that make the
    text match what is printed (symbol fonts, ligatures). [(page, y0, y1, page_height, text)]"""
    from .symbols import fix_text, span_text_with_spaces
    out = []
    pdf = pymupdf.open(path)
    symbols.learn(pdf)
    for pno, page in enumerate(pdf, 1):
        H, W = page.rect.height, page.rect.width
        lines = []
        for b in symbols.name_unknowns(page, page.get_text("rawdict"))["blocks"]:
            for l in b.get("lines", []):
                # (an accent set before the letter it sits over is read with that letter, as the tool reads it)
                from .extract_digital import _accents_onto_letters
                sp = _accents_onto_letters([{"text": fix_text(s["font"], span_text_with_spaces(s)), "bbox": s["bbox"],
                                             "size": s["size"]} for s in l["spans"]])
                t = "".join(s["text"] for s in sp)
                # a lone punctuation glyph set huge (a 120-pt "-" as a bar beside "RESEARCH PAPER") is decoration
                if t.strip() and not (len(t.strip()) == 1 and not t.strip().isalnum()
                                      and max(s_["size"] for s_ in l["spans"]) >= 30):
                    lines.append((l, t))
        up = lambda l: abs(l["dir"][1]) > 0.9
        for l, t in lines:
            # 6th: a line running up or down the outer edge of the page (a publisher's download stamp)
            x0, x1 = l["bbox"][0], l["bbox"][2]
            side = up(l) and (x0 > 0.85 * W or x1 < 0.15 * W)
            # 7th: the line runs up or down the page (a sideways table): never a running header or footer
            # 8th: the line starts a footnote (its number smaller than its text, or raised): never furniture,
            # though notes repeat in shape from page to page ("4  Op. cit., p. 104.")
            sp = [s for s in l["spans"] if s["chars"] and "".join(c["c"] for c in s["chars"]).strip()]
            first = "".join(c["c"] for c in sp[0]["chars"]) if sp else ""
            note = len(sp) >= 2 and re.fullmatch(r"\s*\d{1,3}\s*", first) is not None \
                and (sp[0]["size"] < 0.85 * sp[1]["size"] or bool(sp[0]["flags"] & 1))
            out.append((pno, l["bbox"][1], l["bbox"][3], H, t, side, up(l), note))
    return out


def _dehyphenate(lines, out_vocab, joins=None):
    """Join hyphens at line ends (layout, not content). Either reading is accepted later; this picks the
    one the copy uses most often so alignment stays tight."""
    joined = "\n".join(lines)

    def j(m):
        a, b = m.group(1), m.group(2)
        if joins is not None:
            joins.add(a + b)
        return a + b if (a + b) in out_vocab else f"{a}-{b}"
    return re.sub(r"(\w+)-[ \t]*\n[ \t]*(\w+)", j, joined)


# a publisher's per-download stamp ("Downloaded from https://... by <institution> on <date>")
DOWNLOAD_STAMP_RE = re.compile(r"^\W*(?:[\d,\s]+)?downloaded\s+from\b|\bby guest on\b|"
                               r"downloaded\s+from\s+\S+\s+by\b", re.I)


def download_stamps(lines) -> set:
    """Indexes of a publisher's download stamp: the same line on at least 2 pages (digits aside) that either
    runs up the outer edge of the page or says "Downloaded from ...". Page furniture added at download time,
    not the article: like a running footer, it is an artifact (and never an attribution notice)."""
    from collections import defaultdict
    norm = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t).strip().lower())[:80]
    pages, said = defaultdict(set), set()
    for l in lines:
        if (len(l) > 5 and l[5]) or DOWNLOAD_STAMP_RE.search(l[4]):
            pages[norm(l[4])].add(l[0])
            if DOWNLOAD_STAMP_RE.search(l[4]):
                said.add(norm(l[4]))
    # pages printed sideways (landscape tables): their own edge lines (a caption, notes) run up the edge too
    chars, upchars = defaultdict(int), defaultdict(int)
    for l in lines:
        chars[l[0]] += len(l[4])
        upchars[l[0]] += len(l[4]) if len(l) > 6 and l[6] else 0
    sideways = {p for p in chars if upchars[p] >= 0.6 * chars[p]}
    npages = max(1, len({l[0] for l in lines}))
    # a stamp says "Downloaded from", or also runs up the edge of an ordinary upright page
    keys = {k for k, v in pages.items() if len(v) >= max(2, min(3, 0.3 * npages)) and (k in said or v - sideways)}
    return {i for i, l in enumerate(lines) if ((len(l) > 5 and l[5]) or DOWNLOAD_STAMP_RE.search(l[4]))
            and norm(l[4]) in keys}


def _page_artifacts(lines):
    """Independent of the remediation: running headers/footers and page numbers (repeated in the top or
    bottom margin on many pages). These are not document content (PDF/UA artifacts)."""
    from collections import Counter
    norm = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t).strip().lower())
    pages = sorted({l[0] for l in lines})
    npages = max(1, len(pages))
    zone, numy = Counter(), Counter()
    inz = lambda l: (l[2] < 0.09 * l[3] or l[1] > 0.85 * l[3]) and not (len(l) > 6 and l[6]) \
        and not (len(l) > 7 and l[7])
    edge = lambda l: l[2] < 0.07 * l[3] or l[1] > 0.92 * l[3]
    alone = lambda i, l: not any(j != i and m[0] == l[0] and abs(m[1] - l[1]) < 3 for j, m in enumerate(lines))
    isnum = lambda t: re.fullmatch(r"(page\s*)?#+(\s*(of|/)\s*#+)?", norm(t)) is not None
    zsets = []
    for p in pages:
        zone.update({norm(l[4]) for l in lines if l[0] == p and inz(l) and not isnum(l[4])})
        # (footers only: a first page's journal line under a running head is the work's citation, not furniture)
        zsets.append({norm(l[4]) for l in lines if l[0] == p and inz(l) and l[1] > 0.85 * l[3] and not isnum(l[4])})
    # a footer carrying more on one page ("Form 1040 (2026) Created 11/17/26"): the repeated part counts there too
    for k in [k for k in zone if len(k) >= 8]:
        for zs in zsets:
            if k not in zs and any(t.startswith(k + " ") for t in zs):
                zone[k] += 1
    for p in pages:
        numy.update({round(l[1] / 4) for l in lines if l[0] == p and inz(l) and isnum(l[4])})
    eqnum = lambda k: re.fullmatch(r"\(#+(\.#+)*[a-z]?\)", k) is not None      # "(4.227)": an equation number
    rep = {k for k, v in zone.items() if v >= max(2, 0.4 * npages) and not eqnum(k)}
    folio = {y for y, c in numy.items() if c >= max(2, 0.4 * npages)}
    art = set()
    # pages whose number sits in the usual place: a second lone number there is a digit of a formula, not a folio
    foliopages = {l[0] for l in lines if inz(l) and isnum(l[4]) and round(l[1] / 4) in folio}
    for i, l in enumerate(lines):
        if not inz(l):
            continue
        if isnum(l[4]):
            if round(l[1] / 4) in folio or (l[0] not in foliopages and edge(l) and alone(i, l)):
                art.add(i)
        elif norm(l[4]) in rep or (l[1] > 0.85 * l[3] and any(len(r) >= 8 and norm(l[4]).startswith(r + " ") for r in rep)):
            art.add(i)
    return art | download_stamps(lines)


# Attribution: a copyright, licence or permission notice is never page furniture, even when it repeats in the
# page margin like a running footer. Its first occurrence is content and must be in the copy.
ATTRIBUTION_RE = re.compile(r"©|\(c\)\s*\d{4}|\bcopyright\s+(?:©\s*)?\d{4}|\bcopyright\s+(?:by|of)\b|all rights reserved|"
                            r"\blicen[cs]ed\s+(?:under|to|by)\b|reprinted\s+(?:with|by)\s+(?:the\s+)?permission|"
                            r"used\s+(?:with|by)\s+permission|creative\s+commons|\bCC[\s-]BY\b", re.I)


def attribution_notices(lines, art=None) -> list:
    """Indexes of the first occurrence of each distinct attribution notice among the margin lines that would
    otherwise be treated as running headers/footers."""
    art = _page_artifacts(lines) if art is None else art
    norm = lambda t: re.sub(r"\s+", " ", t).strip().lower()
    seen, keep = set(), []
    stamps = download_stamps(lines)
    for i in sorted(art):
        t = lines[i][4]
        if i not in stamps and ATTRIBUTION_RE.search(t) and norm(t) not in seen:
            seen.add(norm(t))
            keep.append(i)
    return keep


def _space_lost(a, b):
    """True when the copy fused two real words ("Corresponding authors" -> "Correspondingauthors") or split one."""
    if "-" in a or "-" in b:
        return False                                # a hyphenated form, not a lost space
    # (a hat or tilde set before a math letter, "ˆ𝑋𝑡", is no part of a word)
    wordy = lambda w: w.strip("\u02c6\u02dc").isalpha() and len(w.strip("\u02c6\u02dc")) >= 3
    return sum(map(wordy, a)) != sum(map(wordy, b)) and (sum(map(wordy, a)) >= 2 or sum(map(wordy, b)) >= 2)


def _runs(items):
    items = sorted(items, key=lambda x: x[1])
    runs, cur = [], []
    for w, i in items:
        if cur and i != cur[-1][1] + 1:
            runs.append(cur); cur = []
        cur.append((w, i))
    if cur:
        runs.append(cur)
    return runs


def leftovers_pos(items, left):
    from collections import Counter
    left = Counter(left); out = []
    for w, i in sorted(items, key=lambda x: x[1]):
        if left[w] > 0:
            out.append((w, i)); left[w] -= 1
    return out


def _reconcile_runs(rd, ri, joins, maxlen=6, orig_tok=None, out_tok=None):
    """Pair stretches of unmatched tokens that hold the same characters: the same words elsewhere
    (moved), or the same letters spaced, hyphenated at a line end, or a formula's scripts in another order.
    A space lost or added between two real words is not accepted."""
    R, E = _runs(rd), _runs(ri)
    def segs(runs):
        for run in runs:
            ml = max(maxlen, 12 if sum(len(w) == 1 for w, _ in run) > len(run) / 2 else maxlen)
            for L in range(min(ml, len(run)), 0, -1):
                for s0 in range(0, len(run) - L + 1):
                    yield run[s0:s0 + L]
    exact, nohy, srt = {}, {}, {}
    for e in segs(E):
        k = "".join(w for w, _ in e)
        exact.setdefault(k, []).append(e)
        nohy.setdefault(k.replace("-", ""), []).append(e)
        if not k.isalpha() and len(k) >= 3:
            srt.setdefault("".join(sorted(k)), []).append(e)
    used_d, used_i = set(), set()
    moved = layout = 0
    # moved stretches of 3 or more tokens first, then everything as before (exact or layout matches), so a moved
    # stretch is never split up by a loose match that takes some of its tokens (and leaves a lone "-" behind)
    order = sorted(segs(R), key=lambda s: -len(s))
    for loose, seg in [(False, s) for s in order if len(s) >= 3] + [(True, s) for s in order]:
        if any(i in used_d for _, i in seg):
            continue
        key = "".join(w for w, _ in seg)
        hy = any(w in joins for w, _ in seg) or "-" in key
        opts = exact.get(key, []) + ((nohy.get(key.replace("-", ""), []) if hy else []) +
                                     (srt.get("".join(sorted(key)), []) if not key.isalpha() and len(key) >= 3 else [])
                                     if loose else [])
        for e in opts:
            if any(i in used_i for _, i in e):
                continue
            a_, b_ = [w for w, _ in seg], [w for w, _ in e]
            if a_ != b_ and _space_lost(a_, b_):
                continue
            used_d.update(i for _, i in seg); used_i.update(i for _, i in e)
            if a_ == b_:
                moved += len(a_)
            else:
                layout += 1
            break
    # formulas: stacked scripts read in another order, with a shared token between (UO2 + 2 vs UO22 +)
    if orig_tok is not None:
        rdl = [x for x in rd if x[1] not in used_d]
        ril = [x for x in ri if x[1] not in used_i]
        espans = {}
        for w, j in ril:
            for j2 in range(j, j + 3):
                if j2 < len(out_tok):
                    k = "".join(out_tok[j:j2 + 1])
                    if not k.isalpha():
                        espans.setdefault("".join(sorted(k)), []).append((j, j2))
        for w, i in rdl:
            if i in used_d:
                continue
            for i2 in range(i + 1, i + 3):
                k = "".join(orig_tok[i:i2 + 1])
                if i2 >= len(orig_tok) or not re.search(r"\d", k):
                    continue                                  # formulas only (chemical charges, indices)
                for j, j2 in espans.get("".join(sorted(k)), []):
                    if any(x in used_i for x in range(j, j2 + 1)):
                        continue
                    if _space_lost(orig_tok[i:i2 + 1], out_tok[j:j2 + 1]):
                        continue
                    used_d.update(range(i, i2 + 1)); used_i.update(range(j, j2 + 1)); layout += 1
                    break
                if i in used_d:
                    break
    return ([x for x in rd if x[1] not in used_d], [x for x in ri if x[1] not in used_i], moved, layout)


def _char_reconcile(a, b, hy=False):
    """Within one changed stretch, drop tokens whose characters match the other side exactly once spaces
    (and, at a line break, hyphens) are ignored. Returns the leftover (index, token) pairs on each side."""
    def chars(toks):
        cs, own = [], []
        for k, w in enumerate(toks):
            if hy and w == "-":
                continue
            for ch in w:
                cs.append(ch); own.append(k)
        return "".join(cs), own
    ca, oa = chars(a)
    cb, ob = chars(b)
    sm = SequenceMatcher(None, ca, cb, autojunk=False)
    cov_a, cov_b = [0] * len(a), [0] * len(b)
    for blk in sm.get_matching_blocks():
        if blk.size >= 2 or (blk.size == 1 and len(ca) <= 3):
            for x in range(blk.a, blk.a + blk.size):
                cov_a[oa[x]] += 1
            for x in range(blk.b, blk.b + blk.size):
                cov_b[ob[x]] += 1
    # a space between two real words is content: "Corresponding authors" -> "Correspondingauthors" is a change
    pairs = {}
    for blk in sm.get_matching_blocks():
        for x in range(blk.size):
            pairs.setdefault(("b", ob[blk.b + x]), set()).add(oa[blk.a + x])
            pairs.setdefault(("a", oa[blk.a + x]), set()).add(ob[blk.b + x])
    # (a hat or tilde set before a math letter, "ˆ𝑋𝑡", is no part of a word)
    wordy = lambda w: w.strip("\u02c6\u02dc").isalpha() and len(w.strip("\u02c6\u02dc")) >= 3
    bad_a, bad_b = set(), set()
    for (side, k), others in pairs.items():
        src, dst = (b, a) if side == "b" else (a, b)
        if len(others) >= 2 and wordy(src[k]) and sum(1 for o in others if wordy(dst[o])) >= 2 and not hy:
            (bad_b if side == "b" else bad_a).add(k)
            (bad_a if side == "b" else bad_b).update(others)
    left_a = [(k, w) for k, w in enumerate(a) if k in bad_a or not (cov_a[k] == len(w) or (hy and w == "-"))]
    left_b = [(k, w) for k, w in enumerate(b) if k in bad_b or not (cov_b[k] == len(w) or (hy and w == "-"))]
    return [(k, w) for k, w in left_a], [(k, w) for k, w in left_b]


SET_APART = "letters set apart (map letters, margin marks, and letter-spaced words)"


def _same_after_all(left_d, left_i, orig_tok, out_tok, line_of, kept, raw, art_text, breaks, page_of, opcodes, cats, told):
    """The last look at what the comparison couldn't pair, so that only real differences are left. Each rule needs
    proof that the text is there; what it settles is counted by category like every other layout difference.
    left_d, left_i: [(token, index)] missing from the copy, and only in the copy. told: how many of each token the
    remediation reported as left out. Returns what is still unexplained."""
    from collections import Counter
    o, c = Counter(orig_tok), Counter(out_tok)

    def drop(left, gone, cat):
        if gone:
            cats[cat] = cats.get(cat, 0) + len(gone)
        return [x for x in left if x[1] not in gone]
    moved = "moved (reading order)"
    # 1. the copy holds the word as often as the original does: none was lost or added, only paired differently
    for left, a, b, own in ((left_d, o, c, told), (left_i, c, o, {})):
        seen, gone = Counter(), set()
        for w, i in left:
            seen[w] += 1
            if seen[w] > a[w] - b[w] - own.get(w, 0):
                gone.add(i)
        if left is left_d:
            keep_d = drop(left, gone, moved)
        else:
            keep_i = drop(left, gone, moved)
    left_d, left_i = keep_d, keep_i
    # 2. a page number or running line the copy kept, and a bullet printed between items, are the original's own
    art, bullets = Counter(tokens(art_text)), Counter(ch for ch in raw if ch in BULLETS + "*•")
    kept_art, kept_bul = set(), set()
    for w, j in left_i:
        if art[w] > 0:
            art[w] -= 1
            kept_art.add(j)
        elif w in bullets and c[w] <= bullets[w]:
            kept_bul.add(j)
        elif w == "-" and 0 < j < len(out_tok) - 1 and (out_tok[j - 1], out_tok[j + 1]) in breaks:
            kept_bul.add(j)                               # "non-" at a line end, "zero" on the next: the hyphen is printed
    left_i = drop(left_i, kept_art, "page header/footer/number (artifact)")
    left_i = drop(left_i, kept_bul, "spacing, line-break hyphen, or script order (layout)")
    # 3. a word printed letter by letter ("M edi terrane an") that the copy holds whole
    extra = Counter({w: c[w] - o[w] for w, _ in left_i if len(w) >= 5 and c[w] > o[w]})
    gone, back = set(), set()
    for w, i in left_d:
        if i in gone:
            continue
        spans = ((a, b) for n in range(2, 16) for a in range(max(0, i - n + 1), i + 1) for b in (a + n,) if b <= len(orig_tok))
        for a, b in spans:
            word = "".join(orig_tok[a:b])
            if extra.get(word, 0) > 0:
                extra[word] -= 1
                gone |= {k for _, k in left_d if a <= k < b}
                back |= {next(j for x, j in left_i if x == word and j not in back)}
                break
    left_d, left_i = drop(left_d, gone, "spacing or sub/superscript markup (layout)"), [x for x in left_i if x[1] not in back]
    # 4. a formula's letters and digits read in another order: the same characters missing and added on one page.
    # Ordinary words never count (four letters or more in a row)
    at_page = {}
    for op, i1, i2, j1, j2 in opcodes:
        for j in range(j1, j2):
            at_page[j] = page_of[min(i1 + (j - j1 if op == "equal" else 0), len(page_of) - 1)] if page_of else None
    piece = lambda w: not re.search(r"[A-Za-zÀ-ɏ]{4,}", w)
    for pg in {page_of[i] for _, i in left_d} if page_of else ():
        D = [(w, i) for w, i in left_d if page_of[i] == pg and piece(w)]
        I = [(w, j) for w, j in left_i if at_page.get(j) == pg and piece(w)]
        cd, ci = Counter("".join(w for w, _ in D)), Counter("".join(w for w, _ in I))
        both, gd, gi = cd & ci, set(), set()
        for side, out in ((D, gd), (I, gi)):
            pool = Counter(both)
            for w, k in sorted(side, key=lambda x: -len(x[0])):
                need = Counter(w)
                if not need - pool:
                    pool -= need
                    out.add(k)
        # (only when what is settled on the two sides is the same characters)
        if gd and gi and Counter("".join(w for w, i in D if i in gd)) == Counter("".join(w for w, j in I if j in gi)):
            left_d = drop(left_d, gd, "spacing, line-break hyphen, or script order (layout)")
            left_i = [x for x in left_i if x[1] not in gi]
    # 5. capital letters standing alone on their line: a map's compass and grid letters, the mark beside a margin
    # question, a heading printed letter by letter. Not beside a formula, where a lone letter is a variable
    math = re.compile(r"[=∫∑∏√∂±×÷≤≥≈∈∞^_|+−\u0370-\u03ff\U0001d400-\U0001d7ff]")
    def one(k):                                            # how many letters a line of single letters has ("R e")
        t = kept[k].split() if 0 <= k < len(kept) else []
        return len(t) if t and all(len(x) == 1 and x.isalpha() for x in t) else 0
    alone = set()
    for w, i in left_d:
        k = line_of[i]
        spelled = one(k) and any(one(a) and one(a + 1) and one(a) + one(a + 1) >= 3 for a in (k - 1, k)) \
            or one(k) and any(all(one(x) for x in range(a, a + 3)) for a in (k - 2, k - 1, k))      # "R", "e", "d"
        if (spelled or re.fullmatch(r"\s*(?:\d{1,3}\s*°\s*[NSEW]|[A-Z]{1,2}(?:\s+[A-Z]{1,2})*)\s*", kept[k])) \
                and not any(math.search(t) for t in kept[max(0, k - 3):k + 4]):
            alone.add(i)
    return drop(left_d, alone, SET_APART), left_i


def _tokens_page(lines: list, pages: list, toks: list) -> list:
    """The page each token of the joined original text is printed on. Joining a word hyphenated at a line end changes
    the tokens but never the other characters, so counting those finds each token's line."""
    size = lambda ts: sum(len(t) - t.count("-") for t in ts)
    out, line, end = [], -1, 0
    at = 0
    for t in toks:
        while line + 1 < len(lines) and end <= at:
            line += 1
            end += size(tokens(lines[line]))
        out.append(pages[line] if line >= 0 else None)
        at += size([t])
    return out


def _differences(opcodes, orig_tok, out_tok, left_d, left_i, page_of, line_of=(), lines=(), around=5) -> list:
    """The unexplained differences as a reader meets them: [{"page", "original", "accessible"}], each side
    [words before, the words that differ, words after], or None where that side has nothing. Neighbouring words are one
    difference. A word of one side is set beside one of the other only when the comparison replaced one by the other.
    line_of: the original's line each word is printed on, and lines: those lines, for "spot" (what the review step
    needs to show and place the words: the page area, the words around on both sides, and whether whole printed
    lines are missing)."""
    def pieces(left, toks, lo, hi):
        out = []
        for _, i in left:
            if lo <= i < hi:
                if out and i - out[-1][1] <= 2:
                    out[-1][1] = i
                else:
                    out.append([i, i])
        return [(a, [_words_text(toks[max(0, a - around):a]), _words_text(toks[a:b + 1]),
                     _words_text(toks[b + 1:b + 1 + around])], b) for a, b in out]
    rows = []
    for op, i1, i2, j1, j2 in opcodes:
        if op == "equal":
            continue
        gone, new = pieces(left_d, orig_tok, i1, i2), pieces(left_i, out_tok, j1, j2)
        if len(gone) != len(new):                # which goes with which isn't known: each on its own
            pairs = [(g, None) for g in gone] + [(None, n) for n in new]
        else:
            pairs = list(zip(gone, new))
        for g, n in pairs:
            at = g[0] if g else min(i1, len(orig_tok) - 1)
            row = {"page": page_of[at] if page_of else None, "original": g and g[1], "accessible": n and n[1]}
            if lines and at < len(line_of):
                last = g[2] if g else at
                ka, kb = line_of[at], line_of[last]
                j = n[0] if n else j1
                row["spot"] = {
                    "lines": [list(lines[k][:5]) for k in range(ka, kb + 1)][:12],
                    "whole": bool(g) and (at == 0 or line_of[at - 1] != ka)
                    and (last + 1 >= len(line_of) or line_of[last + 1] != kb),
                    "before": orig_tok[max(0, at - 40):at], "after": orig_tok[last + 1:last + 41],
                    "copy_before": out_tok[max(0, j - 12):j],
                    "copy": out_tok[j:n[2] + 1] if n else [], "copy_after": out_tok[(n[2] + 1 if n else j):][:12]}
            rows.append(row)
    return rows


def _words_text(toks: list) -> str:
    return re.sub(r"([(\[“‘]) ", r"\1", re.sub(r" ([.,;:!?)\]”’])", r"\1", " ".join(toks)))


def content_check(original_lines: list, html_str: str, explained: list | None = None,
                  corrections: list | None = None) -> dict:
    """Word-for-word comparison of the remediated copy with the original (case and punctuation count).

    original_lines: [(page, y0, y1, H, text)] from the source (for scans: the raw OCR of each page).
    Allowed, and reported by category, never silently:
      - accessibility additions, marked data-a11y="added" in the copy (alt text, captions, navigation...)
      - wording that had to change, carrying its original in data-a11y-original (raw URL link text...)
      - page artifacts (running heads, page numbers), dot leaders, list bullets that became list markup
      - line-break hyphens and spacing (layout, not content)
      - reading-order moves (same words, different position)
      - explained: [{"category","text"}] original text the remediation reports as rightly absent
      - corrections: [{"category","before","after"}] OCR fixes that restore the printed text (scans only)
    Anything else is a change to the content and fails the check."""
    from collections import Counter
    cats = Counter()
    art = _page_artifacts(original_lines)
    art -= set(attribution_notices(original_lines, art))     # a copyright notice is content, once
    kept, stars = [], []
    # "o" printed as a sub-bullet (Word's second-level bullet in Courier): a bullet only where the copy has a list
    # item starting with the words after it
    from bs4 import BeautifulSoup as _BS
    _li_starts = set()
    for h_ in (html_str if isinstance(html_str, list) else [html_str]):
        if h_ and "<li" in h_:
            for li in _BS(h_, "lxml").find_all("li"):
                _li_starts.add(re.sub(r"\s+", "", li.get_text(""))[:12])
    lone_dashes = 0
    for i, l in enumerate(original_lines):
        t = l[4]
        if i in art:
            cats["page header/footer/number (artifact)"] += len(tokens(t)); continue
        t0 = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", t)         # math-font control codes: not text
        if t0 != t:
            cats["control characters from math fonts (not text)"] += 1
            t = t0
        # dot leaders (a spaced ellipsis and its full stop, ". . . . Then", is the sentence's own text)
        t2 = re.sub(r"(?:\s*\.\s*){5,}|(?:\s*\.\s*){4}(?=\s*(?:\d|$))", " ", t)
        if t2 != t:
            cats["dot leaders (layout)"] += 1
        if re.fullmatch(r"\s*[–-]\s*", t2):
            lone_dashes += 1        # a dash alone on its line: a table's empty cell, or a list's bullet (below)
            t3 = t2
        else:
            t3 = re.sub(r"^\s*(?:[" + re.escape(BULLETS) + r"]\s+|[•▪●◦‣∙■]\s*$|[•▪●■](?=[^\s•▪●■]))", "", t2)
        # (bullets -> <ul>; a bullet may stand on its own line, apart from its item's words, or touch them,
        # "•Gravity"; a dash alone on its line is a table's empty cell, not a bullet)
        m_o = re.match(r"^\s*o\s+(\S.*)", t2)
        if t3 == t2 and m_o and re.sub(r"\s+", "", m_o.group(1))[:12] in _li_starts:
            t3 = m_o.group(1)
        if t3 != t2 and t2.lstrip().startswith("*"):
            stars.append(len(kept))                                     # "* Corresponding author": a note mark,
            t3 = t2                                                     # a bullet only if the copy made a list
        elif t3 != t2:
            cats["list bullet → list markup"] += 1
        kept.append(t3)
    # numbered lines that became an <ol>: the browser prints the numbers
    from bs4 import BeautifulSoup
    htmls = html_str if isinstance(html_str, list) else [html_str]
    # Only lines whose words start one of those list items lose their number, so a numbered heading
    # ("5. Perturbation ...") keeps its printed number.
    key = lambda t: re.sub(r"\s+", "", t)[:12]
    li_keys, li_nums = [], []                   # (the number the browser prints for each item)
    for h_ in htmls:
        for ol in BeautifulSoup(h_, "lxml").find_all("ol"):
            if ol.find_parent(attrs={"data-a11y": "added"}) or "refs" in (ol.get("class") or []) \
                    or ol.find_parent("nav", class_="toc"):      # a printed contents list keeps its own numbers
                continue
            try:
                n0 = int(ol.get("start") or 1)
            except ValueError:
                n0 = 1
            for n, li in enumerate(ol.find_all("li", recursive=False)):
                for t in li.select("[data-a11y-original]"):      # a formula reads as the page printed it
                    t.replace_with(t["data-a11y-original"])
                li_keys.append(key(li.get_text("")))
                li_nums.append(n0 + n)
    ul_keys = [key(li.get_text("")) for h_ in htmls for ul in BeautifulSoup(h_, "lxml").find_all("ul")
               for li in ul.find_all("li", recursive=False)]
    for k in stars:
        rest = re.sub(r"^\s*\*\s+", "", kept[k])
        if any(len(x) >= 2 and (x.startswith(key(rest)) or key(rest).startswith(x)) for x in ul_keys):
            kept[k] = rest
            cats["list bullet → list markup"] += 1
    # a list's numbers read as a column of their own, apart from its items ("1." "2." "3." after the items: the
    # tool's own copy, whose browser-drawn numbers stand beside the words): a run of lone numbers 1..n that a
    # numbered list of the copy prints as its numbering
    alone = re.compile(r"\s*(\d{1,2})[.)]\s*")
    k = 0
    while k < len(kept):
        e = k
        while e < len(kept) and alone.fullmatch(kept[e]):
            e += 1
        # (two lists one after the other read as one run, "1. 2. 1. 2.": each counting-up part on its own)
        while k < e:
            s_ = k + 1
            while s_ < e and int(alone.fullmatch(kept[s_]).group(1)) == int(alone.fullmatch(kept[s_ - 1]).group(1)) + 1:
                s_ += 1
            nums = [int(alone.fullmatch(kept[x]).group(1)) for x in range(k, s_)]
            if len(nums) >= 2:
                for j in range(len(li_nums) - len(nums) + 1):
                    if li_nums[j:j + len(nums)] == nums:
                        del li_nums[j:j + len(nums)]
                        del li_keys[j:j + len(nums)]
                        for x in range(k, s_):
                            kept[x] = ""
                        cats["list number → <ol> numbering"] += len(nums)
                        break
            k = s_
        k = max(e, k + 1)
    for k, t in enumerate(kept):
        m = re.match(r"^\s*\d{1,2}[.)](?:\s+|(?=[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]))", t) \
            or re.fullmatch(r"\s*\d{1,2}[.)]\s*", t)
        lk = key(t[m.end():]) if m else ""
        if m and not lk and k + 1 < len(kept):
            lk = key(kept[k + 1])                       # the number set alone on its line, the item's words beside it
        # the original line may end before the list item's first words do (a line break): compare the shorter
        # (one Chinese, Japanese, or Korean character is a whole word: "1. 一")
        # (a one-character item must also carry the printed number: "5. 我" is item 5, not another list's "我")
        num = int(re.match(r"\s*(\d{1,2})", t).group(1)) if m else 0
        long_enough = lambda x, j: len(x) >= 2 or bool(re.match(r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]", x)) \
            and li_nums[j] == num
        cands = [j for j, x in enumerate(li_keys) if long_enough(lk, j) and long_enough(x, j)
                 and (x.startswith(lk) or lk.startswith(x))] if lk else []
        # (the item that carries the same number first: two lists can start alike, "2. 艾美是中国人")
        # (a short start, "3. 艾美" in a table, may only take an item with its own number)
        hit = next((j for j in cands if li_nums[j] == num), cands[0] if cands and len(lk) >= 12 else None)
        if hit is None and m and not t[m.end():].strip():
            # the number set alone after its item's words (the tool's own copy: the browser-drawn number is read
            # after the page's text): an item with that number whose words start one of the lines just before
            near = {key(kept[x]) for x in range(max(0, k - 40), k) if len(key(kept[x])) >= 6}
            hit = next((j for j, x in enumerate(li_keys) if li_nums[j] == num and len(x) >= 6
                        and any(x.startswith(y) or y.startswith(x) for y in near)), None)
        if hit is not None:
            li_keys.pop(hit)
            li_nums.pop(hit)
            kept[k] = t[m.end():]
            cats["list number → <ol> numbering"] += 1
    out_text = "\n".join(remediated_text(h_) for h_ in htmls)
    out_tok = tokens(out_text)
    # words of the copy that hold a raised or lowered piece (F<sup>max</sup><sub>sub</sub>): the page prints
    # the pieces apart, stacked, so the original's text may split them into words
    scripted = set()
    for h_ in htmls:
        if "<sub" in h_ or "<sup" in h_:
            mark = re.sub(r"(<su[bp]\b[^>]*>)", r"\1QzxQ", h_)          # a marker that stays inside the word
            scripted |= {w.replace("QzxQ", "") for w in tokens(remediated_text(mark)) if "QzxQ" in w}
    out_vocab = set(out_tok)
    joins = set()
    orig_tok = tokens(_dehyphenate(kept, out_vocab, joins))

    # 1) align the two texts
    sm = SequenceMatcher(None, orig_tok, out_tok, autojunk=False)
    dele, ins = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        a, b = orig_tok[i1:i2], out_tok[j1:j2]
        if op == "replace" and "".join(a) == "".join(b) and (not _space_lost(a, b) or len(b) == 1 and b[0] in scripted):
            cats["spacing or sub/superscript markup (layout)"] += 1
            continue
        dele += [(w, i1 + k) for k, w in enumerate(a)]
        ins += [(w, j1 + k) for k, w in enumerate(b)]
    # 2) stretches found elsewhere (moved) or the same characters laid out differently
    rd, ri, mv, lay = _reconcile_runs(dele, ins, joins, orig_tok=orig_tok, out_tok=out_tok)
    if mv:
        cats["moved (reading order)"] += mv
    if lay:
        cats["spacing, line-break hyphen, or script order (layout)"] += lay
    dc, ic = Counter(w for w, _ in rd), Counter(w for w, _ in ri)
    # 4) what the remediation itself reported
    for e in explained or []:
        tk = Counter(tokens(e["text"]))
        hit = tk & dc
        dc -= hit
        if hit:
            cats[e["category"]] += sum(hit.values())
    for c in corrections or []:
        b_, a_ = Counter(tokens(c["before"])), Counter(tokens(c["after"]))
        hb, ha = b_ & dc, a_ & ic
        dc -= hb; ic -= ha
        if hb or ha:
            cats[c["category"]] += 1

    dele, ins = rd, ri

    # what is left, with where it is
    left_d = leftovers_pos(dele, dc)
    left_i = leftovers_pos(ins, ic)
    if lone_dashes and left_d:
        # a dash alone on its line that the copy doesn't have as text: the bullet of a list item (now list markup)
        drop = [x for x in left_d if x[0] in ("–", "-")][:lone_dashes]
        if drop:
            gone = set(id(x) for x in drop)
            left_d = [x for x in left_d if id(x) not in gone]
            for w, _ in drop:
                dc[w] -= 1
            cats["list bullet → list markup"] += len(drop)
    if left_i and cats.get("dot leaders (layout)"):
        # the original's dot leaders were set aside as layout; where the copy keeps them as printed text (the
        # tool's own accessible copy uploaded again, its leaders wrapped over line ends), a run of four or more
        # dots in the copy is the same leader
        run = set()
        for j in range(len(out_tok)):
            if out_tok[j] == "." and (j == 0 or out_tok[j - 1] != "."):
                k = j
                while k < len(out_tok) and out_tok[k] == ".":
                    k += 1
                if k - j >= 4:
                    run.update(range(j, k))
        n_dots = sum(1 for w, i in left_i if i in run)
        if n_dots:
            left_i = [(w, i) for w, i in left_i if i not in run]
            ic["."] -= n_dots
            cats["dot leaders (layout)"] += n_dots
    pages = [l[0] for i, l in enumerate(original_lines) if i not in art]
    page_of = _tokens_page(kept, pages, orig_tok) if left_d or left_i else []
    line_of = _tokens_page(kept, list(range(len(kept))), orig_tok) if left_d or left_i else []
    if left_d or left_i:
        told = Counter()
        for (w, _) in dele:
            told[w] += 1
        told -= Counter(w for w, _ in left_d)                  # what "explained" above already accounts for
        breaks = {(a, b) for a, b in re.findall(r"(\w+)-[ \t]*\n[ \t]*(\w+)", "\n".join(kept))}
        left_d, left_i = _same_after_all(
            left_d, left_i, orig_tok, out_tok, line_of, kept,
            "\n".join(l[4] for l in original_lines), " ".join(original_lines[i][4] for i in sorted(art)), breaks, page_of,
            sm.get_opcodes(), cats, told)
    unexplained = ([{"type": "missing from copy", "token": w, "context": " ".join(orig_tok[max(0, i - 7):i + 8])}
                    for w, i in left_d] +
                   [{"type": "not in original", "token": w, "context": " ".join(out_tok[max(0, i - 7):i + 8])}
                    for w, i in left_i])
    return {
        "identical": not unexplained,
        "differences": _differences(sm.get_opcodes(), orig_tok, out_tok, left_d, left_i,
                                    page_of, line_of, [l for i, l in enumerate(original_lines) if i not in art])[:300] if unexplained else [],
        "original_tokens": len(orig_tok), "copy_tokens": len(out_tok),
        "unexplained_count": len(unexplained),
        "unexplained": unexplained[:300],
        "allowed_differences": dict(cats),
        "sequence_match": round(sum(b.size for b in sm.get_matching_blocks()) / max(1, len(orig_tok)), 4),
    }


def pdf_matches_html(pdf_path: str, html_str: str) -> dict:
    """The remediated PDF must say exactly what its HTML says. Allowed: list numbers and bullets that the
    PDF prints as text, table header rows repeated on each PDF page, and reading-order moves."""
    from collections import Counter
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html_str, "lxml")
    for t in soup(["style", "script", "head", "title"]):
        t.decompose()
    for t in soup.select(".sr-only"):
        t.decompose()
    for t in soup.select("math"):
        t.decompose()
    heads = [tokens(th.get_text(" ")) for th in soup.select("thead tr")]
    # the straight middle pieces of tall brackets, parentheses, braces, and integrals look alike, and a font may
    # print them with one shared glyph that the PDF's text layer then names by one of them: compared as one
    same = str.maketrans({c: "\u23aa" for c in "\u239c\u239f\u23a2\u23a5\u23ae"})
    h = tokens(_visible_text(soup).translate(same))
    p = tokens(" ".join(pg.get_text() for pg in pymupdf.open(pdf_path)).translate(same))
    sm = SequenceMatcher(None, h, p, autojunk=False)
    dele, ins = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal" or "".join(h[i1:i2]) == "".join(p[j1:j2]):
            continue
        dele += [(w, i) for i, w in enumerate(h[i1:i2], i1)]
        ins += [(w, j) for j, w in enumerate(p[j1:j2], j1)]
    dc, ic = Counter(w for w, _ in dele), Counter(w for w, _ in ins)
    moved = dc & ic
    dc, ic = dc - moved, ic - moved
    # header rows repeated on each PDF page a table runs over (before list markers take their numbers, "(n = 7)")
    for hr in heads:
        hc = Counter(hr)
        while hc and all(ic[w] >= c for w, c in hc.items()):
            ic -= hc
    marker = Counter()
    for w in list(ic):
        if w in ("•", "◦", "▪", "‣", "–") or (w == "." ) or re.fullmatch(r"\d{1,3}", w):
            marker[w] = ic[w]
    # numbers/dots that are list markers: only as many as the HTML has list items
    nli = len(soup.select("ol > li")) + len(soup.select("ul > li"))
    allowed = Counter()
    budget = 2 * nli + 5
    for w, c in marker.items():
        take = min(c, budget); allowed[w] = take; budget -= take
    ic -= allowed
    # a raised or lowered piece printed apart from its base ("n" with "0" above and "1" below reads "n0" + "1"
    # in the PDF's text layer, "n01" in the HTML): the base is left over in the PDF, and the piece, a short
    # index, is in the PDF too (counted above as a list number or a moved word)
    spare = moved + allowed
    split = 0
    for w in list(dc):
        for k in range(len(w) - 1, 0, -1):
            a, b = w[:k], w[k:]
            if len(b) <= 3 and ic[a] and spare[b]:
                n = min(dc[w], ic[a], spare[b])
                spare[b] -= n
                dc[w] -= n; ic[a] -= n; split += n
                break
    dc, ic = +dc, +ic
    diffs = [{"type": "only in HTML", "token": w, "count": c} for w, c in dc.most_common(40)] + \
            [{"type": "only in PDF", "token": w, "count": c} for w, c in ic.most_common(40)]
    return {"identical": not diffs, "html_tokens": len(h), "pdf_tokens": len(p), "differences": diffs,
            "allowed": {"list markers printed by the PDF": sum(allowed.values()), "moved": sum(moved.values()),
                        "raised or lowered pieces printed apart": split}}


# ------------------------------------------------------------------ images
# The image check is independent of the extraction code: it looks at every picture placed on the original's pages
# and confirms that the same picture, pixel for pixel at the copy's resolution, is in the HTML page and in the PDF.
# Allowed differences mirror the page-layout rules the text check uses (see IMAGE_ALLOWED).
IMAGE_ALLOWED = {
    "decoration": "Logo or decoration repeated on many pages, left out as page layout",
    "margin": "Picture in the page header or footer area, left out as page layout",
    "scan": "Scanned page image, replaced by its text",
    "tiny": "Picture too small to see (under 3 points)",
    "composite": "Part of a figure kept whole as one picture (panels, colour bars, and labels together)",
    "tiles": "Slice of a picture stored in pieces, put back together (plain page colour between pictures left out)",
}
_MEAN = 4.0          # exact size: average gray-level difference (0-255) allowed between the original and the copy
_SPOTS = 0.001       # exact size: share of pixels allowed to differ strongly (anti-aliasing at edges)
_LOOSE = 48          # other sizes: longest side, in pixels, at which the two pictures are compared
_LOOSE_MEAN = 12.0   # other sizes: average difference allowed after scaling both to _LOOSE pixels
_DPIS = (110, 150, 200)   # resolutions the tool draws figures and inline pictures at


def _diff_stats(a, b, strong=64):
    from PIL import ImageChops
    hist = ImageChops.difference(a.convert("L"), b.convert("L")).histogram()
    total = max(1, sum(hist))
    return sum(i * c for i, c in enumerate(hist)) / total, sum(hist[strong + 1:]) / total


def _loose(a, b) -> float:
    """Average difference of two pictures scaled to the same small size, allowing a one-pixel shift either way
    (the copy may be cut a point wider or narrower than the original's picture)."""
    from PIL import Image
    s = _LOOSE / max(a.size)
    size = (max(4, round(a.size[0] * s)), max(4, round(a.size[1] * s)))
    ga = a.convert("L").resize(size, Image.BILINEAR)
    gb = b.convert("L").resize((size[0] + 2, size[1] + 2), Image.BILINEAR)
    best = 255.0
    for dx in range(3):
        for dy in range(3):
            best = min(best, _diff_stats(ga, gb.crop((dx, dy, dx + size[0], dy + size[1])))[0])
    return min(best, _diff_stats(ga, b.convert("L").resize(size, Image.BILINEAR))[0])


def _match(renders, ar, pool) -> tuple:
    """(found, closest score). renders: the original's area drawn at the tool's resolutions, by pixel size."""
    best = 255.0
    for cand in pool:
        car = cand.size[0] / max(cand.size[1], 1)
        if abs(car - ar) > 0.1 * ar:
            continue
        exact = renders.get(cand.size)
        if exact is not None:
            mean, spots = _diff_stats(exact, cand)
            if mean <= _MEAN and spots <= _SPOTS:
                return True, mean
        ref = exact or max(renders.values(), key=lambda im: im.size[0])
        score = _loose(ref, cand)
        best = min(best, score)
        if score <= _LOOSE_MEAN:
            return True, score
    return False, best


def _html_images(html_str: str) -> list:
    import base64, io
    from PIL import Image
    out = []
    for m in re.finditer(r"data:image/[a-z+]+;base64,([A-Za-z0-9+/=]+)", html_str):
        try:
            out.append(Image.open(io.BytesIO(base64.b64decode(m.group(1)))).convert("RGB"))
        except Exception:
            pass
    return out


def _pdf_images(pdf_path: str) -> list:
    import io
    from PIL import Image
    doc = pymupdf.open(pdf_path)
    out, seen, listed = [], set(), set()
    for page in doc:
        # pages that share one list of resources (every page of the tool's own PDF does) have the same pictures:
        # the list is read once, not once a page
        res = doc.xref_get_key(page.xref, "Resources")
        if res[0] == "xref":
            if res[1] in listed:
                continue
            listed.add(res[1])
        for im in page.get_images(full=True):
            x = im[0]
            if x in seen:
                continue
            seen.add(x)
            try:
                pix = pymupdf.Pixmap(doc, x)
                if pix.n - pix.alpha >= 4:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                if pix.alpha:
                    pix = pymupdf.Pixmap(pix, 0)
                out.append(Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB"))
            except Exception:
                pass
    return out


def image_check(src_pdf: str, html_str: str, pdf_path: str, scanned: bool = False, composites=(),
                pictured=frozenset()) -> dict:
    """Every picture on the original's pages must be in the HTML page and in the PDF, unchanged, unless it is one
    of the allowed page-layout differences. Returns counts plus the pictures that fail. pictured: the scanned pages
    kept as pictures because their text couldn't be read (unread.py)."""
    import io
    from PIL import Image
    src = pymupdf.open(src_pdf)
    n = len(src)
    placements, xref_pages = [], {}
    for page in src:
        for info in page.get_image_info(xrefs=True):
            r = pymupdf.Rect(info["bbox"]) & page.rect
            placements.append((page, r, info.get("xref", 0)))
            xref_pages.setdefault(info.get("xref", 0), set()).add(page.number)
    html_pool, pdf_pool = _html_images(html_str), _pdf_images(pdf_path)
    allowed, missing, kept, seen = Counter(), [], 0, {}
    for page, r, x in placements:
        H = page.rect.height
        if r.is_empty or r.width < 3 or r.height < 3:
            allowed[IMAGE_ALLOWED["tiny"]] += 1
            continue
        # scanned: True for a scan, or the scanned pages of a file of typed and scanned pages (pdfa11y/mixed.py)
        scan_page = scanned is True or (isinstance(scanned, (set, frozenset)) and page.number + 1 in scanned)
        if scan_page and abs(r) > 0.4 * abs(page.rect):
            if page.number + 1 in pictured:
                kept += 1
                continue
            allowed[IMAGE_ALLOWED["scan"]] += 1
            continue
        if scan_page:
            # a figure inside a scan is cut from the page picture, not placed as its own image: nothing to compare
            continue
        hit = next(((pymupdf.Rect(c[1]), c[2:]) for c in composites if c[0] == page.number + 1 and
                    abs(r & pymupdf.Rect(c[1])) > 0.9 * abs(r)), None)
        is_tile = lambda c: any(max(abs(a - b) for a, b in zip(tuple(r), t)) < 1 for t in c[3]) if len(c) > 3 else True
        if hit and hit[1] and hit[1][0] == "tiles" and is_tile(hit[1]):
            in_html = in_pdf = False           # a slice: the copy never keeps it alone, only the picture it belongs to
            score_h = score_p = 0
        else:
            hit = None
        key = (x, round(r.width), round(r.height))
        if hit:
            pass
        elif key in seen:                     # the same picture placed again: one comparison is enough
            res = seen[key]
        else:
            renders = {}
            for dpi in _DPIS:
                im = Image.open(io.BytesIO(page.get_pixmap(clip=r, dpi=dpi, alpha=False).tobytes("png"))).convert("RGB")
                renders[im.size] = im
            ar = r.width / r.height
            res = (_match(renders, ar, html_pool), _match(renders, ar, pdf_pool))
            seen[key] = res
        if not hit:
            (in_html, score_h), (in_pdf, score_p) = res
        if in_html and in_pdf:
            kept += 1
            continue
        # a panel of a figure the copy keeps whole: the whole figure, cut from the original, must be in both copies
        hit = next(((pymupdf.Rect(c[1]), c[2:]) for c in composites if c[0] == page.number + 1 and
                    abs(r & pymupdf.Rect(c[1])) > 0.9 * abs(r)), None)
        box, kind = hit if hit else (None, ())
        if box is not None and kind and kind[0] == "tiles" and is_tile(kind):
            # a slice of a picture put back together and cut into the parts that show something: every part,
            # as the copy keeps it, must be in both copies (the plain page colour between parts is left out)
            ck = ("tiles", page.number, tuple(box))
            if ck not in seen:
                from .extract_digital import pictures_png
                ok = True
                for pr, remove in kind[1]:
                    renders = {}
                    for dpi in _DPIS:
                        im = Image.open(io.BytesIO(pictures_png(page, pr, remove, dpi=dpi))).convert("RGB")
                        renders[im.size] = im
                    ar = pymupdf.Rect(pr).width / pymupdf.Rect(pr).height
                    ok = ok and _match(renders, ar, html_pool)[0] and _match(renders, ar, pdf_pool)[0]
                seen[ck] = (ok, ok)
            if all(seen[ck]):
                allowed[IMAGE_ALLOWED["tiles"]] += 1
                continue
        elif box is not None:
            ck = ("composite", page.number, tuple(box))
            if ck not in seen:
                renders = {}
                for dpi in _DPIS:
                    png = page.get_pixmap(clip=box, dpi=dpi, alpha=False).tobytes("png")
                    im = Image.open(io.BytesIO(png)).convert("RGB")
                    renders[im.size] = im
                ar = box.width / box.height
                seen[ck] = (_match(renders, ar, html_pool)[0], _match(renders, ar, pdf_pool)[0])
            if all(seen[ck]):
                allowed[IMAGE_ALLOWED["composite"]] += 1
                continue
        if in_html or in_pdf:
            pass                              # in one copy only: always a failure
        elif x and len(xref_pages.get(x, ())) >= max(3, 0.3 * n):
            allowed[IMAGE_ALLOWED["decoration"]] += 1
            continue
        elif r.y1 < 0.08 * H or r.y0 > 0.93 * H:
            allowed[IMAGE_ALLOWED["margin"]] += 1
            continue
        missing.append({"page": page.number + 1, "where": "the PDF" if in_html else ("the HTML page" if in_pdf else "both copies"),
                        "size": f"{round(r.width)} × {round(r.height)} points",
                        "closest": round(min(score_h, score_p), 1)})
    return {"ok": not missing, "original": len(placements), "kept": kept, "allowed": dict(allowed),
            "missing": missing}
