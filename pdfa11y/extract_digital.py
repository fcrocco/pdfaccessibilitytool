"""Born-digital PDF -> document model.

Recovers logical structure from layout: reading order (XY-cut for multi-column pages),
headings (type size/weight), lists, ruled and unruled tables, links, figures, inline icons
(tiny images and emoji/symbol glyphs that extract as blanks), margin notes, highlights,
and running headers/footers (dropped as artifacts).
"""
from __future__ import annotations
import hashlib
import os
import html
import re
import statistics
import unicodedata
from collections import Counter, defaultdict

import pdfplumber
import pymupdf

from .model import Block, Document
from . import symbols
from .symbols import PUA_BULLETS, fix_text, span_text_with_spaces

BULLETS = "•▪●◦–‣⁃■o-"
# bullets that are never part of a word: a line may start with one with no space after it ("•Gravity")
TIGHT_BULLET = re.compile(r"^\s*([•▪●■])(?=[^\s•▪●■])")
ICON_FONTS = re.compile(r"emoji|wingding|webding|symbol(?!mt)|zapf", re.I)


def _rgb(v):
    return ((v >> 16) & 255, (v >> 8) & 255, v & 255)


class Item:
    """A layout item placed on a page: a text line, table, figure, or inline icon."""
    __slots__ = ("kind", "bbox", "page", "data", "order")

    def __init__(self, kind, bbox, page, data, order=0):
        self.kind, self.bbox, self.page, self.data, self.order = kind, pymupdf.Rect(bbox), page, data, order


# ------------------------------------------------------------------ reading order
def xy_cut(items, depth=0, cuts=()):
    """Recursive XY-cut: columns before rows when a real column gutter exists. `cuts` are known
    column boundaries (see _frame_gutters) that count as gutters even when narrower than 9 pt."""
    if len(items) <= 1 or depth > 300:
        return sorted(items, key=lambda it: (it.bbox.y0, it.bbox.x0))
    # vertical gutters
    xs = sorted(items, key=lambda it: it.bbox.x0)
    reach, vcuts = xs[0].bbox.x1, []
    for it in xs[1:]:
        if it.bbox.x0 - reach >= 9:
            vcuts.append((reach + it.bbox.x0) / 2)
        reach = max(reach, it.bbox.x1)
    for c in cuts:
        if all(it.bbox.x1 <= c + 3 or it.bbox.x0 >= c - 3 for it in items) and \
                not any(abs(c - v) < 9 for v in vcuts):
            vcuts.append(c)
    band_h = max(it.bbox.y1 for it in items) - min(it.bbox.y0 for it in items)
    for c in vcuts:
        left = [it for it in items if it.bbox.x1 <= c or (c in cuts and (it.bbox.x0 + it.bbox.x1) / 2 < c)]
        right = [it for it in items if it.bbox.x0 >= c or (c in cuts and (it.bbox.x0 + it.bbox.x1) / 2 >= c)]
        lh = (max(i.bbox.y1 for i in left) - min(i.bbox.y0 for i in left)) if left else 0
        rh = (max(i.bbox.y1 for i in right) - min(i.bbox.y0 for i in right)) if right else 0
        if left and right and lh > 0.35 * band_h and rh > 0.35 * band_h and len(left) >= 2 and len(right) >= 2:
            top_l, top_r = min(i.bbox.y0 for i in left), min(i.bbox.y0 for i in right)
            if abs(top_l - top_r) < 30 or not _has_hgap(items):
                return xy_cut(left, depth + 1, cuts) + xy_cut(right, depth + 1, cuts)
    # two columns with a box set into the bottom of both (a textbook's "Thinking Critically" questions under a
    # Point/Counterpoint feature): each column, then the box
    inset = _inset_box_cut(items, band_h)
    if inset:
        left, right, box = inset
        return xy_cut(left, depth + 1, cuts) + xy_cut(right, depth + 1, cuts) + xy_cut(box, depth + 1, cuts)
    # horizontal cut at the widest clear gap (classic XY-cut), then recurse
    ys = sorted(items, key=lambda it: it.bbox.y0)
    bottom, best, at = ys[0].bbox.y1, 0, None
    for k, it in enumerate(ys[1:], 1):
        g = it.bbox.y0 - bottom
        if g > 1.5 and g > best:
            best, at = g, k
        bottom = max(bottom, it.bbox.y1)
    # a margin note beside a column, where no row gap clear of the note separates them: read the note on
    # its own (a gap that leaves the note whole is cut first)
    note = _sidebar_cut(items, vcuts)
    if note and at is not None:
        gap_y = ys[at].bbox.y0
        if not min(o.bbox.y0 for o in note) < gap_y < max(o.bbox.y1 for o in note):
            note = None
    if note:
        rest = xy_cut([o for o in items if o not in note], depth + 1, cuts)
        return _insert_note(rest, sorted(note, key=lambda o: (o.bbox.y0, o.bbox.x0)))
    if at is None:
        # no clear gap because a picture behind the text (a banner across two columns) touches every row: the
        # text's own columns, after the picture
        pics = [it for it in items if it.kind != "line"]
        words = [it for it in items if it.kind == "line"]
        if pics and len(words) >= 4 and all(p_.kind == "figure" for p_ in pics):
            xs_ = sorted(words, key=lambda it: it.bbox.x0)
            reach = xs_[0].bbox.x1
            for it in xs_[1:]:
                if it.bbox.x0 - reach >= 9:
                    c = (reach + it.bbox.x0) / 2
                    left = [w for w in words if w.bbox.x1 <= c]
                    right = [w for w in words if w.bbox.x0 >= c]
                    if len(left) >= 2 and len(right) >= 2 and len(left) + len(right) == len(words) \
                            and all(p_.bbox.x0 < c < p_.bbox.x1 for p_ in pics):
                        return sorted(pics, key=lambda it: (it.bbox.y0, it.bbox.x0)) + \
                            xy_cut(left, depth + 1, cuts) + xy_cut(right, depth + 1, cuts)
                reach = max(reach, it.bbox.x1)
        # no clear gap, e.g. a full-width table touching the columns above it: split where the
        # item that spans a known column boundary starts or ends, so the columns stay apart
        for c in cuts:
            spans = [it for it in items if it.bbox.x0 < c - 3 and it.bbox.x1 > c + 3]
            if not spans or len(spans) == len(items):
                continue
            for y in sorted({it.bbox.y0 for it in spans} | {it.bbox.y1 for it in spans}):
                above = [it for it in items if it.bbox.y1 <= y + 2]
                below = [it for it in items if it.bbox.y0 >= y - 2 and it.bbox.y1 > y + 2]
                if above and below and len(above) + len(below) == len(items):
                    return xy_cut(above, depth + 1, cuts) + xy_cut(below, depth + 1, cuts)
        return sorted(items, key=lambda it: (round(it.bbox.y0 / 3), it.bbox.x0))
    upper, lower = ys[:at], ys[at:]
    if best < 6:
        # a narrow gap between two parts set in the same two columns (a feature's headings and quotes, then its
        # columns of text, with a box set into their bottoms): each column read top to bottom across both parts
        both = _same_columns(upper, lower, band_h)
        if both:
            pics, left, right, box = both
            return sorted(pics, key=lambda it: (it.bbox.y0, it.bbox.x0)) + xy_cut(left, depth + 1, cuts) + \
                xy_cut(right, depth + 1, cuts) + xy_cut(box, depth + 1, cuts)
    return xy_cut(upper, depth + 1, cuts) + xy_cut(lower, depth + 1, cuts)


def _prose(col, n=25) -> bool:
    """Lines of running text (a column of prose), not a table's column of symbols or a formula's number."""
    t = [len((i.data.get("text", "") if isinstance(i.data, dict) else "").strip()) for i in col if i.kind == "line"]
    return bool(t) and statistics.median(t) >= n


def _same_columns(upper, lower, band_h):
    """(pictures of the upper part, left column, right column, inset box) when the text of both parts splits at
    one gutter: the lower part's own columns (or columns around an inset box), the upper part's lines on either
    side of the same gutter. Else None."""
    inset = _inset_box_cut(lower, band_h)
    if inset:
        l2, r2, box = inset
    else:
        lines = [it for it in lower if it.kind == "line"]
        if len(lines) != len(lower) or len(lines) < 6:
            return None
        xs = sorted(lines, key=lambda it: it.bbox.x0)
        reach, c2 = xs[0].bbox.x1, None
        for it in xs[1:]:
            if it.bbox.x0 - reach >= 9:
                c2 = (reach + it.bbox.x0) / 2
                break
            reach = max(reach, it.bbox.x1)
        if c2 is None:
            return None
        l2, r2, box = [i for i in lines if i.bbox.x1 <= c2], [i for i in lines if i.bbox.x0 >= c2], []
        if len(l2) + len(r2) != len(lines):
            return None
    if len(l2) < 3 or len(r2) < 3 or not _prose(l2) or not _prose(r2):
        return None
    g0, g1 = max(i.bbox.x1 for i in l2), min(i.bbox.x0 for i in r2)
    words = [it for it in upper if it.kind == "line"]
    pics = [it for it in upper if it.kind != "line"]
    l1 = [w for w in words if w.bbox.x1 <= g1 - 2 and w.bbox.x0 < g0]
    r1 = [w for w in words if w.bbox.x0 >= g0 + 2 and w.bbox.x1 > g1]
    if not l1 or not r1 or len(l1) + len(r1) != len(words):
        return None
    return pics, l1 + l2, r1 + r2, box


def _inset_box_cut(items, band_h):
    """Two columns whose bottoms narrow around a box set into the middle of the page, over the gutter. The
    gutter is clear above the box; the box's lines cross it. Returns (left column, right column, box) or None."""
    lines = [it for it in items if it.kind == "line"]
    if len(lines) < 12:
        return None
    ys = sorted(items, key=lambda it: it.bbox.y0)
    upper = ys[: max(6, len(ys) // 2)]
    xs = sorted(upper, key=lambda it: it.bbox.x0)
    reach, cands = xs[0].bbox.x1, []
    for it in xs[1:]:
        if it.bbox.x0 - reach >= 9:
            cands.append((reach + it.bbox.x0) / 2)
        reach = max(reach, it.bbox.x1)
    for c in cands:
        cross = [it for it in items if it.bbox.x0 < c - 3 and it.bbox.x1 > c + 3]
        if len(cross) < 2:
            continue
        top = min(it.bbox.y0 for it in cross)
        bx0, bx1 = min(it.bbox.x0 for it in cross), max(it.bbox.x1 for it in cross)
        box = [it for it in items if it.bbox.y0 >= top - 2 and it.bbox.x0 >= bx0 - 2 and it.bbox.x1 <= bx1 + 2]
        rest = [it for it in items if it not in box]
        left = [it for it in rest if it.bbox.x1 <= c]
        right = [it for it in rest if it.bbox.x0 >= c]
        if len(left) + len(right) != len(rest) or len(left) < 4 or len(right) < 4 or not _prose(left) \
                or not _prose(right):
            continue
        lx0, rx1 = min(i.bbox.x0 for i in left), max(i.bbox.x1 for i in right)
        lh = max(i.bbox.y1 for i in left) - min(i.bbox.y0 for i in left)
        rh = max(i.bbox.y1 for i in right) - min(i.bbox.y0 for i in right)
        # (set into the columns: narrower than both together, below their tops, and the columns run on beside it)
        if bx0 < lx0 + 20 or bx1 > rx1 - 20 or lh < 0.5 * band_h or rh < 0.5 * band_h:
            continue
        if top < min(i.bbox.y0 for i in left) + 0.3 * band_h or top < min(i.bbox.y0 for i in right) + 0.3 * band_h:
            continue
        if not any(i.bbox.y1 > top + 2 for i in left) or not any(i.bbox.y1 > top + 2 for i in right):
            continue
        return left, right, box
    return None


def _sidebar(side, other):
    """A short note in the margin beside a tall column of text (a textbook's "MAIN IDEA" question, a
    vocabulary box): a narrow stack of at least 3 lines in smaller type, a clear gutter (10 pt or more) from the column,
    and lines that don't sit on the column's lines the way a label sits beside its value or an equation
    number beside its equation. Read on its own, not line by line into the column (which splits the
    column's words: "civ-" + "achievements" + "ilizations")."""
    if len(side) < 3 or len(other) < 3:
        return False
    sx0, sx1 = min(i.bbox.x0 for i in side), max(i.bbox.x1 for i in side)
    ox0, ox1 = min(i.bbox.x0 for i in other), max(i.bbox.x1 for i in other)
    gap = ox0 - sx1 if sx1 <= ox0 else sx0 - ox1
    if gap < 10 or (sx1 - sx0) > 0.7 * (ox1 - ox0):
        return False

    def size(i):
        ss = [sp["size"] for sp in i.data.get("spans", ()) if sp["text"].strip()] if isinstance(i.data, dict) else []
        return statistics.median(ss) if ss else 0
    # set in smaller type than the column beside it (a box or column of the same type is part of the layout)
    if statistics.median(size(i) for i in side) >= 0.95 * statistics.median(size(o) for o in other):
        return False
    top, bot = min(i.bbox.y0 for i in side), max(i.bbox.y1 for i in side)
    beside = [o for o in other if o.bbox.y1 > top and o.bbox.y0 < bot]
    if len(beside) < 3:
        return False
    mids = [(o.bbox.y0 + o.bbox.y1) / 2 for o in beside]
    level = sum(1 for i in side if any(abs((i.bbox.y0 + i.bbox.y1) / 2 - m) < 1.5 for m in mids))
    return level < 0.8 * len(side)


def _sidebar_cut(items, vcuts=()):
    """Take out a margin note (see _sidebar) that sits in a gutter beside a column, to be read on its own.
    A picture behind the note (the box of a "MAIN IDEA" label) or below it may reach across the gutter, but
    no line of text beside the note, or just above or below it, may. Only where no clear gutter runs down the
    whole part (vcuts), which the usual column cut handles. Returns the note's items or None."""
    lines = [it for it in items if it.kind == "line"]
    if len(lines) < 6:
        return None
    for c in sorted({round(L.bbox.x1 + 5) for L in lines} | {round(L.bbox.x0 - 5) for L in lines}):
        if any(abs(c - v) < 15 for v in vcuts):
            continue                          # a clear gutter down the whole part: the usual column cut handles it
        for left_note in (True, False):
            side = [L for L in lines if (L.bbox.x1 <= c if left_note else L.bbox.x0 >= c)]
            side.sort(key=lambda L: L.bbox.y0)
            # stacks of lines on that side, one at a time
            stacks, cur = [], []
            for L in side:
                if cur and L.bbox.y0 - max(o.bbox.y1 for o in cur) > 1.5 * L.bbox.height:
                    stacks.append(cur); cur = []
                cur.append(L)
            if cur:
                stacks.append(cur)
            for note in stacks:
                top, bot = min(o.bbox.y0 for o in note), max(o.bbox.y1 for o in note)
                nx0, nx1 = min(o.bbox.x0 for o in note), max(o.bbox.x1 for o in note)
                h = max(o.bbox.height for o in note)
                # a longer line of the same block just above or below: the stack is only part of a block
                if any(o not in note and o.bbox.x0 < nx1 and (o.bbox.x1 > c if left_note else o.bbox.x0 < c)
                       and o.bbox.x1 > nx0 and (top - 1.2 * h < o.bbox.y1 <= top + 2 or bot - 2 <= o.bbox.y0 < bot + 1.2 * h)
                       for o in lines):
                    continue
                band = [o for o in items if o not in note and o.bbox.y1 > top + 2 and o.bbox.y0 < bot - 2]
                other = [o for o in band if o.kind == "line"]
                if any((o.bbox.x0 < nx1 - 0.5 and o.bbox.x1 > nx0 + 0.5) if o.kind == "line" else
                       (o.bbox.x0 < nx1 - 0.5 and o.bbox.x1 > nx0 + 0.5 and
                        not (o.bbox.x0 <= nx0 + 2 and o.bbox.x1 >= nx1 - 2 and o.bbox.y0 <= top + 2 and o.bbox.y1 >= bot - 2)
                        and (o.bbox.x1 > c + 2 if left_note else o.bbox.x0 < c - 2))
                       for o in band):
                    continue
                if not _sidebar(note, other):
                    continue
                return note
    return None


def _insert_note(rest, note):
    """Put a margin note where it is printed: before the first item at or below its top, unless that item
    carries on a paragraph (a line right under the line before it, in the same column); then after that
    paragraph."""
    top = note[0].bbox.y0

    def continues(prev, it):
        return prev.kind == it.kind == "line" and abs(prev.bbox.x0 - it.bbox.x0) < 20 \
            and 0 <= it.bbox.y0 - prev.bbox.y1 < 0.6 * max(it.bbox.height, 1) and it.bbox.y0 > prev.bbox.y0
    k = next((k for k, it in enumerate(rest) if it.bbox.y0 >= top - 2), len(rest))
    while 0 < k < len(rest) and continues(rest[k - 1], rest[k]):
        k += 1
    return rest[:k] + note + rest[k:]


def _has_hgap(items):
    ys = sorted(items, key=lambda it: it.bbox.y0)
    bottom = ys[0].bbox.y1
    for it in ys[1:]:
        if it.bbox.y0 - bottom > 1.5:
            return True
        bottom = max(bottom, it.bbox.y1)
    return False



FIG_CAPTION = re.compile(r"^\s*(?:(?:Extended\s+Data|Supplementary)\s+)?(?:Fig\.?|Figure)\s*\d+[a-z]?\s*[|.:]", re.I)


def _composite_figures(page, lines, body, H):
    """Figures put together from several pictures, drawn lines, and small labels. For each caption line
    ("Fig. 2 | ..."), the band above it, up to the nearest line of body text, holds the figure when it has
    pictures or many drawn lines and at least three small labels (text set well below the body size).
    Returns (figure rects, the lines left after removing the labels inside them); the labels' text is
    recorded as part of the picture."""
    caps = [L for L in lines if FIG_CAPTION.match(L["text"]) and L["bbox"].y0 > 0.1 * H]
    if not caps:
        return [], lines
    imgs = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    draws = [d_["rect"] for d_ in page.get_drawings() if d_["rect"].width < 0.9 * page.rect.width]
    small = lambda L: max((s["size"] for s in L["spans"] if s["text"].strip()), default=body) < 0.85 * body
    regions, used = [], set()
    for C in caps:
        cb = C["bbox"]
        # (body text: a full line of a column; a bold panel letter "a" in the figure is not)
        above = [L for L in lines if L is not C and L["bbox"].y1 <= cb.y0 + 1 and not small(L)
                 and L["bbox"].width > 0.3 * page.rect.width
                 and L["bbox"].y0 > 0.07 * H and not FIG_CAPTION.match(L["text"])]
        top = max((L["bbox"].y1 for L in above), default=0.06 * H)
        band = pymupdf.Rect(0, top, page.rect.width, cb.y0)
        if band.height < 3 * body:
            continue
        ins = lambda r: band.contains(pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))
        pics = [r for r in imgs if ins(r)]
        lines_in = [L for L in lines if ins(L["bbox"]) and id(L) not in used]
        # (small labels, and panel letters or tick values set larger: "a", "d", "100")
        labels = [L for L in lines_in if small(L) or len(L["text"].strip()) <= 3]
        drawn = [r for r in draws if ins(r)]
        bwords = [pymupdf.Rect(w[:4]) for w in page.get_text("words") if ins(pymupdf.Rect(w[:4]))]
        # (a figure whose labels are drawn as shapes has no text at all: many drawn pieces or several pictures
        # above a figure caption, with no line of text among them, is the figure)
        drawn_only = not lines_in and not bwords and (len(drawn) >= 100 or len(pics) >= 2)
        if not drawn_only and (max(len(labels), len(bwords)) < 3 or not (len(pics) >= 2 or len(drawn) >= 20) or
                               len(labels) < 0.6 * len(lines_in)):
            continue
        # turned labels (an axis title set sideways) are not among the page's lines: their text is in the picture too
        turned = []
        for blk in page.get_text("dict", clip=band)["blocks"]:
            for ln in blk.get("lines", []):
                t = "".join(sp["text"] for sp in ln["spans"]).strip()
                if t and abs(ln.get("dir", (1, 0))[1]) > 0.5 and ins(pymupdf.Rect(ln["bbox"])):
                    turned.append((pymupdf.Rect(ln["bbox"]), t))
        r = pymupdf.Rect()
        for x in pics + drawn + [L["bbox"] for L in labels] + [b for b, _ in turned] + bwords:
            r |= x
        r = (r + (-2, -2, 2, 2)) & page.rect
        regions.append(r)
        for L in lines_in:
            if r.contains(L["bbox"]) or abs(L["bbox"] & r) > 0.6 * abs(L["bbox"]):
                used.add(id(L))
        # the words as the page stores them (labels set close together can join into one line of ours)
        words = [w[4] for w in page.get_text("words") if r.contains(pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))]
        if words:
            DISPOSITIONS.append({"category": "text inside a figure (part of the picture)", "text": " ".join(words),
                                 "page": page.number + 1})
    return regions, [L for L in lines if id(L) not in used]


def _drop_shadows(lines, page_no):
    """Display titles printed with a drop shadow: the same words set twice, a point or two apart, in two colours
    (a dark copy behind a light one). The copy keeps the one on top; the shadow is recorded as layout."""
    drop = set()
    for i, a in enumerate(lines):
        t = a["text"].strip()
        if len(t) < 2 or id(a) in drop:
            continue
        sa = max((s_["size"] for s_ in a["spans"] if s_["text"].strip()), default=0)
        for b in lines[i + 1:]:
            if id(b) in drop or b["text"].strip() != t:
                continue
            sb = max((s_["size"] for s_ in b["spans"] if s_["text"].strip()), default=0)
            ca = {s_.get("color") for s_ in a["spans"] if s_["text"].strip()}
            cb = {s_.get("color") for s_ in b["spans"] if s_["text"].strip()}
            if abs(sa - sb) < 0.1 and ca != cb and abs(a["bbox"].x0 - b["bbox"].x0) <= 0.15 * sa \
                    and abs(a["bbox"].y0 - b["bbox"].y0) <= 0.15 * sa and (a["bbox"].x0, a["bbox"].y0) != (b["bbox"].x0, b["bbox"].y0):
                drop.add(id(a))                          # (printed first, so it lies behind)
                DISPOSITIONS.append({"category": "drop shadow (the same words printed again behind a title)",
                                     "text": t, "page": page_no + 1})
                break
    return [L for L in lines if id(L) not in drop]


def _drawn_diagrams(page, lines, body):
    """Slides: a diagram drawn as lines and shapes (a circuit, a sketch) with short labels set beside it
    ("1A", "5V 20mA", "i3"). The drawing pieces are grouped by nearness; a group of five or more, whose
    nearby text is only short labels, becomes one picture with its labels. Only on landscape (slide) pages
    and only for drawn pieces: photos keep their own captions and callouts, and tables keep their rules.
    Returns (diagram rects, the lines left)."""
    W, Hh = page.rect.width, page.rect.height
    if W <= Hh:
        return [], lines
    rects = [d_["rect"] for d_ in page.get_drawings()
             if d_["rect"].width < 0.8 * W and d_["rect"].height < 0.8 * Hh and abs(d_["rect"]) < 0.25 * W * Hh]
    if len(rects) < 5:
        return [], lines
    imgs = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    # group drawn pieces that touch or sit within 24 pt of each other (a sign beside its part)
    parent = list(range(len(rects)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    # (straight lines have no width or height, so boxes are compared by their numbers, not by area)
    near_ = lambda a, b: a.x0 - 24 <= b.x1 and b.x0 <= a.x1 + 24 and a.y0 - 24 <= b.y1 and b.y0 <= a.y1 + 24
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            if near_(rects[i], rects[j]):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(rects)):
        groups.setdefault(find(i), []).append(rects[i])
    short = lambda t: len(t.strip()) <= 12 and len(t.split()) <= 2
    regions, used = [], set()
    for g in groups.values():
        if len(g) < 5:
            continue
        r = pymupdf.Rect(min(x.x0 for x in g), min(x.y0 for x in g), max(x.x1 for x in g), max(x.y1 for x in g))
        if r.width < 40 or r.height < 25 or any(abs(r & im) > 0.2 * abs(r) for im in imgs):
            continue
        near = r + (-18, -18, 18, 18)
        lines_in = [L for L in lines if near.intersects(L["bbox"]) and id(L) not in used]
        # (a table's rules are only straight lines and its cells many: a diagram has shapes and few labels)
        if not any(x.width > 3 and x.height > 3 for x in g) or len(lines_in) > 12:
            continue
        if not lines_in or not all(short(L["text"]) for L in lines_in):
            continue                                     # (a box drawn around a sentence, or a table: text stays)
        for L in lines_in:
            r |= L["bbox"]
            used.add(id(L))
        r = (r + (-2, -2, 2, 2)) & page.rect
        regions.append(r)
        words = [w[4] for w in page.get_text("words") if r.contains(pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))]
        if words:
            DISPOSITIONS.append({"category": "text inside a figure (part of the picture)", "text": " ".join(words),
                                 "page": page.number + 1})
    return regions, [L for L in lines if id(L) not in used]


def _accents_onto_letters(spans):
    """A hat (or other accent) that math typesetting places as its own piece just before the letter it sits
    over ("^" then "U" for U-hat): the accent goes after that letter, where Unicode expects a combining mark,
    so the letter and its accent read and print as one. Some fonts store the accent at the end of the piece
    before ("=" + hat, then " U"): it moves the same way when nothing it could belong to precedes it (a sign,
    a bracket, or a space) and the next letter starts right where that piece ends."""
    out = [dict(s_) for s_ in spans]
    for k in range(len(out) - 1):
        a = out[k]
        at = a["text"].rstrip()
        if not at or not unicodedata.combining(at[-1]):
            continue
        t = at[-1]
        prev = at[:-1].rstrip()
        if prev and (prev[-1].isalnum() or unicodedata.combining(prev[-1])) and at[:-1] == prev:
            continue                                     # the accent belongs to the letter before it
        j = k + 1
        if not out[j]["text"].strip() and j + 1 < len(out):
            j += 1                                       # (a space set as its own piece)
        b = out[j]
        bt = b["text"]
        i = len(bt) - len(bt.lstrip())
        if i >= len(bt) or i > 1 or not bt[i].isalpha():
            continue
        if len(at) == 1 and j == k + 1:
            ax = (a["bbox"][0] + a["bbox"][2]) / 2
            if not (b["bbox"][0] - 1 <= ax <= b["bbox"][0] + 0.8 * b["size"]):
                continue
        elif not -1 <= out[k + 1]["bbox"][0] - a["bbox"][2] <= 1.5:
            continue
        b["text"] = bt[:i + 1] + t + bt[i + 1:]
        cut = a["text"].rfind(t)
        a["text"] = a["text"][:cut] + a["text"][cut + 1:]
    return out


def _frame_gutters(frames, lines, page_h, page_w):
    """Column boundaries between side-by-side text frames whose gutter is too narrow for the
    whitespace test in xy_cut (desktop-publishing layouts, e.g. Microsoft Publisher, can leave
    only a few points between justified columns).

    frames: (bbox, number of lines with text) of each text block as the PDF stores it; a frame's
    box keeps its full height even when its text fills only the top of it. A boundary counts
    only when two column-wide frames (each over 30% of the page width, so never a label beside
    its value) sit next to each other across it, the frames on each side reach down a quarter of
    the page, both sides hold several lines there, and no line of text crosses it there."""
    boxes = [pymupdf.Rect(r) for r, n in frames if n >= 1]
    cands = {}
    for a in boxes:
        for b in boxes:
            top, bot = max(a.y0, b.y0), min(a.y1, b.y1)
            if a is not b and -0.5 <= b.x0 - a.x1 < 12 and bot > top and min(a.width, b.width) > 0.3 * page_w:
                c = round((a.x1 + b.x0) / 2, 1)
                t0, b0 = cands.get(c, (top, bot))
                cands[c] = (min(t0, top), max(b0, bot))
    cuts = []
    for c in sorted(cands):
        left = [r for r in boxes if r.x1 <= c + 3]
        right = [r for r in boxes if r.x0 >= c - 3]
        if not left or not right:
            continue
        if max(r.y1 for r in left) - min(r.y0 for r in left) < 0.2 * page_h or \
                max(r.y1 for r in right) - min(r.y0 for r in right) < 0.2 * page_h:
            continue
        top, bot = cands[c]
        band = [L for L in lines if L["bbox"].y1 > top and L["bbox"].y0 < bot]
        if any(L["bbox"].x0 < c - 3 and L["bbox"].x1 > c + 3 for L in band):
            continue
        ls, rs = [L for L in band if L["bbox"].x1 <= c + 3], [L for L in band if L["bbox"].x0 >= c - 3]
        if len(ls) < 5 or len(rs) < 3:
            continue
        if not cuts or c - cuts[-1] >= 12:                # one boundary per gutter
            cuts.append(c)
    return cuts


def _side(x, cuts):
    return sum(1 for c in cuts if x > c)


# ------------------------------------------------------------------ helpers
BOLD_RE = re.compile(r"bold|black|heavy|semibold|demi|[-,](?:B|Bd|SB|BI|BoldIt)$", re.I)
ITAL_RE = re.compile(r"italic|oblique|[-,](?:I|It|BI|Ita)$", re.I)


def is_bold(s):
    return bool(s["flags"] & 16) or bool(BOLD_RE.search(s["font"].split("+")[-1]))


def _span_html(s, link=None, mark=False):
    t = html.escape(s["text"])
    bold = is_bold(s)
    ital = s["flags"] & 2 or ITAL_RE.search(s["font"].split("+")[-1])
    if bold and t.strip():
        t = f"<strong>{t}</strong>"
    if ital and t.strip():
        t = f"<em>{t}</em>"
    if mark and t.strip():
        t = f"<mark>{t}</mark>"
    return t


def _clean(t):
    return re.sub(r"\s+", " ", t).strip()


def _unspace(t):
    """'a r t i c l e  i n f o' -> 'article info' (letter-spaced display text)."""
    if not re.search(r"(?:\b\w ){4,}\w\b", t):
        return t
    words = re.split(r"\s{2,}", t.strip())
    if len(words) == 1:
        toks = t.split(" ")
        if all(len(x) <= 1 for x in toks if x):
            # single spaces everywhere: fall back to dictionary-free join on known pattern
            return "".join(toks)
    return " ".join(w.replace(" ", "") if all(len(x) <= 1 for x in w.split(" ")) else w for w in words)


def _tile_groups(infos):
    """Pictures cut into tiles that sit edge to edge (textbook layouts often store one large painting as a grid
    of slices). Returns lists of the tiles' boxes, each list one picture: three or more tiles, each touching
    another along most of a side, and none lying on top of another."""
    boxes = [pymupdf.Rect(i["bbox"]) for i in infos]
    n = len(boxes)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def abut(a, b):
        if abs(a & b) > 0.05 * min(abs(a), abs(b)):
            return False                                 # one lies on top of the other (a photo on a background)
        ov_y = min(a.y1, b.y1) - max(a.y0, b.y0)
        ov_x = min(a.x1, b.x1) - max(a.x0, b.x0)
        side_x = (abs(a.x1 - b.x0) < 3 or abs(b.x1 - a.x0) < 3) and ov_y > 0.6 * min(a.height, b.height)
        side_y = (abs(a.y1 - b.y0) < 3 or abs(b.y1 - a.y0) < 3) and ov_x > 0.6 * min(a.width, b.width)
        return side_x or side_y
    for i in range(n):
        for j in range(i + 1, n):
            if abut(boxes[i], boxes[j]):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) >= 3]


_PIC_PAGES = {}


def pictures_png(page, rect, remove=(), dpi=110, images_only=False):
    """The picture in rect as printed, without the text set over it that the copy keeps as text (a painting
    under a paragraph): that text must not also be baked into the picture. remove: boxes of that text.
    images_only: the pictures alone (no text, no drawn lines), to find where the pictures are."""
    key = (id(page.parent), page.number, bool(images_only), tuple(tuple(r) for r in remove))
    if _PIC_PAGES.get("key") == key:                    # (the checks render one part at several sizes)
        return _PIC_PAGES["page"].get_pixmap(clip=pymupdf.Rect(rect), dpi=dpi, alpha=False).tobytes("png")
    tmp = pymupdf.open()
    tmp.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
    tp = tmp[0]
    _PIC_PAGES.update(key=key, doc=tmp, page=tp)
    if images_only:
        tp.add_redact_annot(tp.rect)
        tp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED, text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    elif remove:
        for r in remove:
            tp.add_redact_annot(pymupdf.Rect(r))
        tp.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                            text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    return tp.get_pixmap(clip=pymupdf.Rect(rect), dpi=dpi, alpha=False).tobytes("png")


