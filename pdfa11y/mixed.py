"""PDFs with some typed pages and some scanned pages, read page by page (owner's choice, 12-21).

A JSTOR article is the usual case: a typed cover page in front of the scanned article. Each whole page is read by
the reader that fits it: typed pages by the typed reader (extract_digital), scanned pages by text recognition
(extract_scan). The switch happens only between pages, never inside one. A file that is all typed or all scanned
is never split here, so it is read exactly as before.

How a page is sorted (from the audit's own page facts, plus one quick look at the pages that are mostly an image):
  - scanned: the page is mostly one image, and it carries an invisible text layer (an earlier OCR) or, in a file
    that is mostly scans, no text at all
  - scanned, in a file that is mostly typed: a page that is mostly pictures, with no hidden text, whose picture
    turns out to show running text (text_scans: one quick look with Tesseract, only at such pages)
  - typed: the page is not mostly an image and has a real text layer (20 words or more)
  - anything else (a blank page, a full-page photo in a typed file) goes with the reader the whole file would
    have had, so a typed book with a picture cover stays typed
Only a file with at least one page of each kind is split."""
from __future__ import annotations

import os
import re

import pymupdf


def _invisible_text(page) -> bool:
    """The page has text drawn invisibly (render mode 3, as OCR layers on scans are) or fully transparent."""
    try:
        for t in page.get_texttrace():
            if t.get("type") == 3 or t.get("opacity", 1) == 0:
                if any(chr(c[0]).strip() for c in t["chars"]):
                    return True
    except Exception:                                  # noqa: BLE001 - an odd page just isn't counted as a scan
        pass
    return False


# Words read with confidence in lines of five words or more. A page of printed text has 60 or more; the photos, maps,
# charts, slides, and program screenshots of the sample readings have 26 at most (one, a printed exercise, has 39).
RUNNING_WORDS = 40
# A page beside a scanned page (a chapter's title page, its short last page) needs only this many words.
NEIGHBOR_WORDS = 10
# This many marks that look like words, hardly any of them read with confidence, are print too poor to read. Of the
# sample readings' charts with as many marks, the hardest has 27 in 100 read.
POOR_MARKS, POOR_SHARE = 60, 0.15


def _look(img) -> tuple:
    """(words in running lines, words) Tesseract reads with confidence on a small picture of a page, and whether it is
    print too poor to read. A page scanned sideways or upside down reads as many odd marks and few words, so only then
    are the other three turns tried."""
    from . import unread
    from .extract_scan import _tess_data

    def read(im):
        d = _tess_data(im, config="--psm 3 --oem 1")
        lines, marks = {}, 0
        n, sure = unread.count_words([{"words": d["text"], "conf": [float(c) for c in d["conf"]]}])
        for k, w in enumerate(d["text"]):
            marks += bool(re.search(r"\w", w))
            if float(d["conf"][k]) >= 70 and re.search(r"[^\W\d_]{2,}", w):
                key = (d["block_num"][k], d["par_num"][k], d["line_num"][k])
                lines[key] = lines.get(key, 0) + 1
        return (sum(n for n in lines.values() if n >= 5), sum(lines.values())), marks, (n, sure)
    best, marks, (n, sure) = read(img)
    poor = n >= POOR_MARKS and sure / n < POOR_SHARE
    if best[0] < RUNNING_WORDS and marks >= 60:
        for turn in (90, 270, 180):
            turned, _, (n, sure) = read(img.rotate(turn, expand=True))
            best = max(best, turned)
            poor = poor and not (n >= unread.ENOUGH_MARKS and sure / n >= unread.READABLE)   # (a chart set sideways)
            if best[0] >= RUNNING_WORDS:
                break
    # (blurrier still: hardly a mark is read, but the page has the evenly spaced lines of print)
    return *best, poor or best[1] < NEIGHBOR_WORDS and unread.looks_like_print(img)


