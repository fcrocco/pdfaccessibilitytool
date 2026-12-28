"""Scanned pages that text recognition can't read: too blurry, too faint, or handwritten (owner's choice, 12-28).

Their words can't be put into the accessible copy, and leaving the page out would lose it without a word. So the page
stays in the copy as a picture, and Review Scanned Text tells the reviewer, with a short description already filled in
that they can approve or change. The picture is never sent to the AI.

A page is told apart from
  - a readable page: at least three words in ten are read with confidence (on the sample readings, four in
    ten or more; blurred copies of the same pages have hardly any)
  - a blank page: nothing on it is darker than the paper around it, apart from specks and the shadows at its edges
  - a photo or drawing, which the layout model finds: that is a picture for Review Alt Text. When the model takes
    blurry print for a picture, the marks read as letters, the evenly spaced lines, or the page's faintness show it."""
from __future__ import annotations

import io
import re

import numpy as np
from PIL import Image, ImageFilter

READABLE = 0.3          # share of the words read with confidence, from which a page counts as readable
ENOUGH_MARKS = 20       # marks read as words, from which that share can be trusted
PRINT_PIECES = 18       # pieces of the page with lines like print, from which it is print (_pieces_like_print)
SIDES = {0: "left side", 1: "right side"}


def key_of(page: int, side: int | None) -> str:
    return f"unread-{page}" + ("" if side is None else f"-{side}")


def description(page: int, side: int | None = None) -> str:
    """The description filled in for the reviewer."""
    return f"Scanned page {page}{'' if side is None else ', ' + SIDES[side]}, text not readable."


def count_words(lines) -> tuple:
    """(marks read as words of two characters or more, how many of them were read with confidence)"""
    marks = [c for L in lines for w, c in zip(L.get("words") or [], L.get("conf") or [])
             if len(re.sub(r"[\W_]", "", w)) > 1]
    return len(marks), sum(c >= 60 for c in marks)


def has_marks(img) -> bool:
    """Something is on the page: not only paper, specks, and shadows at the edges."""
    small = img.convert("L").resize((200, max(40, round(img.height * 200 / img.width))), Image.BOX)
    small = small.crop((10, 10, small.width - 10, small.height - 10)).filter(ImageFilter.MedianFilter(3))
    paper = np.asarray(small.filter(ImageFilter.GaussianBlur(10)), dtype=np.float32)
    return float((np.abs(np.asarray(small, dtype=np.float32) - paper) > 3).mean()) >= 0.004


def _faint(img) -> bool:
    """Hardly darker than the paper anywhere: a scan that is nearly washed out, not a photo."""
    a = np.asarray(img.convert("L").resize((850, max(40, round(img.height * 850 / img.width))), Image.BOX))[30:-30, 30:-30]
    light, dark = np.percentile(a, [99.5, 0.5])
    return light - dark < 50


def _rows(patch):
    """How dark each row of a small piece of the page is, against the rows around it."""
    rows = patch.mean(1)
    return rows - np.convolve(np.pad(rows, 15, "edge"), np.ones(31) / 31, "valid")


def _pieces_like_print(img) -> int:
    """How many pieces of the page (about 150 overlapping ones) show evenly spaced lines that run across the piece, as
    print does however blurry. The photos and charts of the sample readings have 17 at most; a page of text has 20 to
    100, also when it is far too blurry to read."""
    small = img.convert("L").resize((700, max(200, round(img.height * 700 / img.width))), Image.BOX)
    a, n = np.asarray(small, dtype=np.float32), 0
    for y in range(int(len(a) * 0.04), int(len(a) * 0.96) - 150, 75):
        for x in range(20, 570, 60):
            piece = a[y:y + 150, x:x + 110]
            rows = _rows(piece)
            power = float((rows * rows).mean())
            if piece.std() < 2 or power < 0.3:
                continue
            left, right = _rows(piece[:, :55]), _rows(piece[:, 55:])
            if float((left * right).mean()) < 0.5 * float((left * left).mean() * (right * right).mean()) ** 0.5:
                continue
            alike = [float((rows[:-d] * rows[d:]).mean()) / power for d in range(5, 45)]
            n += any(alike[i] > 0.45 and alike[i - 1] <= alike[i] >= alike[i + 1] and min(alike[:i + 1]) < -0.1
                     for i in range(1, len(alike) - 1))
    return n