def _tiled_pictures(page, group, lines, body):
    """A picture stored as slices often fills the whole page behind the text (a painting under the chapter
    opener, a white page with a spearhead and a globe on it). The slices are put back together and the
    picture is cut into the parts that show something: the plain page colour between them is left out.
    Short labels on a part (map names, set flat or turned) become part of it; longer text stays text and is
    left out of the picture. Returns [(part rect, boxes of text left out of it)] and the lines left."""
    import numpy as np
    from PIL import Image
    import io
    dpi = 18
    sc = dpi / 72
    im = np.asarray(Image.open(io.BytesIO(pictures_png(page, group, dpi=dpi, images_only=True))).convert("RGB")).astype(int)
    q = (im // 24).reshape(-1, 3)
    vals, counts = np.unique(q, axis=0, return_counts=True)
    bg = vals[counts.argmax()] * 24 + 12
    mask = np.abs(im - bg).max(axis=2) > 40
    for _ in range(2):                                   # join pieces of one picture across thin gaps
        m = mask.copy()
        m[1:] |= mask[:-1]; m[:-1] |= mask[1:]; m[:, 1:] |= mask[:, :-1]; m[:, :-1] |= mask[:, 1:]
        mask = m
    h, w = mask.shape
    seen = np.zeros_like(mask)
    boxes = []
    for y in range(h):
        for x in range(w):
            if mask[y, x] and not seen[y, x]:
                stack, seen[y, x] = [(y, x)], True
                y0 = y1 = y
                x0 = x1 = x
                while stack:
                    cy, cx = stack.pop()
                    y0, y1, x0, x1 = min(y0, cy), max(y1, cy), min(x0, cx), max(x1, cx)
                    for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                        if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
                r = pymupdf.Rect(group.x0 + x0 / sc, group.y0 + y0 / sc, group.x0 + (x1 + 1) / sc, group.y0 + (y1 + 1) / sc)
                boxes.append(r)
    # parts whose boxes overlap are one picture
    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                if boxes[i].intersects(boxes[j]):
                    boxes[i] |= boxes.pop(j)
                    merged = True
                    break
            if merged:
                break
    parts = [(r & group) for r in boxes if r.width >= 30 and r.height >= 30 and abs(r) >= 0.005 * abs(group)]
    size = lambda L: max((s_["size"] for s_ in L["spans"] if s_["text"].strip()), default=body)
    # (a map's names: a few words in small type; a title or a list set over a painting stays text)
    short = lambda L: 0 < len(L["text"].split()) <= 3 and not re.search(r"[.?!:;,]$", L["text"].strip()) \
        and (size(L) < 0.9 * body or len(L["text"].strip()) <= 2)     # (or a piece of words set along a curve)
    used, out = set(), []
    words = page.get_text("words")
    for r in parts:
        r = pymupdf.Rect(r)
        inside = [L for L in lines if r.contains(pymupdf.Point((L["bbox"].x0 + L["bbox"].x1) / 2,
                                                             (L["bbox"].y0 + L["bbox"].y1) / 2))]
        # (a label stands alone: lines stacked with others into a few sentences, such as a timeline entry or a
        # margin question, are text, whatever their size)
        def block_words(L):
            sz = size(L)
            group, grew = [L], True
            while grew:
                grew = False
                for M in lines:
                    if M in group:
                        continue
                    if any(abs(M["bbox"].y0 - G["bbox"].y1) < 0.6 * sz or abs(G["bbox"].y0 - M["bbox"].y1) < 0.6 * sz
                           or M["bbox"].intersects(G["bbox"]) for G in group if
                           min(M["bbox"].x1, G["bbox"].x1) - max(M["bbox"].x0, G["bbox"].x0) > 0):
                        group.append(M)
                        grew = True
            return sum(len(G["text"].split()) for G in group)
        labels = [L for L in inside if short(L) and block_words(L) <= 4]
        if len(labels) > 25:                             # (a list or a table, not a map's names)
            labels = []
        for L in labels:
            r |= L["bbox"]                               # (a label reaching past the picture's edge is kept whole)
        keep_text = [L for L in lines if r.intersects(L["bbox"]) and L not in labels]
        remove = [tuple(L["bbox"]) for L in keep_text]
        for L in labels:
            used.add(id(L))
        cut = [w_[4] for w_ in words if r.contains(pymupdf.Point((w_[0] + w_[2]) / 2, (w_[1] + w_[3]) / 2))
               and not any(pymupdf.Rect(L["bbox"]).contains(pymupdf.Point((w_[0] + w_[2]) / 2, (w_[1] + w_[3]) / 2))
                           for L in keep_text)]
        if cut:
            DISPOSITIONS.append({"category": "text inside a figure (part of the picture)", "text": " ".join(cut),
                                 "page": page.number + 1})
        out.append((r, remove))
    return out, [L for L in lines if id(L) not in used]


def _render_clip(page, rect, dpi=110):
    pix = page.get_pixmap(clip=rect, dpi=dpi, alpha=False)
    return pix.tobytes("png")


# ------------------------------------------------------------------ main
ARXIV_STAMP_RE = re.compile(r"arXiv:\s*\d{4}\.\d{4,5}(?:v\d+)?\s*\[[\w.\-]+\]\s*\d{1,2}\s+[A-Z][a-z]{2}\s+\d{4}$")
STAMP_RE = re.compile(r"^\W*(?:[\d,\s]+)?downloaded\s+from\s+\S+.*\bon\b|\bby guest on\b", re.I)


def _sideways_pages(doc) -> dict:
    """{page index: rotation} for pages printed sideways on a portrait page (a landscape table with its caption
    and notes): most of their text runs up (or down) the page."""
    out = {}
    for pno, page in enumerate(doc):
        up = down = flat = 0
        W = page.rect.width
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                n = sum(len(sp["text"].strip()) for sp in ln["spans"])
                dx, dy = ln["dir"]
                if abs(dy) > 0.9 and (ln["bbox"][0] > 0.85 * W or ln["bbox"][2] < 0.15 * W):
                    continue                             # a stamp up the page edge, not the page's content
                if abs(dy) > 0.9:
                    up, down = (up + n, down) if dy < 0 else (up, down + n)
                else:
                    flat += n
        total = up + down + flat
        if total >= 100 and max(up, down) >= 0.6 * total:
            out[pno] = 270 if up >= down else 90
    return out


def _upright_copy(path: str, workdir: str | None = None):
    """A copy of the PDF in which sideways pages are turned upright (as a reader turns the page), so their text
    and tables are read like any other page. Returns (path to read, {page: rotation}) — the original path when no
    page is sideways. The copy is only read from; the original stays the reference for every check. It is written to
    workdir (the run's own folder, deleted with the document), and build_document removes it after reading."""
    import tempfile
    src = pymupdf.open(path)
    turn = _sideways_pages(src)
    if not turn:
        src.close()
        return path, {}
    out = pymupdf.open()
    out.insert_pdf(src)
    for pno, rot in sorted(turn.items()):
        r = src[pno].rect
        out.delete_page(pno)
        page = out.new_page(pno, width=r.height, height=r.width)
        page.show_pdf_page(page.rect, src, pno, rotate=rot)
    out.set_metadata(src.metadata or {})
    try:
        out.set_toc(src.get_toc())
    except Exception:                                # noqa: BLE001 - an odd outline: headings are found anyway
        pass
    fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="upright-", dir=workdir)
    os.close(fd)
    out.save(tmp)
    out.close()
    src.close()
    return tmp, turn


def build_document(path: str, source_name: str, workdir: str | None = None) -> Document:
    read, turned = _upright_copy(path, workdir)
    try:
        return _build_document(read, source_name, path, turned)
    finally:
        if read != path:
            try:
                os.remove(read)                          # a copy of the whole PDF: never left behind
            except OSError:
                pass


def _build_document(path: str, source_name: str, orig_path: str, turned: dict) -> Document:
    doc = pymupdf.open(path)
    global PLACED_OBJECTS
    # slides and notes that Mac OS X (Quartz) printed from PowerPoint or Word: their formulas are separate
    # objects set beside the words (big operators with their limits as pieces of their own)
    PLACED_OBJECTS = "quartz" in ((doc.metadata or {}).get("producer") or "").lower()
    symbols.learn(doc)
    plum = pdfplumber.open(path)
    notes = []
    if turned:
        notes.append(f"Read {len(turned)} sideways page{'s' if len(turned) != 1 else ''} (landscape tables) turned "
                     "upright, so their text and tables are kept.")
    DISPOSITIONS.clear()
    COMPOSITES.clear()
    npages = len(doc)

    # ---------- pass 1: raw lines with spans (spacing rebuilt from glyphs, symbol fonts repaired)
    counters_glob = Counter()
    page_lines = []
    page_frames = []
    size_chars = Counter()
    side_stamps = []
    arxiv_stamps = []
    for pno, page in enumerate(doc):
        d = symbols.name_unknowns(page, page.get_text("rawdict", sort=False))
        page_frames.append([(b["bbox"], sum(1 for l in b["lines"] if any(c["c"].strip() for s in l["spans"] for c in s["chars"])))
                            for b in d["blocks"] if b["type"] == 0])
        lines = []
        for bi, b in enumerate(d["blocks"]):
            if b["type"] != 0:
                continue
            for l in b["lines"]:
                if abs(l["dir"][1]) > 0.1:
                    t_side = "".join(c["c"] for s_ in l["spans"] for c in s_["chars"])
                    if STAMP_RE.search(t_side):
                        side_stamps.append((pno, t_side))
                    elif ARXIV_STAMP_RE.match(t_side.strip()) and l["spans"]:
                        arxiv_stamps.append((pno, re.sub(r"\s+", " ", t_side).strip(), l["spans"][0]))
                    continue
                new_spans = []
                for s in l["spans"]:
                    for s2 in _split_at_tabs(s):
                        raw = span_text_with_spaces(s2)
                        raw = "".join(PUA_BULLETS.get(c, c) for c in raw)   # a bullet, not a repaired symbol
                        s2["text"] = fix_text(s2["font"], raw)
                        if s2["text"] != raw:
                            counters_glob["symbols"] += sum(1 for a, b2 in zip(raw, s2["text"]) if a != b2) or 1
                        s2.pop("chars", None)
                        new_spans.append(s2)
                l["spans"] = _accents_onto_letters(new_spans)
                spans = [s for s in l["spans"] if s["text"] != ""]
                if not spans:
                    continue
                text = "".join(s["text"] for s in spans)
                if len(text.strip()) == 1 and not text.strip().isalnum() and max(s["size"] for s in spans) >= 30:
                    continue                             # a huge lone "-" or "|" drawn as a bar: decoration
                icon_spans = [s for s in spans if ICON_FONTS.search(s["font"]) and not s["text"].strip()]
                if not text.strip() and not icon_spans:
                    continue
                lines.append({"bbox": pymupdf.Rect(l["bbox"]), "spans": spans, "text": text, "block": bi,
                              "seq": len(lines)})
                for s in spans:
                    if s["text"].strip():
                        size_chars[round(s["size"], 1)] += len(s["text"])
        page_lines.append(lines)
    # a publisher's download stamp ("Downloaded from ... by <institution> on <date>") repeated on 2 or more pages:
    # page furniture added at download time (verify.download_stamps treats it the same way)
    snorm = lambda t: re.sub(r"\d+", "#", re.sub(r"\s+", " ", t).strip().lower())[:80]
    stamp_pages = defaultdict(set)
    for pno, t in side_stamps:
        stamp_pages[snorm(t)].add(pno)
    for pno, lines in enumerate(page_lines):
        for L in lines:
            if STAMP_RE.search(L["text"]):
                stamp_pages[snorm(L["text"])].add(pno)
    stamps = {k for k, v in stamp_pages.items() if len(v) >= 2}
    if stamps:
        page_lines = [[L for L in lines if snorm(L["text"]) not in stamps] for lines in page_lines]
    body = size_chars.most_common(1)[0][0] if size_chars else 11
    # arXiv's identifier stamp up the left edge of the first page ("arXiv:2612.00353v1 [quant-ph] 30 Nov 2026"):
    # part of the document as published, so it is kept, as a small line at the top of its page
    arx_pages = Counter(t for _, t, _ in arxiv_stamps)
    for pno, t, sp0 in arxiv_stamps:
        if arx_pages[t] > 1 or not page_lines[pno]:
            continue                                     # the same stamp on every page: furniture
        top = min(L["bbox"].y0 for L in page_lines[pno])
        x0 = min(L["bbox"].x0 for L in page_lines[pno])
        size = round(0.8 * body, 1)
        span = {"text": t, "size": size, "font": sp0.get("font", ""), "flags": 0, "color": sp0.get("color", 0),
                "bbox": (x0, top - 2 - size, x0 + 0.5 * size * len(t), top - 2)}
        span["origin"] = (x0, top - 4)
        page_lines[pno].insert(0, {"bbox": pymupdf.Rect(span["bbox"]), "spans": [span], "text": t, "block": -1,
                                   "seq": -1, "arxiv_stamp": True})
    VOCAB.clear()
    for lines in page_lines:
        for L in lines:
            VOCAB.update(w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]*[A-Za-z]", L["text"]))

    # ---------- running headers / footers
    def norm(t):
        return re.sub(r"\d+", "#", _clean(t).lower())

    def note_start(L):
        # a footnote at the foot of the page ("4  Op. cit., p. 104."): its number is set smaller than its text
        # or raised. Notes repeat in shape from page to page ("# op. cit., p. #.") but are not furniture.
        sp = [s_ for s_ in L["spans"] if s_["text"].strip()]
        return len(sp) >= 2 and re.fullmatch(r"\s*\d{1,3}\s*", sp[0]["text"]) is not None \
            and (sp[0]["size"] < 0.85 * sp[1]["size"] or bool(sp[0]["flags"] & 1))
    zone_count = Counter()
    zone_sets = []
    for pno, lines in enumerate(page_lines):
        H = doc[pno].rect.height
        seen = set()
        for L in lines:
            if (L["bbox"].y1 < 0.09 * H or L["bbox"].y0 > 0.85 * H) and not note_start(L):
                seen.add(norm(L["text"]))
        zone_count.update(seen)
        # (footers only: a first page's journal line under a running head is the work's citation, not furniture)
        zone_sets.append({norm(L["text"]) for L in lines if L["bbox"].y0 > 0.85 * H and not note_start(L)})
    # a footer that carries more on one page ("Form 1040 (2026)" and, on page 1 only, "Created 11/17/26"):
    # the part every page repeats counts on that page too
    for k in [k for k in zone_count if len(k) >= 8]:
        for S in zone_sets:
            if k not in S and any(t.startswith(k + " ") for t in S):
                zone_count[k] += 1
    if turned:
        # a page read turned upright still carried the running header across its top as printed: count it there
        with pymupdf.open(orig_path) as od:
            for pno in turned:
                H = od[pno].rect.height
                seen = set()
                for b in od[pno].get_text("dict")["blocks"]:
                    for l in b.get("lines", []):
                        bb = l["bbox"]
                        if abs(l["dir"][1]) <= 0.1 and (bb[3] < 0.09 * H or bb[1] > 0.85 * H):
                            seen.add(norm("".join(sp["text"] for sp in l["spans"])))
                zone_count.update(seen)
    # an equation number such as "(4.227)" can sit in the bottom margin on many pages: it is content, not a footer
    repeated = {k for k, v in zone_count.items() if v >= max(2, 0.4 * npages)
                and not re.fullmatch(r"\(#+(\.#+)*[a-z]?\)", k)}
    # bare page numbers: alone on their baseline (or beside only the running header, as in
    # "2   S. Sun and R. Zhang"), at the same height on many pages
    def _alone_but_header(L, lines):
        return not any(M is not L and abs(M["bbox"].y0 - L["bbox"].y0) < 3 and norm(M["text"]) not in repeated
                       for M in lines)
    num_y = Counter()
    for pno, lines in enumerate(page_lines):
        H = doc[pno].rect.height
        for L in lines:
            if re.fullmatch(r"(page\s*)?\d+(\s*of\s*\d+)?", _clean(L["text"]), re.I) and \
                    (L["bbox"].y1 < 0.09 * H or L["bbox"].y0 > 0.85 * H) and _alone_but_header(L, lines):
                num_y[round(L["bbox"].y0 / 4)] += 1
    folio_y = {y for y, c in num_y.items() if c >= max(2, 0.4 * npages)}
    # the journal's name as the running header ("Convergențe Divergențe"): on the first page, set larger in the
    # masthead ("Convergențe / Divergențe"), it is not the article's title or a heading
    letters = lambda t: re.sub(r"[\W\d_]+", "", t.lower())
    mastheads = {letters(k) for k in repeated if len(letters(k)) >= 6}
    artifacts = 0
    for pno, lines in enumerate(page_lines):
        H = doc[pno].rect.height
        # when this page's number sits in the usual place, another lone number near the edge is part of a formula
        has_folio = any(re.fullmatch(r"(page\s*)?\d+(\s*of\s*\d+)?", _clean(L["text"]), re.I)
                        and (L["bbox"].y1 < 0.09 * H or L["bbox"].y0 > 0.85 * H)
                        and round(L["bbox"].y0 / 4) in folio_y and _alone_but_header(L, lines) for L in lines)
        keep = []
        for L in lines:
            inzone = L["bbox"].y1 < 0.09 * H or L["bbox"].y0 > 0.85 * H
            edge = L["bbox"].y1 < 0.07 * H or L["bbox"].y0 > 0.92 * H
            nl = norm(L["text"])
            alone = _alone_but_header(L, lines)
            is_num = re.fullmatch(r"(page\s*)?[#\s]+(\s*of\s*#+)?", nl) is not None
            if inzone and is_num:
                # a bare number is a page number only when it stands alone on its line
                # ("1 of 13" names itself a page number: beside the journal line on page 1 it still is one)
                if (alone or (" of " in nl and round(L["bbox"].y0 / 4) in folio_y)) and \
                        (round(L["bbox"].y0 / 4) in folio_y or (edge and not has_folio)):
                    artifacts += 1
                    continue
            elif inzone and (nl in repeated or (L["bbox"].y0 > 0.85 * H and
                                                any(len(r) >= 8 and nl.startswith(r + " ") for r in repeated))):
                artifacts += 1
                continue
            keep.append(L)
        page_lines[pno] = keep
    fracs = sum(_attach_numerators(lines, body) for lines in page_lines)
    if fracs:
        notes.append(f"Kept {fracs} small stacked fractions in sentences together (numerator before denominator).")
    if artifacts:
        notes.append(f"Marked {artifacts} repeated running headers/footers and page numbers as artifacts "
                     "(no longer read aloud on every page).")

    # ---------- margin-note column (e.g., values-to-enter sidebar)
    W = doc[0].rect.width
    margin_pages = sum(1 for lines in page_lines
                       if sum(1 for L in lines if L["bbox"].x0 > 0.74 * W and L["bbox"].width < 0.24 * W) >= 2)
    long_right = sorted(L["bbox"].x1 for lines in page_lines for L in lines if len(L["text"]) > 50)
    body_right = long_right[int(0.9 * len(long_right))] if long_right else W
    margin_mode = margin_pages >= max(3, 0.2 * npages) and body_right < 0.76 * W

    # ---------- repeated images (logos, decorations)
    xref_pages = defaultdict(set)
    for pno, page in enumerate(doc):
        for info in page.get_image_info(xrefs=True):
            xref_pages[info["xref"]].add(pno)
    repeated_x = {x for x, ps in xref_pages.items() if len(ps) >= max(3, 0.3 * npages)}

    blocks: list[Block] = []
    counters = Counter()
    # a fillable form's boxes: each goes into the text next to its printed label (a mark in the line's html)
    form_specs = _form_specs(doc, page_lines, body)
    for pno, page in enumerate(doc):
        H, Wp = page.rect.height, page.rect.width
        page_specs = [f for f in form_specs if f["page"] == pno + 1]

        def specs_in(rect, anchored=False):
            """The page's boxes not yet placed whose middle is in rect (a table cell), or (anchored) whose label
            words are in rect (a text line)."""
            got = []
            for f in page_specs:
                if f.get("placed"):
                    continue
                if anchored:
                    if f.get("anchor") and (pymupdf.Rect(f["anchor"][0]) & rect).get_area() > \
                            0.6 * pymupdf.Rect(f["anchor"][0]).get_area():
                        got.append(f)
                else:
                    fr = pymupdf.Rect(f["rect"])
                    if rect.contains(pymupdf.Point((fr.x0 + fr.x1) / 2, (fr.y0 + fr.y1) / 2)):
                        got.append(f)
            for f in got:
                f["placed"] = True
            return got
        lines = _join_form_rows(page_lines[pno], page_specs, body) if page_specs else page_lines[pno]
        cuts = _frame_gutters(page_frames[pno], lines, H, Wp)
        links = [(pymupdf.Rect(lk["from"]), lk["uri"]) for lk in page.get_links() if lk.get("uri")]
        hl_rects = []
        for dr in page.get_drawings():
            f = dr.get("fill")
            if f and f[0] > 0.9 and f[1] > 0.85 and f[2] < 0.35 and dr["rect"].height < 25:
                hl_rects.append(dr["rect"])
        items = []

        # a figure built from several pictures, drawn lines, and small printed labels (panels, colour bars, axis
        # ticks): the whole figure above its caption becomes one picture, its labels part of it
        lines = _drop_shadows(lines, pno)
        fig_regions, lines = _composite_figures(page, lines, body, H)
        drawn_regions, lines = _drawn_diagrams(page, lines, body)
        fig_regions += drawn_regions
        for r in fig_regions:
            items.append(Item("figure", r, pno, {"png": _render_clip(page, r, dpi=150)}))
            counters["composite_figures"] += 1
            COMPOSITES.append((pno + 1, tuple(r)))

        # display equations: numbered "(n)" at the column's right edge + the indented math lines around it
        eq_items, eq_lines, eq_extra = _find_equations(page, lines, body)
        for it in eq_items:
            it.page = pno
            items.append(it)
            counters["equations"] += 1
        lines = [L for L in lines if id(L) not in eq_lines]

        # tables (ruled) via pdfplumber
        ppage = plum.pages[pno]
        table_rects = []
        cell_rects = []                                  # where ruled-table text is actually read from
        tables = _ruled_tables(ppage, boxes=bool(page_specs)) if _may_have_rules(page, bool(page_specs)) else []
        for t in tables:
            all_rows = t.extract()
            all_cells = [[(pymupdf.Rect(c) if c else None) for c in row.cells] for row in t.rows]
            for rows, cells in _split_stacked_tables(all_rows, all_cells):
                if len(rows) < 2 or max(len(r) for r in rows) < 2:
                    continue
                r = pymupdf.Rect()
                for crow in cells:
                    for c in crow:
                        if c is not None:
                            r |= c
                table_rects.append(r)
                cell_rects += [c for crow in cells for c in crow if c is not None]
                # a form's grid: words inside the grid's outline but in no cell ("Total" before the total's box)
                # go into the empty place just before the row's first cell
                row_words = {}
                if any(r.contains(pymupdf.Point((f["rect"][0] + f["rect"][2]) / 2, (f["rect"][1] + f["rect"][3]) / 2))
                       for f in page_specs):
                    for ri, crow in enumerate(cells):
                        cs = [c for c in crow if c is not None]
                        if not cs or crow[0] is not None:
                            continue
                        y0, y1 = min(c.y0 for c in cs), max(c.y1 for c in cs)
                        got = [L for L in lines if r.contains(L["bbox"]) and y0 - 1 <= (L["bbox"].y0 + L["bbox"].y1) / 2 <= y1 + 1
                               and not any(L["bbox"].intersects(c) for c in cs)]
                        if got:
                            row_words[ri] = got
                            cell_rects += [L["bbox"] for L in got]
                items.append(Item("table", r, pno, {"rows": rows, "cells": cells, "row_words": row_words}))
        # unruled tables via column alignment
        anchor_boxes = [pymupdf.Rect(f["anchor"][0]) for f in page_specs if f.get("anchor")]
        free = [L for L in lines if not any(L["bbox"].intersects(tr) for tr in table_rects)
                and not any((ab & L["bbox"]).get_area() > 0.6 * ab.get_area() for ab in anchor_boxes)]
        hrules = _join_rules([d_["rect"] for d_ in page.get_drawings() if d_["rect"].height < 1.6 and d_["rect"].width > 3])
        cols_free = defaultdict(list)
        for L in free:                                   # a table never spans a frame gutter
            cols_free[_side((L["bbox"].x0 + L["bbox"].x1) / 2, cuts)].append(L)
        parts = []
        for col_lines in cols_free.values():
            parts += _split_side_by_side(col_lines, hrules, Wp)
        for col_lines in parts:
            for r, rows, hspans in _aligned_tables(col_lines, body, hrules):
                if page_specs and _leader_lines(rows):
                    continue                             # a form's numbered lines with dot leaders (a tax form): text
                table_rects.append(r)
                cell_rects.append(r)
                items.append(Item("table", r, pno, {"rows": rows, "hspans": hspans}))
            rest = [L for L in col_lines if not any(L["bbox"].intersects(tr) for tr in table_rects)]
            for r, rows, hspans in _definition_tables(rest, body):
                table_rects.append(r)
                cell_rects.append(r)
                items.append(Item("table", r, pno, {"rows": rows, "hspans": hspans}))

        small_imgs = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info() if pymupdf.Rect(i["bbox"]).height < 2.4 * body]
        lines = _merge_baseline_fragments(lines, table_rects, Wp, margin_mode, small_imgs, cuts)

        # images
        infos = page.get_image_info(xrefs=True)
        tiled = set()
        for g in _tile_groups(infos):
            r = pymupdf.Rect()
            for k in g:
                r |= pymupdf.Rect(infos[k]["bbox"])
            r &= page.rect
            if r.is_empty or any(abs(r & tr) > 0.5 * abs(r) for tr in table_rects):
                continue
            tiled.update(g)
            parts, lines = _tiled_pictures(page, r, lines, body)
            for pr, remove in parts:
                items.append(Item("figure", pr, pno, {"png": pictures_png(page, pr, remove, dpi=110)}))
                counters["tiled_pictures"] += 1
            COMPOSITES.append((pno + 1, tuple(r), "tiles", tuple((tuple(pr), tuple(rm)) for pr, rm in parts),
                               tuple(tuple(pymupdf.Rect(infos[k]["bbox"]) & page.rect) for k in g)))
        placed = []
        for k_, info in enumerate(infos):
            if k_ in tiled:
                continue                                 # a slice of a picture already put back together
            r = pymupdf.Rect(info["bbox"]) & page.rect
            if any(abs(r.x0 - q.x0) < 1 and abs(r.y0 - q.y0) < 1 and abs(r.x1 - q.x1) < 1 and abs(r.y1 - q.y1) < 1
                   for q in placed):
                continue                                 # placed twice at the same spot: the page shows it once
            placed.append(r)
            if r.is_empty or r.width < 3 or r.height < 3:
                continue
            if any(abs(r & tr) > 0.5 * abs(r) for tr in table_rects):
                continue
            if any(abs(r & fr) > 0.5 * abs(r) for fr in fig_regions):
                continue                                 # a panel of a figure already cut whole
            x = info["xref"]
            if r.y1 < 0.08 * H or r.y0 > 0.93 * H or (margin_mode and r.x0 > 0.74 * Wp):
                counters["decorative_images"] += 1
                continue
            on_line = [L for L in lines if L["bbox"].y0 - 3 <= (r.y0 + r.y1) / 2 <= L["bbox"].y1 + 3
                       and L["bbox"].x0 - r.width - 30 <= r.x0 <= L["bbox"].x1 + 30]
            if r.height < 2.4 * body and on_line:
                L = min(on_line, key=lambda L: abs((L["bbox"].y0 + L["bbox"].y1) / 2 - (r.y0 + r.y1) / 2))
                png = _render_clip(page, r, dpi=150)
                L.setdefault("inline", []).append((r, png))
                counters["inline_icons"] += 1
                continue
            if x in repeated_x:
                counters["decorative_images"] += 1
                continue
            png = _render_clip(page, r, dpi=110)
            items.append(Item("figure", r, pno, {"png": png}))
        # a page with no text and no pictures, only drawn lines (handwriting in digital ink, a diagram): the drawing
        # itself is the content, so it becomes one picture that needs a description, instead of an empty page
        if not lines and not any(it.kind == "figure" and it.page == pno for it in items):
            drawn = [d_["rect"] for d_ in page.get_drawings() if d_["rect"].width > 1 or d_["rect"].height > 1]
            if len(drawn) >= 5:
                r = pymupdf.Rect()
                for d_ in drawn:
                    r |= d_
                r = (r + (-6, -6, 6, 6)) & page.rect
                if r.width > 20 and r.height > 20:
                    items.append(Item("figure", r, pno, {"png": _render_clip(page, r, dpi=150)}))
                    counters["drawn_pages"] += 1

        # emoji / symbol-font glyphs that extract as blanks -> inline icons. The key names the glyph itself (its
        # number in the font), so different symbols of one font get their own description, and the same symbol
        # used again shares one
        glyphs = None
        for L in lines:
            for s in L["spans"]:
                if ICON_FONTS.search(s["font"]) and not s["text"].strip():
                    r = pymupdf.Rect(s["bbox"])
                    if glyphs is None:
                        glyphs = _icon_glyphs(page)
                    gids = [g for gr, g in glyphs if r.contains(pymupdf.Point((gr.x0 + gr.x1) / 2, (gr.y0 + gr.y1) / 2))]
                    gkey = "#g" + "-".join(map(str, gids[:4])) if gids else ""
                    png = _render_clip(page, r, dpi=200)
                    if _blank_png(png):
                        continue    # a plain space in a symbol font (the symbol beside it is real text): nothing drawn
                    L.setdefault("inline", []).append((r, png, f"{s['font'].split('+')[-1]}#{s['color']:06x}{gkey}"))
                    counters["glyph_icons"] += 1

        # text lines (excluding those read into table cells; text inside a table's outline but in
        # no cell, such as a neighbouring column, stays as text rather than being lost)
        margin_items = []
        for L in lines:
            c = pymupdf.Point((L["bbox"].x0 + L["bbox"].x1) / 2, (L["bbox"].y0 + L["bbox"].y1) / 2)
            if any(c in tr for tr in cell_rects):
                continue
            if margin_mode and L["bbox"].x0 > 0.74 * Wp and L["bbox"].width < 0.24 * Wp:
                margin_items.append(L)
                continue
            items.append(Item("line", L["bbox"], pno, L))

        ordered = xy_cut(items, cuts=cuts)
        foot_lines, note_starts, notice_lines = _footnote_lines([it.data for it in items if it.kind == "line"], hrules, body, H, Wp)
        counters["footnotes"] += len(note_starts)

        # ---------- turn ordered items into blocks
        para = None
        prev_line = None
        pending_bullet = False

        def flush():
            nonlocal para
            if para:
                # short stacked lines (address/credit blocks) keep their line breaks
                words_per_line = sum(len(re.sub("<[^>]+>", "", h).split()) for h in para.lines_html) / max(1, len(para.lines_html))
                if getattr(para, "nlines", 1) >= 2 and para.kind == "para" and words_per_line < 4 and (para.max_w < 0.3 * Wp or (
                        para.max_w < 0.45 * Wp and not any(re.search(r"[a-z,]$", re.sub("<[^>]+>", "", h).strip())
                                                           for h in para.lines_html[:-1]))):
                    para.html = "<br>".join(para.lines_html)
                blocks.append(para)
            para = None

        for it in ordered:
            if it.kind == "table":
                flush()
                if "cells" in it.data:
                    rows, bold0 = [], None
                    for ri, crow in enumerate(it.data["cells"]):
                        hrow = [(_cell_html(lines, c, links, hl_rects) if c is not None else None) for c in crow]
                        hrow = [(h or "") + "".join(_field_token(f) for f in specs_in(c)) if c is not None else h
                                for h, c in zip(hrow, crow)]
                        if ri in it.data.get("row_words", {}):
                            k = next(i for i, c in enumerate(crow) if c is not None) - 1
                            hrow[k] = " ".join(_line_html(L, links, hl_rects)[0] for L in it.data["row_words"][ri])
                        if not any(h for h in hrow if h):
                            continue
                        rows.append(hrow)
                        if bold0 is None:
                            bold0 = _cells_bold(lines, [c for c in crow if c is not None])
                    hdr = 1 if bold0 else 0
                    plain = lambda h: re.sub("<[^>]+>|\ue000\\d+\ue001", "", h or "").strip()
                    if len(rows) >= 2 and any(plain(h) for h in rows[0]) and "\ue000" not in "".join(
                            h or "" for h in rows[0]) and all("\ue000" in "".join(h or "" for h in row) for row in rows[1:]):
                        hdr = 1                          # a form's grid: printed headings over rows of boxes
                    blocks.append(Block("table", rows=rows, header_rows=hdr, page=pno + 1))
                    blocks[-1].html_cells = True
                    blocks[-1].y = it.bbox.y0
                else:
                    rows = [[_clean(c or "") for c in r] for r in it.data["rows"]]
                    rows = [r for r in rows if any(r)]
                    hs = it.data.get("hspans")
                    blocks.append(Block("table", rows=rows, header_rows=0 if hs else 1, page=pno + 1))
                    blocks[-1].header_spans = hs
                    blocks[-1].y = it.bbox.y0
                    _script_cells(blocks[-1], it.bbox, lines, links, hl_rects)
                counters["tables"] += 1
                prev_line = None
                continue
            if it.kind == "equation":
                flush()
                blocks.append(Block("equation", img_bytes=it.data["png"], img_id=f"eq:{it.data['num']}",
                                    text=it.data["text"], page=pno + 1, caption=it.data["num"]))
                blocks[-1].y = it.bbox.y0
                blocks[-1].eq_size = it.data.get("size")
                blocks[-1].preview_png = it.data.get("preview")
                blocks[-1].eq_rect = it.data.get("rect")      # where it is printed (formula_model crops it)
                blocks[-1].eq_num_rect = it.data.get("num_rect")  # its number, blanked out of the crop
                prev_line = None
                continue
            if it.kind == "figure":
                flush()
                ctx = blocks[-1].text if blocks and blocks[-1].kind in ("para", "heading") else ""
                blocks.append(Block("figure", img_bytes=it.data["png"], img_id=hashlib.sha1(it.data["png"]).hexdigest()[:12],
                                    page=pno + 1, review_note=ctx[:300]))
                blocks[-1].y = it.bbox.y0
                blocks[-1].rect = pymupdf.Rect(it.bbox)
                counters["figures"] += 1
                prev_line = None
                continue
            L = it.data
            lhtml, ltext = _line_html(L, links, hl_rects)
            here = specs_in(L["bbox"], anchored=True) if page_specs else []
            if here:
                lhtml = _insert_field_tokens(lhtml, here)
            lt = _clean(L["text"])
            sizes = [s["size"] for s in L["spans"] if s["text"].strip()]
            size = max(sizes) if sizes else body
            allbold = all(is_bold(s) for s in L["spans"] if s["text"].strip())
            bullet = re.match(rf"^\s*([{re.escape(BULLETS)}])\s+", L["text"]) or re.match(r"^\s*(\d{1,2}|[a-z])[.)]\s+", L["text"]) \
                or re.match(r"^\s*\[\d{1,3}\]\s+", L["text"])
            if bullet and bullet.group(0).lstrip().startswith("[") and prev_line is not None and \
                    re.match(r"[a-z]", L["text"][bullet.end():]) and not re.search(r"[.:;]\s*$", prev_line["text"]):
                bullet = None                       # "... (see Section 6.7 of | [7] for instance):": a citation wrapped
            numbered_head = False                   # to the line's start, not a reference list item
            first_sp = next((s_ for s_ in L["spans"] if s_["text"].strip()), None)
            if bullet and bullet.lastindex and bullet.group(1) == "o" and first_sp is not None and "italic" in first_sp["font"].lower():
                bullet = None                       # an italic letter "o" (a pronunciation table's vowel), not a bullet
            if bullet and allbold and re.match(r"^\s*\d+(\.\d+)*\.?\s+\S", L["text"]) and len(lt) < 100:
                bullet = None                       # "2.1. Molecular dynamics" is a numbered heading
                numbered_head = True
            gap = (L["bbox"].y0 - prev_line["bbox"].y1) if prev_line else 99
            same_block = prev_line is not None and gap < size * 0.9 and (
                prev_line["block"] == L["block"]
                or (gap < size * 0.75 and para is not None and abs(L["bbox"].x0 - para.first_x) < 2 * size
                    and not para.text.rstrip().endswith((":",))))
            bullet_only = re.fullmatch(rf"\s*[{re.escape(BULLETS)}]\s*", L["text"]) is not None \
                and not (L["text"].strip() == "o" and first_sp is not None and "italic" in first_sp["font"].lower())
            if bullet_only:
                pending_bullet = L["bbox"].x0         # (where the bullet is printed: its indent sets its level)
                prev_line = L
                continue
            bullet_x = L["bbox"].x0
            if not bullet and TIGHT_BULLET.match(L["text"]):
                bullet = True
            if pending_bullet is not False:
                bullet = True
                bullet_x = pending_bullet
                pending_bullet = False
            if (not same_block and para is not None and para.kind == "listitem" and prev_line is not None
                    and gap < size * 0.8 and 0 < L["bbox"].x0 - para.first_x < 5 * size):
                same_block = True                        # hanging-indent continuation of a list item
            foot = id(L) in foot_lines
            notice = id(L) in notice_lines
            if (same_block and not foot and para is not None and para.kind == "para" and prev_line is not None
                    and not getattr(para, "footnote", False)):
                # an indented first line after a short last line starts a new paragraph (books and journals mark
                # paragraphs by indent, with no space between them)
                margin = getattr(para, "min_x", para.first_x)
                right = getattr(para, "max_x1", prev_line["bbox"].x1)
                if 0.8 * size < L["bbox"].x0 - margin < 3 * size and prev_line["bbox"].x1 < right - 2 * size \
                        and abs(prev_line["bbox"].x0 - margin) < 0.5 * size \
                        and re.search(r"[.!?:;\"”’)\]]\s*$", _clean(prev_line["text"])):
                    same_block = False
            if foot:                                 # a footnote: its own paragraph, never joined to the text
                bullet = None
                same_block = para is not None and getattr(para, "footnote", False) and id(L) not in note_starts
            elif para is not None and getattr(para, "footnote", False):
                same_block = False
            if notice != bool(para is not None and getattr(para, "notice", False)):
                same_block = False                   # a licence notice under the notes stands alone
            continuing = (para is not None and para.kind in ("para", "listitem") and same_block and not bullet
                          # (a numbered bold line starts its own piece: "1. Human-Environment Interaction"
                          # under a box's title "GEOGRAPHY SKILLBUILDER")
                          and not (numbered_head and para.text.strip())
                          and (foot or abs(size - para.level_size) < 0.5) and para.allbold == allbold)
            if continuing:
                m_h = re.search(r"([A-Za-z0-9]+)-$", para.text)
                m_n = re.match(r"([A-Za-z0-9]+)", lt)
                if m_h and m_n:
                    keep_hy = True if not m_n.group(1)[0].islower() else _keep_hyphen(m_h.group(1), m_n.group(1))
                    para.text = para.text[:-1] + ("-" if keep_hy else "") + lt
                    para.html = re.sub(r"-((?:</[a-z]+>)*)\s*$", ("-" if keep_hy else "") + r"\1", para.html) + lhtml
                else:
                    para.html += " " + lhtml
                    para.text += " " + lt
                para.nlines = getattr(para, "nlines", 1) + 1
                para.min_x = min(getattr(para, "min_x", L["bbox"].x0), L["bbox"].x0)
                para.max_x1 = max(getattr(para, "max_x1", 0), L["bbox"].x1)
                para.lines_html.append(lhtml)
                para.max_w = max(para.max_w, L["bbox"].width)
                para.line_ws.append(L["bbox"].width)
                para.rect = pymupdf.Rect(para.rect) | L["bbox"]
            else:
                flush()
                if bullet:
                    t = re.sub(rf"^\s*[{re.escape(BULLETS)}]\s+", "", lt)
                    if TIGHT_BULLET.match(t):
                        t = TIGHT_BULLET.sub("", t)
                    h = re.sub(rf"^\s*(?:<[^>]+>)*\s*[{re.escape(BULLETS)}]\s*(?:</[^>]+>)*\s*", "", lhtml)
                    para = Block("listitem", text=t, html=h, page=pno + 1, ordered=bool(re.match(r"^\s*\d", L["text"])))
                    para.bullet_x, para.bullet_size = bullet_x, size
                else:
                    para = Block("para", text=lt, html=lhtml, page=pno + 1)
                    if page_specs:
                        para.form_page = True
                    if foot:
                        para.footnote = True
                        para.note_start = id(L) in note_starts
                    if notice:
                        para.notice = True
                para.level_size = size
                para.allbold = allbold
                para.first_x = L["bbox"].x0
                para.max_x1 = L["bbox"].x1
                para.lines_html = [lhtml]
                para.max_w = L["bbox"].width
                para.line_ws = [L["bbox"].width]
                para.y = L["bbox"].y0
                para.rect = pymupdf.Rect(L["bbox"])
            prev_line = L
        flush()

        # margin notes: attach to nearest preceding main block on this page by y
        if margin_items:
            groups = []
            Hp = page.rect.height
            for L in sorted(margin_items, key=lambda L: L["bbox"].y0):
                if re.fullmatch(r"(page\s*)?\d{1,3}(\s*(of|/)\s*\d{1,3})?", _clean(L["text"]).strip(), re.I) and L["bbox"].y0 > 0.85 * Hp:
                    counters["artifacts_margin_folio"] = counters.get("artifacts_margin_folio", 0) + 1
                    continue                       # the page number printed in the margin: an artifact
                if groups and L["bbox"].y0 - groups[-1][-1]["bbox"].y1 < body * 1.2:
                    groups[-1].append(L)
                else:
                    groups.append([L])
            for g in groups:
                txt = "\n".join(_clean(x["text"]) for x in g)        # keep the note's own line breaks
                notes_block = Block("aside", text=txt, page=pno + 1)
                notes_block.y = g[0]["bbox"].y0
                counters["margin_notes"] += 1
                blocks.append(notes_block)   # placed later by y
            _place_asides(blocks, pno + 1, ordered, margin_items)

    # ---------- post-process: headings, lists
    blocks = _merge_split_tables(blocks)
    blocks = _fix_headerless_tables(blocks)
    _widen_lone_boxes(blocks)
    blocks = _letterspaced(blocks)
    blocks = _parallel_columns_across_pages(blocks)
    blocks = _merge_continued(blocks)
    blocks = _classify_headings(blocks, body, mastheads)
    blocks = _join_across_page_notes(blocks)
    blocks = _join_across_footnotes(blocks)
    blocks = _join_broken_words(blocks)
    blocks = _group_lists(blocks)
    blocks = _continue_refs(blocks)
    from . import language
    doc_lang = language.main_language([b.text for b in blocks if b.kind == "para" and b.text])
    blocks = _rejoin_split_words(blocks, doc_lang)
    blocks = _toc_headings(blocks, doc.get_toc())
    blocks = _captions(blocks)
    blocks = _label_value_groups(blocks)
    blocks = _toc_tables(blocks)
    blocks = _drop_toc_leaders(blocks)
    blocks = _strip_controls(blocks)
    _place_leftover_fields(blocks, form_specs)
    nfields = len(form_specs)
    if nfields:
        notes.append(f"Kept {nfields} fill-in box{'es' if nfields != 1 else ''} of the form fillable, each named by the "
                     "text printed beside or above it.")
    if counters_glob["symbols"]:
        notes.append(f"Repaired {counters_glob['symbols']} math/symbol glyphs that the PDF mapped to the wrong characters "
                     "(e.g., ‘ð’→‘(’, ‘¼’→‘=’, ‘b’→‘β’, ‘C@O’→‘C=O’).")
    if counters["inline_icons"] or counters["glyph_icons"]:
        notes.append(f"Converted {counters['inline_icons'] + counters['glyph_icons']} inline icons "
                     f"(buttons, emoji/symbol glyphs that extracted as blank spaces) into images with text alternatives.")
    if margin_mode:
        notes.append(f"Moved {counters['margin_notes']} margin notes into the reading order next to the step they belong to.")
    if counters["equations"]:
        notes.append(f"Converted {counters['equations']} numbered display equations to MathML (HTML) and tagged formulas with spoken alt text (PDF).")
    if counters["tables"]:
        notes.append(f"Rebuilt {counters['tables']} table{'s' if counters['tables'] != 1 else ''} with real header cells.")
    if counters["decorative_images"]:
        notes.append(f"Marked {counters['decorative_images']} repeated logos/decorations as decorative.")

    title = (doc.metadata or {}).get("title", "").strip()
    first_h = next((b.text for b in blocks if b.kind == "heading"), "")
    if not title or re.search(r"[Œ�]", title) or len(title) < 4:
        title = first_h or source_name
    _d = Document(title=_clean(title), lang=doc_lang, blocks=blocks, source_name=source_name,
                  source_kind="born-digital", notes=notes)
    _d.dispositions = list(DISPOSITIONS)
    _d.composite_figures = list(COMPOSITES)
    _d.form_fields = form_specs
    return _d