def text_scans(src: str, info: dict, workers: int = 4) -> set:
    """Pages (1-based) of a mostly typed file that are scans of printed text with no hidden text behind them: the
    typed reader would keep each one as a picture for a person to describe. Only pages that are mostly pictures with
    little typed text are looked at (audit's maybe_scan_pages), so most files take no time here. Photos, maps,
    charts, and handwriting stay pictures. A page of print too poor to read counts as a scan: the scan reader keeps it
    as a picture and Review Scanned Text says so (unread.py). The same picture on several pages is a slide background, not a scan."""
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor
    from . import scan_cache
    from .extract_scan import draw_pictures, pictures_box
    maybe = info.get("maybe_scan_pages") or []
    if not maybe or not _has_tesseract():
        return set()
    scan_cache.start(src)                             # kept with the PDF's other readings, for the next build
    read = {}
    with pymupdf.open(src) as d, ThreadPoolExecutor(max(1, workers)) as pool:
        largest = {p: max(d[p - 1].get_image_info(xrefs=True), key=lambda x: abs(pymupdf.Rect(x["bbox"])))["xref"]
                   for p in maybe}
        used = Counter(largest.values())
        maybe = [p for p in maybe if not largest[p] or used[largest[p]] < 3]

        def picture(p):
            box = pictures_box(d[p - 1])
            return draw_pictures(d, p - 1, 1100 / max(1, min(box.width, box.height)))
        for at in range(0, len(maybe), 2 * workers):  # a handful at a time, so a long file doesn't fill the memory
            part = maybe[at:at + 2 * workers]
            read.update(zip(part, pool.map(_look, [picture(p) for p in part])))
    found = {p for p, (running, _, poor) in read.items() if running >= RUNNING_WORDS or poor}
    for order in (sorted(read), sorted(read, reverse=True)):
        for p in order:
            if read[p][1] >= NEIGHBOR_WORDS and {p - 1, p + 1} & found:
                found.add(p)
    return found


def typed_beside(src: str, found: set) -> dict:
    """The scans of text_scans with typed text on the same page (a caption over a pasted scan, a download stamp):
    {page: how far down its largest picture's middle is}. The typed reader reads those words from their own letters."""
    out = {}
    with pymupdf.open(src) as d:
        for p in sorted(found):
            page = d[p - 1]
            if page.get_text().strip() and not _invisible_text(page):
                box = max((pymupdf.Rect(x["bbox"]) for x in page.get_image_info()), key=abs)
                out[p] = (box.y0 + box.y1) / 2
    return out


def _has_tesseract() -> bool:
    from .extract_scan import _tess_version
    return bool(_tess_version())


def split_pages(src: str, info: dict, scan_route: bool, found: set = frozenset(), beside=()):
    """(typed pages, scanned pages), 1-based sets covering every page, or None when the file is one kind.
    found: the scans with no hidden text in a mostly typed file (text_scans); beside: those with typed text on the
    page too (typed_beside), which need both readers even when no page is typed throughout."""
    n = info.get("pages") or 0
    like = set(info.get("scan_like_pages") or [])
    text_pages = set(info.get("text_pages") or []) - set(found)
    if not (like or found) or not (beside or text_pages and n >= 2):
        return None
    scans = set(found)
    with pymupdf.open(src) as d:
        for p in sorted(like - scans):
            page = d[p - 1]
            if _invisible_text(page) or (scan_route and not page.get_text().strip()):
                scans.add(p)
    if not scans:
        return None
    typed = set(text_pages)
    rest = set(range(1, n + 1)) - scans - typed
    (scans if scan_route else typed).update(rest)
    return typed, scans


def only_pages(src: str, keep: set, path: str, beside=()) -> str:
    """A copy of the PDF with every page not in keep made blank (same size), so page numbers stay as printed. A page
    in beside (typed_beside) loses only its pictures: its typed words stay.
    Saved without a new file ID, so the same file gives the same copy (its saved readings are reused)."""
    d = pymupdf.open(src)
    for i in reversed(range(len(d))):
        if i + 1 in beside:
            page = d[i]
            page.add_redact_annot(page.rect * page.derotation_matrix, fill=False, cross_out=False)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_NONE)
        elif i + 1 not in keep:
            r = d[i].rect
            d.delete_page(i)
            d.new_page(pno=i, width=r.width, height=r.height)
    d.save(path, garbage=1, no_new_id=True)
    d.close()
    return path


_END = re.compile(r"[.!?:;\"”’)\]]\s*$")


def _above_scan(b, lines, middle) -> bool:
    """A typed block of a page in beside starts above the middle of the scan (a caption, not a stamp or source note
    under it)."""
    start = "".join((b.text or " ".join(str(x) for x in b.items or [])).split())[:12]
    y = next((ln[1] for ln in lines if ln[0] == b.page and start and "".join(ln[4].split()).startswith(start)), 0)
    return y < middle


