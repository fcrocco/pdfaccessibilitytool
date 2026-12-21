"""PDFs with some typed pages and some scanned pages, read page by page (owner's choice, 12-21).

A JSTOR article is the usual case: a typed cover page in front of the scanned article. Each whole page is read by
the reader that fits it: typed pages by the typed reader (extract_digital), scanned pages by text recognition
(extract_scan). The switch happens only between pages, never inside one. A file that is all typed or all scanned
is never split here, so it is read exactly as before.

How a page is sorted (from the audit's own page facts, plus one quick look at the pages that are mostly an image):
  - scanned: the page is mostly one image, and it carries an invisible text layer (an earlier OCR) or, in a file
    that is mostly scans, no text at all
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


def split_pages(src: str, info: dict, scan_route: bool):
    """(typed pages, scanned pages), 1-based sets covering every page, or None when the file is one kind."""
    n = info.get("pages") or 0
    like = set(info.get("scan_like_pages") or [])
    text_pages = set(info.get("text_pages") or [])
    if not like or not text_pages or n < 2:
        return None
    scans = set()
    with pymupdf.open(src) as d:
        for p in sorted(like):
            page = d[p - 1]
            if _invisible_text(page) or (scan_route and not page.get_text().strip()):
                scans.add(p)
    if not scans:
        return None
    typed = set(text_pages)
    rest = set(range(1, n + 1)) - scans - typed
    (scans if scan_route else typed).update(rest)
    return typed, scans


def only_pages(src: str, keep: set, path: str) -> str:
    """A copy of the PDF with every page not in keep made blank (same size), so page numbers stay as printed.
    Saved without a new file ID, so the same file gives the same copy (its saved readings are reused)."""
    d = pymupdf.open(src)
    for i in reversed(range(len(d))):
        if i + 1 not in keep:
            r = d[i].rect
            d.delete_page(i)
            d.new_page(pno=i, width=r.width, height=r.height)
    d.save(path, garbage=1, no_new_id=True)
    d.close()
    return path


_END = re.compile(r"[.!?:;\"”’)\]]\s*$")


def merge(sdoc, tdoc, typed: set, scans: set):
    """One document from the two readings: blocks in page order, each marked with the reader that made it
    (b.from_scan). A paragraph that runs from the last page of one kind onto the first page of the other (no full
    stop before the switch, a small letter after it) is joined back into one paragraph."""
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
    allb.sort(key=lambda x: (x[0], 0 if (x[0] in scans) == x[2].from_scan else 1, x[1]))
    blocks = []
    for _, _, b in allb:
        prev = blocks[-1] if blocks else None
        if prev is not None and prev.from_scan != b.from_scan and prev.kind == "para" and b.kind == "para" \
                and prev.text and b.text and not _END.search(prev.text) and b.text.lstrip()[:1].islower():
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
    doc.notes.insert(0, f"Read {len(typed)} typed page{'' if len(typed) == 1 else 's'} ({page_list(typed)}) from "
                        f"their text, and {len(scans)} scanned page{'' if len(scans) == 1 else 's'} "
                        f"({page_list(scans)}) with text recognition, page by page.")
    return doc


def lines_in_page_order(typed_lines: list, scan_lines: list, typed: set) -> list:
    """The original's lines for the content check: each page's lines from the reader that read it."""
    by = {}
    for ln in typed_lines:
        if ln[0] in typed:
            by.setdefault(ln[0], []).append(ln)
    for ln in scan_lines:
        if ln[0] not in typed:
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