# ------------------------------------------------------------------ line -> html
def _attach_numerators(lines, body) -> int:
    """A small fraction in a sentence (k over 2π, as in "dual to k/2π") is stored as two pieces: the numerator
    on a tiny line of its own just above, and the denominator low in the sentence's line. Read by height, the
    numerator lands at the end of the line above and the denominator sticks to the word before it ("to2π").
    The numerator is moved into the sentence, just before its denominator, so the text reads "to k 2π" as
    printed. Changes lines in place; returns how many fractions were joined."""
    joined = 0
    small = lambda sp: sp["text"].strip() and sp["size"] <= 0.86 * body
    for N in list(lines):
        nsp = [sp for sp in N["spans"] if sp["text"].strip()]
        if not nsp or len(_clean(N["text"])) > 6 or not all(small(sp) for sp in nsp):
            continue
        nb = N["bbox"]
        best = None
        for M in lines:
            if M is N or M["bbox"].width <= nb.width * 1.5 or not re.search(r"[A-Za-z]{3,}", M["text"]):
                continue                                # only in a sentence; a display formula keeps its order
            big = [sp for sp in M["spans"] if sp["text"].strip() and "origin" in sp]
            main = max(big, key=lambda sp: (sp["size"], len(sp["text"]))) if big else None
            if main is None or main["size"] < body * 0.95:
                continue
            spans = M["spans"]
            touch = lambda i, j: pymupdf.Rect(spans[i]["bbox"]).x1 >= pymupdf.Rect(spans[j]["bbox"]).x0 - 1.5
            for k, sp in enumerate(spans):
                if not small(sp) or "origin" not in sp or _script_kind(sp, main) != "sub":
                    continue
                # the denominator may be several pieces (2 then π, or d1 + d2): measure the whole small run
                s0, s1 = k, k
                while s0 > 0 and small(spans[s0 - 1]) and touch(s0 - 1, s0):
                    s0 -= 1
                while s1 + 1 < len(spans) and small(spans[s1 + 1]) and touch(s1, s1 + 1):
                    s1 += 1
                r = pymupdf.Rect(spans[s0]["bbox"])
                for j in range(s0 + 1, s1 + 1):
                    r |= pymupdf.Rect(spans[j]["bbox"])
                overlap = min(r.x1, nb.x1) - max(r.x0, nb.x0)
                gap = r.y0 - nb.y1
                if overlap >= 0.5 * min(r.width, nb.width) and -0.35 * body <= gap <= 0.5 * body:
                    best = (M, s0)
                    break
            if best:
                break
        if not best:
            continue
        M, k = best
        num = [dict(sp, frac="num") for sp in N["spans"] if sp["text"].strip()]
        num[0]["frac"] = "num0"                    # first piece of the numerator: a word space before it
        M.setdefault("stream", [(M.get("seq", 0), _clean(M["text"]))])
        M["stream"] += N.get("stream", [(N.get("seq", 0), _clean(N["text"]))])   # for an equation's text
        M["spans"][k] = dict(M["spans"][k], frac="den")
        M["spans"] = M["spans"][:k] + num + M["spans"][k:]
        M["text"] = "".join(sp["text"] for sp in M["spans"])
        lines.remove(N)
        joined += 1
    return joined


def _script_kind(s, main):
    """'sup' / 'sub' / None from a span's size and baseline relative to the line's main text."""
    if main is None or s["size"] > 0.86 * main["size"] or not s["text"].strip():
        return None
    dy = s["origin"][1] - main["origin"][1]
    if dy < -0.18 * main["size"]:
        return "sup"
    if dy > 0.08 * main["size"]:
        return "sub"
    return None