def looks_like_print(img) -> bool:
    return _pieces_like_print(img) >= PRINT_PIECES


def unreadable(lines, img, picture: bool = False, shares: tuple = (0, 0)) -> bool:
    """The scanned page (its OCR'd lines, its picture) has something on it that text recognition couldn't read.
    picture: the layout model found a picture on it; shares: how much of it the model takes for text, and for pictures."""
    marks, sure = count_words(lines)
    if marks and sure / marks >= READABLE:
        # (a few words read well, such as a heading, on a page of print whose other lines can't be made out)
        return marks < ENOUGH_MARKS and max(img.size) >= 600 and looks_like_print(img)
    if max(img.size) < 600 or not has_marks(img):         # (a logo on a typed page is no scan of a page)
        return False
    if marks >= ENOUGH_MARKS or not picture:
        return True
    text, pictures = shares
    return text >= 0.3 and text > pictures or _faint(img) or looks_like_print(img)


def _joined(ocr, page: int, members: list) -> Image.Image:
    """The page's picture from the pieces it was cut into for text recognition, with the band above its columns."""
    parts, band = [ocr.halves[k] for k in members], getattr(ocr, "band_pictures", {}).get(page)
    if len(parts) == 1 and not band:
        return parts[0]
    img = Image.new("L", (sum(p.width for p in parts), max(p.height for p in parts)), 255)
    x = 0
    for p in parts:
        img.paste(p, (x, 0))
        x += p.width
    if band:
        img.paste(Image.open(io.BytesIO(band)), (0, 0))
    return img


def set_apart(keys, pages, ocr, dispose) -> list:
    """Replace the lines of each unreadable page with one picture of the page. keys: (page, half) of each entry of
    pages; ocr: extract_scan.ocr_document, with what it kept about the pages. A two-column page is judged as one page,
    a book spread as two. Returns the unreadable pages: [{"page", "side", "key"}]."""
    halves, columns = getattr(ocr, "halves", {}), getattr(ocr, "columns", set())
    by_key = dict(zip(keys, pages))
    units = {}
    for page, half in keys:
        units.setdefault((page, None if page in columns or (page, 1) not in halves else half), []).append((page, half))
    found = []
    for (page, side), members in units.items():
        lines = [L for k in members for L in by_key[k]]
        marks, sure = count_words(lines)
        if marks >= ENOUGH_MARKS and sure / marks >= READABLE:    # (nearly every page: no need to look at its picture)
            continue
        pictured = any(getattr(ocr, name, {}).get(k) for name in ("pictures", "tables") for k in members)
        if unreadable(lines, _joined(ocr, page, members), pictured, getattr(ocr, "shares", {}).get(page, (0, 0))):
            if found and found[-1][0] == page:           # both pages of a book spread: one picture, asked about once
                members, side = found.pop()[2] + members, None
            found.append((page, side, members))
    out = []
    for page, side, members in found:
        lines, img = [L for k in members for L in by_key[k]], _joined(ocr, page, members)
        for L in lines:
            dispose("OCR of a picture’s labels (the picture is kept as an image)", L)
        for name in ("pictures", "tables", "formulas"):
            for k in members:
                getattr(ocr, name, {}).pop(k, None)
        shown = img
        if max(img.size) > 2200:
            shown = img.copy()
            shown.thumbnail((2200, 2200))
        b = io.BytesIO()
        shown.save(b, "PNG")
        info = {"page": page, "side": side, "key": key_of(page, side)}
        W, H = img.size
        for k in members:
            by_key[k][:] = []
        by_key[members[0]].append({"text": "", "words": [], "conf": [100], "x0": 0.05 * W, "x1": 0.95 * W, "y0": 0.05 * H,
                                   "y1": 0.95 * H, "h": 20, "page": page, "half": members[0][1], "W": W, "H": H,
                                   "figure": b.getvalue(), "unread": info})
        out.append(info)
    return out