def merge(sdoc, tdoc, typed: set, scans: set, beside: dict | None = None, typed_lines: list = ()):
    """One document from the two readings: blocks in page order, each marked with the reader that made it
    (b.from_scan). A paragraph that runs from the last page of one kind onto the first page of the other (no full
    stop before the switch, a small letter after it) is joined back into one paragraph. beside (typed_beside) and
    typed_lines (the typed copy's lines) place the words typed on a scanned page above or below its scan."""
    beside = beside or {}
    def placed(blocks, from_scan):
        out, last = [], 0
        for i, b in enumerate(blocks):
            b.from_scan = from_scan
            last = b.page or last
            out.append((last, i, b))
        return out
    words = lambda d: sum(len((b.text or "").split()) for b in d.blocks)
    n_scan, n_typed = words(sdoc), words(tdoc)
    allb = placed(sdoc.blocks, True) + placed(tdoc.blocks, False)
    # blocks of one page all come from one reader; a block with no page stays after the block before it
    # (words typed above or below a scan on the same page stand before or after what the scan says)
    allb.sort(key=lambda x: (x[0], -1 if x[0] in beside and not x[2].from_scan
                             and _above_scan(x[2], typed_lines, beside[x[0]])
                             else 0 if (x[0] in scans) == x[2].from_scan else 1, x[1]))
    blocks = []
    for _, _, b in allb:
        prev = blocks[-1] if blocks else None
        if prev is not None and prev.from_scan != b.from_scan and b.page not in beside \
                and prev.kind == "para" and b.kind == "para" and prev.text and b.text and not _END.search(prev.text) and b.text.lstrip()[:1].islower():
            prev.text = prev.text.rstrip() + " " + b.text.lstrip()
            if prev.html or b.html:
                import html as _html
                prev.html = (prev.html or _html.escape(prev.text)).rstrip() + " " + \
                    (b.html or _html.escape(b.text)).lstrip()
            continue
        blocks.append(b)
    # the work's title: from the reader that read page 1 (a JSTOR cover names the article exactly)
    first = tdoc if 1 in typed else sdoc
    other = sdoc if first is tdoc else tdoc
    doc = first
    doc.title = first.title or other.title
    doc.blocks = blocks
    doc.source_kind = "scanned"                      # it has scanned pages: their text is proofread by a person
    doc.lang = sdoc.lang if n_scan >= n_typed else tdoc.lang
    doc.notes = list(tdoc.notes) + list(sdoc.notes)
    doc.dispositions = list(getattr(tdoc, "dispositions", []) or []) + list(getattr(sdoc, "dispositions", []) or [])
    doc.corrections = list(getattr(sdoc, "corrections", []) or [])
    doc.low_conf_words = list(getattr(sdoc, "low_conf_words", []) or [])
    doc.form_fields = list(getattr(tdoc, "form_fields", []) or [])
    doc.composite_figures = list(getattr(tdoc, "composite_figures", []) or [])
    doc.notes.insert(0, (f"Read {len(typed)} typed page{'' if len(typed) == 1 else 's'} ({page_list(typed)}) from "
                         f"their text, and " if typed else "Read ") +
                        f"{len(scans)} scanned page{'' if len(scans) == 1 else 's'} "
                        f"({page_list(scans)}) with text recognition, page by page.")
    return doc


def lines_in_page_order(typed_lines: list, scan_lines: list, typed: set, beside: dict | None = None) -> list:
    """The original's lines for the content check: each page's lines from the reader that read it (both, on a scanned
    page with typed words above or below the scan)."""
    by, beside, below = {}, beside or {}, []
    for ln in typed_lines:
        if ln[0] in typed:
            by.setdefault(ln[0], []).append(ln)
        elif ln[0] in beside:
            if ln[1] < beside[ln[0]]:
                by.setdefault(ln[0], []).append(ln)
            else:
                below.append(ln)
    for ln in scan_lines:
        if ln[0] not in typed:
            by.setdefault(ln[0], []).append(ln)
    for ln in below:
        by.setdefault(ln[0], []).append(ln)
    return [ln for p in sorted(by) for ln in by[p]]


def page_list(pages: set) -> str:
    """'page 1', 'pages 2 and 3', 'pages 2 to 12', 'pages 1, 3, and 5 to 7'."""
    ps = sorted(pages)
    runs, start = [], None
    for i, p in enumerate(ps):
        if start is None:
            start = p
        if i + 1 == len(ps) or ps[i + 1] != p + 1:
            runs += [str(start)] if start == p else [str(start), str(p)] if p == start + 1 else [f"{start} to {p}"]
            start = None
    word = "page" if len(ps) == 1 else "pages"
    if len(runs) == 1:
        return f"{word} {runs[0]}"
    if len(runs) == 2:
        return f"{word} {runs[0]} and {runs[1]}"
    return f"{word} " + ", ".join(runs[:-1]) + ", and " + runs[-1]


def scratch(outdir: str) -> str:
    d = os.path.join(outdir, "_pages")
    os.makedirs(d, exist_ok=True)
    return d