def _blank_png(png: bytes) -> bool:
    """True if nothing is drawn in the middle of the picture (one flat colour; ink only at the very edges is
    the neighbouring character's)."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("L")
        w, h = im.size
        x0, x1 = max(int(w * 0.2), 2), min(int(w * 0.8), w - 2)   # a narrow space: also skip 2 edge columns
        if x1 <= x0:
            return True
        lo, hi = im.crop((x0, 0, x1, h)).getextrema()
        return hi - lo < 24
    except Exception:
        return False


def _icon_glyphs(page):
    """(rect, glyph number) for every character drawn in an emoji or symbol font on the page."""
    out = []
    try:
        for t in page.get_texttrace():
            if ICON_FONTS.search(t.get("font", "")):
                out += [(pymupdf.Rect(c[3]), c[1]) for c in t["chars"]]
    except Exception:
        pass
    return out


def _line_html(L, links, hl_rects):
    big = [s for s in L["spans"] if s["text"].strip() and "origin" in s]
    # (a big operator, ∫ or ∑, is set larger than the formula around it: never the line's main text)
    ops = [s for s in big if PLACED_OBJECTS and re.fullmatch(r"\s*[∫∑∏∮]\s*", s["text"])]
    main = max([s for s in big if s not in ops] or big, key=lambda s: (s["size"], len(s["text"]))) if big else None
    if main is not None and PLACED_OBJECTS:
        # a formula set larger than the words of its line ("F⃗ = ma⃗ is your friend" on a slide): the words,
        # far more of them, are the line's main text, not raised pieces of the formula
        small = [s for s in big if s["size"] <= 0.86 * main["size"]]
        n_small = sum(len(s["text"].strip()) for s in small)
        if n_small >= 3 * sum(len(s["text"].strip()) for s in big if s not in small) \
                and any(re.search(r"[A-Za-z]{4,}", s["text"]) for s in small):
            main = max(small, key=lambda s: (len(s["text"].strip()), s["size"]))
    inline = sorted(L.get("inline", []), key=lambda t: t[0].x0)
    used = set()
    out = []
    for s in L["spans"]:
        r = pymupdf.Rect(s["bbox"])
        # inline images/icons that sit before this span
        for k, icon in enumerate(inline):
            if k not in used and icon[0].x0 <= r.x0 + 1:
                out.append(("icon", icon)); used.add(k)
        if ICON_FONTS.search(s["font"]) and not s["text"].strip():
            for k, icon in enumerate(inline):
                if k not in used and len(icon) == 3 and abs(icon[0].x0 - r.x0) < 1:
                    out.append(("icon", icon)); used.add(k)
            continue
        # (the plain comparisons first: a link that doesn't touch the span can't cover half of it, and a page of
        # references has hundreds of links for every span)
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1
        uri = next((u for lr, u in links if lr.x0 < x1 and lr.x1 > x0 and lr.y0 < y1 and lr.y1 > y0
                    and abs(lr & r) > 0.5 * abs(r)), None)
        mark = any(abs(hr & r) > 0.5 * abs(r) for hr in hl_rects)
        out.append(("span", s, uri, mark))
    for k, icon in enumerate(inline):
        if k not in used:
            out.append(("icon", icon))
    html_parts, text_parts = [], []
    i = 0
    while i < len(out):
        o = out[i]
        if o[0] == "icon":
            icon = o[1]
            key = icon[2] if len(icon) == 3 else hashlib.sha1(icon[1]).hexdigest()[:12]
            html_parts.append(f"\x00ICON:{key}\x00")
            ICON_STORE[key] = icon[1]
            text_parts.append(" ")
            i += 1
            continue
        _, s, uri, mark = o
        if uri:
            group = [s]
            j = i + 1
            while j < len(out) and out[j][0] == "span" and out[j][2] == uri:
                group.append(out[j][1]); j += 1
            inner = "".join(_span_html(g, mark=mark) for g in group)
            html_parts.append(f'<a href="{html.escape(uri)}">{inner}</a>')
            text_parts.append("".join(g["text"] for g in group))
            i = j
            continue
        h1 = _span_html(s, mark=mark)
        k = _script_kind(s, main) if "origin" in s else None
        if s.get("frac"):
            # a stacked fraction joined by _attach_numerators: numerator raised, denominator lowered, each a word
            k = "sub" if s["frac"] == "den" else "sup"
            trail = " " if h1.endswith(" ") else ""
            lead = "" if s["frac"] == "num" else " "
            h1 = f"{lead}<{k}>{h1.strip()}</{k}>{trail if k == 'sub' else ''}"
        elif k:
            trail = " " if h1.endswith(" ") else ""        # the word space after a script run is text
            h1 = f"<{k}>{h1.strip()}</{k}>{trail}"
            prev = out[i - 1] if i else None
            spaced = (prev and prev[0] == "span" and not prev[1]["text"].strip()
                      and prev[1]["size"] <= 0.86 * main["size"])
            # a space typed at script size just before a raised fraction ("notation ds/s") is a real word space
            if html_parts and html_parts[-1].endswith(" ") and not spaced:
                html_parts[-1] = html_parts[-1].rstrip()
        html_parts.append(h1)
        text_parts.append(s["text"])
        i += 1
    h = re.sub(r"\s+", " ", "".join(html_parts)).strip()
    h = h.replace("</strong><strong>", "").replace("</em><em>", "").replace("</mark><mark>", "")
    h = h.replace("</sup><sup>", "").replace("</sub><sub>", "")
    return h, _clean("".join(text_parts))


ICON_STORE: dict = {}
VOCAB: set = set()


def _keep_hyphen(a, b):
    """Line-end hyphen between a and b: a real compound ('self-assembly') or a syllable break ('deter-mined')?"""
    from .audit import _SPELL
    j, h = (a + b).lower(), f"{a}-{b}".lower()
    if h in VOCAB and j not in VOCAB:
        return True                                   # the compound appears unbroken elsewhere
    if j in _SPELL or j in VOCAB:
        return False
    return a.lower() in _SPELL and b.lower() in _SPELL and len(a) > 2 and len(b) > 2


def _merge_continued(blocks):
    """Rejoin paragraphs split by a column or page break (no terminal punctuation, next starts lowercase).
    A display equation between the two parts is part of the sentence, read where it is printed: the parts
    stay apart around it rather than the equation moving after the whole paragraph."""
    out = []
    for b in blocks:
        if getattr(b, "footnote", False):
            # a note cut off at the foot of a page goes on at the top of the next page's notes (no number)
            prev = next((x for x in reversed(out) if getattr(x, "footnote", False)), None)
            if prev is not None and not getattr(b, "note_start", True) and b.page == prev.page + 1:
                prev.text = prev.text.rstrip() + " " + b.text
                prev.html = (prev.html or "").rstrip() + " " + (b.html or "")
                continue
            out.append(b)
            continue
        # footnotes printed between the two halves of a paragraph stay after it: the text joins across them
        prev = next((x for x in reversed(out) if x.kind not in ("figure", "aside")
                     and not getattr(x, "footnote", False) and not getattr(x, "notice", False)), None)
        if (b.kind == "para" and prev is not None and not getattr(b, "notice", False) and prev.kind == "para" and b.text[:1].islower()
                and not re.search(r"[.!?:;]$", prev.text.rstrip())
                and b.page - getattr(prev, "last_page", prev.page) <= 1    # (a paragraph that already ran on a page)
                and not getattr(prev, "allbold", False)):
            prev.last_page = b.page
            m_h = re.search(r"([A-Za-z0-9]+)-$", prev.text)
            m_n = re.match(r"([A-Za-z0-9]+)", b.text)
            if m_h and m_n:
                keep = True if not m_n.group(1)[0].islower() else _keep_hyphen(m_h.group(1), m_n.group(1))
                prev.text = prev.text[:-1] + ("-" if keep else "") + b.text
                prev.html = re.sub(r"-((?:</[a-z]+>)*)\s*$", ("-" if keep else "") + r"\1", prev.html) + (b.html or "")
            else:
                prev.text += " " + b.text
                prev.html = (prev.html or "") + " " + (b.html or "")
            continue
        out.append(b)
    return out


# ------------------------------------------------------------------ tables
def _first_row_is_header(data, rows):
    t = data.get("src")
    if t is not None:
        try:
            r0 = t.rows[0]
            chars = [c for c in t.page.chars if r0.bbox[1] <= c["top"] <= r0.bbox[3]]
            if chars and sum("Bold" in c["fontname"] for c in chars) > 0.6 * len(chars):
                return True
        except Exception:
            pass
    if rows and all(len(c) < 40 for c in rows[0] if c):
        return True
    return False


def _split_at_tabs(span):
    """Split one text run where its glyphs jump by a tab-sized gap (Word tables often store
    'Windy City Bikes<tab>Inv: Bike & Accessories' as a single run)."""
    chars = span.get("chars") or []
    if len(chars) < 2:
        return [span]
    # justified text stretches every word space of a line by the same amount; tab stops leave uneven jumps
    sp = [b["bbox"][0] - a["bbox"][2] for a, b in zip(chars, chars[1:]) if a["c"] == " " and b["c"] != " "]
    justified = len(sp) >= 2 and max(sp) - min(sp) < 0.15 * span["size"]
    parts, cur = [], [chars[0]]
    for a, b in zip(chars, chars[1:]):
        gap = b["bbox"][0] - a["bbox"][2]
        # a tab stop shows up as a jump after the space glyph (ordinary word spaces abut the next glyph)
        if gap > 1.6 * span["size"] or (not justified and a["c"] == " " and b["c"] != " " and gap > 0.3 * span["size"]):
            parts.append(cur); cur = []
        cur.append(b)
    parts.append(cur)
    if len(parts) == 1:
        return [span]
    out = []
    for p in parts:
        if not p:
            continue
        s2 = dict(span)
        s2["tab"] = bool(out)
        s2["chars"] = p
        s2["bbox"] = (p[0]["bbox"][0], span["bbox"][1], p[-1]["bbox"][2], span["bbox"][3])
        s2["origin"] = (p[0]["origin"][0], span["origin"][1]) if "origin" in p[0] else span.get("origin")
        out.append(s2)
    return out or [span]


def _merge_iv(ivs, tol=2):
    ivs = sorted([tuple(v) for v in ivs])
    out = []
    for x0, x1 in ivs:
        if out and x0 <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], x1)
        else:
            out.append([x0, x1])
    return out


def _ov(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def _split_side_by_side(lines, hrules, W):
    """Two tables (or a table and the other column's text) side by side, one in each half of the page: their
    lines share heights, so read together they would mix into one table. When an empty gutter runs down the
    middle and the drawn rules stop at it (none crosses it), each half is read on its own."""
    if not lines or not hrules:
        return [lines]
    lo, hi = int(0.3 * W), int(0.7 * W)
    busy = [False] * (hi - lo + 1)
    for L in lines:
        for x in range(max(lo, int(L["bbox"].x0)), min(hi, int(L["bbox"].x1)) + 1):
            busy[x - lo] = True
    runs, start = [], None
    for k, b in enumerate(busy + [True]):
        if not b and start is None:
            start = k
        elif b and start is not None:
            if k - start >= 6:
                runs.append((lo + start, lo + k))
            start = None
    if not runs:
        return [lines]
    a, b = min(runs, key=lambda r: abs((r[0] + r[1]) / 2 - W / 2))
    mid = (a + b) / 2
    if any(h.x0 < mid - 2 and h.x1 > mid + 2 for h in hrules):
        return [lines]                                   # a rule across the gutter: one table across the page
    left = [L for L in lines if L["bbox"].x1 <= mid]
    right = [L for L in lines if L["bbox"].x0 >= mid]
    return [left, right] if left and right else [lines]


def _bold_row(g):
    sp = [s for L in g["lines"] for s in L["spans"] if s["text"].strip()]
    return bool(sp) and all(s["flags"] & 16 or "bold" in s["font"].lower() for s in sp)


CAPTION_START = re.compile(r"^\s*(table|fig\.?|figure)\s+\d+", re.I)


def _aligned_tables(lines, body, hrules=()):
    """Borderless/booktabs tables: >=3 consecutive rows whose cells fall into shared column intervals
    (works for left-, right- and centre-aligned columns). Header rows above the body may wrap or span
    columns; spans come from the table's own rules (cmidrule) or the nearest group label."""
    def span_cells(L):
        cs = []
        for s in L["spans"]:
            if not s["text"].strip():
                continue
            # words of one phrase stay together; a gap wider than ~1.5 spaces may be a column gap
            # (a row's list number, "10." before "叫", is a cell of its own: set a little wider than "9.", it
            # comes close to the next column)
            num = len(cs) == 1 and re.fullmatch(r"\d{1,3}[.)]", cs[0][1].strip()) is not None \
                and s["bbox"][0] - cs[-1][2] > 0.1 * s["size"] \
                and re.match(r"\s*[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]", s["text"]) is not None
            if cs and not s.get("tab") and not num and s["bbox"][0] - cs[-1][2] < 0.45 * s["size"]:
                sep = " " if s["bbox"][0] - cs[-1][2] > 0.1 * s["size"] and not cs[-1][1].endswith(" ") else ""
                cs[-1][1] += sep + s["text"]; cs[-1][2] = s["bbox"][2]
            else:
                cs.append([s["bbox"][0], s["text"], s["bbox"][2], s["bbox"][1]])
        for c in cs:
            c[1] = c[1].rstrip()
        return cs

    # a speaker's name set as two stacked characters beside the line it speaks ("东" over "尼:", with
    # "艾美，早安。" centred between them): each piece belongs to the line it overlaps most, not a row of its own
    piece = re.compile(r"\s*[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]{1,2}[:：]?\s*")
    pieces = [L for L in lines if piece.fullmatch(L["text"])]
    rows = []
    for L in sorted([L for L in lines if not piece.fullmatch(L["text"])], key=lambda L: (L["bbox"].y0 + L["bbox"].y1) / 2):
        yc = (L["bbox"].y0 + L["bbox"].y1) / 2
        if rows and abs(rows[-1]["yc"] - yc) < 3:
            rows[-1]["lines"].append(L)
        else:
            rows.append({"yc": yc, "lines": [L]})
    stacked = set()
    for L in pieces:
        ov = lambda r: min(L["bbox"].y1, max(M["bbox"].y1 for M in r["lines"])) - max(L["bbox"].y0, min(M["bbox"].y0 for M in r["lines"]))
        best = max(rows, key=ov, default=None)
        if best is not None and ov(best) > 0.3 * L["bbox"].height:
            best["lines"].append(L)
            stacked.add(id(L))
            continue
        yc = (L["bbox"].y0 + L["bbox"].y1) / 2
        near = next((r for r in rows if abs(r["yc"] - yc) < 3), None)
        if near is not None:
            near["lines"].append(L)
        else:
            rows.append({"yc": yc, "lines": [L]})
            rows.sort(key=lambda r: r["yc"])
    for r in rows:
        cells = []
        # (the pieces of one stacked name, top to bottom, and the start of the line under it at the same place,
        # are one cell: "东" + "尼:", or "金" + "妮:")
        for L in sorted(r["lines"], key=lambda L: L["bbox"].y0):
            for c in span_cells(L):
                same = next((d for d in cells if abs(d[0] - c[0]) < 2 and (id(L) in stacked or d[4])), None) \
                    if id(L) in stacked or any(d[4] for d in cells) else None
                if same is not None and len(same[1].strip()) <= 3:
                    same[1] = same[1].strip() + c[1].strip()
                    same[2] = max(same[2], c[2])
                    same[4] = same[4] and id(L) in stacked
                else:
                    cells.append(c + [id(L) in stacked])
        r["cells"] = sorted([c[:4] for c in cells], key=lambda c: c[0])
        r["rect"] = pymupdf.Rect(r["lines"][0]["bbox"])
        for L in r["lines"]:
            r["rect"] |= L["bbox"]
    def prose(r):
        # ("ratio = 16" is a cell of a table, not words of a sentence)
        multi = [c[1].strip() for c in r["cells"] if len(re.findall(r"[^\W\d_]{2,}", c[1])) >= 3]
        if len(multi) == 1 and len(multi[0]) < 30 and not any(re.match(r"\s*[•▪●◦‣⁃■]", c[1])
                                                              for c in r["cells"]) and (len(r["cells"]) >= 4 or len(r["cells"]) == 3 and all(
                len(c[1].strip()) <= 8 for c in r["cells"] if c[1].strip() != multi[0])):
            # one short phrase in a row of short cells ("10. | 叫 | jiào | (v) | to be named", "g | [k] |
            # unaspirated k, as in skill"): a table row, not running text
            return False
        return bool(multi) and sum(1 for t in multi if t[:1].islower()) > 0.3 * len(multi)

    found, i = [], 0
    while i < len(rows):
        if len(rows[i]["cells"]) < 3 or prose(rows[i]) or CAPTION_START.match(rows[i]["cells"][0][1]):
            i += 1; continue
        group = [rows[i]]
        cols = _merge_iv([(c[0], c[2]) for c in rows[i]["cells"]])
        j = i + 1

        def full(r):
            hit = sum(1 for c in r["cells"] if any(_ov(c[0], c[2], a, b) > 0 for a, b in cols))
            return len(r["cells"]) >= 2 and hit >= min(3, len(r["cells"]))

        def wrapped(r, above):
            # the second line of cells that wrap ("bank)" under "1D conv (filter"): set tight under the row above,
            # every piece inside a column
            # (each piece within one column: a line of running text crosses the columns)
            return len(r["cells"]) <= 2 and r["rect"].y0 - above["rect"].y1 < body * 0.6 and \
                all(sum(1 for a, b in cols if _ov(c[0], c[2], a, b) > 0) == 1 for c in r["cells"])
        since_rule = 1

        def rule_between(a, b):
            gx0 = min(c[0] for c in a["cells"]) if a["cells"] else a["rect"].x0
            w = max(x1 for _, x1 in cols) - min(x0 for x0, _ in cols)
            return any(a["rect"].y1 - 2 <= h.y0 <= b["rect"].y0 + 2 and h.width >= 0.6 * w and h.x0 < gx0 + w
                       for h in hrules)
        while j < len(rows):
            r = rows[j]
            gap = r["rect"].y0 - group[-1]["rect"].y1
            if gap >= body * 1.5:
                # a wider gap before full rows still inside the table's rules ("No. of states", "T", "N x T" under
                # the estimates): the table's bottom rule is still to come
                w = max(x1 for _, x1 in cols) - min(x0 for x0, _ in cols)
                # (also the gap under the header's underline, when the bottom rule is still below)
                inside = gap < body * 3.5 and full(r) and any(
                    h.y0 > r["rect"].y1 and h.width >= 0.6 * w and h.x0 < r["rect"].x1 and h.x1 > r["rect"].x0
                    for h in hrules)
                if not inside:
                    break
            if rule_between(group[-1], r):
                # a rule across the table after several rows is its bottom rule (a footnote follows), not the
                # header's underline
                if since_rule >= 4:
                    break
                since_rule = 0
            if prose(r) and not wrapped(r, rows[j - 1]):
                break
            if full(r):
                group.append(r)
                since_rule += 1
                cols = _merge_iv(cols + [(c[0], c[2]) for c in r["cells"]])
                j += 1
                continue
            # wrapped lines join only when a full row of the table follows them
            k = j
            while k < len(rows) and wrapped(rows[k], rows[k - 1]):
                k += 1
            last = rows[k - 1]["rect"] if k > j else None
            ends = last is not None and any(last.y1 - 2 <= h.y0 <= last.y1 + body * 1.5 and h.x0 < last.x1 and h.x1 > last.x0
                                            for h in hrules)     # the table's bottom rule right under them
            if k > j and (ends or k < len(rows) and rows[k]["rect"].y0 - rows[k - 1]["rect"].y1 < body * 1.5
                          and not prose(rows[k]) and full(rows[k])):
                group += rows[j:k]
                j = k
                continue
            break
        cols = _columns_by_coverage(group) or cols
        if len(group) < 3 or len(cols) < 3:
            i += 1; continue
        lens = [len(c[1].strip()) for g in group for c in g["cells"]]
        if sum(lens) / len(lens) > 30 or sum(1 for x in lens if x > 60) > 0.2 * len(lens) or max(lens) > 90:
            i += 1; continue                             # long running text in columns, not a data table
        # leading text-only rows of a numeric table are header rows
        numf = lambda g: sum(1 for c in g["cells"] if re.search(r"\d", c[1]) and re.fullmatch(r"[\d.,\u2013\u2212\-+\u00d7%()\s]+", c[1].strip())) / max(1, len(g["cells"]))
        inner = []
        span = cols[-1][1] - cols[0][0]
        # a rule across most of the table (the header's underline; not the short rule under a column group)
        ruled = lambda a, b: any(a["rect"].y1 - 2 <= h.y0 <= b["rect"].y0 + 2 and h.x0 < b["rect"].x1 and h.x1 > b["rect"].x0
                                 and h.width >= 0.6 * span for h in hrules)
        while len(group) > 2 and numf(group[0]) < 0.3 and any(numf(g) >= 0.5 for g in group[1:]) \
                and not (inner and ruled(inner[-1], group[0])):   # the header ends at its underline
            inner.append(group.pop(0))
        ncol = len(cols)

        def col_of(c):
            return max(range(ncol), key=lambda k: _ov(c[0], c[2], *cols[k]) or -abs((c[0] + c[2]) / 2 - sum(cols[k]) / 2))
        body_rows, ext = [], [[1e9, -1e9] for _ in range(ncol)]
        for g in group:
            row = [""] * ncol
            for c in g["cells"]:
                k = col_of(c)
                row[k] = (row[k] + " " + c[1]).strip()
                ext[k] = [min(ext[k][0], c[0]), max(ext[k][1], c[2])]
            body_rows.append(row)
        # a header label centred over a column of left-aligned text ("Method" over long method names) can
        # look like a column of its own: one cell, inside the span of the column beside it -> that column
        for k in range(ncol - 1, 0, -1):
            filled = [ri for ri, r in enumerate(body_rows) if r[k]]
            if len(filled) <= 1 and len(body_rows) >= 3 and not (filled and body_rows[filled[0]][k - 1]) and \
                    ext[k - 1][0] <= (cols[k][0] + cols[k][1]) / 2 <= ext[k - 1][1]:
                if filled:
                    body_rows[filled[0]][k - 1] = body_rows[filled[0]][k]
                for r in body_rows:
                    del r[k]
                cols[k - 1] = [cols[k - 1][0], max(cols[k - 1][1], cols[k][1])]
                del cols[k]
                del ext[k]
                ncol -= 1
        # continuation lines: a row with only 1-2 cells directly under a full row continues its cells
        merged_rows = []
        for g, row in zip(group, body_rows):
            filled = sum(1 for c in row if c)
            # (a first-column label that wraps, "DAM channel / attention", only when set as tight as wrapped lines)
            gap = g["rect"].y0 - merged_rows[-1][1].y1 if merged_rows else 0
            # (a bold line under plain ones is a section head inside the table, "Structure", not a continuation)
            # (up to half the columns: "attention | ratio = 16 | 1024]" finishes three cells of the row above)
            if merged_rows and filled <= max(2, ncol // 2 - 1) and filled < ncol - 1 and gap < body * 0.6 and \
                    (not row[0] or gap < body * 0.4) and not (_bold_row(g) and not _bold_row(merged_rows[-1][2])) and \
                    not any(merged_rows[-1][1].y1 - 2 <= h.y0 <= g["rect"].y0 + 2 and h.x0 < g["rect"].x1 and h.x1 > g["rect"].x0
                            for h in hrules):                # never across a drawn rule (the header's underline)
                prev = merged_rows[-1][0]
                for k in range(ncol):
                    if row[k]:
                        prev[k] = (prev[k] + " " + row[k]).strip()
                merged_rows[-1] = (prev, merged_rows[-1][1] | g["rect"], merged_rows[-1][2])
            else:
                merged_rows.append((row, pymupdf.Rect(g["rect"]), g))
        # a column of speakers' names ("金妮:", "欧文:"): a name set in two lines ("欧" | "文:") makes two rows,
        # each with a part of every line beside it; the row whose name has no colon yet goes on in the next row
        named = [k for k in range(ncol) if sum(1 for r, _, _ in merged_rows if r[k].endswith((":", "："))) >= 0.5 * len(merged_rows)
                 and all(len(r[k]) <= 8 for r, _, _ in merged_rows)]
        if named and len(merged_rows) >= 3:
            out, k = [], 0
            while k < len(merged_rows):
                row, rr, g = merged_rows[k]
                nxt = merged_rows[k + 1] if k + 1 < len(merged_rows) else None
                if nxt and all(row[c] and not row[c].endswith((":", "：")) and nxt[0][c].endswith((":", "："))
                               for c in named) and nxt[1].y0 - rr.y1 < body * 0.6:
                    cjk = r"[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af\uff01-\uff60\u3000-\u303f]"
                    row = [a + ("" if re.search(cjk + "$", a) and re.match(cjk, b) else " ") + b if a and b else a or b
                           for a, b in zip(row, nxt[0])]
                    out.append((row, rr | nxt[1], g))
                    k += 2
                    continue
                out.append((row, rr, g))
                k += 1
            merged_rows = out
        body_rows = [r for r, _, _ in merged_rows]
        refnums = sum(1 for r in body_rows for c in r if re.fullmatch(r"\[\d+\]", c))
        cells_all = [c for r in body_rows for c in r if c]
        nums = sum(1 for c in cells_all if re.fullmatch(r"[\d.,\u2013\u2212\-+%()\s]+", c))
        # cited references in a results table ("[22] | Deep learning | 90.76 ...") are not a reference list
        reflist = refnums >= 2 and nums < 0.3 * len(cells_all)
        # a column of numbers or counts in most rows makes it a table even when another column holds long
        # quoted responses ("Example responses" beside their counts)
        numcol = any(sum(1 for r in body_rows if re.fullmatch(r"[\d.,%()\-\u2212\s]+", r[k] or "x")) >= 0.6 * len(body_rows)
                     for k in range(ncol))
        # bullets down the first column: a bulleted list whose items wrap, not a table (a dash is an empty cell)
        bulleted = sum(1 for r in body_rows if re.fullmatch(r"[•◦▪‣●■](\s*[•◦▪‣●■])*", (r[0] or "").strip())) >= 0.5 * len(body_rows)
        if len(body_rows) < 3 or reflist or bulleted or max(len(c) for r in body_rows for c in r) > (600 if numcol else 150):
            i += 1; continue                             # two-column reference list / wrapped prose, not a table
        rect = pymupdf.Rect(group[0]["rect"])
        for g in group:
            rect |= g["rect"]
        for g in inner:
            rect |= g["rect"]
        # header rows above
        hrows, top = [], rect.y0
        for r in reversed(rows[max(0, i - 6):i]):
            if not (-body * 1.6 <= top - r["rect"].y1 < body * 1.6):
                break
            c0 = r["cells"]
            # (a line set larger than the text is the section heading above the table, "5 Station Readings")
            # (one or two pieces, a number and a title, starting left of the table; a scan's column heads can
            # read large too)
            # (or one bold line a little larger, flush with the table's first column: "Dialogue 2")
            if len(c0) == 1 and len(c0[0][1].strip()) < 60 and abs(c0[0][0] - cols[0][0]) < 3 and _bold_row(r) \
                    and top - r["rect"].y1 > body * 0.5 and max(
                    (s_["size"] for L in r["lines"] for s_ in L["spans"] if s_["text"].strip()), default=0) > body * 1.08:
                break
            if len(c0) <= 2 and c0[0][0] < cols[0][0] - 3 and max((s_["size"] for L in r["lines"] for s_ in L["spans"] if s_["text"].strip()),
                                    default=0) > body * 1.15:
                break
            # (a one-piece line that starts left of the table's first column is its caption, set flush left)
            if (len(c0) == 1 and (c0[0][2] - c0[0][0]) > 0.5 * rect.width) or re.match(r"^\s*table\s+\d+", c0[0][1], re.I) \
                    or (prose(r) and not all(sum(1 for a, b in cols if _ov(c[0], c[2], a, b) > 0) == 1 for c in c0)) \
                    or (len(c0) == 1 and c0[0][0] < cols[0][0] - 3 and c0[0][2] > cols[1][0]):
                break
            hrows.insert(0, r)
            rect |= r["rect"]
            top = r["rect"].y0
        # rows between the header's underline and the first full row ("Personnel", a group label) are body rows
        cut = next((k for k in range(len(hrows) - 1, 0, -1) if ruled(hrows[k - 1], hrows[k])), None)
        if cut is not None and not inner:
            lead = []
            for g in hrows[cut:]:
                row = [""] * ncol
                for c in g["cells"]:
                    k = col_of(c)
                    row[k] = (row[k] + " " + c[1]).strip()
                lead.append(row)
            body_rows = lead + body_rows
            hrows = hrows[:cut]
        hrows = hrows + inner
        merged_h = []
        for r in hrows:
            if merged_h and r["rect"].y0 < merged_h[-1]["rect"].y1 - 1:
                m = merged_h[-1]
                merged_h[-1] = {"yc": m["yc"], "lines": m["lines"] + r["lines"],
                                "cells": sorted(m["cells"] + r["cells"], key=lambda c: c[0]), "rect": m["rect"] | r["rect"]}
            else:
                merged_h.append(r)
        hrows = merged_h
        if _math_display(body_rows + [[c[1] for c in r["cells"]] for r in hrows]):
            i = j; continue                              # equations or a matrix set out in columns, not a table
        hspans = _header_spans(hrows, cols, hrules) if hrows else None
        found.append((rect, body_rows, hspans))
        i = j
    return found


DEFINED = re.compile(r"=\s*[\u2212\-]?\d")


def _definition_tables(lines, body):
    """Two-column tables of symbols and their meanings ("parameter | meaning", then "a1 = 0.4 | expenditure
    share of good 1"): a header of two short words set apart, then at least three rows whose left cell
    defines a value and whose right cell, starting under the second header word, explains it."""
    ls = sorted(lines, key=lambda L: (L["bbox"].y0, L["bbox"].x0))
    found, i = [], 0
    while i < len(ls) - 1:
        h0, h1 = ls[i], ls[i + 1]
        words = [h0["text"].strip(), h1["text"].strip()]
        if not (abs(h0["bbox"].y0 - h1["bbox"].y0) < 2 and h1["bbox"].x0 - h0["bbox"].x1 > 0.6 * body
                and all(re.fullmatch(r"[A-Za-z][A-Za-z-]{1,15}", w) for w in words)):
            i += 1; continue
        x0, x1 = h0["bbox"].x0, h1["bbox"].x0
        rect = h0["bbox"] | h1["bbox"]
        left, right, j = [], [], i + 2
        while j < len(ls):
            L = ls[j]; bb = L["bbox"]
            if bb.y0 - rect.y1 > 1.5 * body or bb.x0 < x0 - 4:
                break                                    # a gap, or a line set further left: the table has ended
            (left if bb.x0 < x1 - 4 else right).append(L)
            rect |= bb
            j += 1
        # each defining line ("= 0.4436") starts a row; the lines just above it (raised pieces) belong to it
        body_rows, pend = [], []
        for L in left:
            pend.append(L)
            if DEFINED.search(L["text"]):
                body_rows.append({"l": pend, "r": [], "y": (pend[0]["bbox"].y0 + L["bbox"].y1) / 2,
                                  "top": pend[0]["bbox"].y0})
                pend = []
        if len(body_rows) < 3 or pend or (right and abs(min(L["bbox"].x0 for L in right) - x1) > 6):
            i += 1; continue
        k = 0
        for L in right:                                  # a meaning goes with the row it starts beside
            yc = (L["bbox"].y0 + L["bbox"].y1) / 2
            if L["bbox"].x0 < x1 + 6 or not body_rows[k]["r"]:
                k = max([n for n, r in enumerate(body_rows) if r["top"] - 2 <= yc] or [0])
            body_rows[k]["r"].append(L)                  # (a lowered piece further right stays with its line)
        if any(not r["r"] for r in body_rows):
            i += 1; continue
        txt = lambda Ls: " ".join(L["text"].strip() for L in Ls)
        found.append((rect, [words] + [[txt(r["l"]), txt(sorted(r["r"], key=lambda L: (L["bbox"].y0, L["bbox"].x0)))]
                                       for r in body_rows], None))
        i = j
    return found


EQ_NUMBER = re.compile(r"\((?:[A-Z]\.?)?\d{1,3}(?:\.\d{1,3})?[a-z]?\)")
BRACKET_PIECES = set(chr(c) for c in range(0x239B, 0x23B4))


def _math_display(rows):
    """Rows laid out in columns that are display math, not a table: equation numbers ("(B12)", "(103)") as
    cells, drawn bracket pieces of a matrix, or cells that are only an equals sign ("B =", "=")."""
    cells = [c.strip() for r in rows for c in r if c and c.strip()]
    if not cells:
        return False
    # (an equation number ends a row that holds an equation; "(1)" over a column of a results table does not)
    eqnum = 0
    for r in rows:
        filled = [c.strip() for c in r if c and c.strip()]
        if len(filled) >= 2 and EQ_NUMBER.fullmatch(filled[-1]) and any("=" in c for c in filled[:-1]):
            eqnum += 1
    pieces = sum(1 for c in cells if any(ch in BRACKET_PIECES for ch in c))
    equals = sum(1 for c in cells if re.fullmatch(r"\S{0,6}\s*=|=", c))
    # a matrix: most entries are bare 0, 1 or -1 (a data table's numbers are counts, values, and decimals)
    unit = sum(1 for c in cells if re.fullmatch(r"[\u2212\-]?[01]", c))
    return eqnum >= 1 or pieces >= 1 or equals >= 1 or (len(cells) >= 9 and unit >= 0.5 * len(cells))


def _columns_by_coverage(group):
    """Column boundaries where most rows have no text (tolerates a few cells that run into the next column)."""
    xs = [(c[0], c[2]) for g in group for c in g["cells"]]
    if not xs:
        return None
    x0, x1 = int(min(a for a, _ in xs)), int(max(b for _, b in xs)) + 1
    n = len(group)
    cov = [0] * (x1 - x0 + 1)
    for g in group:
        seen = set()
        for a, b, in [(c[0], c[2]) for c in g["cells"]]:
            for x in range(int(a), int(b) + 1):
                seen.add(x)
        for x in seen:
            cov[x - x0] += 1
    cols, start, gap = [], None, 0
    for i, c in enumerate(cov):
        busy = c > 0.25 * n
        if busy:
            if start is None:
                start = i
            gap = 0
            end = i
        elif start is not None:
            gap += 1
            if gap >= 3:
                cols.append([start + x0, end + x0]); start = None; gap = 0
    if start is not None:
        cols.append([start + x0, end + x0])
    return cols if len(cols) >= 3 else None


def _header_spans(hrows, cols, hrules=()):
    """Header rows -> [[(text, first_col, colspan), ...], ...], wrapped rows merged."""
    ncol = len(cols)
    centers = [(a + b) / 2 for a, b in cols]
    out, inside = [], set()                              # (header row, column) of labels inside one column
    for ri, r in enumerate(hrows):
        cells = r["cells"]
        row = []
        lower_has_more = any(len(h["cells"]) > len(cells) for h in hrows[ri + 1:]) or len(cells) < ncol - 1
        for ci, (x0, txt, x1, *_y) in enumerate(cells):
            cov = [k for k in range(ncol) if _ov(x0, x1, *cols[k]) > 0.3 * (cols[k][1] - cols[k][0])
                   or x0 <= centers[k] <= x1]
            # a rule drawn just under the label marks exactly the grouped columns
            rule = next((h for h in hrules if 0 <= h.y0 - r["rect"].y1 < 6 and h.x0 - 2 <= (x0 + x1) / 2 <= h.x1 + 2
                         and h.width < 0.9 * (cols[-1][1] - cols[0][0])), None)
            if rule is not None:
                cov = [k for k in range(ncol) if rule.x0 - 3 <= centers[k] <= rule.x1 + 3] or cov
            elif lower_has_more and len(cells) > 1 and (
                    (len(cov) == 1 and not any(_ov(x0, x1, *cols[k]) > 0 for k in range(ncol) if k != cov[0]))
                    or any(abs((x0 + x1) / 2 - (o[0] + o[2]) / 2) < 0.25 * max(x1 - x0, o[2] - o[0])
                           or abs(x0 - o[0]) < 2 for o in (hrows[ri + 1]["cells"] if ri + 1 < len(hrows) else []))):
                # (stacked straight over a label of the next line: "Accuracy" over "(%)")
                cov = [min(range(ncol), key=lambda k: abs(centers[k] - (x0 + x1) / 2))] if len(cov) != 1 else cov
                inside.add((ri, cov[0]))
            elif lower_has_more and len(cells) > 1:
                # (a label sitting inside one column is the top line of that column's own header, "Accuracy"
                # over "(%)", not a label for a group of columns)
                # group label: take the columns nearer to it than to its neighbouring labels
                mids = [(c[0] + c[2]) / 2 for c in cells]
                me = mids[ci]
                lo = (mids[ci - 1] + me) / 2 if ci > 0 else x0 - (cols[0][1] - cols[0][0])
                hi = (mids[ci + 1] + me) / 2 if ci + 1 < len(cells) else 1e9
                cov = [k for k in range(ncol) if lo <= centers[k] < hi and centers[k] >= x0 - 0.6 * (cols[k][1] - cols[k][0])] or cov
            if not cov:
                cov = [min(range(ncol), key=lambda k: abs(centers[k] - (x0 + x1) / 2))]
            words = txt.split()
            y = cells[ci][3] if len(cells[ci]) > 3 else 0
            stacked = any(o is not cells[ci] and len(o) > 3 and o[3] < y - 2 and
                          (len(cov) > 1 and _ov(o[0], o[2], *cols[cov[1]]) > 0) for o in cells)
            if len(words) == 2 and len(cov) == 2 and rule is None and (len(hrows) > 1 or stacked):
                row.append([words[0], cov[0], 1, y]); row.append([words[1], cov[1], 1, y])
                continue
            row.append([txt.strip(), cov[0], cov[-1] - cov[0] + 1, y])
        # several labels landing in the same column of one row (stacked header text) read top to bottom
        byk = {}
        for t, k, sp, y in sorted(row, key=lambda v: (v[1], v[3])):
            if k in byk and sp == 1 and byk[k][2] == 1:
                byk[k][0] = byk[k][0] + " " + t
            elif k not in byk:
                byk[k] = [t, k, sp]
            elif sp > 1 and byk[k][2] == 1 and k - 1 in byk:
                # a two-word label ("Historical Norm:") split over two columns ran into a group label ("20 Year MA"):
                # the word goes back to its first half, the group label keeps its columns
                byk[k - 1][0] = byk[k - 1][0] + " " + byk[k][0]
                byk[k] = [t, k, sp]
            else:
                byk[k][0] = byk[k][0] + " " + t          # never lose a label: it joins the one already there
        row = sorted(byk.values(), key=lambda v: v[1])
        out.append(row)
    # group-label rows: a label reaches to where the next label starts
    for ri, row in enumerate(out):
        if len(row) < ncol and len(row) > 1:
            for a, b2 in zip(row, row[1:]):
                if a[1] + a[2] < b2[1] and (ri, a[1]) not in inside:
                    a[2] = b2[1] - a[1]
    merged = []
    for row in out:
        sig = [(k, sp) for _, k, sp in row]
        if merged:
            prev = merged[-1]
            psig = [(k, sp) for _, k, sp in prev]
            if sig == psig or set(sig) <= set(psig) or (all(sp == 1 for _, _, sp in row) and all(sp == 1 for _, _, sp in prev)):
                byk = {k: list(v) for v in prev for k in [v[1]]}
                for t, k, sp in row:
                    if k in byk:
                        byk[k][0] = (byk[k][0] + " " + t).strip()
                    else:
                        byk[k] = [t, k, sp]
                merged[-1] = sorted(byk.values(), key=lambda v: v[1])
                continue
        merged.append(row)
    return [[tuple(c) for c in row] for row in merged]


# ------------------------------------------------------------------ structure passes
def _place_asides(blocks, pageno, ordered, margin_items):
    """Move this page's margin notes right after the main block that starts closest above them."""
    page_idx = [k for k, b in enumerate(blocks) if b.page == pageno]
    if not page_idx:
        return
    asides = [blocks[k] for k in page_idx if blocks[k].kind == "aside"]
    seq = [blocks[k] for k in page_idx if blocks[k].kind != "aside"]
    for a in sorted(asides, key=lambda a: a.y):
        idx = 0
        for k, b in enumerate(seq):
            if b.kind != "aside" and getattr(b, "y", 0) <= a.y + 4:
                idx = k + 1
            elif b.kind == "aside" and b.y <= a.y:
                idx = k + 1
        seq.insert(idx, a)
    first = page_idx[0]
    rest = [b for k, b in enumerate(blocks) if k not in set(page_idx)]
    blocks[:] = rest[:first] + seq + rest[first:]


_OPEN_ENDS = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "but", "with", "by", "from", "as", "at",
              "that", "have", "has", "had", "is", "are", "was", "were", "be", "off", "its", "their", "his", "her"}
_MAP_LABEL = re.compile(r"(?:[A-Z]+ )*(?:OCEAN|SEA|GULF|BAY|RIVER|LAKE|MOUNTAINS|DESERT|STRAIT)(?: [A-Z]+)*|"
                        r"ATLANTIC|PACIFIC|INDIAN|ARCTIC|MEDITERRANEAN")


def _never_heading(t: str) -> bool:
    """Text that is never a heading, whatever its type: a line that carries on a sentence (starts in lower
    case or with a comma), a list item ("•Hohokam"), a line of a quotation (opens or closes with quote marks),
    a piece of an equation (opens with "=", "+", or "∫") or an equation, or a scrap of a word set letter by letter or along a curve ("NIT", "A,AN", ", AFR")."""
    t = t.strip()
    if not t or t[0].islower() or t[0] in ",;:.)]}•▪◦‣–-" or t[0] in "“\"‘'" or t.endswith(("”", "\"", ".’", "’”")):
        return True
    # a piece of an equation ("= đq", "+ ∫", "∫"): opens with a sign of relation or operation
    if t[0] in "=+−×÷±∓<>≤≥≈≠∫∬∮∑∏∂√":
        return True
    # an equation set large on a slide ("F⃗ = ma⃗", "ΔU = ΔPE = ...", "F⃗⋅ds⃗"): a vector arrow or a dot of a
    # product, or "=" beside math signs
    if "\u20d7" in t or "\u22c5" in t or ("=" in t and any(c in "Δ∫−∑√⋅" for c in t)):
        return True
    words = t.split()
    # letters spread out or set along a curve, read in pieces ("U T U T NI", "TL IG O O")
    if len(words) >= 2 and all(len(re.sub(r"[^A-Za-zÀ-ÿ]", "", w)) <= 2 for w in words) \
            and re.sub(r"[^A-Za-zÀ-ÿ]", "", t).isupper():
        return True
    # a line cut off mid-sentence: a title never ends on "the", "of", "and", or "have"
    if len(words) >= 2 and words[-1] in _OPEN_ENDS:
        return True
    # a run-in heading with its paragraph ("TRADING NETWORKS Trade was one of the biggest ..."): the paragraph
    if re.match(r"^(?:[A-Z][A-Z’'\-]{2,}\s+)+[A-Z][a-z]", t) and len(re.findall(r"(?<!\S)[a-z][a-z’'\-]*", t)) >= 2:
        return True
    letters = re.sub(r"[^A-Za-zÀ-ÿ]", "", t)
    return len(letters) <= 3 and not re.search(r"[\d=]", t) and not re.fullmatch(r"[IVXLC]+\.?", t) \
        and (letters.isupper() or re.search(r"[,;]", t) is not None)


def _join_stacked_titles(blocks):
    """A bold title printed on two stacked lines ("Tax and" over "Credits") is one title: the first line ends on
    a word like "and" or "the", and the line just under it starts a new word in capitals, in the same type."""
    out, gone = [], set()
    paras = [b for b in blocks if b.kind == "para" and getattr(b, "rect", None) is not None and b.text]
    for b in blocks:
        if id(b) in gone:
            continue
        w = (b.text or "").split()
        if b.kind == "para" and getattr(b, "allbold", False) and getattr(b, "rect", None) is not None \
                and 2 <= len(w) <= 6 and w[-1] in _OPEN_ENDS:
            r, h = b.rect, max(b.rect.height, 4)
            nxt = [o for o in paras if o is not b and id(o) not in gone and o.page == b.page
                   and getattr(o, "allbold", False) and abs(getattr(o, "level_size", 0) - getattr(b, "level_size", 0)) < 0.5
                   and -2 <= o.rect.y0 - r.y1 < 0.6 * h and abs(o.rect.x0 - r.x0) < 4
                   and o.text.strip()[:1].isupper() and len(o.text.split()) <= 6]
            if nxt:
                o = nxt[0]
                b.text = b.text.rstrip() + " " + o.text.strip()
                b.html = (b.html or "").rstrip() + " " + (o.html or "")
                b.rect = pymupdf.Rect(b.rect) | o.rect
                b.nlines = getattr(b, "nlines", 1) + getattr(o, "nlines", 1)
                gone.add(id(o))
        elif b.kind in ("para", "heading") and getattr(b, "form_page", False) and getattr(b, "allbold", False) \
                and getattr(b, "rect", None) is not None and b.rect.x0 < 60 and len(w) <= 3:
            # a form's margin title set over two or three short lines ("Paid" / "Preparer" / "Use Only")
            while True:
                r = b.rect
                nxt = [o for o in blocks if o is not b and id(o) not in gone and o.kind in ("para", "heading")
                       and o.page == b.page and getattr(o, "allbold", False) and getattr(o, "rect", None) is not None
                       and abs(getattr(o, "level_size", 0) - getattr(b, "level_size", 0)) < 0.5
                       and -3 <= o.rect.y0 - r.y1 <= 0.5 and abs(o.rect.x0 - r.x0) < 3
                       and o.text.strip()[:1].isupper() and len(o.text.split()) <= 3]
                if not nxt:
                    break
                o = nxt[0]
                b.text = b.text.rstrip() + " " + o.text.strip()
                b.html = (b.html or "").rstrip() + " " + (o.html or "")
                b.rect = pymupdf.Rect(b.rect) | o.rect
                b.nlines = getattr(b, "nlines", 1) + getattr(o, "nlines", 1)
                gone.add(id(o))
        out.append(b)
    return [b for b in out if id(b) not in gone]


def _line_of_paragraph(b, others) -> bool:
    """A one-line piece that is really a line of a paragraph or list item set line by line in a box: the line
    just under it, in the same column, carries on its sentence (starts in lower case), or the line just above it
    is a list item ("•Columbian" over "Exchange")."""
    r = b.rect
    h = max(r.height, 4)
    for o in others:
        q = o.rect
        if o is b or min(q.x1, r.x1) - max(q.x0, r.x0) < 0.3 * min(q.width, r.width):
            continue
        if -2 <= q.y0 - r.y1 < 0.6 * h and abs(q.x0 - r.x0) < 4 and o.text.strip()[:1].islower() \
                and not r.y1 - r.y0 > 2 * h:
            return True
        if -2 <= r.y0 - q.y1 < 0.6 * h and (o.kind == "listitem" or o.text.strip().startswith(("•", "\u2022"))) \
                and len(b.text.split()) <= 3:
            return True
    return False


def _inside(a, r, tol=2):
    return a.x0 >= r.x0 - tol and a.y0 >= r.y0 - tol and a.x1 <= r.x1 + tol and a.y1 <= r.y1 + tol


_AFFILIATION = re.compile(r"\b(Universit\w*|Univ\.|College|Coll[eè]ge|Institut\w*|Department|D[ée]partement|Faculty|"
                          r"Facult\w*|School of|Laborato\w*|Academy|Acad[ée]mie)\b", re.I)


def _byline(blocks, n, first_page):
    """An article's byline on its first page: an author's institution under the title ("University of
    Craiova"), and the author's name just above it ("Ionel BUŞE"). Neither is a heading."""
    b = blocks[n]
    if b.page != first_page:
        return False
    is_aff = lambda x: x is not None and x.kind in ("para", "heading") and x.page == first_page and x.text \
        and _AFFILIATION.search(x.text) is not None and len(x.text.split()) <= 10 and getattr(x, "nlines", 1) <= 2 \
        and not x.text.rstrip().endswith((".", ":"))
    if is_aff(b):
        return True
    nxt = blocks[n + 1] if n + 1 < len(blocks) else None
    return is_aff(nxt) and 1 <= len((b.text or "").split()) <= 5 and getattr(b, "nlines", 1) == 1 \
        and not re.search(r"\d", b.text or "")


def _under_title(blocks, n, first_page, body):
    """A line of a title block under the document's title (LaTeX's \\maketitle: the author or subtitle, then the
    date), set centred under it in plain type a little larger than the text: not a heading."""
    b = blocks[n]
    r = getattr(b, "rect", None)
    if b.page != first_page or r is None or getattr(b, "allbold", False) or getattr(b, "nlines", 1) > 2 \
            or len((b.text or "").split()) > 12 or (b.text or "").rstrip().endswith((".", ":")):
        return False
    k = n - 1
    while k >= 0 and blocks[k].kind in ("para", "heading") and blocks[k].page == first_page:
        t = blocks[k]
        tr = getattr(t, "rect", None)
        if tr is None or abs((tr.x0 + tr.x1) / 2 - (r.x0 + r.x1) / 2) > 4 or r.y0 - tr.y1 > 4 * body:
            return False
        if getattr(t, "level_size", body) >= 1.3 * getattr(b, "level_size", body):
            # the title: the first text of the page, above everything between
            return all(x.kind not in ("para", "heading", "listitem") or x.page != first_page for x in blocks[:k])
        r = tr
        k -= 1
    return False


def _classify_headings(blocks, body, mastheads=()):
    cands = []
    # a column label of a numbered series ("Dependent 4" after "Dependent 1  Dependent 2  Dependent 3"): the others
    # are in the page's text, so this one is a label like them, not a heading
    series = {}
    for b in blocks:
        txt = (b.text or "") + " " + re.sub(r"<[^>]+>", " ", getattr(b, "html", "") or "") + " " + \
            " ".join(str(c) for row in (getattr(b, "rows", None) or []) for c in (row or []))
        for m in re.finditer(r"\b([A-Z][a-z]+) (\d{1,2})\b", txt):
            series.setdefault((b.page, m.group(1)), set()).add(m.group(2))
    figs = {}
    for b in blocks:
        if b.kind == "figure" and getattr(b, "rect", None) is not None:
            figs.setdefault(b.page, []).append(b.rect)
    blocks = _join_stacked_titles(blocks)
    lines_on = {}
    for b in blocks:
        if b.kind in ("para", "listitem") and getattr(b, "rect", None) is not None and b.text:
            lines_on.setdefault(b.page, []).append(b)
    first_page = min((b.page for b in blocks if b.text), default=1)
    for n, b in enumerate(blocks):
        if b.kind != "para" or "\ue000" in (b.html or ""):      # a form label with its box is not a heading
            continue
        if b.page == first_page and mastheads and re.sub(r"[\W\d_]+", "", (b.text or "").lower()) in mastheads:
            continue                                     # the journal's name in the first page's masthead
        if _byline(blocks, n, first_page) or _under_title(blocks, n, first_page, body):
            continue
        m = re.fullmatch(r"\s*([A-Z][a-z]+) (\d{1,2})\s*", b.text or "")
        if m and getattr(b, "form_page", False) and len(series.get((b.page, m.group(1)), ())) >= 3:
            continue
        if getattr(b, "form_page", False) and re.fullmatch(r"\s*\d{1,3}[a-z]?\s*", b.text or ""):
            continue                                     # a form's line number ("12f") is not a heading
        if re.search(r"=\s*$", b.text or "") or not re.search(r"[^\W\d_]{2,}", b.text or "") and \
                not re.fullmatch(r"\s*\d{3,4}\s*[\u2013\u2014-]\s*\d{2,4}\s*", b.text or ""):
            continue                                     # a piece of an equation ("A =", "Y 0") is not a heading
        size = getattr(b, "level_size", body)
        t = b.text
        if len(t) > 110 or len(t) < 2 or t.endswith((".", ",", ";")) and size < body + 2:
            continue
        # (small text inside a picture, such as a map's labels, is not a heading; a title at the top of a
        # box or chart drawn as a picture is)
        boxed_title = getattr(b, "allbold", False) and getattr(b, "nlines", 1) == 1 and len(t.split()) >= 2 \
            and size >= 0.9 * body and t.upper() == t      # a bold capitals title of a feature box drawn as a picture
        on_fig = getattr(b, "rect", None) is not None and any(_inside(b.rect, r) for r in figs.get(b.page, ()))
        if on_fig and (_MAP_LABEL.fullmatch(t.strip()) or t.upper() == t and "," in t):
            continue                                     # a map's label ("ATLANTIC OCEAN", "ICA, AND ASIA")
        if getattr(b, "level_size", body) < body + 1.4 and getattr(b, "rect", None) is not None \
                and _line_of_paragraph(b, lines_on.get(b.page, ())):
            continue
        if _never_heading(t) or size < body + 1.4 and not boxed_title and any(
                getattr(b, "rect", None) is not None and _inside(b.rect, r) and b.rect.y0 - r.y0 > 36
                for r in figs.get(b.page, ())):
            continue
        nlines = getattr(b, "nlines", 1)
        caps = sum(c.isupper() for c in t if c.isalpha()) > 0.9 * max(1, sum(c.isalpha() for c in t))
        if (size >= body + 1.4
                or (size >= body + 0.6 and nlines <= 2)
                # (bold small print, such as a timeline's entries set line by line, is not a heading)
                or (getattr(b, "allbold", False) and nlines == 1 and len(t) < 80 and not t.endswith(":")
                    and size >= 0.9 * body and not t.endswith("-") and not t[:1].islower())
                or (caps and nlines == 1 and 2 <= len(t.split()) <= 9 and len(t) < 70 and not re.search(r"\d{3}", t))
                # a numbered capitals title set over two lines ("3. DEVELOPING HISTORICAL" / "PERSPECTIVE"),
                # like its one-line peers ("4. SUMMARIZING")
                or (caps and getattr(b, "allbold", False) and nlines == 2 and len(t.split()) <= 6
                    and re.match(r"^\d{1,2}\.\s+[A-Z]", t) and not re.search(r"[.:;,!?]$", t))
                or (nlines == 1 and len(t) < 80 and re.match(r"^\d+(\.\d+)+\.?\s+[A-Z][^.]*$", t))):
            cands.append((b, round(size * 2) / 2 + (0.25 if getattr(b, "allbold", False) else 0)))
    sizes = sorted({s for _, s in cands}, reverse=True)
    level = {s: min(i + 1, 4) for i, s in enumerate(sizes)}
    for b, s in cands:
        b.kind = "heading"
        b.level = level[s]
    # normalize: one H1 (the first/largest), no skipped levels, same rank -> same level within a run
    prev, assigned, seen_h1 = 0, {}, False
    for b in blocks:
        if b.kind != "heading":
            continue
        rank = b.level
        if not seen_h1:
            b.level, seen_h1, prev = 1, True, 1
            assigned = {rank: 1}
            continue
        if rank in assigned:
            lvl = max(2, assigned[rank])                     # one H1 per document; same-rank peers become H2
        else:
            lvl = max(2, min(rank, prev + 1))
        assigned = {r: l for r, l in assigned.items() if r < rank}
        assigned[rank] = lvl
        b.level = lvl
        prev = lvl
    # style consistency: when section titles are ALL CAPS, an ALL-CAPS title at nearly the same size is a peer
    def caps(t):
        a = [c for c in re.sub("<[^>]+>", "", t) if c.isalpha()]
        return bool(a) and sum(c.isupper() for c in a) > 0.9 * len(a)
    h2 = [b for b in blocks if b.kind == "heading" and b.level == 2]
    if len(h2) >= 3 and sum(caps(b.text) for b in h2) >= 0.7 * len(h2):
        sz = sorted(getattr(b, "level_size", body) for b in h2)[len(h2) // 2]
        for b in blocks:
            if b.kind == "heading" and b.level > 2 and caps(b.text) and abs(getattr(b, "level_size", body) - sz) <= 1.2:
                b.level = 2
    return blocks


def _group_lists(blocks):
    """Runs of list items become lists. An item whose bullet is printed further right than the item before it
    is a sub-item of that item (levels, one per item: 0 for the list's own items)."""
    out = []
    for b in blocks:
        if b.kind == "listitem":
            bx, sz = getattr(b, "bullet_x", None), getattr(b, "bullet_size", 0) or 10
            if out and out[-1].kind == "list" and out[-1].page in (b.page, b.page - 1) and out[-1].ordered == b.ordered:
                lst = out[-1]
                stack = lst._indents
                if bx is None or not stack or lst._lastpage != b.page or b.ordered:
                    # (numbered lists stay flat: their printed numbers are kept as printed)
                    lst._indents = [bx] if bx is not None else []
                    level = 0
                elif stack[-1] + 0.8 * sz < bx < stack[-1] + 4 * sz and len(stack) < 3 \
                        and getattr(b, "y", 0) > lst._lasty:
                    stack.append(bx)                     # a little further in than the item above: its sub-item
                    # (far further in is another column, not a sub-item)
                    level = len(stack) - 1
                else:
                    while len(stack) > 1 and bx < stack[-1] - 0.8 * sz:
                        stack.pop()                      # back out to the level its bullet lines up with
                    if abs(bx - stack[-1]) > 0.8 * sz:
                        lst._indents = stack = [bx]      # neither: another column, the list's own level
                    level = len(stack) - 1
                lst._lastpage, lst._lasty = b.page, getattr(b, "y", 0)
                lst.items.append(b.html or html.escape(b.text))
                lst.levels.append(level)
            else:
                lst = Block("list", items=[b.html or html.escape(b.text)], ordered=b.ordered, page=b.page)
                lst.levels = [0]
                lst._indents = [bx] if bx is not None else []
                lst._lastpage, lst._lasty = b.page, getattr(b, "y", 0)
                out.append(lst)
        else:
            out.append(b)
    for b in out:
        if b.kind == "list" and hasattr(b, "_indents"):
            del b._indents, b._lastpage, b._lasty
            if not any(b.levels):
                del b.levels
    return out


_NOTE_CUE = re.compile(r"^\s*(\*|†|‡|§|\d{1,2}\s|E-mail|https?:|©|\d{4}-\d{3}[\dX]/|Received|Available online)")


def _footnote_lines(lines, hrules, body, H, Wp):
    """Footnotes at the foot of a page: the small-type lines under a short rule (a footnote separator, less than
    half the page wide) whose run holds at least one numbered note. A note starts where a line begins with its
    number set smaller than the note's text (or raised). Returns (ids of footnote lines, ids of lines that start
    a note, ids of notice lines such as a licence printed with the notes). Without such a rule nothing is taken: small type elsewhere (captions, table notes) stays as it is."""
    def size(L):
        ss = [s["size"] for s in L["spans"] if s["text"].strip()]
        return max(ss) if ss else body

    def starts_note(L):
        sp = [s for s in L["spans"] if s["text"].strip()]
        if len(sp) < 2 or not re.fullmatch(r"\s*(\d{1,3}|[*†‡§])\s*", sp[0]["text"]):
            return False
        return sp[0]["size"] < 0.85 * sp[1]["size"] or bool(sp[0]["flags"] & 1)

    foot, starts, notices = set(), set(), set()
    for r in hrules:
        if not (25 < r.width < 0.5 * Wp and r.y0 > 0.3 * H):
            continue
        cand = sorted((L for L in lines if L["bbox"].y0 > r.y1 - 1 and L["bbox"].x0 >= r.x0 - 4
                       and id(L) not in foot), key=lambda L: L["bbox"].y0)
        run, prev = [], None
        for L in cand:
            if size(L) > 0.92 * body or (prev is None and L["bbox"].y0 - r.y1 > 2.5 * body) \
                    or (prev is not None and L["bbox"].y0 - prev["bbox"].y1 > 2 * body):
                break
            run.append(L)
            prev = L
        # a licence or "Cite this article" notice printed with the notes is not a note: the notice and its
        # following lines (up to the next numbered note) are set apart
        kept, notice, in_notice = [], [], False
        for L in run:
            if re.match(r"\s*(©|Cite this article|\(c\)\s)", L["text"]):
                in_notice = True
            elif starts_note(L):
                in_notice = False
            (notice if in_notice else kept).append(L)
        st = [L for L in kept if starts_note(L)]
        if st:
            foot |= {id(L) for L in kept}
            starts |= {id(L) for L in st}
            notices |= {id(L) for L in notice}
    return foot, starts, notices


_JUNK_FIELD_NAME = re.compile(r"(undefined|untitled|text|field|check ?box|button|radio|choice)[\s_]*\d*", re.I)


def _span_groups(L, body):
    """A line's words in groups split at wide gaps (a form row holds several labels on one text line)."""
    groups = []
    for sp in L["spans"]:
        if not sp["text"].strip():
            continue
        bb = pymupdf.Rect(sp["bbox"])
        if groups and bb.x0 - groups[-1][0].x1 < 1.5 * body:
            gap = bb.x0 - groups[-1][0].x1 > 0.15 * body and not groups[-1][1].endswith(" ") \
                and not sp["text"].startswith(" ")
            groups[-1][0] |= bb
            groups[-1][1] += (" " if gap else "") + sp["text"]
        else:
            groups.append([bb, sp["text"]])
    return [(bb, _clean(t).strip()) for bb, t in groups if _clean(t).strip(" _.")]


def _row(L, r, frac=0.4):
    return min(L["bbox"].y1, r.y1) - max(L["bbox"].y0, r.y0) > frac * min(r.height, L["bbox"].height)


def _label_left(lines, r, body, widgets, reach=6, question=False):
    """The words printed on the box's row just left of it (not past another box). question: words that are
    another tick box's own label (just right of that box) don't count."""
    best = None
    for L in lines:
        if not _row(L, r):
            continue
        for bb, t in _span_groups(L, body):
            if bb.x1 <= r.x0 + 4 and r.x0 - bb.x1 < reach * body and (best is None or bb.x1 > best[0].x1):
                if not any(o.rect.x0 >= bb.x1 - 1 and o.rect.x1 <= r.x0 + 1 and _row(L, o.rect, 0.3)
                           for o in widgets if o.rect != r) and not (question and any(
                        o.rect.width <= 16 and o.rect.height <= 16 and o.rect.x1 <= bb.x0 + 2
                        and bb.x0 - o.rect.x1 < 3 * body and _row(L, o.rect, 0.3) for o in widgets)):
                    best = (bb, t, L)
    return (best[1], best[2]) if best else ("", None)


def _label_above(lines, r, body):
    """The words printed just above the box, within its width (the question over an answer line, or a cell's
    small label over its box)."""
    best = None
    for L in lines:
        if not (L["bbox"].y1 <= r.y0 + 3 and r.y0 - L["bbox"].y1 < 2.5 * body):
            continue
        parts = [(bb, t) for bb, t in _span_groups(L, body) if bb.x0 < r.x1 and bb.x1 > r.x0 - 2]
        if parts and (best is None or L["bbox"].y1 > best[0]):
            best = (L["bbox"].y1, " ".join(t for _, t in parts), L)
    return (best[1], best[2]) if best else ("", None)


def _label_right(lines, r, body, widgets):
    """The words just right of a tick box, with the line above them when they wrap onto the box's row."""
    hit = None
    for L in lines:
        if not _row(L, r, 0.3):
            continue
        for bb, t in _span_groups(L, body):
            if bb.x0 >= r.x1 - 2 and bb.x0 - r.x1 < 3 * body and (hit is None or bb.x0 < hit[1].x0):
                hit = (L, bb, t)
    if not hit:
        return "", None
    L, bb, t = hit[0], hit[1], hit[2]
    first = t
    out = [t]
    top = bb
    for _ in range(2):          # wrapped label: lines just above that start at the same x, with no box of their own
        up = [(L2, bb2, t2) for L2 in lines if 0 <= top.y0 - L2["bbox"].y1 < 0.6 * body
              for bb2, t2 in _span_groups(L2, body) if abs(bb2.x0 - bb.x0) < 2]
        if not up or any(_row(up[0][0], o.rect, 0.3) and o.rect.x1 <= bb.x0 + 2 and bb.x0 - o.rect.x1 < 3 * body
                         for o in widgets if o.rect != r):
            break
        out.insert(0, up[0][2])
        top = up[0][1]
    return " ".join(out), (L, first)


_ROW_NUM = re.compile(r"^\(?\d{1,2}[).]\s*|^\([a-z]\)\s*")


def _grid_labels(lines, widgets, body) -> dict:
    """A grid of boxes under numbered column headings ("Dependent 1  Dependent 2  Dependent 3"), with each row's
    question printed at the left ("(1) First name", "(7) Credits"). Each box is named by its column, its row, and,
    for a tick box, its own words to the right, including words that wrap below ("Dependent 2, Credits: Child tax
    credit"). A tick box left of the grid, on the grid's rows, is named by the words printed left of it ("If more
    than four dependents, see instructions and check here"). Returns id(widget) -> label."""
    heads = []
    for L in lines:
        m = re.fullmatch(r"\s*(.*\S)\s+(\d{1,2})\s*", L["text"])
        if m and len(m.group(1)) <= 30:
            heads.append((m.group(1), int(m.group(2)), L))
    best = []
    for stem in {h[0] for h in heads}:
        row = sorted((h for h in heads if h[0] == stem), key=lambda h: h[2]["bbox"].x0)
        for h in row:
            same = [g for g in row if abs(g[2]["bbox"].y0 - h[2]["bbox"].y0) < 2]
            nums = [g[1] for g in same]
            if len(same) >= 3 and nums == list(range(nums[0], nums[0] + len(nums))) and len(same) > len(best):
                best = same
    if not best:
        return {}
    cx = [(h[2]["bbox"].x0 + h[2]["bbox"].x1) / 2 for h in best]
    step = (cx[-1] - cx[0]) / (len(cx) - 1)
    left, right = cx[0] - step / 2, cx[-1] + step / 2
    top = max(h[2]["bbox"].y1 for h in best)
    inside = sorted((w for w in widgets if w.rect.y0 >= top - 1 and left - 4 <= w.rect.x0 and w.rect.x1 <= right + 4),
                    key=lambda w: w.rect.y0)
    if not inside:
        return {}
    # the grid ends at the first gap of more than 2.5 lines between its rows of boxes
    bottom = inside[0].rect.y1
    for w in inside:
        if w.rect.y0 - bottom > 2.5 * body:
            break
        bottom = max(bottom, w.rect.y1)
    inside = [w for w in inside if w.rect.y1 <= bottom + 1]
    # row questions: text left of the grid, split where a numbered line starts ("(5) Check if lived with you ...")
    lefts = sorted((L for L in lines if L["bbox"].x1 <= left + 2 and top - 1 <= L["bbox"].y0 <= bottom + 2
                    and L["bbox"].x0 >= left - 0.45 * (right - left)), key=lambda L: L["bbox"].y0)
    starts = [L["bbox"].x0 for L in lefts if _ROW_NUM.match(L["text"].strip())]
    if len(starts) < 2:
        return {}
    qx = statistics.median(starts)       # the column of row questions; text further left is a side note

    def split(ls):
        bl = []
        for L in ls:
            if not bl or _ROW_NUM.match(L["text"].strip()) or L["bbox"].y0 - bl[-1][-1]["bbox"].y1 > 0.6 * body:
                bl.append([L])
            else:
                bl[-1].append(L)
        return bl
    numbered = [b for b in split([L for L in lefts if L["bbox"].x0 >= qx - 3])
                if _ROW_NUM.match(b[0]["text"].strip())]
    blocks = split([L for L in lefts if L["bbox"].x0 < qx - 3])
    if len(numbered) < 2:
        return {}

    def question(r):
        cy = (r.y0 + r.y1) / 2
        for k, b in enumerate(numbered):
            y0 = b[0]["bbox"].y0 - 3
            y1 = numbered[k + 1][0]["bbox"].y0 - 3 if k + 1 < len(numbered) else bottom + 2
            if y0 <= cy < y1:
                return re.sub(r"\s+", " ", _ROW_NUM.sub("", " ".join(L["text"].strip() for L in b))).strip(" :")
        return ""
    out = {}
    for w in inside:
        r = w.rect
        col = min(range(len(cx)), key=lambda i: abs((r.x0 + r.x1) / 2 - cx[i]) if left <= (r.x0 + r.x1) / 2 <= right else 1e9)
        head = f"{best[col][0]} {best[col][1]}"
        q = question(r)
        if not q:
            continue
        lab = f"{head}, {q}"
        if w.field_type_string in ("CheckBox", "RadioButton") or (r.width <= 16 and r.height <= 16):
            own = [L for L in lines if 0 <= L["bbox"].x0 - r.x1 < 3 * body and L["bbox"].y0 >= r.y0 - 3
                   and L["bbox"].y0 < r.y1 + 3 * body]
            words = []
            if own:
                x0 = min(own, key=lambda L: (round(L["bbox"].y0), L["bbox"].x0))["bbox"].x0
                y = None
                for L in sorted((L for L in own if abs(L["bbox"].x0 - x0) < 2), key=lambda L: L["bbox"].y0):
                    if y is not None and (L["bbox"].y0 - y > 0.6 * body or
                                          any(o is not w and abs(o.rect.x0 - r.x0) < 2 and o.rect.y0 < L["bbox"].y1
                                              and o.rect.y1 > L["bbox"].y0 for o in widgets)):
                        break                     # the next box's words start here
                    words.append(L["text"].strip())
                    y = L["bbox"].y1
            if words:
                lab += ": " + re.sub(r"\s+", " ", " ".join(words)).strip(" .")
        out[id(w)] = lab
    # a tick box just left of the grid, on its rows: the words printed left of it, read as one block
    for w in widgets:
        r = w.rect
        if id(w) in out or r.x1 > left + 2 or not (top <= r.y0 <= bottom) or r.width > 16:
            continue
        for b in blocks:
            if b[0]["bbox"].y0 <= r.y1 and b[-1]["bbox"].y1 >= r.y0 - 2 \
                    and all(L["bbox"].x1 <= r.x0 + 2 for L in b if L["bbox"].y1 > r.y0 + 1):    # lines on its row
                out[id(w)] = re.sub(r"\s+", " ", " ".join(L["text"].strip() for L in b)).strip(" .")
    return out


def _form_specs(doc, page_lines, body) -> list:
    """The fill-in boxes of a fillable form (text boxes, check boxes, option buttons, drop-down lists) stay fillable.
    Each box is named by the printed text it answers, cut to the words that belong to it (a form row holds several
    labels): a tick box by the words right of it (a bare Yes/No with the question), any other box by the words just
    left of it on its row, or else by the words just above it within its width (the question over an answer line,
    a cell's label over its box). The form's own name for the box is used only when no printed text fits and it is
    a real name (not 'undefined', 'Text1', or a form tool's path). Left out: boxes not printed on the page (no box,
    line, cell, underscores, or border), boxes laid over a running header or footer, hidden and read-only boxes.
    Returns one dict per kept box (kind, label, name, rect, and "anchor": the label's line box and words)."""
    specs = []
    last_label = None
    # a box at the same place on 3 or more pages, in the top or bottom margin, is part of the page furniture
    spots = Counter()
    for page in doc:
        try:
            for w in page.widgets() or []:
                if w.rect.y0 > 0.89 * page.rect.height or w.rect.y1 < 0.08 * page.rect.height:
                    spots[tuple(round(v / 4) for v in w.rect)] += 1
                    spots[re.sub(r"[\d_\s]+", "", w.field_name or "")] += 1
        except Exception:                                 # noqa: BLE001
            pass
    for pno, page in enumerate(doc):
        H = page.rect.height
        try:
            widgets = list(page.widgets() or [])
        except Exception:                                 # noqa: BLE001 - a damaged form just isn't kept
            continue
        lines = [L for L in page_lines[pno] if not re.fullmatch(r"[\s_.]*", L["text"])]
        # a table of boxes: boxes stacked in a column under a heading are named "<heading>, row <n>"
        col_labels = {}
        texts = sorted((o for o in widgets if o.field_type_string == "Text"), key=lambda o: o.rect.y0)
        seen = set()
        for o in texts:
            if id(o) in seen:
                continue
            chain = [o]
            for o2 in texts:
                if id(o2) not in seen and o2 is not o and abs(o2.rect.x0 - chain[-1].rect.x0) < 4 \
                        and abs(o2.rect.x1 - chain[-1].rect.x1) < 4 \
                        and 0 <= o2.rect.y0 - chain[-1].rect.y1 < 0.6 * chain[-1].rect.height:
                    chain.append(o2)
            seen |= {id(c) for c in chain}
            side = any(o2 is not chain[0] and abs(o2.rect.y0 - chain[0].rect.y0) < 3
                       and (abs(o2.rect.x0 - chain[0].rect.x1) < 6 or abs(o2.rect.x1 - chain[0].rect.x0) < 6)
                       for o2 in texts)                   # boxes side by side: a table, not answer lines
            if len(chain) >= 2 and side:
                head, _ = _label_above(lines, chain[0].rect, body)
                if head:
                    for i, c in enumerate(chain):
                        col_labels[id(c)] = f"{re.sub(r'[\s:]+$', '', head)}, row {i + 1}"
        grid = _grid_labels(lines, widgets, body)
        drawn = [d["rect"] for d in page.get_drawings()]
        # every printed word, running headers and footers included (page_lines has them taken out)
        page_words = page.get_text("words")
        words = [pymupdf.Rect(wd[:4]) for wd in page_words if wd[4].strip("_.")]

        def over_text(r):
            return any((wb & r).get_area() > 0.4 * wb.get_area() for wb in words if wb.get_area() > 0)
        unders = [L["bbox"] for L in page_lines[pno] if re.search(r"_{4,}", L["text"])]

        def shown(r):
            """The box is printed on the page: a drawn box or answer line, a line of underscores, or a border of
            its own. Form tools also drop invisible boxes over ordinary text; those are not kept."""
            near = pymupdf.Rect(r.x0 - 3, r.y0 - 3, r.x1 + 3, r.y1 + 4)
            if any(near.contains(d) or (d.height < 3 and d.width > 0.5 * r.width and near.intersects(d))
                   or (abs(d.x0 - r.x0) < 3 and abs(d.x1 - r.x1) < 3 and abs(d.y0 - r.y0) < 3 and abs(d.y1 - r.y1) < 3)
                   for d in drawn):
                return True
            if any(near.intersects(u) for u in unders):
                return True
            # an empty table cell: a rule along its bottom, with no printed words under the box
            if not over_text(r):
                for d in drawn:
                    if d.height < 3 and min(d.x1, r.x1) - max(d.x0, r.x0) > 0.5 * r.width and r.y1 - 4 < d.y0 < r.y1 + 8:
                        return True
            return bool((w.border_width or 0) > 0 and w.border_color)
        for w in sorted(widgets, key=lambda w: (round(w.rect.y0), w.rect.x0)):
            r = w.rect
            if (r.is_empty and not (OWN_COPY and r.height > 0)) or (w.field_flags or 0) & 1 or (getattr(w, "field_display", 0) or 0) == 1:
                continue
            margin = r.y0 > 0.89 * H or r.y1 < 0.08 * H
            if margin and (spots[tuple(round(v / 4) for v in r)] >= 3 or over_text(r)
                           or spots[re.sub(r"[\d_\s]+", "", w.field_name or "")] >= 3):
                continue                                  # a box laid over the running header or footer

            kind = {"Text": "text", "CheckBox": "checkbox", "RadioButton": "radio", "ComboBox": "select",
                    "ListBox": "select"}.get(w.field_type_string)
            if kind is None:
                continue
            if not shown(r) and not OWN_COPY:
                continue
            tick = r.width <= 16 and r.height <= 16 or kind in ("checkbox", "radio")   # a box to tick
            label, anchor, before, how = "", None, False, None
            if tick:
                # named by the words just right of it (with the line above when the words wrap onto the box's
                # row); a "Yes" or "No" box also takes the question printed before its own boxes
                right, hit = _label_right(lines, r, body, widgets)
                if hit:
                    anchor, before = hit, True
                if right and kind == "radio":
                    # an option button: the group's question, printed before its first button
                    grp = [o.rect for o in widgets if o.field_name == w.field_name
                           and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.3 * r.height]
                    q, _ = _label_left(lines, pymupdf.Rect(min(g.x0 for g in grp), r.y0, r.x1, r.y1), body, widgets,
                                       reach=60, question=True)
                    q = re.sub(r"[\s:]+$", "", q)
                    right = f"{q}: {right}" if q else right
                elif right and re.fullmatch(r"(?i)\s*(yes|no|true|false)\b.{0,20}", right):
                    # the question before this cluster of boxes ("You [] Yes [] No   Spouse [] Yes [] No")
                    ticks = sorted((o.rect for o in widgets if o.rect.width <= 16 and o.rect.height <= 16
                                    and o.rect.x1 <= r.x0 + 1 and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.3 * r.height),
                                   key=lambda t: -t.x0)
                    x0 = r.x0
                    for t in ticks:
                        between = [wb[4] for wb in page_words
                                   if wb[0] >= t.x1 - 1 and wb[2] <= x0 + 1 and min(wb[3], r.y1) - max(wb[1], r.y0) > 0]
                        if any(not re.fullmatch(r"(?i)yes|no|y|n|true|false", wd.strip(".:")) for wd in between):
                            break                         # words other than a box's own Yes/No: another question
                        x0 = t.x0
                    q, _ = _label_left(lines, pymupdf.Rect(x0, r.y0, r.x1, r.y1), body, widgets, reach=60, question=True)
                    q = re.sub(r"[\s:]+$", "", q)
                    right = f"{q}: {right}" if q else right
                label = right
                if not label:
                    label, L0 = _label_left(lines, r, body, widgets)
                    anchor = (L0, label) if L0 else None
            else:
                label, L0 = _label_left(lines, r, body, widgets)
                how = "left" if label else None
                if not label and id(w) in col_labels:
                    label, L0 = col_labels[id(w)], None
                    how = "column" if label else None
                if not label:
                    label, L0 = _label_above(lines, r, body)
                    how = "above" if label else None
                    if L0 is not None and label:
                        # a label line over several boxes ("Foreign province/state/county   Foreign postal code"):
                        # only its words that start over this box
                        lb = L0["bbox"]
                        own = [wd[4] for wd in page_words if r.x0 - 3 <= wd[0] < r.x1
                               and min(wd[3], lb[3]) - max(wd[1], lb[1]) > 0.5 * (wd[3] - wd[1])]
                        allw = [wd for wd in page_words if lb[0] - 1 <= wd[0] and wd[2] <= lb[2] + 1
                                and min(wd[3], lb[3]) - max(wd[1], lb[1]) > 0.5 * (wd[3] - wd[1])]
                        # ...only when the other words start over another box on this row
                        rowmates = [o.rect for o in widgets if o is not w
                                    and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.5 * r.height]
                        others = [wd for wd in allw if not (r.x0 - 3 <= wd[0] < r.x1)]
                        if own and others and all(any(m.x0 - 3 <= wd[0] < m.x1 for m in rowmates) for wd in others) \
                                and " ".join(own) in label:
                            label = " ".join(own)
                anchor = (L0, label) if L0 else None
            prevf = specs[-1] if specs and specs[-1]["page"] == pno + 1 else None
            if id(w) in grid:
                label = grid[id(w)]           # a box in a grid of numbered columns: "<column>, <row>: <own words>"
            elif not tick and how in (None, "above") and prevf is not None and prevf["kind"] == "text" \
                    and prevf.get("source") == "printed" \
                    and abs(prevf["rect"][1] - r.y0) < 3 and abs(prevf["rect"][3] - r.y1) < 3 \
                    and 0 <= r.x0 - prevf["rect"][2] < 6 \
                    and (not label or anchor is None or anchor[0]["bbox"][0] - r.x0 > 0.25 * r.width
                         # the words above belong to the row of boxes above ("Deceased [] MM / DD / YYYY")
                         or any(min(o.rect.y1, anchor[0]["bbox"][3]) - max(o.rect.y0, anchor[0]["bbox"][1]) > 2
                                for o in widgets)) and not any(
                        wd[0] >= prevf["rect"][2] - 1 and wd[2] <= r.x0 + 1 and min(wd[3], r.y1) - max(wd[1], r.y0) > 0
                        for wd in page_words):
                # one answer line cut into boxes side by side ("Other ____|____|____"): the next piece of the line
                m_ = re.search(r", part (\d+)$", prevf["label"])
                label = (prevf["label"][:m_.start()] + f", part {int(m_.group(1)) + 1}") if m_ \
                    else prevf["label"] + ", part 2"
            elif not tick and re.fullmatch(r"\s*\d{1,2}[a-z]?\s*", label or ""):
                label = _line_item_words(page_words, r, label.strip()) or label
            elif tick:
                label = _row_tick_label(page_words, r, label, widgets, lines, body) or label
            elif not label:
                # "3 [] ____": the line to write the other choice on, right after its option box
                opt = next((o.rect for o in widgets if o.rect.width <= 16 and o.rect.height <= 16
                            and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.3 * o.rect.height
                            and 0 <= r.x0 - o.rect.x1 < 12), None)
                ol = _row_tick_label(page_words, opt, "", widgets, lines, body) if opt is not None else ""
                row = [wd for wd in _row_words(page_words, r) if wd[2] <= r.x0 + 1]
                if re.search(r": \d$", ol) and not any(wd[0] >= opt.x1 - 1 for wd in row):
                    label = ol + ", write-in"
                elif row and re.fullmatch(r"\d{1,2}[a-z]?", row[-1][4]) and r.x0 - row[-1][2] < 20:
                    label = _line_item_words(page_words, r, row[-1][4])     # an amount box beside its line number
            label = re.sub(r"^[\s•\u2022\uf0b7\-–]+|[\s_.:]+$", "", label)
            name = (w.field_label or w.field_name or "").strip()
            printed = bool(label)
            source = "printed" if printed else "none"
            if not label and name and not _JUNK_FIELD_NAME.fullmatch(name) and not re.search(r"[\[\]]", name):
                label = re.sub(r"_\d+$", "", name)
                source = "form"                           # the form program's own name, not printed words
            if margin and not printed:
                continue                                  # a box in the margin with no printed words of its own
            if not label:
                label = "Check box" if tick else "Answer box"
            label = label[:120]
            if printed and not tick and last_label and last_label[0] == label and last_label[1] == pno \
                    and 0 <= r.y0 - last_label[2] < 3 * body and abs(r.x0 - last_label[3]) < 2 * body:
                label = label + " (continued)"                  # a second answer line under the same question
            last_label = (label.removesuffix(" (continued)"), pno, r.y1, r.x0) if printed and not tick else None
            key = f"p{pno + 1}-{round(r.x0)}-{round(r.y0)}"        # the same box in every run of this PDF
            if OWN_COPY and (w.field_label or "").strip():
                label, source = " ".join(w.field_label.split())[:120], "carried"
            if FIELD_LABELS.get(key, "").strip():
                label, source = " ".join(FIELD_LABELS[key].split())[:120], "reviewer"
            f = {"idx": len(specs), "key": key, "source": source,
                 "kind": kind, "label": label, "name": w.field_name or f"field-{pno}-{len(specs)}",
                 "value": w.field_value if isinstance(w.field_value, str) else "",
                 "width": r.width, "lines": max(1, round(r.height / (1.6 * body))) if w.field_flags & 4096 else 1,
                 "maxlen": w.text_maxlen or 0, "page": pno + 1, "y": r.y0}
            if kind == "select":
                f["options"] = [o if isinstance(o, str) else o[-1] for o in (w.choice_values or [])]
            if kind == "radio":
                f["on"] = w.on_state() or "Yes"
            f["rect"] = tuple(r)
            if anchor:
                f["anchor"] = (tuple(anchor[0]["bbox"]), anchor[1], before)
            specs.append(f)
    # boxes printed with the same words on one page ("Last name" for you and for your spouse): the row's
    # earlier box says whose ("Your first name ...", "If joint return, spouse's first name ...")
    dup = Counter((f["page"], f["label"]) for f in specs if f["source"] == "printed" and f["kind"] == "text")
    for f in specs:
        if f["source"] != "printed" or f["kind"] != "text" or dup[(f["page"], f["label"])] < 2:
            continue
        mates = sorted((g for g in specs if g is not f and g["page"] == f["page"]
                        and abs(g["rect"][1] - f["rect"][1]) < 3 and g["rect"][2] <= f["rect"][0] + 1),
                       key=lambda g: -g["rect"][0])
        for g in mates:
            m = re.search(r"\b(your|[A-Za-z]+[’']s)\b", g["label"], re.I)
            if m and m.group(1).lower() not in f["label"].lower():
                f["label"] = m.group(1)[0].upper() + m.group(1)[1:] + " " + f["label"][:1].lower() + f["label"][1:]
                break
    _flag_form_fields(specs)
    return specs


def _line_item_words(page_words, r, num):
    """An amount box named only by its line number ("1a"): the words of that numbered line, read along the box's
    row ("1 a Total amount from Form(s) W-2, box 1 (see instructions) . . . 1a"), up to the dot leaders:
    "1a, Total amount from Form(s) W-2, box 1 (see instructions)". Empty when the row has no such line."""
    row = sorted((wd for wd in page_words if wd[2] <= r.x0 + 1
                  and min(wd[3], r.y1) - max(wd[1], r.y0) > 0.5 * (wd[3] - wd[1])), key=lambda wd: wd[0])
    toks = [wd[4] for wd in row]
    n, letter = re.fullmatch(r"(\d{1,2})([a-z]?)", num).groups()
    for i, t in enumerate(toks):
        if t == num:
            start = i + 1
        elif t == n and letter and i + 1 < len(toks) and toks[i + 1] == letter:
            start = i + 2
        else:
            continue
        words = []
        for t2 in toks[start:]:
            if re.fullmatch(r"[.\u2026]+", t2) or t2 == num:
                break
            words.append(t2)
        if len(words) >= 2:
            return f"{num}, " + " ".join(words)
        break
    return ""


def _row_words(page_words, r):
    """The words printed on the box's row, left to right."""
    return sorted((wd for wd in page_words if min(wd[3], r.y1) - max(wd[1], r.y0) > 0.5 * (wd[3] - wd[1])),
                  key=lambda wd: wd[0])


def _numbered_line_head(row, ticks):
    """The numbered line a box sits on ("4c Check if (see instructions) . . . 1 [] Rollover"): its number and
    words, up to the dot leaders or the first numbered option ("4c, Check if (see instructions)"). Empty when the
    row starts no numbered line."""
    for k, wd in enumerate(row):
        t = wd[4]
        if re.fullmatch(r"\d{1,2}", t) and k + 1 < len(row) and re.fullmatch(r"[a-z]", row[k + 1][4]):
            num, i = t + row[k + 1][4], k + 2
        elif re.fullmatch(r"\d{1,2}[a-z]?", t):
            num, i = t, k + 1
        else:
            continue
        words = []
        for wd2 in row[i:]:
            t2 = wd2[4]
            if re.fullmatch(r"[.\u2026]+", t2) or t2 == num or any(
                    re.fullmatch(r"\d", t2) and 0 <= tr.x0 - wd2[2] < 12 for tr in ticks):
                break
            words.append(t2)
        return f"{num}, " + re.sub(r"[\s:]+$", "", " ".join(words)) if words else ""
    return ""


def _row_tick_label(page_words, r, label, widgets, lines, body):
    """A better name for a tick box on a numbered line of a tax-style form. An option box ("1 [] Rollover",
    "3 [] ____") takes its line's words and its own: "4c, Check if (see instructions): Rollover" (two lines may
    offer the same options). A box named by nothing, or only by the next line's number ("35a"), takes the words
    printed before it on its row ("27b, Clergy filing Schedule SE (see instructions)"), with the line above when
    those words start mid-sentence. Empty when the row gives nothing better."""
    row = _row_words(page_words, r)
    ticks = [o.rect for o in widgets if o.rect.width <= 16 and o.rect.height <= 16
             and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.5 * r.height]
    left = [wd for wd in row if wd[2] <= r.x0 + 1]
    head = _numbered_line_head(left, ticks)
    opt = left[-1][4] if left and re.fullmatch(r"\d", left[-1][4]) and r.x0 - left[-1][2] < 12 else ""
    if opt and head:
        own = []
        for wd in row:
            if wd[0] < r.x1 - 1:
                continue
            if re.fullmatch(r"\d", wd[4]) or any(o.rect.x0 >= r.x1 and o.rect.x0 <= wd[0]
                                                  and min(o.rect.y1, r.y1) - max(o.rect.y0, r.y0) > 0.3 * r.height
                                                  for o in widgets) \
                    or re.fullmatch(r"[.\u2026_]+", wd[4]):
                break
            own.append(wd[4])
        return f"{head}: {' '.join(own) or opt}"
    if label and not re.fullmatch(r"\s*\d{1,2}[a-z]?\s*", label):
        return ""
    if head:
        return head
    # no line number: the text line just before the box on its row, with the line above when it starts
    # mid-sentence ("If treating a nonresident alien ... for the / entire tax year, check the box")
    cand = [L for L in lines if _row(L, r) and L["bbox"].x0 < r.x0 - 2 * body]
    cand = [(L, [wd for wd in left if wd[0] >= L["bbox"].x0 - 1 and wd[2] <= L["bbox"].x1 + 1]) for L in cand]
    cand = [(L, ws) for L, ws in cand if ws and r.x0 - ws[-1][2] < 6 * body]
    if not cand:
        return ""
    L, ws = max(cand, key=lambda c: c[1][-1][2])
    text = re.sub(r"(?:\s*[.\u2026]){2,}\s*$", "", " ".join(wd[4] for wd in ws)).strip()
    if len(text.split()) < 2:
        return ""
    if text[:1].islower():
        up = [L2 for L2 in lines if -2 <= L["bbox"].y0 - L2["bbox"].y1 < 0.8 * body and L2["bbox"].y0 < L["bbox"].y0 - 3
              and abs(L2["bbox"].x0 - L["bbox"].x0) < 3]
        if up:
            text = up[0]["text"].strip() + " " + text
    return re.sub(r"[\s:]+$", "", text)


# names a reviewer gave form boxes on the Review Form Boxes page: {box key: name} (pipeline sets it for a rebuild)
FIELD_LABELS: dict = {}
# the tool's own accessible copy uploaded again (pipeline, carried.py): its boxes are kept as they are, named by
# the spoken names the copy gave them (a reviewer's names included)
OWN_COPY = False


def _flag_form_fields(specs):
    """Boxes whose spoken name is doubtful, for the review page and the accessibility report ("flag"): no printed words
    were found ("none"), the name is only the form program's own ("form"), a bare line number or code ("number"),
    or another box on the same page got the same name ("same"; option buttons of one group share a question, and
    "(continued)" lines are told apart). A name the reviewer gave is never flagged."""
    # a tick box and a text box may share words ("[] Combat zone ____"): screen readers tell them apart by kind
    tickish = lambda f: f["kind"] in ("checkbox", "radio")
    seen = Counter((f["page"], f["label"], tickish(f)) for f in specs if f["kind"] != "radio")
    for f in specs:
        flag = ""
        if f["source"] == "reviewer":
            pass
        elif f["source"] in ("none", "form"):
            flag = f["source"]
        elif re.fullmatch(r"[\W\d_]*\d[\w]{0,2}[\W_]*|[A-Za-z]\d*", f["label"]):
            flag = "number"
        elif f["kind"] != "radio" and seen[(f["page"], f["label"], tickish(f))] > 1:
            flag = "same"
        f["flag"] = flag


FIELD_TOKEN = re.compile("\ue000(\\d+)\ue001")


def _field_token(f) -> str:
    """A mark for a form box inside a block's html, where the box goes (render puts the control there)."""
    return f"\ue000{f['idx']}\ue001"


def _insert_field_tokens(lhtml, fields):
    """Put each box's mark into a line's html next to its label words: a tick box just before its words, any other
    box just after them; when the words aren't found, at the end of the line."""
    out = lhtml
    for f in sorted(fields, key=lambda f: f["rect"][0]):
        words = re.findall(r"\w+", f["anchor"][1])
        tok = _field_token(f)
        if not words:
            out += tok
            continue
        gap = r"(?:\s|&nbsp;|<[^>]+>)*"
        before = f["anchor"][2]
        pat = re.escape(words[0]) if before else gap.join(re.escape(x) for x in words) + r"[^\s\w<&]*"
        # search text only (never inside a tag), after the marks already placed
        last = max([m.end() for m in FIELD_TOKEN.finditer(out)] or [0])
        m = None
        for mm in re.finditer(pat, out):
            if mm.start() >= last and out.rfind("<", 0, mm.start()) <= out.rfind(">", 0, mm.start()):
                m = mm
                break
        if m is None:
            out += tok
        elif before:
            out = out[:m.start()] + tok + out[m.start():]
        else:
            out = out[:m.end()] + tok + out[m.end():]
    return out


def _margin_title(L, body) -> bool:
    """A form's section title in its left margin ("Amount" over "You Owe", "Sign" over "Here"): bold, set larger
    than the form's text, a few words, at the page's left edge."""
    sp = [s_ for s_ in L["spans"] if s_["text"].strip()]
    return bool(sp) and all(s_["flags"] & 16 or "bold" in s_["font"].lower() or "-bd" in s_["font"].lower() for s_ in sp) \
        and min(s_["size"] for s_ in sp) >= 1.15 * body and len(L["text"].split()) <= 3 and L["bbox"].x0 < 60


def _join_form_rows(lines, specs, body):
    """A form row with tick boxes ("Will you attend?  [] Yes  [] No") prints as separate pieces of text that the
    layout step could read as columns. The pieces on a tick box's row become one line, read left to right."""
    rows = [pymupdf.Rect(f["rect"]) for f in specs if f["kind"] in ("checkbox", "radio")
            or (f["rect"][2] - f["rect"][0] <= 16 and f["rect"][3] - f["rect"][1] <= 16)]
    if not rows:
        return lines
    groups, used = [], set()
    for r in sorted(rows, key=lambda r: r.y0):
        # (a section title set large and bold in the form's left margin, "Third Party" beside a question, is not
        # part of the question's row)
        on = [L for L in lines if id(L) not in used and _row(L, r, 0.3) and L["bbox"].height < 3 * body
              and not _margin_title(L, body)]
        if len(on) >= 2:
            groups.append(sorted(on, key=lambda L: L["bbox"].x0))
            used |= {id(L) for L in on}
    if not groups:
        return lines
    out, first = [], {id(g[0]): g for g in groups}
    for L in lines:
        if id(L) in first:
            g = first[id(L)]
            spans = []
            for k, x in enumerate(g):
                sp = [dict(s_) for s_ in x["spans"]]
                if k and sp and not sp[0]["text"].startswith(" ") and not spans[-1]["text"].endswith(" "):
                    sp[0]["text"] = " " + sp[0]["text"]
                spans += sp
            bb = pymupdf.Rect(g[0]["bbox"])
            for x in g[1:]:
                bb |= x["bbox"]
            out.append(dict(g[0], bbox=bb, spans=spans, text="".join(s_["text"] for s_ in spans)))
        elif id(L) not in used:
            out.append(L)
    return out


def _place_leftover_fields(blocks, specs) -> None:
    """Boxes whose mark didn't land in any block (their label line went into a table or picture): kept after the
    last block printed above them (b.fields)."""
    seen = set()
    for b in blocks:
        for t in [b.html or "", b.text or ""] + [str(x) for x in (b.items or [])] + \
                [str(c) for row in (b.rows or []) for c in row]:
            seen |= {int(m.group(1)) for m in FIELD_TOKEN.finditer(t)}
    for f in specs:
        if f["idx"] in seen:
            continue
        host = None
        for b in blocks:
            if b.page > f["page"]:
                break
            by = getattr(b, "y", None)
            if b.page < f["page"] or by is None or by <= f["y"] + 1:
                host = b
        if host is not None:
            host.fields = getattr(host, "fields", []) + [f]


def _join_across_page_notes(blocks):
    """A paragraph cut by a page break, with that page's footnotes printed in between: the text on the next page
    continues it when its first line starts at the left edge of the text (a new paragraph is indented). The two
    halves are joined and the footnotes follow the paragraph, so a sentence is no longer split by notes."""
    out = list(blocks)
    i = 0
    while i < len(out):
        a = out[i]
        if a.kind == "para" and not getattr(a, "footnote", False) and not getattr(a, "notice", False) \
                and (a.text or "").strip():
            k = i + 1
            while k < len(out) and out[k].kind == "para" and (getattr(out[k], "footnote", False)
                                                              or getattr(out[k], "notice", False)):
                k += 1
            if k > i + 1 and k < len(out):
                b = out[k]
                left = getattr(b, "min_x", None)
                if all(x.page == a.page for x in out[i + 1:k]) \
                        and b.kind == "para" and not getattr(b, "footnote", False) and not getattr(b, "notice", False) \
                        and b.page == a.page + 1 and b.text \
                        and ((left is not None and getattr(b, "nlines", 1) >= 2
                              and b.first_x - left < 0.6 * getattr(b, "level_size", 10))
                             or (getattr(b, "nlines", 1) == 1 and re.match(r"[a-z]", b.text))):
                    ta = a.text.rstrip()
                    w1 = re.findall(r"(\w+)-$", ta)
                    m2 = re.match(r"\w+", b.text)
                    if w1 and m2 and not _keep_hyphen(w1[0], m2.group(0)):
                        a.text = ta[:-1] + b.text
                        a.html = re.sub(r"-\s*((?:</[a-z]+>)*)\s*$", r"\1", (a.html or "").rstrip()) + (b.html or "")
                    else:
                        a.text = ta + " " + b.text
                        a.html = (a.html or "").rstrip() + " " + (b.html or "")
                    out = out[:i + 1] + out[i + 1:k] + out[k + 1:]      # the notes now follow the paragraph
        i += 1
    return out


def _join_broken_words(blocks, reach=15):
    """A paragraph cut in the middle of a word by a sidebar, map, or margin note read in between ("the court reli-",
    the sidebar, "gion of the large empire"): the two halves are joined, and what stood between follows them. Only
    when the halves make a word (in the dictionary, or printed elsewhere in the document) and the second half is
    the start of a paragraph, so nothing is guessed."""
    from .audit import _SPELL
    printed = {w.lower() for b in blocks for w in re.findall(r"[^\W\d_]{4,}(?![\w-])", b.text or "")}
    out = list(blocks)
    i = 0
    while i < len(out):
        a = out[i]
        m = re.search(r"([^\W\d_]{2,})-$", (a.text or "").rstrip()) if a.kind == "para" else None
        for k in range(i + 1, min(i + 1 + reach, len(out))) if m else ():
            b = out[k]
            m2 = re.match(r"[a-z]{2,}", b.text or "") if b.kind == "para" and b.page in (a.page, a.page + 1) else None
            word = (m.group(1) + m2.group(0)).lower() if m2 else ""
            if not m2 or _keep_hyphen(m.group(1), m2.group(0)) or not (word in _SPELL or word in printed):
                continue
            ta, ha, hb = a.text.rstrip(), a.html or html.escape(a.text), b.html or html.escape(b.text)
            a.text = ta[:-1] + b.text
            a.html = re.sub(r"-\s*((?:</[a-z]+>)*)\s*$", r"\1", ha.rstrip()) + hb
            del out[k]
            i -= 1                                        # (the joined paragraph may break off again)
            break
        i += 1
    return out


def _join_across_footnotes(blocks):
    """A paragraph that breaks at the bottom of a column (often mid-word, 'driv-') continues after the
    footnotes printed there ('ing forces...'). Join the two halves and put the notes after the paragraph."""
    out = list(blocks)
    i = 0
    while i < len(out):
        a = out[i]
        ta = (a.text or "").rstrip()
        if a.kind == "para" and ta and not ta.endswith((".", "!", "?", ":", ";", '"', "”", ")")) \
                and not getattr(a, "footnote", False):
            for k in range(i + 2, min(i + 7, len(out))):
                b = out[k]
                mid = out[i + 1:k]
                if not all(x.kind == "para" and x.text and len(x.text) < 600 for x in mid) or \
                        not any(_NOTE_CUE.match(x.text) for x in mid):
                    if not all(x.kind == "para" for x in mid):
                        break
                    continue
                if b.kind == "para" and b.text and b.page in (a.page, a.page + 1) and re.match(r"[a-z]", b.text) \
                        and not getattr(b, "footnote", False) \
                        and not _NOTE_CUE.match(b.text):
                    w1 = re.findall(r"(\w+)-$", ta)
                    w2 = re.match(r"\w+", b.text).group(0)
                    if w1 and not _keep_hyphen(w1[0], w2):
                        a.text = ta[:-1] + b.text                         # driv- + ing -> driving
                        if a.html and b.html:
                            a.html = re.sub(r"-\s*((?:</[a-z]+>)*)\s*$", r"\1", a.html.rstrip()) + b.html
                    elif w1:
                        a.text = ta + b.text
                        if a.html and b.html:
                            a.html = a.html.rstrip() + b.html
                    else:
                        a.text = ta + " " + b.text
                        if a.html and b.html:
                            a.html = a.html.rstrip() + " " + b.html
                    out = out[:i + 1] + mid + out[k + 1:]           # the notes follow the paragraph
                    break
        i += 1
    return out


def _continue_refs(blocks):
    """A reference whose last line was pushed into a new paragraph (e.g., by a stacked sub/superscript
    such as UO2 2+) is joined back onto its list item."""
    out = []
    for b in blocks:
        prev = out[-1] if out else None
        if b.kind == "para" and prev is not None and prev.kind == "list" and prev.items and \
                re.match(r"^\s*(?:<[^>]+>)*\s*\[\d+\]", prev.items[0]) and \
                not re.search(r"[.)]\s*(?:</a>)?\s*$", re.sub(r"<(?!/a)[^>]+>", "", prev.items[-1])) and \
                not re.match(r"^\s*\[\d+\]", b.text or "") and b.page in (prev.page, prev.page + 1):
            last = prev.items[-1]
            cont = b.html or html.escape(b.text)
            m = re.match(r"^\s*(\d)\s+", cont)
            if m and re.search(r"<sup>[^<]*</sup>\s*$", last):     # stacked subscript: UO<sup>2+</sup> + "2" -> UO<sub>2</sub><sup>2+</sup>
                last = re.sub(r"(<sup>[^<]*</sup>)\s*$", f"<sub>{m.group(1)}</sub>\\1", last)
                cont = cont[m.end():]
            prev.items[-1] = last.rstrip() + " " + cont
            continue
        out.append(b)
    return out


def _rejoin_split_words(blocks, doc_lang="en"):
    """Rejoin words that letter-spacing split in two ('h omepage' -> 'homepage'): only when the joined form is a
    dictionary word and one of the pieces is not."""
    from .audit import _SPELL

    def fix(t):
        def j(m):
            a, b = m.group(1), m.group(2)
            w = (a + b).lower()
            if sum(ch.isupper() for ch in a) > 1:
                return m.group(0)                        # "STR and" is an abbreviation and a word, not "STRand"
            if w in _SPELL and (b.lower() not in _SPELL or (len(a) > 1 and a.lower() not in _SPELL)):
                return a + b
            return m.group(0)
        # text nodes only, never inside tags or URLs
        return re.sub(r"(?<![\w/.:-])([A-Za-z]{1,12}) ([a-z]{2,15})(?![\w/.-])", j, t)

    def fix_html(h):
        return re.sub(r">([^<]+)<", lambda m: ">" + fix(m.group(1)) + "<", ">" + h + "<")[1:-1]
    from . import language

    def english(t):
        # the joined form must be an English word, so only English passages are rejoined ("cita del" is not
        # "citadel" in Spanish, nor "tous les" "tousles" in French)
        lang = language.detect(t) if len(t or "") >= 40 else None
        return (lang or doc_lang) == "en"
    for b in blocks:
        if b.kind in ("para", "heading") and b.text:
            if not english(b.text):
                continue
            b.text = fix(b.text)
            if b.html:
                b.html = fix_html(b.html)
        elif b.kind == "list":
            b.items = [fix_html(x) if english(re.sub(r"<[^>]+>", "", x)) else x for x in b.items]
    return blocks


_DOTS = re.compile(r"[\s.·…]*[.·…][\s.·…]*")
_PAGE_NO = re.compile(r"[ivxlcdm]+|\d{1,4}", re.I)


def _toc_tables(blocks):
    """A printed table of contents whose dot leaders were read as a ruled grid comes out as a "table" with a
    cell for every dot ("1.1 | Background and main results . . . | . | . | … | 2"): 20 or more columns that
    run off the page, read by a screen reader as "dot, dot, dot". Such a table (many cells that are only
    dots, and most rows ending in a page number) becomes the same contents list a dot-leader paragraph
    becomes: "1.1 Background and main results – page 2". Its title row ("Contents", often read as a header
    row) stays as a paragraph before the list. Pieces of one contents (columns, pages) become one list, in
    page-number order; a page number or page-foot line printed between them moves after the list. No words
    are dropped; the dots are layout."""
    out = []
    for b in blocks:
        toc = _toc_from_table(b) if b.kind == "table" else None
        if toc is None:
            out.append(b)
            continue
        title, entries = toc
        # the previous piece of the same contents, with at most 3 paragraphs (a page number, a page-foot
        # licence line) printed between them: those move after the joined list
        prev = next((i for i in range(len(out) - 1, max(-1, len(out) - 5), -1) if out[i].kind == "toc"), None)
        if not title and prev is not None and all(x.kind == "para" for x in out[prev + 1:]):
            between = out[prev + 1:]
            del out[prev + 1:]
            out[prev].items = _by_page(out[prev].items + entries)
            out.extend(between)
            continue
        if title:
            out.append(Block("heading", text=title, html=html.escape(title), page=b.page, level=0))
        out.append(Block("toc", items=_by_page(entries), page=b.page))
    # the title ("Contents") is a heading at the level of the document's first section heading, so it never
    # comes before a higher level (checkers fail an H2 before the first H1)
    # (after the article's title, an H1, that is the level of the next section heading, so not a second H1)
    top = min((x.level for x in out if x.kind == "heading" and x.level), default=1)
    for n, x in enumerate(out):
        if x.kind == "heading" and x.level == 0:
            seen_h1 = any(y.kind == "heading" and y.level == 1 for y in out[:n])
            nxt = next((y.level for y in out[n + 1:] if y.kind == "heading" and y.level), top)
            x.level = max(nxt, 2) if seen_h1 else top
    return out


_CONTROLS = re.compile(r"[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _strip_controls(blocks):
    """Math fonts often map the pieces of big brackets and radicals to control characters (\\x02, \\x03, …).
    They print as part of a drawn symbol, are not text, and a screen reader may read them as "control" or
    garbage. They are taken out of every block's text. (\\x00 is kept: the tool marks inline icons with it.)"""
    def sub(v):
        # a space, not nothing: the code stood for a drawn symbol between two pieces of text
        return re.sub(r"(?<=\S) {2,}(?=\S)", " ", _CONTROLS.sub(" ", v)).strip() if _CONTROLS.search(v) else v

    def fix(v):
        if isinstance(v, str):
            return sub(v)
        if isinstance(v, list):
            return [fix(x) for x in v]
        if isinstance(v, tuple):
            return tuple(fix(x) for x in v)
        return v
    for b in blocks:
        for f in ("text", "html", "caption", "alt"):
            v = getattr(b, f, None)
            if isinstance(v, str) and _CONTROLS.search(v):
                setattr(b, f, sub(v))
        b.items = fix(b.items)
        b.rows = fix(b.rows)
        if getattr(b, "header_spans", None):              # header cells too ("\x02θ\x04˜Tit(m)+" read as header)
            b.header_spans = fix(b.header_spans)
        if getattr(b, "caption_html", None):
            b.caption_html = sub(b.caption_html)
    # a line that held only such codes (pieces of a drawn sum or bracket) leaves an empty paragraph: dropped
    return [b for b in blocks if not (b.kind == "para" and not (b.text or "").strip()
                                      and not re.sub(r"<[^>]+>", "", b.html or "").strip() and "<img" not in (b.html or ""))]


def _by_page(entries):
    """Contents entries in page order (a stable sort), when every entry has a page number."""
    pages = [re.search(r"– page (\d+)$", e) for e in entries]
    if not all(pages):
        return entries
    return [e for _, e in sorted(zip([int(m.group(1)) for m in pages], entries), key=lambda x: x[0])]


def _toc_from_table(b):
    """(title, entries) if table block b is a dot-leader contents page read as a grid, else None."""
    if len(b.rows) < 3:
        return None
    cells = [(c or "").strip() for r in b.rows for c in r]
    filled = [c for c in cells if c]
    dots = [c for c in filled if _DOTS.fullmatch(c)]
    rows = [[c.strip() for c in r if (c or "").strip() and not _DOTS.fullmatch(c.strip())] for r in b.rows]
    paged = [r for r in rows if len(r) >= 2 and _PAGE_NO.fullmatch(r[-1])]
    if not filled or len(dots) < max(6, 0.25 * len(filled)) or len(paged) < 0.6 * len([r for r in rows if r]):
        return None
    title = " ".join(t.strip() for hrow in (getattr(b, "header_spans", None) or [])
                     for t, *_ in sorted(hrow, key=lambda c: c[1]) if t.strip())
    if re.match(r"\d", title) or _PAGE_NO.fullmatch(title.split()[-1] if title else "x"):
        title = ""      # a header row that is really an entry ("4.2 Kähler geometry … 66") is in the rows
    entries = []
    for r in rows:
        if not r:
            continue
        if len(r) >= 2 and _PAGE_NO.fullmatch(r[-1]):
            entries.append(f"{_strip_leader(' '.join(r[:-1]))} – page {r[-1]}")
        elif not entries and len(r) == 1:
            title = (title + " " + r[0]).strip()
        else:
            entries.append(_strip_leader(" ".join(r)))
    return title, entries


def _strip_leader(t):
    """Drop a dot leader (". . . ." or a lone " .") at the end of a contents entry."""
    return re.sub(r"(?:\s*[.·…]){2,}\s*$|\s+[.·…]\s*$", "", t).strip()


def _drop_toc_leaders(blocks):
    """Collapse dot-leader table-of-contents lines into a single TOC list."""
    out = []
    for b in blocks:
        if b.kind == "para" and re.search(r"\.{6,}\s*\d+\s*$", b.text):
            entries = [f"{lab.strip()} – page {num}" for lab, num in
                       re.findall(r"(.+?)\s*\.{4,}\s*(\d+)\s*", b.text)] or [re.sub(r"\s*\.{4,}\s*", " – page ", b.text)]
            if out and out[-1].kind == "toc":
                out[-1].items.extend(entries)
            else:
                out.append(Block("toc", items=entries, page=b.page))
        else:
            out.append(b)
    return out


def _leader_lines(rows) -> bool:
    """Rows that are a form's numbered lines run out to their amounts with dot leaders ("21  Add lines 19 and
    20 . . . . . ."), set in columns only by the leaders: text, not a table. Half or more of the rows have a cell
    holding nothing but leader dots."""
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    dots = sum(1 for r in rows if any(re.fullmatch(r"(?:\s*[.\u2026])+\s*", re.sub("<[^>]+>", "", c or ""))
                                      for c in r))
    return len(rows) >= 2 and dots >= 0.5 * len(rows)


def _may_have_rules(page, boxes=False) -> bool:
    """Could this page have a ruled table? False only when its drawings can't give the two upright and two level
    lines a table needs (a page of plain text). A quick look with PyMuPDF, so that pdfplumber, which reads every
    character of a page before it can list the page's lines, is opened only for pages that may have one. It errs on
    the side of yes: every rectangle counts both ways, and a line counts when it is nearly upright or nearly level."""
    v = h = 0
    try:
        for d in page.get_cdrawings():
            for it in d.get("items") or ():
                kind = it[0]
                if kind in ("re", "qu") or (kind == "c" and boxes):
                    v += 2
                    h += 2
                elif kind == "l":
                    (x0, y0), (x1, y1) = it[1], it[2]
                    v += abs(x0 - x1) <= 0.5
                    h += abs(y0 - y1) <= 0.5
                if v >= 2 and h >= 2:
                    return True
    except Exception:       # noqa: BLE001 - when in doubt, look properly
        return True
    return False


def _ruled_tables(ppage, boxes=False):
    """pdfplumber tables using only thin rules (ignores cell shading / highlight boxes). boxes (a page with form
    boxes): outlined boxes count as cell borders too, so a grid of drawn answer cells is read as a table."""
    # rules, and outlined boxes with no fill (a grid of drawn cells, as on forms); shaded boxes are not borders
    thin = [r for r in ppage.rects if r["width"] < 2.5 or r["height"] < 2.5
            or (boxes and r.get("stroke") and not r.get("fill") and r["width"] < 0.9 * float(ppage.width))]
    v = [e for r in thin for e in pdfplumber.utils.rect_to_edges(r) if e["orientation"] == "v"]
    h = [e for r in thin for e in pdfplumber.utils.rect_to_edges(r) if e["orientation"] == "h"]
    v += [e for e in ppage.edges if e["object_type"] == "line" and e["orientation"] == "v"]
    h += [e for e in ppage.edges if e["object_type"] == "line" and e["orientation"] == "h"]
    # an outlined box drawn as a closed path (no fill) is a cell border too
    for c in ppage.curves if boxes else []:
        if c.get("stroke") and not c.get("fill") and len(c.get("pts") or []) <= 6 \
                and c["x1"] - c["x0"] < 0.9 * float(ppage.width):
            for e in pdfplumber.utils.curve_to_edges(c):
                (v if e["orientation"] == "v" else h if e["orientation"] == "h" else []).append(e)
    if len(v) < 2 or len(h) < 2:
        return []
    try:
        return ppage.find_tables({"vertical_strategy": "explicit", "horizontal_strategy": "explicit",
                                  "explicit_vertical_lines": v, "explicit_horizontal_lines": h,
                                  "snap_tolerance": 3, "join_tolerance": 3})
    except Exception:
        return []


def _split_stacked_tables(rows, cells):
    """pdfplumber joins ruled tables whose borders touch (a narrow table sitting on a full-width
    one) into one grid. Split it where the rows' horizontal extent changes."""
    def extent(crow):
        cs = [c for c in crow if c is not None]
        return (min(c.x0 for c in cs), max(c.x1 for c in cs)) if cs else None
    groups = []
    for row, crow in zip(rows, cells):
        e = extent(crow)
        if groups and (e is None or groups[-1][2] is None or
                       (abs(e[0] - groups[-1][2][0]) < 6 and abs(e[1] - groups[-1][2][1]) < 6)):
            groups[-1][0].append(row); groups[-1][1].append(crow)
            if groups[-1][2] is None:
                groups[-1][2] = e
        else:
            groups.append([[row], [crow], e])
    if len(groups) < 2 or any(len(g[0]) < 2 for g in groups):
        return [(rows, cells)]                           # one table (or a ragged row): leave as found
    return [(g[0], g[1]) for g in groups]


def _cell_html(lines, rect, links, hl_rects):
    inside = [L for L in lines
              if pymupdf.Point((L["bbox"].x0 + L["bbox"].x1) / 2, (L["bbox"].y0 + L["bbox"].y1) / 2) in rect]
    inside.sort(key=lambda L: (round(L["bbox"].y0), L["bbox"].x0))
    out = []
    prev = None
    cur = None
    pending = False
    lone = None
    for L in inside:
        h, t = _line_html(L, links, hl_rects)
        if re.fullmatch(rf"\s*[{re.escape(BULLETS)}]\s*", L["text"]):
            pending = True; lone = h; continue
        is_b = pending or re.match(rf"^\s*[{re.escape(BULLETS)}]\s+", L["text"])
        h = re.sub(rf"^\s*(?:<[^>]+>)*\s*[{re.escape(BULLETS)}]\s*(?:</[^>]+>)*\s*", "", h) if is_b else h
        gap = L["bbox"].y0 - prev["bbox"].y1 if prev else 0
        if is_b:
            cur = ["li", h]; out.append(cur)
        elif cur is not None and gap < 6 and not (cur[0] == "li" and L["bbox"].x0 < prev["bbox"].x0 - 4):
            cur[1] = _join_html(cur[1], h)
        else:
            cur = ["p", h]; out.append(cur)
        pending = False
        prev = L
    if pending and not out:
        out = [["p", lone]]           # a dash alone in its cell is the cell's text (an empty value), not a bullet
    html_out, k = "", 0
    while k < len(out):
        if out[k][0] == "li":
            lis = []
            while k < len(out) and out[k][0] == "li":
                lis.append(f"<li>{out[k][1]}</li>"); k += 1
            html_out += "<ul>" + "".join(lis) + "</ul>"
        else:
            html_out += (f"<p>{out[k][1]}</p>" if len(out) > 1 else out[k][1]); k += 1
    return html_out


def _join_html(a, b):
    """Join two wrapped lines of inline HTML, resolving a line-end hyphen."""
    ta = re.sub("<[^>]+>", "", a).rstrip()
    tb = re.sub("<[^>]+>", "", b).lstrip()
    m_h = re.search(r"([A-Za-z0-9]+)-$", ta)
    m_n = re.match(r"([A-Za-z0-9]+)", tb)
    if m_h and m_n:
        keep = True if not m_n.group(1)[0].islower() else _keep_hyphen(m_h.group(1), m_n.group(1))
        return re.sub(r"-((?:</[a-z]+>)*)\s*$", ("-" if keep else "") + r"\1", a.rstrip()) + b.lstrip()
    return a + " " + b


def _cells_bold(lines, rects):
    spans = [s for L in lines for s in L["spans"] if s["text"].strip()
             and any(pymupdf.Point((s["bbox"][0] + s["bbox"][2]) / 2, (s["bbox"][1] + s["bbox"][3]) / 2) in r for r in rects)]
    return bool(spans) and all(is_bold(s) for s in spans)


DISPOSITIONS = []
COMPOSITES = []       # (page, rect) of figures cut whole from several pictures, drawn lines, and labels


_LIST_END = re.compile(r"(</li>\s*</[uo]l>)\s*$")
_FIRST_P = re.compile(r"^\s*<p>(.*?)</p>", re.S)


def _continues_row(last, first, strip):
    """Is the first row on a new page the rest of the previous page's last row?
    Either its first cell is empty, or it only has text where the previous row's cells have text
    (e.g. the points column is blank) and the previous text stops mid-sentence."""
    a, b = strip(last), strip(first)
    if not b[0]:
        return True
    if any(y and not x for x, y in zip(a, b)):        # text in a column the previous row left empty
        return False
    if not any(x and not y for x, y in zip(a, b)):     # nothing blank where the previous row has text
        return False
    ends = [x for x, y in zip(a, b) if x and y]
    return bool(ends) and not re.search(r"[.!?:;)\]\u201d\"]$", ends[-1])


def _join_cell_html(a, c):
    """Join the two halves of a cell broken by a page break. When the first half ends inside a list item
    and the second starts with a paragraph, that paragraph's words go back into the list item."""
    a, c = (a or "").strip(), (c or "").strip()
    if not a or not c:
        return a or c
    m, p = _LIST_END.search(a), _FIRST_P.match(c)
    if m and p:
        return a[:m.start()] + " " + p.group(1).strip() + m.group(1) + c[p.end():]
    return a + " " + c


def _side_by_side_run(blocks, start, step):
    """The blocks from index start, walking by step (-1 = back from a page's end, +1 = on from a page's top),
    that sit in two side-by-side columns: (left blocks, right blocks) in reading order, or None. Reading order
    gives one column after the other, so the walk meets one column and then the other."""
    page = blocks[start].page
    run, i = [], start
    while 0 <= i < len(blocks) and blocks[i].page == page and blocks[i].kind == "para" \
            and getattr(blocks[i], "rect", None) is not None and not getattr(blocks[i], "footnote", False):
        run.append(blocks[i]); i += step
    if step < 0:
        run.reverse()
    def split(part):
        for k in range(1, len(part)):
            if max(b.rect.x1 for b in part[:k]) + 9 <= min(b.rect.x0 for b in part[k:]):
                return part[:k], part[k:]
        return None
    best = None
    for n in range(2, len(run) + 1):                    # the longest stretch from the page break that splits
        found = split(run[:n] if step > 0 else run[-n:])
        if found:
            best = found
        elif best:
            break
    return best


def _parallel_columns_across_pages(blocks):
    """Text set as two parallel columns (a dialogue in pinyin beside its English) that starts low on one page
    and runs onto the next: each page's part is read left column, then right column, so the reader would hear
    pinyin, English, pinyin, English. Put the two left parts together, then the two right parts.
    Only for ragged lines (one utterance per line, unlike a justified article column), the same column
    positions on both pages, about as many lines on each side, and columns that start below other text on the
    first page and end above other text on the next. A line cut by the page break is joined again."""
    out = list(blocks)
    i = 0
    while i < len(out) - 1:
        a, b = out[i], out[i + 1]
        if a.page + 1 != b.page:
            i += 1; continue
        upper = _side_by_side_run(out, i, -1)
        lower = _side_by_side_run(out, i + 1, +1)
        if not upper or not lower:
            i += 1; continue
        (l1, r1), (l2, r2) = upper, lower
        first = out.index(l1[0])
        last = out.index(r2[-1])
        before = first > 0 and out[first - 1].page == a.page
        after = last + 1 < len(out) and out[last + 1].page == b.page
        lines = lambda bs: sum((getattr(x, "line_ws", None) or [x.rect.width] for x in bs), [])
        ws = lines(l1 + l2) + lines(r1 + r2)
        nl = lambda bs: len(lines(bs))
        if not (before and after
                and abs(min(x.rect.x0 for x in l1) - min(x.rect.x0 for x in l2)) < 6
                and abs(min(x.rect.x0 for x in r1) - min(x.rect.x0 for x in r2)) < 6
                and abs(nl(l1) - nl(r1)) <= 1 and abs(nl(l2) - nl(r2)) <= 1
                and len(ws) >= 6 and statistics.median(ws) < 0.85 * max(ws)
                and min(x.rect.y0 for x in r1) < max(x.rect.y1 for x in l1)
                and min(x.rect.y0 for x in r2) < max(x.rect.y1 for x in l2)):
            i += 1; continue
        joined = []
        for top, rest in ((l1, l2), (r1, r2)):
            end, cont = top[-1], rest[0]
            if not re.search(r"[.!?:;\u3002\uff01\uff1f]$", end.text.rstrip()):   # a line cut by the page break
                end.text = end.text.rstrip() + " " + cont.text
                end.html = (end.html or "").rstrip() + " " + (cont.html or "")
                end.last_page = cont.page
                rest = rest[1:]
            joined += top + rest
        out[first:last + 1] = joined
        i = first + len(joined)
    return out


def _merge_split_tables(blocks):
    out = []
    for b in blocks:
        prev = out[-1] if out else None
        if (b.kind == "table" and prev is not None and prev.kind == "table"
                and b.page == getattr(prev, "last_page", prev.page) + 1 and len(b.rows[0]) == len(prev.rows[0])):
            rows = b.rows
            strip = lambda r: [re.sub("<[^>]+>", "", c or "").strip().lower() for c in r]
            if prev.header_rows and strip(rows[0]) == strip(prev.rows[0]):
                DISPOSITIONS.append({"category": "table header row repeated after a page break",
                                     "text": " ".join(re.sub("<[^>]+>", " ", html.unescape(c or "")) for c in rows[0]),
                                     "page": b.page})
                rows = rows[1:]                         # repeated header row
            if rows and prev.rows and _continues_row(prev.rows[-1], rows[0], strip):
                last = prev.rows[-1]                    # a cell that broke across the page
                prev.rows[-1] = [_join_cell_html(a, c) for a, c in zip(last, rows[0])]
                rows = rows[1:]
            prev.rows.extend(rows)
            prev.last_page = b.page
            prev.continued = getattr(prev, "continued", 1) + 1
            continue
        out.append(b)
    return out


PLACED_OBJECTS = False


def _merge_baseline_fragments(lines, table_rects, W, margin_mode, small_imgs=(), cuts=()):
    """Join line pieces that share a baseline and are separated by a small gap (e.g. around an inline icon)."""
    def in_table(L):
        c = pymupdf.Point((L["bbox"].x0 + L["bbox"].x1) / 2, (L["bbox"].y0 + L["bbox"].y1) / 2)
        return any(c in tr for tr in table_rects)
    keep = [L for L in lines if in_table(L) or (margin_mode and L["bbox"].x0 > 0.74 * W)]
    free = [L for L in lines if L not in keep]
    mid = {id(L): (L["bbox"].y0 + L["bbox"].y1) / 2 for L in free}
    body = Counter(round(s["size"], 1) for L in free for s in L["spans"] if s["text"].strip()).most_common(1)
    body = body[0][0] if body else 10
    xkey = {id(L): L["bbox"].x0 for L in free}
    glued = set()
    # A radical sign or a big operator (∫, ∑), or a tiny raised/lowered piece of a formula (the "n − 2" over "n" of an exponent, a
    # subscript "j" under it), can be stored as a line of its own. When the PDF stores such pieces between
    # two parts of one text line, they belong inside that line, in the PDF's own order, not before or
    # after the whole line (which is where sorting by height puts them).
    def tiny(L, bracketed=False):
        sp = [s_ for s_ in L["spans"] if s_["text"].strip()]
        t = _clean(L["text"])
        # (after a big bracket drawn as its own piece, the rest of an inline fraction or exponent: "(𝐿𝑗" over
        # "𝑇𝑗", then "2 · 𝑇" with a raised 2)
        small = [s_ for s_ in sp if s_["size"] <= 0.86 * body]
        return bool(sp) and (re.fullmatch(r"\s*[√∛∜∫∬∭∮∑∏∐⋃⋂]+\s*", L["text"]) is not None
                             or len(t) <= 4 and all(s_["size"] <= 0.86 * body for s_ in sp)
                             or bracketed and len(t) <= 5 and bool(small) and not re.search(r"[A-Za-z]{2,}", t))
    # (an inline bracket a little taller than the line: a display formula's tall brackets are another matter)
    brk = lambda L: re.search(r"[\x01-\x1f]", L["text"]) is not None and len(_clean(L["text"])) <= 4 \
        and L["bbox"].height <= 2 * body
    by_seq = sorted((L for L in free if "seq" in L), key=lambda L: L["seq"])
    i = 0
    while i < len(by_seq):
        j, bracketed = i + 1, False
        while j < len(by_seq) and (brk(by_seq[j]) or tiny(by_seq[j], bracketed)):
            bracketed = bracketed or brk(by_seq[j])
            j += 1
        if j > i + 1 and j < len(by_seq):
            A, B, run = by_seq[i], by_seq[j], by_seq[i + 1:j]
            ab = A["bbox"]
            bb = B["bbox"]
            if B["seq"] - A["seq"] <= j - i + 2 and abs(mid[id(A)] - mid[id(B)]) < 3 and bb.x0 >= ab.x1 - 4 \
                    and all(ab.x1 - 4 <= r["bbox"].x0 and r["bbox"].x1 <= bb.x0 + 2 * body for r in run) \
                    and all(r["bbox"].y1 >= ab.y0 - 0.6 * body and r["bbox"].y0 <= ab.y1 + 0.6 * body for r in run):
                for t, r in enumerate(run, 1):
                    mid[id(r)] = mid[id(A)]
                    xkey[id(r)] = ab.x1 + 0.01 * t
                    glued.add(id(r))
                xkey[id(B)] = max(xkey[id(B)], ab.x1 + 0.01 * (len(run) + 1))
                mid[id(B)] = mid[id(A)]
                glued.add(id(B))
            elif B["seq"] - A["seq"] <= j - i + 2 and all(
                    abs(r["bbox"].x0 - bb.x0) <= 2 * body and r["bbox"].y1 >= bb.y0 - 0.6 * body
                    and r["bbox"].y0 <= bb.y1 for r in run):
                # the pieces open the line (a "√" and a numerator at the start of a line): they go first
                for t, r in enumerate(run):
                    mid[id(r)] = mid[id(B)]
                    xkey[id(r)] = min(r_["bbox"].x0 for r_ in run + [B]) - 0.01 * (len(run) - t)
                    if t:
                        glued.add(id(r))
                glued.add(id(B))
            i = j
            continue
        i += 1
    # One row of a display formula with fractions (unnumbered, so not cut out as an equation) is stored as
    # several overlapping pieces at different heights: "( 1" then "16 𝑦" then "𝛼𝛽 𝑑𝑟 − 3". Read top to bottom
    # they come apart into separate lines; kept in the PDF's own order they read as printed.
    def mathy(L):
        t = _clean(L["text"])
        return bool(t) and not re.search(r"[A-Za-z]{4,}", t) and re.search(r"[\U0001D400-\U0001D7FF\u0370-\u03FF\u2200-\u22FF]", t)
    i = 0
    while i < len(by_seq):
        A = by_seq[i]
        if id(A) in glued or not mathy(A):
            i += 1
            continue
        band = pymupdf.Rect(A["bbox"])
        j = i + 1
        while j < len(by_seq) and by_seq[j]["seq"] == by_seq[j - 1]["seq"] + 1 and id(by_seq[j]) not in glued \
                and mathy(by_seq[j]) and by_seq[j]["bbox"].y0 < band.y1 - 1 and by_seq[j]["bbox"].y1 > band.y0 + 1 \
                and by_seq[j]["bbox"].x0 >= band.x0 - 2:
            band |= by_seq[j]["bbox"]
            j += 1
        run = by_seq[i:j]
        if len(run) >= 2 and max(abs(mid[id(r)] - mid[id(A)]) for r in run) >= 0.3 * body and band.height <= 3 * body:
            row = sorted(mid[id(r)] for r in run)[len(run) // 2]
            for t, r in enumerate(run):
                mid[id(r)] = row
                xkey[id(r)] = band.x0 + 0.01 * t
                if t:
                    glued.add(id(r))
        i = max(j, i + 1)
    # Stacked scripts split a text line: the PDF ends one line with a raised piece (the prime of w′, the 2 of
    # C²) and starts the next, stored right after it, with the lowered piece printed under it (the 2 of w′₂,
    # the TN of C²_TN). The next line goes on the same row, right after the first.
    def stacked(A, L):
        sa = [s_ for s_ in A["spans"] if s_["text"].strip()]
        sl = [s_ for s_ in L["spans"] if s_["text"].strip()]
        if not (sa and sl) or sa[-1]["size"] > 0.86 * body or sl[0]["size"] > 0.86 * body:
            return False
        # footnotes in small print: a line that ends in the notes' own text size is not a raised piece, and the
        # next note ("2  Voir ...", its number set smaller than its text) is not a lowered one
        if len(sl) >= 2 and re.fullmatch(r"\s*\d{1,3}\s*", sl[0]["text"]) and sl[0]["size"] < 0.85 * sl[1]["size"] \
                and sa[-1]["size"] >= 0.95 * sl[1]["size"]:
            return False
        k = len(sa) - 1                                  # the raised piece may be several spans ("𝑛", "−", "2")
        while k > 0 and sa[k - 1]["size"] <= 0.86 * body:
            k -= 1
        return L["bbox"].y0 < A["bbox"].y1 - 1 and L["bbox"].y1 > A["bbox"].y0 + 1 \
            and sa[k]["bbox"][0] - 1 <= L["bbox"].x0 < sa[-1]["bbox"][2] + 1 \
            and sl[0]["bbox"][1] > min(s_["bbox"][1] for s_ in sa[k:]) + 1
    # The line stored next that carries on to the right of such a row stays on it too (rounded heights
    # would otherwise put it before the row's start).
    row_x1 = {}
    for A, L in zip(by_seq, by_seq[1:]):
        if L["seq"] != A["seq"] + 1:
            continue
        ax1 = row_x1.get(id(A), A["bbox"].x1)
        if stacked(A, L):
            glued.add(id(L))
        elif id(A) in row_x1 and ax1 - 4 <= L["bbox"].x0 <= ax1 + 1.3 * body \
                and abs(mid[id(A)] - (L["bbox"].y0 + L["bbox"].y1) / 2) < 3:
            pass
        else:
            continue
        mid[id(L)] = mid[id(A)]
        xkey[id(L)] = max(xkey[id(L)], xkey[id(A)] + 0.01)
        row_x1[id(L)] = max(ax1, L["bbox"].x1)
        row_x1.setdefault(id(A), ax1)
    # A big operator stored on its own with its limits as tiny lines above and below it (a slide's
    # "ΔPE = −∫_A^B F⃗⋅ds⃗"): the operator, its lower then upper limit, and the pieces just left and right of it
    # are one row, in that order
    for O in [L for L in free if PLACED_OBJECTS and re.fullmatch(r"\s*[∫∑∏∮]\s*", L["text"]) and id(L) not in glued]:
        ob = O["bbox"]
        h = ob.height
        lims = [L for L in free if L is not O and len(_clean(L["text"])) <= 4 and L["bbox"].height <= 0.6 * h
                and L["bbox"].x0 >= ob.x0 - 0.5 * h and L["bbox"].x1 <= ob.x1 + 0.5 * h
                and (-0.3 * h <= ob.y0 - L["bbox"].y1 <= 0.3 * h or -0.3 * h <= L["bbox"].y0 - ob.y1 <= 0.3 * h)]
        lower = [L for L in lims if L["bbox"].y0 > (ob.y0 + ob.y1) / 2]
        upper = [L for L in lims if L["bbox"].y1 < (ob.y0 + ob.y1) / 2]
        if len(lower) > 1 or len(upper) > 1 or not lims:
            continue
        x1 = max([ob.x1] + [L["bbox"].x1 for L in lims])
        near = lambda L: L is not O and L not in lims and L["bbox"].y0 < ob.y1 and L["bbox"].y1 > ob.y0 \
            and ob.y0 - 2 <= (L["bbox"].y0 + L["bbox"].y1) / 2 <= ob.y1 + 2
        left = [L for L in free if near(L) and ob.x0 - h <= L["bbox"].x1 <= ob.x0 + 1]
        right = [L for L in free if near(L) and x1 - 1 <= L["bbox"].x0 <= x1 + h]
        if not left and not right:
            continue
        A = max(left, key=lambda L: L["bbox"].x1) if left else None
        row = mid[id(A)] if A else mid[id(O)]
        base = xkey[id(A)] if A else xkey[id(O)]
        seq = [O] + lower + upper + ([min(right, key=lambda L: L["bbox"].x0)] if right else [])
        for t, L in enumerate(seq, 1):
            mid[id(L)] = row
            xkey[id(L)] = base + 0.01 * t
            glued.add(id(L))
    # A formula set as one taller object inside a text line (a slide's "F⃗ = ma⃗" opening a bullet, "∫ F⃗⋅ds⃗" in
    # the middle of one): its middle sits a little above or below the line's, enough to sort it out of the line.
    # When a line of text ends right before it, on a row inside its height, it takes that line's row, and so
    # does a line that starts right after it
    def formula_object(L):
        t = _clean(L["text"])
        return bool(t) and not re.search(r"[A-Za-z]{4,}", t) and re.search(r"[\u20d7\u2192∫∑=⋅·±×]", t) is not None
    by_x = sorted(free, key=lambda L: L["bbox"].x0)
    for F in [L for L in free if PLACED_OBJECTS and formula_object(L) and id(L) not in glued]:
        fb = F["bbox"]
        inside = lambda L: fb.y0 - 1 <= mid[id(L)] <= fb.y1 + 1 and fb.height >= 1.2 * L["bbox"].height
        size = lambda L: max((s_["size"] for s_ in L["spans"] if s_["text"].strip()), default=body)
        left = [A for A in by_x if A is not F and inside(A) and fb.x0 - 1.5 * size(A) <= A["bbox"].x1 <= fb.x0 + 2]
        if not left:
            continue
        A = max(left, key=lambda A: A["bbox"].x1)
        mid[id(F)] = mid[id(A)]
        xkey[id(F)] = max(xkey[id(F)], xkey[id(A)] + 0.01)
        right = [B for B in by_x if B is not F and inside(B) and fb.x1 - 2 <= B["bbox"].x0 <= fb.x1 + 1.5 * size(B)]
        if right:
            B = min(right, key=lambda B: B["bbox"].x0)
            mid[id(B)] = mid[id(A)]
            glued.add(id(B))
        glued.add(id(F))
    free.sort(key=lambda L: (round(mid[id(L)]), xkey[id(L)]))
    out = []
    for L in free:
        if out:
            A = out[-1]
            ya, yb = mid.get(id(A), (A["bbox"].y0 + A["bbox"].y1) / 2), mid[id(L)]
            gap = L["bbox"].x0 - A["bbox"].x1
            size = max((s["size"] for s in A["spans"]), default=10)
            icon_between = any(r.x0 >= A["bbox"].x1 - 2 and r.x1 <= L["bbox"].x0 + 2 and abs((r.y0 + r.y1) / 2 - ya) < size
                               for r in small_imgs)
            across = any(A["bbox"].x0 < c <= L["bbox"].x0 + 3 for c in cuts)    # neighbouring column, not a fragment
            forced = id(L) in glued and abs(ya - yb) < 3
            if forced or abs(ya - yb) < 3 and -1 <= gap and not across and (gap < 1.3 * size or (icon_between and gap < 90)):
                A = dict(A)
                last = dict(A["spans"][-1])
                if not last["text"].endswith(" ") and not L["spans"][0]["text"].startswith(" ") \
                        and (gap > 0.1 * size or forced):
                    last["text"] = last["text"] + " "
                A["spans"] = A["spans"][:-1] + [last] + L["spans"]
                A["text"] = A["text"] + " " + L["text"]
                A["bbox"] = pymupdf.Rect(A["bbox"]) | L["bbox"]
                mid[id(A)] = ya
                out[-1] = A
                continue
        out.append(L)
    return out + keep


GRADE = re.compile(r"^[A-F][+\-\u2013]?$")


def _script_cells(b, rect, lines, links, hl_rects):
    """A table cell that holds a formula with raised or lowered parts ("θ̂" with "ΔT̃it(m)+" set small below
    it, a climate paper's row labels): the cell keeps those marks, as the same formula does in the text, so the
    formula can be read as math. Only such cells change; the table's cells become HTML (the others escaped)."""
    spans = [s for L in lines if L["bbox"].intersects(rect) for s in L["spans"] if s["text"].strip() and "origin" in s]
    if not spans or not any(re.search(r"[\u0370-\u03ff\u02c6\u02dc]", c or "") for r in b.rows for c in r):
        return
    by_line = [[s for s in L["spans"] if s["text"].strip() and "origin" in s] for L in lines if L["bbox"].intersects(rect)]
    found = {}
    used = set()
    for ri, r in enumerate(b.rows):
        for ci, c in enumerate(r):
            if not c or len(c) > 40 or not re.search(r"[\u0370-\u03ff\u02c6\u02dc]", c):
                continue
            want = re.sub(r"\s+", "", c)
            hit = None
            for li, ss in enumerate(by_line):
                for a in range(len(ss)):
                    if (li, a) in used:
                        continue
                    t = ""
                    for e in range(a, len(ss)):
                        t += re.sub(r"\s+", "", ss[e]["text"])
                        if not want.startswith(t):
                            break
                        if t == want:
                            hit = (li, a, e + 1)
                            break
                    if hit:
                        break
                if hit:
                    break
            if not hit:
                continue
            li, a, e = hit
            run = by_line[li][a:e]
            box = pymupdf.Rect(run[0]["bbox"])
            for x in run:
                box |= x["bbox"]
            h = _line_html({"spans": run, "bbox": box, "text": "".join(x["text"] for x in run)}, links, hl_rects)[0]
            if "<sub>" in h or "<sup>" in h:
                used.add((li, a))
                found[(ri, ci)] = h.strip()
    if not found:
        return
    b.rows = [[found.get((ri, ci), html.escape(c) if isinstance(c, str) else c) for ci, c in enumerate(r)]
              for ri, r in enumerate(b.rows)]
    b.html_cells = True
    b.script_cells = True                # (its numbers stay its text: math_rules.read)


def _widen_lone_boxes(blocks):
    """A form's answer box alone in a table cell, with an empty cell just before it in its row (a dense form grid
    such as the 1040's dependents: the box sits a column right of its own): the box takes that cell too, so it
    has the width of both, not that of a column holding nothing else."""
    for b in blocks:
        if b.kind != "table" or not getattr(b, "html_cells", False):
            continue
        for row in b.rows:
            # a row holding one box and nothing else (the 1040's account number over a grid of digit columns)
            only = sum(1 for c in row if c) == 1
            for i in range(1, len(row)):
                if not (row[i] and FIELD_TOKEN.fullmatch(row[i].strip())):
                    continue
                k = i - 1
                while k > 0 and row[k] is None:          # (the cell before may span several columns)
                    k -= 1
                start = k if row[k] == "" else i
                end = i
                if only:                                  # nothing else in its row: the whole row is the box's
                    start, end = 0, len(row) - 1
                if (start, end) != (i, i):
                    row[start] = row[i]
                    for x in range(start + 1, end + 1):
                        row[x] = None


def _fix_headerless_tables(blocks):
    """Data tables need header cells. Grade-scale grids (A | 93-100 | A- | 90-<93 ...) are reshaped into
    a two-column table with headers; other header-less tables get row headers and a review flag."""
    for b in blocks:
        if b.kind != "table" or b.header_rows:
            continue
        txt = lambda c: re.sub("<[^>]+>", "", c or "").strip()
        cells = [[txt(c) for c in r if txt(c)] for r in b.rows]
        flat = [c for r in cells for c in r]
        labels = flat[0::2]
        if flat and len(flat) % 2 == 0 and all(GRADE.match(x) for x in labels) and \
                all(re.search(r"\d", x) for x in flat[1::2]):
            # keep the grid exactly as printed; each grade label becomes the header of the score beside it
            b.pair_headers = True
            b.review_note = "Grade-scale grid: each grade is marked as the header for the score next to it."
        else:
            b.row_headers = True
            b.needs_review = True
            b.review_note = "Table had no header row; first column marked as row headers. Verify."
    return blocks


def _label_value_groups(blocks):
    """Runs of >=3 (short heading + short values) on one page, e.g. a cover sidebar
    (Product / Level / Authors ...), become a definition list instead of a stack of headings."""
    out, i = [], 0
    while i < len(blocks):
        groups, j = [], i
        while j < len(blocks) and blocks[j].kind == "heading" and blocks[j].level >= 2 and len(blocks[j].text) <= 25:
            vals, k = [], j + 1
            while k < len(blocks) and blocks[k].kind == "para" and len(blocks[k].text) <= 60 and blocks[k].page == blocks[j].page:
                vals.append(blocks[k].html or html.escape(blocks[k].text)); k += 1
            if not vals or k - j > 4:
                break
            groups.append((re.sub("<[^>]+>", "", blocks[j].text).strip(), vals))
            j = k
        if len(groups) >= 3:
            dl = Block("dl", items=groups, page=blocks[i].page)
            out.append(dl)
            i = j
        else:
            out.append(blocks[i]); i += 1
    return out


CONTINUES = "+\u2212-\u00d7\u00b7\u00b1"
RELATION = re.compile("[=\u2264\u2265<>\u2248\u2261\u223c\u2260]")


def _continued_number(rr, N, nums, cand, body):
    """The number below, when a row belongs to ITS equation although the number above is nearer. A tall first
    row with no number of its own (a sum with limits) can lie closer to the number of the equation above than
    to its own, which sits on the last row. It goes to the number below only where everything says so: the row
    lies wholly below the upper number's line, the upper number has an equation on its own line, the row ends
    above the lower number and close to it, and the lower number's line begins with a sign that continues an
    equation ("+ ...") and holds no relation sign of its own (so "−Δu = f" is not taken for a last row)."""
    below = [M for M in nums if M["bbox"].y0 > N["bbox"].y0 + 1]
    if not below or rr.y0 < N["bbox"].y1 - 1:
        return None
    M = min(below, key=lambda M: M["bbox"].y0)
    if rr.y1 > M["bbox"].y0 + 1 or M["bbox"].y0 - rr.y1 > 3 * body:
        return None
    def on_line(K):
        b = K["bbox"]
        return [L for L in cand if min(L["bbox"].y1, b.y1) - max(L["bbox"].y0, b.y0) > 0.5 * b.height]
    own = on_line(M)
    if not on_line(N) or not own:
        return None
    first = min(own, key=lambda L: L["bbox"].x0)
    if any(RELATION.search(L["text"]) for L in own):
        return None
    return M if first["text"].strip()[:1] in CONTINUES and first["text"].strip() else None


def _ink(L):
    """Where a line's ink is. A big sign or a tall bracket of a math extension font (∑, a brace two rows high)
    hangs below its baseline, while the PDF's box for it may be one text line high and sit above: a line holding
    only such a piece is then taken from its baseline down, so it counts with the row it is drawn in, not with
    the equation above."""
    from .math_page import ext_font
    text = L["text"].strip()
    sp = [s for s in L["spans"] if s["text"].strip()]
    if not sp or len(text) > 2 or any(ch in "\u02c6\u02dc" or ch.isalnum() for ch in text) \
            or "origin" not in sp[0] or not all(ext_font(s.get("font", "")) for s in sp):
        return L["bbox"]
    b, oy = L["bbox"], sp[0]["origin"][1]
    if b.height > 1.3 * sp[0].get("size", b.height):
        return b                                 # (a box as tall as the piece itself already holds its ink)
    return pymupdf.Rect(b.x0, oy - 1, b.x1, oy - 1 + b.height)


def _one_column_bands(lines, nums, body):
    """Display equations on a one-column page (math papers): the math lines are set in from the left margin
    (centred), prose and lead-in lines ("By definition,", "where") start at the margin or a paragraph indent.
    Each set-in line goes to the nearest equation number above or below it, so one number never takes
    another equation's lines; stacked parts beyond reach (limits, numerators) join the band they touch."""
    wide = [L for L in lines if L["bbox"].width > 0.6 * max(1, max(M["bbox"].x1 for M in lines) - min(M["bbox"].x0 for M in lines))]
    if not wide or not nums:
        return {}
    margin = min(L["bbox"].x0 for L in wide)
    cw = max(L["bbox"].x1 for L in wide) - margin
    num_ids = {id(N) for N in nums}

    def setin(L):
        return id(L) not in num_ids and L["bbox"].width < 0.8 * cw and L["bbox"].x0 > margin + 2.5 * body \
            and not EQNO.fullmatch(_clean(L["text"])) \
            and _word_count(L["text"]) < 4                         # an indented line of words is prose
    cand = [L for L in lines if setin(L)]
    # a piece of a prose line (math inside a sentence) shares its row with words: not a display line
    rowmate = lambda L, M: min(L["bbox"].y1, M["bbox"].y1) - max(L["bbox"].y0, M["bbox"].y0) > \
        0.5 * min(L["bbox"].height, M["bbox"].height)
    # a wide equation can start closer to the margin than a centred one: a line of math only (no words), set
    # in at least a little, on the row of an equation number or of a set-in math line, is part of the display
    def near_margin_math(L):
        # (a wide formula's first sign, "−" or "tr", can sit right at the margin)
        return id(L) not in num_ids and L["bbox"].width < 0.8 * cw \
            and (L["bbox"].x0 > margin + 0.5 * body or (L["bbox"].width < 3 * body and not re.search(
                r"[A-Za-z0-9]", MATH_WORDS.sub(" ", _clean(L["text"]))))) \
            and not _word_count(L["text"], short=False) \
            and not re.search(r"[A-Za-z]{4,}", MATH_WORDS.sub(" ", L["text"])) \
            and not EQNO.fullmatch(_clean(L["text"]))        # ("5Specifically, z" starts a footnote)
    cids = {id(L) for L in cand}
    extra_math = [L for L in lines if id(L) not in cids and near_margin_math(L)]
    grew = True
    while grew and extra_math:
        grew = False
        for L in list(extra_math):
            if any(rowmate(L, M) for M in nums) or any(rowmate(L, M) for M in cand):
                cand.append(L); extra_math.remove(L); grew = True
    ok = {id(L) for L in cand} | num_ids
    cand = [L for L in cand if not any(id(M) not in ok and rowmate(L, M) for M in lines)]
    # a raised piece stored right before or after a sentence's line and touching it (the ∫ of "the
    # integral ∫_D ...") is part of that sentence
    seq_line = {L.get("seq"): L for L in lines if "seq" in L}
    def glued_to_prose(L):
        for dq in (-1, 1):
            M = seq_line.get(L.get("seq", -99) + dq)
            if M is not None and id(M) not in ok and \
                    min(L["bbox"].y1, M["bbox"].y1) - max(L["bbox"].y0, M["bbox"].y0) > -1.5 and \
                    (abs(M["bbox"].x0 - L["bbox"].x1) < 6 or abs(L["bbox"].x0 - M["bbox"].x1) < 6):
                return True
        return False
    cand = [L for L in cand if not glued_to_prose(L)]
    mid = lambda r: (r.y0 + r.y1) / 2
    bands = {id(N): [] for N in nums}
    rects = {id(N): pymupdf.Rect(N["bbox"]) for N in nums}
    left = []
    # pieces of one row (stored one after another in the PDF, overlapping in height: a fraction's numerator,
    # denominator, and the rest of the row) go to the same equation, measured from the whole row
    rows = []
    for L in sorted(cand, key=lambda L: L.get("seq", 0)):
        R = rows[-1] if rows else None
        if R and L.get("seq", -9) == R[-1].get("seq", -99) + 1 and \
                min(_ink(L).y1, _ink(R[-1]).y1) - max(_ink(L).y0, _ink(R[-1]).y0) > 1:
            R.append(L)
        else:
            rows.append([L])
    # rows of a first line with no number of its own go to the number below, but only when one of them holds
    # the equation's relation sign (the limits printed under the row above hold none)
    moved = {}
    def place_rows(first_rows):
        for R in rows:
            rr = pymupdf.Rect(_ink(R[0]))
            for L in R:
                rr |= _ink(L)
            d, N = min(((abs(mid(rr) - mid(N["bbox"])), N) for N in nums), key=lambda t: t[0])
            M = _continued_number(rr, N, nums, cand, body)
            if M is not None:
                moved.setdefault(id(M), []).append(R)
                if id(M) in first_rows:
                    d, N = 0, M
            if d <= 2.2 * body:
                bands[id(N)] += R; rects[id(N)] |= rr
            else:
                left.extend(R)
    place_rows(())
    first_rows = {k for k, RR in moved.items() if any(RELATION.search(L["text"]) for R in RR for L in R)}
    if first_rows:
        for N in nums:
            bands[id(N)] = []; rects[id(N)] = pymupdf.Rect(N["bbox"])
        del left[:]
        place_rows(first_rows)
    # a piece stored right next to a band's piece in the PDF, on the same row, is part of that equation
    # (a numerator at the far end of a tall equation is closer to the next number down)
    band_of = {id(L): k for k, b in bands.items() for L in b}
    seq_at = {L.get("seq"): L for L in lines if "seq" in L}
    def stored_beside():
        changed = True
        while changed:
            changed = False
            for L in list(left):
                for dq in (-1, 1, -2, 2):
                    M = seq_at.get(L.get("seq", -99) + dq)
                    if M is not None and id(M) in band_of and \
                            min(_ink(L).y1, _ink(M).y1) - max(_ink(L).y0, _ink(M).y0) > 0:
                        k = band_of[id(M)]
                        bands[k].append(L); rects[k] |= L["bbox"]; band_of[id(L)] = k; left.remove(L)
                        changed = True
                        break
    stored_beside()
    for _ in range(3):
        for L in list(left):
            for N in nums:
                r = rects[id(N)]
                if bands[id(N)] and L["bbox"].intersects(pymupdf.Rect(r.x0 - 2, r.y0 - 1.2 * body, r.x1 + 2, r.y1 + 1.2 * body)):
                    bands[id(N)].append(L); rects[id(N)] |= L["bbox"]; band_of[id(L)] = id(N); left.remove(L)
                    break
        stored_beside()      # the start of a row that reaches further left than the rows nearer the number
    for k in bands:                                     # keep the page's reading order
        bands[k].sort(key=lambda L: lines.index(L))
    return bands


def equation_image(page, rect, blank=()) -> bytes:
    """The printed equation, cut from the page. EQUATION_IMAGES:
    "vector" (default): an SVG copy of the page's own drawing, for the PDF: sharp at any zoom (the web page
    shows the light picture, an SVG data address being several times larger than the picture);
    "light": a 150 dpi picture, in 16 shades of gray unless the equation has color;
    "sharp": the old 220 dpi color picture."""
    mode = os.environ.get("EQUATION_IMAGES", "vector").strip().lower()
    if mode == "vector":
        try:
            one = pymupdf.open()
            one.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
            p = one[0]
            box = rect * page.derotation_matrix & p.mediabox
            # keep only what is drawn inside the equation's box: everything around it is removed, then cropped
            R = p.mediabox
            # (and the equation number, when a longer line of the equation runs past where it starts)
            inside = [pymupdf.Rect(b) * page.derotation_matrix & box for b in blank]
            for r in (pymupdf.Rect(R.x0, R.y0, R.x1, box.y0), pymupdf.Rect(R.x0, box.y1, R.x1, R.y1),
                      pymupdf.Rect(R.x0, box.y0, box.x0, box.y1), pymupdf.Rect(box.x1, box.y0, R.x1, box.y1), *inside):
                if not r.is_empty:
                    p.add_redact_annot(r)
            p.apply_redactions(images=2, graphics=2, text=0)
            p.set_cropbox(box)
            svg = p.get_svg_image(text_as_path=True)
            if svg.lstrip().startswith("<"):
                # glyph outlines come with 8 decimals: 4 are a thousandth of a point at text size, and the PDF
                # builder has far less to read
                svg = re.sub(r"(\d\.\d{4})\d+", r"\1", svg)
                return svg.encode()
        except Exception:                                 # noqa: BLE001 - fall back to a picture
            pass
        mode = "light"
    if mode == "sharp":
        return _blanked(page.get_pixmap(clip=rect, dpi=220, alpha=False), rect, blank, 220).tobytes("png")
    return _light_png(page, rect, blank)


def _blanked(pm, rect, blank, dpi):
    """White over the parts of a page picture that are not the equation (its number)."""
    z = pymupdf.Matrix(dpi / 72, dpi / 72)
    for b in blank:
        r = pymupdf.Rect(b) & rect
        if not r.is_empty:
            pm.set_rect((r * z).irect & pm.irect, (255, 255, 255))   # (the picture keeps page coordinates)
    return pm


def _light_png(page, rect, blank=()) -> bytes:
    pm = _blanked(page.get_pixmap(clip=rect, dpi=150, alpha=False), pymupdf.Rect(rect), blank, 150)
    from PIL import Image
    import io
    im = Image.frombytes("RGB", (pm.width, pm.height), pm.samples)
    r, g, b = im.split()
    from PIL import ImageChops
    colorful = max(ImageChops.difference(r, g).getextrema()[1], ImageChops.difference(g, b).getextrema()[1]) > 40
    im = im.quantize(32) if colorful else im.convert("L").quantize(16)
    bio = io.BytesIO()
    im.save(bio, "PNG")
    return bio.getvalue()


def _preview(page, rect, img: bytes, blank=()):
    """A picture for the review screen and the optional AI draft, which can't take SVG."""
    if not img.lstrip().startswith(b"<"):
        return None
    return _light_png(page, rect, blank)


# operator names printed upright inside formulas: not words of a sentence
MATH_WORDS = re.compile(r"(?<![A-Za-z])(?:log|ln|exp|sin|cos|tan|sinh|cosh|tanh|mod|min|max|sup|inf|lim|det|dim|"
                        r"Tr|tr|dvol|vol|Re|Im|deg|ker|id|Hom|End|Ric|diag|span|rank|sgn|arg)(?![A-Za-z])")
# an equation number: "(12)", "(3a)", or by section "(2.5)", "(3.291)"
EQNO = re.compile(r"\(\d{1,3}(?:\.\d{1,3}){0,2}[a-z]?\)")


# short words of a sentence; two letters set as an index ("hk", "bn", "ns") are not words
SHORT_WORDS = {"a", "an", "as", "at", "be", "by", "if", "in", "is", "it", "of", "on", "or", "so", "to", "we"}


def _word_count(text, short=True):
    """How many words of a sentence a line holds: runs of three or more letters that are not function names
    ("sin", "max"), plus, with short, the common one- and two-letter words standing alone. Letters set as
    indices ("hu(v) hw(v) bk") are not counted."""
    text = MATH_WORDS.sub(" ", _clean(text))
    n = len(re.findall(r"(?<!\w)[A-Za-z][a-z]{2,}(?!\w)", text))
    if short:
        n += sum(1 for w in re.findall(r"(?<!\S)[A-Za-z]{1,2}(?!\S)", text) if w.lower() in SHORT_WORDS)
    return n


def _inside_lines(band, N, lines, taken):
    """Lines that sit wholly within the height of the formula's box and start inside it, left of its number:
    the row of a case list that reads as words ("1, if the subset is selected,") and the pieces of its brace
    beside it. Words printed inside a formula's box are part of the formula."""
    if not band:
        return band
    rect = pymupdf.Rect(band[0]["bbox"])
    for L in band:
        rect |= L["bbox"]
    ids = {id(L) for L in band} | {id(N)}
    for L in lines:
        b = L["bbox"]
        if id(L) in ids or id(L) in taken or EQNO.fullmatch(_clean(L["text"])):
            continue
        if b.y0 >= rect.y0 - 1 and b.y1 <= rect.y1 + 1 and b.x0 >= rect.x0 - 1 and b.x1 <= N["bbox"].x0 - 4 \
                and b.x0 < rect.x1:
            band.append(L); ids.add(id(L))
    return band


def _stream_text(band, N):
    """An equation's text in the order the PDF itself stores its pieces (the order a screen reader reads the
    original in), not top to bottom: stacked fractions and big brackets interleave line by line."""
    pieces = [p for L in band if L is not N for p in L.get("stream", [(L.get("seq", 0), _clean(L["text"]))])]
    return " ".join(t for _, t in sorted(pieces, key=lambda p: p[0]))


# three plain words in a row, one of them 5+ letters ("feature extraction stage"): words of a sentence, not a formula
PROSE_RUN = re.compile(r"(?<![\w\\])(?=(?:[A-Za-z]{3,}\s+){2}[A-Za-z]{3,})(?=[^=+×/]*[A-Za-z]{5,})"
                       r"[A-Za-z]{3,}\s+[A-Za-z]{3,}\s+[A-Za-z]{3,}\b")


def _drop_prose_clusters(band, N, body):
    """Lines of the band that sit apart from the formula (a gap of half a line or more) and together read as
    words of a sentence ("... C]: Normalized channel / weight vector." split at each subscript) are prose."""
    if not band:
        return band
    srt = sorted(band, key=lambda L: L["bbox"].y0)
    clusters, cur, bottom = [], [srt[0]], srt[0]["bbox"].y1
    for L in srt[1:]:
        if L["bbox"].y0 > bottom + 0.6 * body:
            clusters.append(cur); cur = []
        cur.append(L)
        bottom = max(bottom, L["bbox"].y1)
    clusters.append(cur)
    keep = []
    for c in clusters:
        y0, y1 = min(L["bbox"].y0 for L in c), max(L["bbox"].y1 for L in c)
        text = " ".join(_clean(L["text"]) for L in sorted(c, key=lambda L: (round(L["bbox"].y0 / 4), L["bbox"].x0)))
        # (or the end of a sentence: a word and its full stop, "weight vector.")
        if not (y0 < N["bbox"].y1 and y1 > N["bbox"].y0) and (PROSE_RUN.search(text)
                                                               or re.search(r"\b[a-z]{3,}[.:]$", text)):
            continue
        keep += c
    return keep


def _edge_lines(band, N, lines, taken, body):
    """Lines the band's box cuts through or just misses: the row above in an aligned block whose foot already
    sits inside the box, a sum's upper limit or a big brace a few points outside. Such a line joins the band
    when it is short math, not prose, and no other equation has it."""
    ids = {id(L) for L in band} | {id(N)}
    for _ in range(2):
        rect = pymupdf.Rect(N["bbox"])
        for L in band:
            rect |= L["bbox"]
        added = False
        for L in lines:
            b = L["bbox"]
            if id(L) in ids or id(L) in taken or EQNO.fullmatch(_clean(L["text"])) or PROSE_RUN.search(_clean(L["text"])):
                continue
            if b.x1 < rect.x0 - 5 or b.x0 > rect.x1 + 5:
                continue
            if re.search(r"[A-Za-z]{2,}", MATH_WORDS.sub(" ", L["text"])):
                continue                                           # words: a sentence's line, not the formula's
            cut = min(b.y1, rect.y1) - max(b.y0, rect.y0)          # how much of the line the box already holds
            row_above = 2 <= cut < b.height - 0.5 and b.y0 < rect.y0 and b.x1 <= rect.x1 + 3
            small = b.width < 3 * body and b.height < 3 * body
            limit_above = small and rect.y0 - 5 <= b.y1 <= rect.y0 + 1 and b.x0 >= rect.x0 - 2 and b.x1 <= rect.x1 + 2
            brace_left = small and rect.x0 - 5 <= b.x1 <= rect.x0 + 1 and cut >= 0.5 * b.height
            # a piece hanging off a sentence's line (the subscript of "Ω₀" in the lead-in) belongs to the sentence
            in_sentence = any(M is not L and id(M) not in ids and re.search(r"[A-Za-z]{2,}", MATH_WORDS.sub(" ", M["text"]))
                              and min(b.y1, M["bbox"].y1) - max(b.y0, M["bbox"].y0) > 0 for M in lines)
            if (row_above or limit_above or brace_left) and not in_sentence:
                band.append(L); ids.add(id(L)); added = True
        if not added:
            break
    return band


def _body_rect(band, N):
    """The equation's box, without its number: lines on other rows may run past where the number starts
    (the number itself is blanked out of the picture)."""
    rect = pymupdf.Rect(N["bbox"])
    for L in band:
        rect |= L["bbox"]
    right = max([L["bbox"].x1 for L in band if L is not N] + [N["bbox"].x0 - 6]) + 2
    return pymupdf.Rect(rect.x0 - 2, rect.y0 - 2, max(N["bbox"].x0 - 4, right), rect.y1 + 2)


def _find_equations(page, lines, body):
    """Numbered display equations: a "(n)" line at a column's right edge plus the indented/math lines
    around it. Returns (items, consumed line ids)."""
    W = page.rect.width
    items, used = [], set()
    # an equation number sharing a line with math: split it off when separated by a wide gap
    extra = []
    for L in lines:
        sp = [s for s in L["spans"] if s["text"].strip()]
        if len(sp) >= 2 and EQNO.fullmatch(sp[-1]["text"].strip()) \
                and sp[-1]["bbox"][0] - sp[-2]["bbox"][2] > 3 * body:
            N = {"bbox": pymupdf.Rect(sp[-1]["bbox"]), "spans": [sp[-1]], "text": sp[-1]["text"].strip(), "block": L["block"]}
            L["spans"] = [s for s in L["spans"] if s is not sp[-1]]
            L["text"] = "".join(s["text"] for s in L["spans"])
            L["bbox"] = pymupdf.Rect(L["spans"][0]["bbox"])
            for s in L["spans"]:
                L["bbox"] |= s["bbox"]
            extra.append(N)
    lines = lines + extra
    nums = [L for L in lines if EQNO.fullmatch(_clean(L["text"]))]
    # one text column (a full-width page): every line is in the number's column
    crossing = sum(1 for L in lines if L["bbox"].x0 < W / 2 - 20 and L["bbox"].x1 > W / 2 + 20)
    in_half = sum(1 for L in lines if L["bbox"].width > 0.3 * W and (L["bbox"].x1 <= W / 2 + 20 or L["bbox"].x0 >= W / 2 - 20))
    one_col = crossing >= 3 and crossing > in_half      # a two-column page with a wide table or caption is not
    bands = _one_column_bands(lines, nums, body) if one_col else {}
    for N in nums:
        if OWN_COPY and N["bbox"].x0 < W / 2:
            continue        # the tool's own copy sets equation numbers at the right: one at the left numbers a row
        if one_col:
            band = bands.get(id(N))
            # the end of a sentence set beside the formula's first line is prose, not part of it
            band = [L for L in band or [] if not (PROSE_RUN.search(_clean(L["text"]))
                                                  and not (L["bbox"].y0 < N["bbox"].y1 and L["bbox"].y1 > N["bbox"].y0))]
            band = _drop_prose_clusters(band, N, body)
            if not band:
                continue
            others = {id(L) for M in nums if M is not N for L in (bands.get(id(M)) or [])} | used
            band = _edge_lines(band, N, lines, others, body)
            band = _inside_lines(band, N, lines, others)
            rect = pymupdf.Rect(N["bbox"])
            for L in band:
                rect |= L["bbox"]
            body_rect = _body_rect(band, N)
            band = band + [N]
            if body_rect.width < 10 or body_rect.height < 5:
                continue
            png = equation_image(page, body_rect, blank=[N["bbox"]])
            lin = _stream_text(band, N)
            items.append(Item("equation", rect, 0, {"png": png, "num": _clean(N["text"]).strip("()"), "text": lin,
                                                    "size": (body_rect.width, body_rect.height), "rect": tuple(body_rect),
                                                    "num_rect": tuple(N["bbox"]),
                                                "preview": _preview(page, body_rect, png, [N["bbox"]])}))
            used |= {id(L) for L in band}
            continue
        right_col = (N["bbox"].x0 + N["bbox"].x1) / 2 > W / 2
        col_lines = lines if one_col else [
            L for L in lines if ((L["bbox"].x0 + L["bbox"].x1) / 2 > W / 2) == right_col
            and (L["bbox"].x1 < W / 2 + 12 if not right_col else L["bbox"].x0 > W / 2 - 12)]
        if not col_lines:
            continue
        cx0 = min(L["bbox"].x0 for L in col_lines)
        cx1 = max(L["bbox"].x1 for L in col_lines)
        cw = cx1 - cx0

        prose_blocks = {L["block"] for L in col_lines if L["bbox"].width > 0.7 * cw}

        cy = lambda R: (R.y0 + R.y1) / 2
        # other equation numbers in this column: a line nearer one of them belongs to that equation (a stack of
        # short equations, each with its own number, is split between them)
        peers = [M for M in nums if M is not N and M in col_lines]

        def mathy(L):
            if L is N or L["bbox"].width >= 0.7 * cw or L["block"] in prose_blocks or EQNO.fullmatch(_clean(L["text"])):
                return False
            d = abs(cy(L["bbox"]) - cy(N["bbox"]))
            if any(abs(cy(L["bbox"]) - cy(M["bbox"])) < d for M in peers):
                return False
            # a set-in heading or the end of a sentence above or below ("...: Normalized channel weight vector.")
            # is prose, not part of the formula, unless it shares the number's line
            if PROSE_RUN.search(_clean(L["text"])) and not (L["bbox"].y0 < N["bbox"].y1 and L["bbox"].y1 > N["bbox"].y0):
                return False
            if not (L["bbox"].y0 < N["bbox"].y1 and L["bbox"].y1 > N["bbox"].y0):
                # the short last line of a paragraph, or the lead-in, starts at the column's edge and has words
                # ("which we verify numerically in Fig. 1.", "where Π = U/v and ω = ΩH/v.")
                if L["bbox"].x0 < cx0 + 0.5 * body and _word_count(L["text"], short=False) >= 2:
                    return False
                # a piece of a sentence's line (the math inside it, or its first words) shares its row with words
                for M in col_lines:
                    if M is not L and M is not N and _word_count(M["text"]) >= 2 and \
                            min(L["bbox"].y1, M["bbox"].y1) - max(L["bbox"].y0, M["bbox"].y0) > \
                            0.5 * min(L["bbox"].height, M["bbox"].height) and \
                            (M["bbox"].width >= 0.3 * cw or M["bbox"].x0 < cx0 + 0.5 * body):
                        return False
            return True

        seq = col_lines
        band = [L for L in col_lines if mathy(L) and L["bbox"].y1 > N["bbox"].y0 - 2.5 * body
                and L["bbox"].y0 < N["bbox"].y1 + 2.5 * body]
        if not band:
            continue
        rect = pymupdf.Rect(N["bbox"])
        for L in band:
            rect |= L["bbox"]
        for _ in range(2):                              # pull in stacked parts (numerator, limits, operator)
            grow = pymupdf.Rect(rect.x0 - 2, rect.y0 - 1.2 * body, rect.x1 + 2, rect.y1 + 1.2 * body)
            for L in seq:
                if L not in band and L["bbox"].intersects(grow) and mathy(L):
                    band.append(L); rect |= L["bbox"]
        band = _drop_prose_clusters(band, N, body)
        if not band:
            continue
        band = _edge_lines(band, N, col_lines, used, body)
        band = _inside_lines(band, N, col_lines, used)
        rect = pymupdf.Rect(N["bbox"])
        for L in band:
            rect |= L["bbox"]
        body_rect = _body_rect(band, N)
        band.append(N)
        if body_rect.width < 10 or body_rect.height < 5:
            continue
        png = equation_image(page, body_rect, blank=[N["bbox"]])
        lin = _stream_text(band, N)
        num = _clean(N["text"]).strip("()")
        items.append(Item("equation", rect, 0, {"png": png, "num": num, "text": lin,
                                                "size": (body_rect.width, body_rect.height), "rect": tuple(body_rect),
                                                "num_rect": tuple(N["bbox"]),
                                                "preview": _preview(page, body_rect, png, [N["bbox"]])}))
        used |= {id(L) for L in band}
    return items, used, extra


def _captions(blocks):
    """'Fig. N.' paragraphs become the caption of the nearest figure on the page;
    'Table N' (+ its caption text) becomes the caption of the next table."""
    out = []
    i = 0
    while i < len(blocks):
        b = blocks[i]
        t = b.text or ""
        if b.kind == "para" and re.match(r"^(?:(?:extended\s+data|supplementary)\s+)?(fig\.?|figure)\s*\d+", t, re.I):
            # nearest figure on same page without a caption, prefer the one before
            cand = [x for x in out[::-1] if x.kind == "figure" and x.page == b.page and not x.caption]
            if not cand:
                cand = [x for x in blocks[i + 1:] if x.kind == "figure" and x.page == b.page and not x.caption]
            if cand:
                cand[0].caption = t
                cand[0].caption_html = b.html
                i += 1
                continue
        m = re.match(r"^table\s+(\d+)\b\.?\s*(.*)$", t, re.I) if b.kind in ("para", "heading") else None
        if m:
            cap = t
            j = i + 1
            if not m.group(2) and j < len(blocks) and blocks[j].kind == "para":
                cap = f"{t.strip()} {blocks[j].text}"          # join as printed: no punctuation added
                j += 1
            nxt = next((x for x in blocks[j:j + 3] if x.kind == "table"), None)
            # another "Table N" line nearer the table is its caption ("Table 3: ..." in the text, then the
            # table's own "TABLE 3. ..."): this one stays a paragraph, and is never lost
            if nxt is not None and not nxt.caption and not any(
                    x.kind in ("para", "heading") and re.match(r"^table\s+\d+\b", x.text or "", re.I)
                    for x in blocks[j:blocks.index(nxt, j)]):
                nxt.caption = cap
                i = j
                continue
        # a short title set right above a table that has none ("Derived parameters", a second part of Table 2)
        nb = blocks[i + 1] if i + 1 < len(blocks) else None
        if b.kind == "para" and nb is not None and nb.kind == "table" and not nb.caption and nb.page == b.page \
                and not getattr(b, "form_page", False) and "\ue000" not in (b.html or "") \
                and 0 < len(t.split()) <= 8 and not re.search(r"[.:;,]\s*$", t) and t[:1].isupper():
            nb.caption = t
            i += 1
            continue
        out.append(b)
        i += 1
    return out


def _segment(word):
    """Split a run-together word into dictionary words (for letter-spaced headings)."""
    from .audit import _SPELL
    n = len(word)
    best = [None] * (n + 1)
    best[0] = []
    for e in range(1, n + 1):
        for st in range(max(0, e - 20), e):
            if best[st] is not None and (word[st:e].lower() in _SPELL or e - st == 1 and word[st:e] in "aI"):
                cand = best[st] + [word[st:e]]
                if best[e] is None or len(cand) < len(best[e]):
                    best[e] = cand
    return " ".join(best[n]) if best[n] else word


def _letterspaced(blocks):
    for b in blocks:
        if b.kind in ("para", "heading") and re.fullmatch(r"(?:\S ){3,}\S", (b.text or "").strip()):
            b.text = _segment(b.text.replace(" ", ""))
            b.html = html.escape(b.text)
            b.letterspaced = True
    return blocks


def _toc_headings(blocks, toc):
    """Use the PDF's own bookmark outline as the authority for section headings."""
    if not toc:
        return blocks
    # NFKC turns math letters (𝐶, 𝑆) into plain ones, so "4.1. … 𝐶2, 𝛼-Kähler" matches the outline's "C2,α-Kähler"
    key = lambda t: re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", t or "").lower())
    # a broken outline title can carry an escape code for an accent ('on "0362Xt' for 'on X̂t'): dropped
    tk = {key(re.sub(r'"[0-7]{4}', "", t)): lvl for lvl, t, _ in toc if key(t)}

    # LaTeX's bookmarks leave out the section numbers that the page prints ("Why Coastal Weather Changes" for
    # "1 Why Coastal Weather Changes"): a heading whose own key isn't in the outline is looked up without its number
    def toc_key(t):
        k = key(t)
        return k if k in tk else key(re.sub(r"^\s*\d+(?:\.\d+)*\.?\s+", "", t or "")) or k
    seen_levels = {}
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind in ("para", "heading") and toc_key(b.text) not in tk:
            run, acc = [b], key(b.text)
            k2 = i + 1
            while k2 < len(blocks) and len(run) < 4 and any(t.startswith(acc) for t in tk) and acc:
                nb = blocks[k2]
                if nb.kind == "figure":
                    k2 += 1; continue
                if nb.kind not in ("para", "heading"):
                    break
                run.append(nb); acc += key(nb.text)
                k2 += 1
                if acc in tk:
                    b.text = " ".join(x.text for x in run if x.kind != "figure")
                    b.html = html.escape(b.text)
                    for x in run[1:]:
                        x.kind = "_drop"
                    break
        i += 1
    blocks[:] = [b for b in blocks if b.kind != "_drop"]
    # a run-in heading: the section title and the section's first sentence printed as one paragraph
    # ("4.1.1. Kähler metrics on 𝑆1-bundles away from P For 𝑇≫1, we define …"): the title becomes its own block
    numbered = sorted((k for k in tk if re.match(r"\d", k) and len(k) >= 8), key=len, reverse=True)
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b.kind == "para" and toc_key(b.text) not in tk:
            kb = key(b.text)
            k = next((k for k in numbered if kb.startswith(k) and len(kb) > len(k)), None)
            cut = _cut_after_key(b.text, k, key) if k else None
            if cut and b.text[cut:].strip():
                title, rest = b.text[:cut].strip(), b.text[cut:].strip()
                rest_html = _html_after_key(b.html, k, key) if b.html else None
                blocks[i:i + 1] = [Block("para", text=title, html=html.escape(title), page=b.page),
                                   Block("para", text=rest, html=rest_html or html.escape(rest), page=b.page)]
                i += 1
        i += 1
    for b in blocks:
        if b.kind not in ("para", "heading", "list"):
            continue
        txt = b.text if b.kind != "list" else re.sub("<[^>]+>", "", b.items[0]) if len(b.items) == 1 else ""
        k = toc_key(txt)
        if k in tk:
            b.kind, b.level = "heading", tk[k]
            if not b.text:
                b.text = txt
            b.html = b.html or html.escape(txt)
            seen_levels[k] = tk[k]
    # the article's own title (the largest heading, before the first section, clearly bigger than the section
    # headings) stays a heading: it is the document's H1 and its title, and the sections move one level down
    heads = [b for b in blocks if b.kind == "heading"]
    first_sec = next((n for n, b in enumerate(heads) if toc_key(b.text) in tk), None)
    sec_size = max((getattr(b, "level_size", 0) for b in heads if toc_key(b.text) in tk), default=0)
    title = None
    if first_sec:
        before = [b for b in heads[:first_sec] if getattr(b, "level_size", 0) >= sec_size + 2]
        title = max(before, key=lambda b: getattr(b, "level_size", 0), default=None)
    if title is not None and title.page == heads[0].page:
        title.level = 1
        for b in heads:
            if toc_key(b.text) in tk:
                b.level = min(b.level + 1, 6)
    else:
        title = None
    cur = 1
    for b in blocks:
        if b.kind != "heading" or b is title:
            continue
        k = toc_key(b.text)
        if k in tk:
            cur = b.level
            continue
        if re.match(r"^\d+\.\d+\.?\s", b.text or "") or getattr(b, "letterspaced", False):
            b.level = min(cur + 1, 6)                  # numbered subsection under the current section
        else:
            b.kind = "para"                             # banner/author lines etc. are not sections
    return blocks


def _cut_after_key(text, k, key):
    """Index in text just after the characters whose key() is k (k a prefix of key(text)); None if none."""
    acc = ""
    for i, ch in enumerate(text):
        acc += key(ch)
        if acc == k:
            j = i + 1
            while j < len(text) and not key(text[j]) and not text[j].isspace():
                j += 1                      # punctuation that closes the title stays with it
            return j
        if not k.startswith(acc):
            return None
    return None


def _html_after_key(h, k, key):
    """The paragraph's HTML after the title whose key is k, with its inline markup; None if the title isn't
    found. Tags and punctuation that close the title ("</strong>", ")") go with it; the rest is re-balanced."""
    from bs4 import BeautifulSoup
    acc = ""
    parts = re.findall(r"<[^>]+>|&#?\w+;|[^<&]|[<&]", h)
    for n, part in enumerate(parts):
        if part.startswith("<"):
            continue
        acc += key(html.unescape(part))
        if acc == k:
            rest = parts[n + 1:]
            while rest and (rest[0].startswith("<") or (not key(html.unescape(rest[0])) and not rest[0].isspace())):
                rest = rest[1:]            # tags around the title's end, and its closing punctuation
            return str(BeautifulSoup("".join(rest).strip(), "html.parser"))
        if not k.startswith(acc):
            return None
    return None


def _join_rules(rects):
    """Join horizontal rule segments drawn piecewise (one per column) into whole rules."""
    out = []
    for r in sorted(rects, key=lambda r: (round(r.y0, 1), r.x0)):
        if out and abs(out[-1].y0 - r.y0) < 0.6 and r.x0 - out[-1].x1 < 3:
            out[-1] = out[-1] | r
        else:
            out.append(pymupdf.Rect(r))
    return [r for r in out if r.width > 15]
