"""Scanned PDF -> document model via fresh OCR (Tesseract).

Steps: pull the page image, split two-up book spreads at the gutter, clean & upscale,
OCR with word positions, drop running heads/page numbers, rebuild paragraphs across
page breaks (de-hyphenating), and infer headings from type size and isolation.
"""
from __future__ import annotations
import io
import os
import re
import statistics as st
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pymupdf
import functools
import pytesseract
from PIL import Image, ImageOps, ImageFilter

from .model import Block, Document
from . import language, layout_model, unread

# Pages are OCR'd in parallel processes; letting each Tesseract also start its own threads oversubscribes the
# CPU and can make a page take many minutes instead of seconds.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

TERMINAL = tuple('.!?:;"”’)')



@functools.lru_cache(maxsize=1)
def _tess_version() -> str:
    try:
        return str(pytesseract.get_tesseract_version())
    except Exception:                                     # noqa: BLE001
        return ""


def _tess_data(img, lang="eng", config="", output_type=None):
    """Tesseract's words on a picture (saved for the same PDF: scan_cache)."""
    from . import scan_cache
    return scan_cache.memo("tesseract-data", img, [lang, config, _tess_version()],
                           lambda: pytesseract.image_to_data(img, lang=lang, config=config,
                                                             output_type=pytesseract.Output.DICT))


def _tess_string(img, lang="eng", config=""):
    from . import scan_cache
    return scan_cache.memo("tesseract-string", img, [lang, config, _tess_version()],
                           lambda: pytesseract.image_to_string(img, lang=lang, config=config))

def pictures_box(page) -> pymupdf.Rect:
    """The part of the page its pictures cover: a scan pasted into a page, without the margins around it."""
    box = pymupdf.Rect()
    for x in page.get_image_info():
        box |= pymupdf.Rect(x["bbox"])
    box &= page.rect
    return page.rect if box.is_empty else box


def draw_pictures(doc, i, zoom) -> Image.Image:
    """The part of the page its pictures cover, drawn without the page's typed text: a caption or stamp
    typed beside a scan is read from its own letters by the typed reader (mixed.only_pages), not by OCR."""
    page, alone = doc[i], None
    box = pictures_box(page)
    if page.get_text().strip():
        alone = pymupdf.open()
        alone.insert_pdf(doc, from_page=i, to_page=i, links=False, annots=False)
        page = alone[0]
        page.add_redact_annot(page.rect * page.derotation_matrix, fill=False, cross_out=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                              text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=box, colorspace=pymupdf.csGRAY)
    if alone is not None:
        alone.close()
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")


def page_image(doc, i) -> Image.Image:
    page = doc[i]
    infos = sorted(page.get_image_info(xrefs=True), key=lambda x: -abs(pymupdf.Rect(x["bbox"])))
    big = abs(page.rect)
    if i + 1 in WHOLE_PAGES:
        # all of its pictures, drawn at the scan's own resolution (150 to 600 dots per inch)
        size = abs(pymupdf.Rect(infos[0]["bbox"])) if infos else 0
        zoom = (infos[0]["width"] * infos[0]["height"] / size) ** 0.5 if size else 300 / 72
        zoom = min(max(zoom, 150 / 72), 600 / 72)
        return draw_pictures(doc, i, zoom)
    over = [x for x in infos[1:] if abs(pymupdf.Rect(x["bbox"])) > 0.02 * big]
    if infos and infos[0]["xref"] and over and abs(pymupdf.Rect(infos[0]["bbox"])) > 0.8 * big:
        # a picture laid over the page scan (a halftone plate on a JSTOR page, stored apart from the bilevel
        # text scan): the page is drawn whole, at the scan's own resolution, so the picture is on it too
        w = infos[0]["width"]
        zoom = min(w / page.rect.width, 600 / 72)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
        return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    if infos and infos[0]["xref"]:
        try:
            pix = pymupdf.Pixmap(doc, infos[0]["xref"])
            if pix.n - pix.alpha >= 4:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
        except Exception:
            pass
    pix = page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")


def find_gutter(img: Image.Image, columns: bool = False):
    g = _find_gutter(img, columns)
    if g is None and columns:
        # a picture across the top of the page: the columns of text below it show the gap
        g = _find_gutter(img, columns, rows=(0.5, 0.88))
    return g


def _find_gutter(img: Image.Image, columns: bool = False, rows=(0.12, 0.88)):
    """Return x of the gutter if the image is a two-page spread (wider than tall: two pages side by side), else
    None. columns=True: the same search on an upright page finds the gap between its two text columns."""
    if (img.width < 1.15 * img.height) != columns:
        return None
    small = ImageOps.autocontrast(img.resize((img.width // 4, img.height // 4)), cutoff=2)
    a = np.asarray(small, dtype=np.uint8)
    h, w = a.shape
    band = a[int(h * rows[0]):int(h * rows[1])]
    lo, hi = int(w * 0.33), int(w * 0.67)
    narrowed = rows != (0.12, 0.88)
    if columns and not narrowed:
        # a picture set across both columns (a photo at the foot of the page) fills the gap between them: look for
        # the gap only in the rows of text, leaving out rows where the middle of the page is mostly ink
        mid = (band[:, lo:hi] < 150).mean(axis=1)
        text_rows = mid < 0.35
        if text_rows.sum() >= 0.4 * len(mid) and (~text_rows).sum() > 0.08 * len(mid):
            band = band[text_rows]
            narrowed = True
    ink = (band < 150).mean(axis=0)               # dark-pixel share per column
    quiet = ink[lo:hi] < max(0.012, 0.4 * float(np.median(ink[lo:hi])))
    best, cur, start, bstart = 0, 0, 0, 0
    gap = 0
    for j, q in enumerate(quiet):
        if q:
            if cur == 0:
                start = j
            cur += 1 + gap; gap = 0
            if cur > best:
                best, bstart = cur, start
        else:
            if cur and gap < max(2, w // 200):
                gap += 1
            else:
                cur, gap = 0, 0
    if best < w * 0.02:
        return None
    left, right = ink[: lo + bstart].mean(), ink[lo + bstart + best:].mean()
    if left < 0.01 and right < 0.01:
        return None
    if narrowed and (min(left, right) < 0.008 or best > 0.12 * w):
        return None              # the lower part: two real columns of text with a narrow gap, not one column
    return (lo + bstart + best // 2) * 4


def _top_band(img: Image.Image, g: int, regions=()) -> int:
    """On a page read as two columns: the height of a band set across the whole page above them (an article's
    title, author, and abstract), or 0. Its lines cross the gap between the columns; below it, nothing does.
    regions: the layout model's regions on the page; a picture or table in the band means it is not a title."""
    small = ImageOps.autocontrast(img.resize((img.width // 4, img.height // 4)), cutoff=2)
    a = (np.asarray(small, dtype=np.uint8) < 150)
    h, w = a.shape
    x, reach, need = g // 4, max(6, int(0.05 * w)), max(4, int(0.012 * w))
    k = max(4, h // 60)                                    # about two lines of text
    y0, y1 = int(0.04 * h), int(0.88 * h)

    def has_gap(y):
        quiet = a[y:y + k, max(0, x - reach):x + reach].mean(axis=0) < 0.02
        run = best = 0
        for q in quiet:
            run = run + 1 if q else 0
            best = max(best, run)
        return best >= need
    blocks = [(y, has_gap(y)) for y in range(y0, y1, k)]
    crossing = [n for n, (y, ok) in enumerate(blocks) if not ok and y < 0.6 * h]
    if len(crossing) < 2:
        return 0
    last = crossing[-1]
    below = [ok for _, ok in blocks[last + 1:]]
    if len(below) < 8 or sum(below) < 0.95 * len(below):
        return 0                                          # the gap between the columns is not clear below it
    top = blocks[last][0] + k
    # the band must be text: no picture or table the layout model sees in it
    if any(r["label"] in ("picture", "table") and r["box"][1] < 4 * top - 20 for r in regions):
        return 0
    # the clear rows under the band's last line, before the columns start
    y = top
    while y < y1 and a[y].mean() < 0.005:
        y += 1
    return min(4 * ((top + y) // 2), img.height)


def _join_split_heads(left, right):
    """A short line set across the gap between a page's two columns (a centred "REFERENCES") is cut in two
    when the columns are read apart ("REFER" | "ENCES"): the right piece joins the left one. Both pieces touch
    the cut; body lines of the columns stop short of it."""
    for R in list(right):
        if R.get("figure") is not None or R["x0"] > 0.006 * R["W"] or len(R["text"]) > 30:
            continue
        for L in left:
            if L.get("figure") is not None or L["x1"] < L["W"] * 0.994 or len(L["text"]) > 30:
                continue
            ov = min(L["y1"], R["y1"]) - max(L["y0"], R["y0"])
            if ov < 0.6 * min(L["y1"] - L["y0"], R["y1"] - R["y0"]):
                continue
            # a word cut by the split runs on without a space
            cut_word = L["text"][-1:].isalpha() and R["text"][:1].isalpha()
            L["text"] = L["text"] + ("" if cut_word else " ") + R["text"]
            if cut_word:
                L["words"] = L["words"][:-1] + [L["words"][-1] + R["words"][0]] + R["words"][1:]
            else:
                L["words"] = L["words"] + R["words"]
            off = L["W"]
            rwx = [(a + off, b + off) for a, b in R["wx"]]
            if cut_word and L["wx"] and rwx:
                L["wx"][-1] = (L["wx"][-1][0], rwx[0][1])
                rwx = rwx[1:]
            L["wx"] = L["wx"] + rwx
            L["conf"] = L["conf"] + R["conf"][1 if cut_word else 0:]
            L["x1"] = L["W"]                              # (kept inside its column: the column's edges stay)
            L["y0"], L["y1"] = min(L["y0"], R["y0"]), max(L["y1"], R["y1"])
            right.remove(R)
            break


def _band_into_column(band_lines, col_lines, col_img, band_img):
    """The lines read from the band across the top of a page, in the first column's pixels (both pieces start at
    the page's top left corner; _prep may have doubled either), put before that column's own lines."""
    f = (2 if col_img.width < 1400 else 1) / (2 if band_img.width < 1400 else 1)
    W = col_lines[0]["W"] if col_lines else int(col_img.width * (2 if col_img.width < 1400 else 1))
    H = col_lines[0]["H"] if col_lines else int(col_img.height * (2 if col_img.width < 1400 else 1))
    for L in band_lines:
        for k in ("x0", "x1", "y0", "y1", "h"):
            L[k] = L[k] * f
        L["wx"] = [(a * f, b * f) for a, b in L["wx"]]
        L["W"], L["H"], L["band"] = W, H, True
    return band_lines + col_lines


def deskew(img: Image.Image):
    """Straighten a tilted photocopy: pick the small rotation that makes text rows sharpest (projection profile)."""
    small = ImageOps.autocontrast(img.resize((max(1, img.width // 3), max(1, img.height // 3))), cutoff=1)
    ink = (np.asarray(small) < 140).astype(np.uint8) * 255
    base = Image.fromarray(ink)
    best, best_a = -1, 0.0
    for a in np.arange(-3.0, 3.01, 0.25):
        prof = np.asarray(base.rotate(a, resample=Image.BILINEAR, fillcolor=0)).sum(axis=1).astype(float)
        sc = float(np.sum(np.diff(prof) ** 2))
        if sc > best:
            best, best_a = sc, float(a)
    for a in np.arange(best_a - 0.2, best_a + 0.21, 0.05):
        prof = np.asarray(base.rotate(a, resample=Image.BILINEAR, fillcolor=0)).sum(axis=1).astype(float)
        sc = float(np.sum(np.diff(prof) ** 2))
        if sc > best:
            best, best_a = sc, float(a)
    if abs(best_a) < 0.2:
        return img, 0.0
    return img.rotate(best_a, resample=Image.BICUBIC, expand=False, fillcolor=255), best_a


def refine_gutter(img: Image.Image, g: int) -> int:
    """Move the split to the widest gap between OCR'd words near the centre, so a page whose text is short
    (the end of a chapter) is not clipped by a split found in its blank lower half."""
    small = ImageOps.autocontrast(img.resize((img.width // 2, img.height // 2)), cutoff=1)
    d = _tess_data(small, config="--psm 3 --oem 1", output_type=pytesseract.Output.DICT)
    w = small.width
    cover = np.zeros(w, dtype=bool)
    for k in range(len(d["text"])):
        if d["text"][k].strip() and float(d["conf"][k]) > 50 and re.search(r"[A-Za-z]{2,}", d["text"][k]):
            cover[d["left"][k]:d["left"][k] + d["width"][k]] = True
    lo, hi = int(w * 0.3), int(w * 0.7)
    best, run, start, bstart = 0, 0, 0, 0
    for x in range(lo, hi):
        if not cover[x]:
            if run == 0:
                start = x
            run += 1
            if run > best:
                best, bstart = run, start
        else:
            run = 0
    if best < w * 0.015:
        return g
    gw = (bstart + best // 2) * 2
    # keep the original split if it already falls in that gap
    return g if bstart * 2 <= g <= (bstart + best) * 2 else gw


def _prep(img: Image.Image) -> Image.Image:
    """Normalize contrast, upscale small scans, darken faint strokes slightly."""
    img = ImageOps.autocontrast(img, cutoff=1)
    if img.width < 1400:
        img = img.resize((img.width * 2, img.height * 2), Image.LANCZOS)
    img = img.point(lambda v: int(255 * ((v / 255) ** 1.8)))
    return img.filter(ImageFilter.MinFilter(3))


def _ocr_half(args):
    png, src_page, half = args[:3]
    lang = args[3] if len(args) > 3 else "eng"
    img = Image.open(io.BytesIO(png))
    img = _prep(img)
    d = _tess_data(img, lang=lang, config="--psm 4 --oem 1",
                                  output_type=pytesseract.Output.DICT)
    lines = {}
    for k in range(len(d["text"])):
        t = d["text"][k].strip()
        if not t:
            continue
        key = (d["block_num"][k], d["par_num"][k], d["line_num"][k])
        L = lines.setdefault(key, {"words": [], "conf": [], "x0": 1e9, "y0": 1e9, "x1": 0, "y1": 0, "hs": [], "wx": []})
        L["words"].append(t)
        L["wx"].append((d["left"][k], d["left"][k] + d["width"][k]))
        L["conf"].append(float(d["conf"][k]))
        x, y, w, h = d["left"][k], d["top"][k], d["width"][k], d["height"][k]
        L["x0"], L["y0"] = min(L["x0"], x), min(L["y0"], y)
        L["x1"], L["y1"] = max(L["x1"], x + w), max(L["y1"], y + h)
        if re.search(r"[a-z]", t) and not re.search(r"[gjpqy,;]", t):
            L["hs"].append(h)            # cap/ascender height of words without descenders
    # merge fragments that Tesseract split horizontally but which share a baseline
    merged = []
    for L in sorted(lines.values(), key=lambda L: (L["y0"], L["x0"])):
        for M in merged:
            ov = min(M["y1"], L["y1"]) - max(M["y0"], L["y0"])
            xov = min(M["x1"], L["x1"]) - max(M["x0"], L["x0"])
            # fragments of one baseline sit side by side; two stacked lines overlap horizontally
            if ov > 0.6 * min(M["y1"] - M["y0"], L["y1"] - L["y0"]) and xov < 0.1 * min(M["x1"] - M["x0"], L["x1"] - L["x0"]):
                parts = sorted([M, L], key=lambda z: z["x0"])
                M["words"] = parts[0]["words"] + parts[1]["words"]
                M["wx"] = parts[0]["wx"] + parts[1]["wx"]
                M["conf"] = parts[0]["conf"] + parts[1]["conf"]
                M["hs"] += L["hs"]
                M["x0"], M["x1"] = min(M["x0"], L["x0"]), max(M["x1"], L["x1"])
                M["y0"], M["y1"] = min(M["y0"], L["y0"]), max(M["y1"], L["y1"])
                break
        else:
            merged.append(L)
    out = []
    for L in sorted(merged, key=lambda L: (L["y0"], L["x0"])):
        if len(L["conf"]) >= 4 and st.mean(L["conf"]) < 35:
            L["noise"] = True                          # scanner noise read as text
        L["text"] = " ".join(L["words"])
        L["h"] = st.median(L["hs"]) if L["hs"] else (L["y1"] - L["y0"]) * 0.75
        L["page"], L["half"], L["W"], L["H"] = src_page, half, img.width, img.height
        out.append(L)
    # specks and page-edge shadows read as text: tiny short lines, or a letter or two stretched across the page
    hs = [L["h"] for L in out if len(L["text"]) > 40]
    if hs:
        med = st.median(hs)
        for L in out:
            if (
            (L["h"] < 0.55 * med and len(L["words"]) <= 4) or
            ((L["x1"] - L["x0"]) / max(1, len(L["text"])) > 4 * med) or
            (len(L["words"]) <= 3 and not any(re.fullmatch(r"[A-Za-z]{3,}[.,;:!?]?", w) for w in L["words"])
             and not re.search(r"\d", L["text"]) and st.mean(L["conf"]) < 60) or
            (st.mean(L["conf"]) < 55 and _real_ratio(L["words"]) < 0.4)):
                L["noise"] = True
    return out


def _real_ratio(words):
    from .audit import _SPELL
    ws = [re.sub(r"[^A-Za-z]", "", w).lower() for w in words]
    ws = [w for w in ws if w]
    return sum(1 for w in ws if w in _SPELL and len(w) > 1) / len(ws) if ws else 0.0


def _word_score(img):
    """Share of OCR tokens that are dictionary words (cheap orientation test on a reduced image)."""
    from .audit import _SPELL
    small = ImageOps.autocontrast(img.resize((img.width // 2, img.height // 2)), cutoff=1)
    words = re.findall(r"[A-Za-z]{3,}", _tess_string(small, config="--psm 3 --oem 1"))
    return (sum(1 for w in words if w.lower() in _SPELL) / len(words)) if len(words) >= 20 else 0.0, len(words)


def orient(img):
    """Photocopies are often scanned sideways: keep the rotation whose OCR reads as real words."""
    base, _ = _word_score(img)
    if base >= 0.6:
        return img, 0
    best = (base, 0, img)
    for ang in (90, 270, 180):
        r = img.rotate(ang, expand=True)
        sc, _ = _word_score(r)
        if sc > best[0] + 0.15:
            best = (sc, ang, r)
    return best[2], best[1]


def _letter_width(X) -> float:
    n = len(X["text"].replace(" ", ""))
    return (X["x1"] - X["x0"]) / n if n else 0


def _title_shape(t: str) -> bool:
    """Written like a title: every word of four letters or more (but small words such as "from") starts with a
    capital ("A Letter from the Port Captain"), with no comma and no full stop inside it. (A reference, a
    masthead's run-together lines, or OCR of a figure's labels is not a title.)"""
    small = {"from", "with", "into", "onto", "upon", "over", "than", "that", "this", "about", "after", "under",
             "without", "within", "between", "through", "toward", "towards"}
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z'’-]*", t) if len(w) >= 4 and w not in small]
    return bool(words) and all(w[0].isupper() for w in words) and "," not in t and ". " not in t.strip()


def _set_larger(L, page_lines, body_width=None) -> bool:
    """The line is set in clearly larger type than the running text: a title or a section heading, not a one-off
    running head (those are small). Type size is judged by the width of a letter, since a line's height depends on
    which letters it has (OCR boxes); capitals are wider than small letters, so a line in capitals must be wider
    still. body_width: the running text's letter width (else the page's own long lines)."""
    if body_width is None:
        body = [_letter_width(X) for X in page_lines if len(X["text"]) > 30 and X is not L]
        body_width = st.median(body) if body else 0
    w = _letter_width(L)
    if not body_width or not w:
        return False
    caps = L["text"].upper() == L["text"]
    return w > (1.6 if caps else 1.25) * body_width


def _upright(img):
    """A page's picture turned upright, the turn, where it splits in two (None: it doesn't), and whether the split
    is between two columns of one page. Looks only at the picture, so pages can be done side by side."""
    img, ang = orient(img)
    g = find_gutter(img)
    col = None
    if g is None:
        # an upright page in two columns: each column is read on its own, in order (one page, not a spread)
        col = find_gutter(img, columns=True)
        g = col
    if g is not None:
        g = refine_gutter(img, g)
    return img, ang, g, col


def _upright_pages(doc, numbers, workers):
    """(page index, _upright(its picture)) for each page, in order. The quick OCR passes that find a page's turn and
    split are separate Tesseract programs, so a few pages are done at once; the pictures are drawn one after another
    (the PDF library is used by one thread only), a handful at a time so a long scan doesn't fill the memory."""
    from concurrent.futures import ThreadPoolExecutor
    step = max(1, workers) * 2
    with ThreadPoolExecutor(max(1, workers)) as pool:
        for at in range(0, len(numbers), step):
            part = numbers[at:at + step]
            yield from zip(part, pool.map(_upright, [page_image(doc, i) for i in part]))


def ocr_document(path: str, workers: int = 4):
    doc = pymupdf.open(path)
    jobs = []
    spreads = 0
    rotated = 0
    ocr_document.halves = {}
    ocr_document.pictures = {}
    ocr_document.tables = {}
    ocr_document.formulas = {}
    ocr_document.columns = set()                           # pages in two columns (the others with halves are spreads)
    ocr_document.shares = {}                               # page -> the layout model's share of text, and of pictures
    ocr_document.band_pictures = {}
    ocr_document.pt_scale = {}
    ocr_document.column_pages = 0
    ocr_document.deskewed = 0
    bands = {}                                            # job index of a first column -> the band above it
    col_jobs = []                                         # job index of the first column of a two-column page
    for i, (img, ang, g, col) in _upright_pages(doc, [i for i in range(len(doc)) if i + 1 not in SKIP_PAGES], workers):
        rotated += ang != 0
        shown = pictures_box(doc[i]) if i + 1 in WHOLE_PAGES else doc[i].rect
        side = shown.height if ang in (90, 270) else shown.width
        ocr_document.pt_scale[i + 1] = 2 * side / img.width        # image pixels -> 144 dots per inch
        halves = [img] if g is None else [img.crop((0, 0, g, img.height)), img.crop((g, 0, img.width, img.height))]
        regions = layout_model.find_regions(img) if layout_model.available() else None
        # (only with the layout model: without it, a chart or photo set across the top of the page looks the
        # same as a title band, and reading it whole garbles the text around it)
        top = _top_band(img, g, regions) if col is not None and regions is not None else 0
        if top:
            # an article's first page: title, author, and abstract set across the whole page above the two
            # columns. That band is read as one piece (split at the gutter its lines would be cut in half), and
            # the columns below it are read on their own.
            band = img.crop((0, 0, img.width, top))
            for h in halves:
                h.paste(255, (0, 0, h.width, top))
            b = io.BytesIO(); band.save(b, "PNG")
            bands[len(jobs)] = (b.getvalue(), i + 1, 0)
            ocr_document.band_pictures[i + 1] = b.getvalue()
        _model_pictures(img, g, i + 1, columns=col is not None, regions=regions)
        ocr_document.shares[i + 1] = layout_model.shares(img, regions)
        spreads += g is not None and col is None
        ocr_document.column_pages = getattr(ocr_document, "column_pages", 0) + (col is not None)
        if col is not None:
            col_jobs.append(len(jobs))
            ocr_document.columns.add(i + 1)
        for hidx, h in enumerate(halves):
            h, ang = deskew(h)
            ocr_document.deskewed = getattr(ocr_document, "deskewed", 0) + (ang != 0)
            ocr_document.halves[(i + 1, hidx)] = h
            b = io.BytesIO(); h.save(b, "PNG")
            jobs.append((b.getvalue(), i + 1, hidx))
    # (the bands across the top of column pages are read after the columns: each joins its page's first column)
    order = sorted(bands)
    all_jobs = jobs + [bands[k] for k in order]
    with ProcessPoolExecutor(workers) as ex:
        pages = list(ex.map(_ocr_half, all_jobs))
        pages = _ocr_languages(all_jobs, pages, ex)
    for k in col_jobs:
        _join_split_heads(pages[k], pages[k + 1])
    for n, k in enumerate(order):
        pages[k] = _band_into_column(pages[len(jobs) + n], pages[k], ocr_document.halves[(all_jobs[k][1], 0)],
                                     Image.open(io.BytesIO(bands[k][0])))
    pages = pages[:len(jobs)]
    ocr_document.bands = len(order)
    # where each word was read, kept before the lines are cleaned up and joined (word_pictures)
    ocr_document.read_lines = [{"page": L["page"], "half": L["half"], "W": L["W"], "words": list(L["words"]),
                                "wx": list(L["wx"]), "y0": L["y0"], "y1": L["y1"], "noise": bool(L.get("noise"))}
                               for p in pages for L in p if L.get("wx") and len(L["wx"]) == len(L["words"])]
    ocr_document.rotated = rotated
    return pages, spreads, len(doc) - len(SKIP_PAGES & set(range(1, len(doc) + 1)))


def _ocr_languages(jobs, pages, ex):
    """A first English reading shows which languages the scan is in. Book pages or columns with passages in
    another language are read again with that language's OCR pack as well ("eng+fra"), when it is installed:
    English-only OCR reads "français" as "frangais". The document's main language goes first."""
    ocr_document.lang = "en"
    ocr_document.ocr_langs = []
    ocr_document.ocr_packs = ""
    ocr_document.reread = 0
    try:
        have = set(pytesseract.get_languages(config=""))
    except Exception:
        have = {"eng"}
    chunks = []                                           # (job index, text of about six lines)
    for k, lines in enumerate(pages):
        texts = [L["text"] for L in lines if not L.get("noise")]
        for i in range(0, len(texts), 6):
            chunks.append((k, " ".join(texts[i:i + 6])))
    found = [(k, language.detect(t)) for k, t in chunks]
    sizes = {}
    for (k, t), (_, lang) in zip(chunks, found):
        if lang:
            sizes[lang] = sizes.get(lang, 0) + len(t)
    main = max(sizes, key=sizes.get) if sizes else "en"
    ocr_document.lang = main
    redo = {}
    for k, lang in found:
        if lang:
            redo.setdefault(k, set()).add(lang)
    packs = {}
    for k, langs in redo.items():
        order = [main] + sorted(langs - {main}) + (["en"] if "en" not in langs | {main} else [])
        names = [language.TESSERACT.get(c) for c in order]
        names = list(dict.fromkeys(n for n in names if n and n in have))
        if names and names != ["eng"]:
            packs[k] = "+".join(names[:3])
    if not packs:
        return pages
    ks = sorted(packs)
    again = list(ex.map(_ocr_half, [tuple(jobs[k]) + (packs[k],) for k in ks]))
    pages = list(pages)
    for k, lines in zip(ks, again):
        pages[k] = lines
    ocr_document.ocr_langs = sorted({c for k in ks for c in packs[k].split("+")})
    ocr_document.ocr_packs = max(packs.values(), key=lambda v: (list(packs.values()).count(v), len(v)))
    ocr_document.reread = len(ks)
    return pages


def _is_blank(lines):
    if any(L.get("figure") is not None for L in lines):
        return False
    return sum(len(L["text"]) for L in lines) < 15


CORRECTIONS, DISPOSITIONS = [], []
# Words a reviewer said to keep exactly as OCR read them: the automatic look-alike correction is skipped for
# these (set from the fixes file's "__keep_as_read__" list before build_document runs).
KEEP_AS_READ: set = set()
# pages (1-based) another reader handles: the typed pages of a file of typed and scanned pages (pdfa11y/mixed.py)
SKIP_PAGES: set = set()
# pages (1-based) whose pictures are drawn together before they are read, not only the largest: scans found by
# mixed.text_scans, which can be pasted with margins or cut into strips
WHOLE_PAGES: set = set()


def _kept(word: str) -> bool:
    from .verify import tokens
    return word in KEEP_AS_READ or " ".join(tokens(word)) in KEEP_AS_READ


def _log_change(cat, before, after):
    """Record every character-level change made to OCR text, so the content check can show it."""
    if before == after or before is None or after is None:
        return
    from difflib import SequenceMatcher
    from .verify import tokens
    a, b = tokens(before), tokens(after)
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            CORRECTIONS.append({"category": cat, "before": " ".join(a[i1:i2]), "after": " ".join(b[j1:j2])})


def _dispose(cat, L):
    DISPOSITIONS.append({"category": cat, "text": L["text"], "page": L.get("page")})


def _model_pictures(img, g, page_no, columns=False, regions=None):
    """Ask the optional layout model (layout_model.py) where the pictures are on a whole page image, before it is
    split into book pages or columns, so a photo that crosses the split stays one picture. Each picture is cropped
    now and filed under the book page or column where it starts (ocr_document.pictures)."""
    if not layout_model.available():
        return
    if regions is None:
        regions = layout_model.find_regions(img)
    if layout_model.tables_available():
        for x0, y0, x1, y1 in layout_model.tables(img, regions=regions):
            if g is not None and x0 < g - 20 < g + 20 < x1:
                if not columns:
                    continue                              # across the fold of a book spread: leave it as text
                # a table printed across both columns of the page: it is read again as one piece, and its
                # words are taken out of both columns
                crop = img.crop((int(x0), int(y0), int(x1), int(y1)))
                b = io.BytesIO(); crop.save(b, "PNG")
                ya = max(0, int(y0 - 0.12 * img.height))         # the strip above, where its title is printed
                above = img.crop((int(x0), ya, int(x1), int(y0)))
                b2 = io.BytesIO(); above.save(b2, "PNG")
                ocr_document.tables.setdefault((page_no, 0), []).append(
                    {"box": (x0, y0, x1, y1), "scale": ocr_document.pt_scale.get(page_no, 0), "png": b.getvalue(),
                     "gutter": g, "above": {"box": (x0, ya, x1, y0), "png": b2.getvalue()}})
                continue
            h0 = 0 if g is None or x1 <= g + 20 else 1
            off = 0 if h0 == 0 else g
            ocr_document.tables.setdefault((page_no, h0), []).append(
                {"box": (max(0, x0 - off), y0, x1 - off, y1), "scale": ocr_document.pt_scale.get(page_no, 0)})
    if _read_formulas():
        _model_formulas(img, g, page_no, regions)
    for x0, y0, x1, y1 in layout_model.pictures(img, regions=regions):
        if min(x1 - x0, y1 - y0) < 150:                       # specks and tiny marks, not pictures
            continue
        crop = img.crop((int(x0), int(y0), int(x1), int(y1)))
        b = io.BytesIO(); crop.save(b, "PNG")
        if g is None:
            parts = [(0, (x0, y0, x1, y1))]
        else:
            parts = []
            if x0 < g - 20:
                parts.append((0, (x0, y0, min(x1, g), y1)))
            if x1 > g + 20:
                parts.append((1, (max(0, x0 - g), y0, x1 - g, y1)))
        if not parts:
            continue
        (h0, box0), rest = parts[0], parts[1:]
        ocr_document.pictures.setdefault((page_no, h0), []).append(
            {"box": box0, "png": b.getvalue(), "also": rest})


def _model_formulas(img, g, page_no, regions, threshold: float = 0.5):
    """Formulas the layout model sees on a scanned page (printed equations, set apart from the text): each is cut
    from the page as a picture for the formula reader (pipeline.read_scan_formulas), and filed under the book page
    or column it stands in (ocr_document.formulas). One that crosses the fold or gutter is left as text."""
    boxes = []
    for r in regions or ():
        if str(r["label"]).lower() != "formula" or r["score"] < threshold:
            continue
        x0, y0, x1, y1 = r["box"]
        # the same formula found twice (one box inside the other): the surer one is kept
        if any(_overlap((x0, y0, x1, y1), b) > 0.5 for b in boxes):
            continue
        boxes.append((x0, y0, x1, y1))
    for x0, y0, x1, y1 in boxes:
        if g is not None and x0 < g - 20 < g + 20 < x1:
            continue
        m = 6
        crop = img.crop((max(0, int(x0) - m), max(0, int(y0) - m), min(img.width, int(x1) + m),
                         min(img.height, int(y1) + m)))
        b = io.BytesIO(); crop.convert("RGB").save(b, "PNG")
        h0 = 0 if g is None or x1 <= g + 20 else 1
        off = 0 if h0 == 0 else g
        ocr_document.formulas.setdefault((page_no, h0), []).append(
            {"box": (max(0, x0 - off), y0, x1 - off, y1), "png": b.getvalue()})


def _read_formulas() -> bool:
    """The formulas of a scanned document are read as math (admin switch, free formula reader): only then are
    the formula areas set apart from the text; otherwise the pages read as before."""
    from . import formula_model, math_reader
    return math_reader.enabled() and bool(formula_model.readers())


def _formula(b) -> bool:
    """A paragraph that is a printed formula the layout model found: never joined with the text around it."""
    return bool(getattr(b, "scan_formula", None))


def _overlap(a, b) -> float:
    """The share of the smaller box that the two boxes have in common."""
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    small = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / small if small > 0 else 0


# pictures of the printed formulas of a scanned document, by id ("<page>.<n>"), for the formula reader
FORMULA_PNG: dict = {}


def _place_model_formulas(keys, pages) -> int:
    """Mark the OCR'd lines that stand inside a formula the layout model found (line["formula"] = its id): they
    become a paragraph of their own, which the formula reader may replace with the formula as math. Lines of
    prose inside a box (ten words or more) mean the box is not a formula alone: it is left as text."""
    FORMULA_PNG.clear()
    found = getattr(ocr_document, "formulas", {})
    halves = getattr(ocr_document, "halves", {})
    by_key = dict(zip(keys, pages))
    n = 0
    for key in keys:
        lines = by_key.get(key)
        if not lines:
            continue
        img = halves.get(key)
        s = 2 if img is not None and img.width < 1400 else 1
        for k, f in enumerate(found.get(key, [])):
            box = tuple(v * s for v in f["box"])
            inner = [L for L in lines if L.get("figure") is None and not L.get("formula")
                     and box[0] <= (L["x0"] + L["x1"]) / 2 <= box[2] and box[1] <= (L["y0"] + L["y1"]) / 2 <= box[3]]
            if not inner or any(len(L["words"]) >= 10 for L in inner):
                continue
            fid = f"{key[0]}.{key[1]}.{k}"
            for L in inner:
                L["formula"] = fid
            FORMULA_PNG[fid] = f["png"]
            n += 1
    return n


def _place_model_pictures(keys, pages):
    """Put the pictures the layout model found into the OCR'd lines of each book page or column, where they
    start. OCR lines inside a picture are its labels or marks read as letters: they are left out of the text
    and logged. Lines of real text inside the box (four or more good words) stay text. A box that is mostly
    clear text (a block of print, or one line of big type) is not taken as a picture."""
    found = getattr(ocr_document, "pictures", {})
    n_tables = _place_model_pictures.tables = [0]
    _place_table.confirmed = [0]
    if not found and not getattr(ocr_document, "tables", {}):
        return 0
    halves = getattr(ocr_document, "halves", {})
    by_key = dict(zip(keys, pages))
    extra = {}                                             # parts of a picture that crosses a column split
    for (pg, h), pics in found.items():
        for pic in pics:
            for h2, box in pic["also"]:
                extra.setdefault((pg, h2), []).append(box)
    n = 0

    def scale(key):
        img = halves.get(key)
        return 2 if img is not None and img.width < 1400 else 1

    def real_line(L):
        return len(L["words"]) >= 4 and st.mean(L["conf"]) >= 75 and _real_ratio(L["words"]) >= 0.7

    def inside(L, box):
        cx, cy = (L["x0"] + L["x1"]) / 2, (L["y0"] + L["y1"]) / 2
        return box[0] <= cx <= box[2] and box[1] <= cy <= box[3]

    def keep_text(L, whole_page, box):
        # clear words inside a picture stay text only across most of its width (text the box overlaps); a
        # shorter line is the picture's own legend ("Limit of 50% French surnames" under a map)
        if real_line(L) and (L["x1"] - L["x0"] >= 0.7 * (box[2] - box[0]) or whole_page) or re.match(r"\s*(Fig(ure)?\.?|Map|Plate)\s*[\dIVX]+\b", L["text"]):
            return True                                    # (a caption printed beside or across its picture)
        # a picture that fills most of the page is usually a cover: its clearly printed words are its title
        return whole_page and st.mean(L["conf"]) >= 80 and _real_ratio(L["words"]) >= 0.99

    def title_above(L, box):
        # a map's own title printed just above its frame ("CAJUN TERRITORY"): short, set in from the box's
        # left edge, and touching the top of the box
        h = L["y1"] - L["y0"]
        return L["y0"] < box[1] <= L["y1"] + 0.5 * h and box[0] + 0.1 * (box[2] - box[0]) < L["x0"] \
            and L["x1"] <= box[2] + h and not real_line(L) and not keep_text(L, False, box)

    def take(lines, box, whole_page=False):
        kept, gone = [], []
        for L in lines:
            (gone if inside(L, box) and not keep_text(L, whole_page, box) or title_above(L, box)
             else kept).append(L)
        for L in gone:
            DISPOSITIONS.append({"category": "OCR of a picture’s labels (the picture is kept as an image)",
                                 "text": L["text"], "page": L.get("page")})
        return kept

    for key in keys:
        lines = by_key.get(key)
        if lines is None:
            continue
        s = scale(key)
        img = halves.get(key)
        for tb in getattr(ocr_document, "tables", {}).get(key, []):
            n_tables[0] += _place_table(lines, tb, s, img, other=by_key.get((key[0], 1)),
                                        other_scale=scale((key[0], 1)), number=n_tables[0] + 1)
        for pic in found.get(key, []):
            box = tuple(v * s for v in pic["box"])
            area = max(1, (box[2] - box[0]) * (box[3] - box[1]))
            inner = [L for L in lines if inside(L, box)]
            text_area = sum((L["x1"] - L["x0"]) * (L["y1"] - L["y0"]) for L in inner if real_line(L))
            big = [L for L in inner if (L["x1"] - L["x0"]) * (L["y1"] - L["y0"]) > 0.5 * area
                   and st.mean(L["conf"]) >= 80 and re.search(r"[A-Za-z]{2,}", L["text"])]
            if text_area > 0.4 * area or big:
                continue
            pw, ph = (img.width * s, img.height * s) if img is not None else (box[2], box[3])
            lines[:] = take(lines, box, whole_page=area >= 0.7 * pw * ph)
            hs = [L["h"] for L in lines if L.get("h")]
            W = lines[0]["W"] if lines else (img.width * s if img is not None else box[2])
            H = lines[0]["H"] if lines else (img.height * s if img is not None else box[3])
            fig = {"text": "", "words": [], "conf": [100], "x0": box[0], "x1": box[2], "y0": box[1], "y1": box[3],
                   "h": st.median(hs) if hs else 20, "page": key[0], "half": key[1], "W": W, "H": H,
                   "figure": pic["png"], "model_picture": True}
            at = next((i for i, L in enumerate(lines) if L["y0"] >= box[1] and L.get("figure") is None), len(lines))
            lines.insert(at, fig)
            n += 1
        for box in extra.get(key, []):
            lines[:] = take(lines, tuple(v * s for v in box))
    return n


_CLEAN_NUMBER = re.compile(r"\(?[-+−]?\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?%?\)?[a-z*†]?|\(?[-+−]?\.\d+%?\)?|[—–-]+|n\.?a\.?")


def _table_ocr(tb, s, like):
    """OCR a table printed across both columns, as one piece, in the first column's line pixels."""
    crop = Image.open(io.BytesIO(tb["png"]))
    sc = 2 if crop.width < 1400 else 1                    # _prep upscales narrow images
    out = []
    packs = getattr(ocr_document, "ocr_packs", "") or "eng"
    for L in _ocr_half((tb["png"], like["page"], 0, packs)):
        T = dict(L)
        T["x0"], T["x1"] = (L["x0"] / sc + tb["box"][0]) * s, (L["x1"] / sc + tb["box"][0]) * s
        T["y0"], T["y1"] = (L["y0"] / sc + tb["box"][1]) * s, (L["y1"] / sc + tb["box"][1]) * s
        T["wx"] = [((a / sc + tb["box"][0]) * s, (b / sc + tb["box"][0]) * s) for a, b in L["wx"]]
        T["h"] = L["h"] / sc * s
        T["half"], T["W"], T["H"] = 0, like["W"], like["H"]
        out.append(T)
    return crop, [T for T in out if not T.get("noise")]


def _table_title(lines, at):
    """Short lines just above a scanned table that start with its label ("TABLE I", "Table 2") and run down to the
    table: its caption, as printed."""
    j, top = at, None
    while j > 0 and at - j < 5:
        L, below = lines[j - 1], lines[j]
        if L.get("figure") is not None or below["y0"] - L["y1"] > 2.5 * max(L["y1"] - L["y0"], 1):
            break
        if L["x1"] - L["x0"] > 0.7 * L["W"] or len(L["words"]) > 12:
            break
        j -= 1
        if re.match(r"(TABLE|Table)\s+([IVXL]+|\d+)\b", L["text"]):
            top = j
            break
    return top


TABLE_PNG: dict = {}          # a doubtful table number's key -> a picture of it as printed


def _cut(img, box, pad_x, pad_y) -> bytes:
    """A small picture of what is printed in box, with a little of what stands around it, and the box outlined."""
    from PIL import ImageDraw
    x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(img.width, box[2]), min(img.height, box[3])
    if x1 - x0 < 2 or y1 - y0 < 2:
        return b""                                        # nothing of it is on this picture
    left, top = max(0, int(x0 - pad_x)), max(0, int(y0 - pad_y))
    out = img.crop((left, top, min(img.width, int(x1 + pad_x)), min(img.height, int(y1 + pad_y))))
    out = ImageOps.autocontrast(out.convert("L"), cutoff=1).convert("RGB")
    f = 44 / max(1, y1 - y0)                              # every picture shows its words at about the same size
    out = out.resize((max(1, round(out.width * f)), max(1, round(out.height * f))), Image.LANCZOS)
    ImageDraw.Draw(out).rectangle([round(v * f) for v in (x0 - left - 3 / f, y0 - top - 3 / f, x1 - left + 3 / f, y1 - top + 3 / f)],
                                  outline=(200, 0, 0), width=2)
    buf = io.BytesIO()
    out.quantize(32).save(buf, "PNG")
    return buf.getvalue()


def word_pictures(wanted) -> list:
    """For each (word, the text around it), (page, picture of the word as printed), or None when the word can't be
    found where the OCR read it. A word can stand on several lines: the one whose neighbors fit best is shown."""
    halves, lines = getattr(ocr_document, "halves", {}), getattr(ocr_document, "read_lines", [])
    squash = lambda t: re.sub(r"[^\w']", "", t.replace("’", "'"))
    line_words = [[squash(w) for w in L["words"]] for L in lines]
    where = {}
    for i, ws in enumerate(line_words):
        for k, w in enumerate(ws):
            where.setdefault(w, []).append((i, k))
        # a word broken at the end of a line ("connex-" / "ion"): shown where it starts
        if i + 1 < len(lines) and lines[i]["words"][-1][-1:] in ("-", "¬") and lines[i + 1]["page"] == lines[i]["page"]:
            where.setdefault(ws[-1] + line_words[i + 1][0], []).append((i, len(ws) - 1))
    out = []
    for word, context in wanted:
        key = squash(word)
        found = where.get(key) or [(i, k) for w, at in where.items() if len(key) > 2 and key in w for i, k in at]
        near = {squash(t) for t in str(context or "").split()} - {key, ""}

        def fit(at):
            i, k = at
            around = {w for j in range(max(0, i - 1), min(len(lines), i + 2)) for w in line_words[j]}
            return (not lines[i]["noise"], len(near & around))
        best = max(found, key=fit, default=None)
        L = lines[best[0]] if best else None
        img = halves.get((L["page"], L["half"])) if L else None
        if img is None:
            out.append(None)
            continue
        s = img.width / L["W"]
        a, b = L["wx"][best[1]]
        h = (L["y1"] - L["y0"]) * s
        out.append((L["page"], _cut(img, (a * s, L["y0"] * s, b * s, L["y1"] * s), 5 * h, 0.35 * h)))
    return out


def _second_reading(crop, boxes):
    """A doubtful table cell read a second time on its own: (kind, value, confidence). A dash is told by its
    shape (one short flat stroke); a number is read again as one line of digits."""
    if not boxes:
        return None
    pad = 4                                               # (sideways only: the rows above and below are close)
    x0 = max(0, int(min(b["l"] for b in boxes)) - pad)
    y0 = max(0, int(min(b["t"] for b in boxes)))
    x1 = min(crop.width, int(max(b["r"] for b in boxes)) + pad)
    y1 = min(crop.height, int(max(b["b"] for b in boxes)))
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None
    cell = ImageOps.autocontrast(crop.crop((x0, y0, x1, y1)).convert("L"))
    ink = np.asarray(cell, dtype=np.uint8) < 128
    ys, xs = np.nonzero(ink)
    if len(xs) == 0:
        return None
    w, h = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    rows = ink[ys.min():ys.max() + 1].any(axis=1)
    cols = ink[:, xs.min():xs.max() + 1].any(axis=0)
    if w >= 6 and h <= 0.35 * w and rows.all() and cols.all():
        return ("dash", "—", 100)                           # one unbroken flat stroke
    if h >= 1.8 * w and h >= 0.5 * (y1 - y0) and rows.all() and cols.all():
        return ("number", "1", 100)                         # one unbroken upright stroke: the figure one
    big = cell.resize((cell.width * 3, cell.height * 3))
    big = ImageOps.expand(big, border=20, fill=255)
    d = _tess_data(big, config="--psm 7 --oem 1 -c tessedit_char_whitelist=0123456789",
                                  output_type=pytesseract.Output.DICT)
    got = [(t.strip(), float(c)) for t, c in zip(d["text"], d["conf"]) if t.strip()]
    if len(got) != 1:
        return None
    return ("number", got[0][0], got[0][1])


def _place_table(lines, tb, s, img, other=None, other_scale=1, number=1):
    """A table the layout model found on a scanned page: the table model sorts the OCR'd words inside it into
    rows and columns. The words are the OCR's own, none changed or dropped (if the model leaves one out, the
    lines stay as they were). Numbers that may be misread are listed for a person to check."""
    if img is None or not tb.get("scale") or not lines:
        return 0
    box = tuple(v * s for v in tb["box"])                 # in the OCR'd lines' pixels

    def within(L, bx):
        return (L.get("figure") is None and bx[0] <= (L["x0"] + L["x1"]) / 2 <= bx[2]
                and bx[1] <= (L["y0"] + L["y1"]) / 2 <= bx[3])
    gone_other, strip_title = [], None
    if tb.get("png"):                                     # across both columns: read again as one piece
        crop, inside = _table_ocr(tb, s, lines[0])
        g = tb["gutter"]
        top_y = tb["box"][1]
        if inside and tb.get("above"):                    # its title, printed across both columns too
            _, strip = _table_ocr(tb["above"], s, lines[0])
            t = _table_title(strip + inside[:1], len(strip))
            if t is not None:
                strip_title = strip[t:]
                top_y = strip_title[0]["y0"] / s - 5
        band = (tb["box"][0], top_y, tb["box"][2], tb["box"][3])
        here = [L for L in lines if within(L, tuple(v * s for v in band))]
        if other is not None:
            ob = tuple(v * other_scale for v in (band[0] - g, band[1], band[2] - g, band[3]))
            gone_other = [L for L in other if within(L, ob)]
    else:
        inside = here = [L for L in lines if within(L, box)]
        crop = None
    if len(inside) < 3:
        return 0
    f = tb["scale"] / s                                    # OCR'd-line pixels -> table picture at 144 dpi
    x0, y0 = box[0], box[1]
    tokens, words = [], []
    for L in inside:
        wx = L.get("wx") or [(L["x0"], L["x1"])] * len(L["words"])
        for w, (a, b), c in zip(L["words"], wx, L["conf"]):
            tokens.append({"id": len(tokens), "text": w,
                           "bbox": {"l": (a - x0) * f, "t": (L["y0"] - y0) * f, "r": (b - x0) * f, "b": (L["y1"] - y0) * f}})
            words.append((w, c))
    if crop is None:
        crop = img.crop(tuple(int(v) for v in tb["box"]))
    crop = crop.resize((max(1, int(crop.width * tb["scale"])), max(1, int(crop.height * tb["scale"]))))
    cells = layout_model.read_table(crop, tokens)
    if not cells:
        return 0
    nrow = max(c["row"] + c["rows"] for c in cells)
    ncol = max(c["col"] + c["cols"] for c in cells)
    if nrow < 2 or ncol < 2:
        return 0

    def text(c):
        ids = sorted(c["ids"], key=lambda i: (round(tokens[i]["bbox"]["t"] / 8), tokens[i]["bbox"]["l"]))
        return " ".join(tokens[i]["text"] for i in ids)
    # header rows: the top rows whose filled cells are all column headers
    hdr = 0
    for r in range(nrow):
        row = [c for c in cells if c["row"] == r and c["ids"]]
        if row and all(c["header"] for c in row) and r == hdr:
            hdr += 1
        else:
            break
    hdr = min(hdr, nrow - 1)
    header_spans = [[(text(c), c["col"], c["cols"]) for c in cells if c["row"] == r and c["ids"]] for r in range(hdr)]
    rows = [[""] * ncol for _ in range(nrow - hdr)]
    for c in cells:
        if c["row"] >= hdr:
            rows[c["row"] - hdr][c["col"]] = text(c)
    # a second header row of short unit labels under the group names ("N  %  N  %"), read by the model as the
    # first body row: it is a header row too
    if header_spans and len(rows) > 2:
        unit = [v for v in rows[0][1:] if v]
        if len(unit) >= 2 and all(len(v) <= 4 and not re.search(r"\d", v) for v in unit):
            header_spans.append([(v, k, 1) for k, v in enumerate(rows[0]) if v])
            rows = rows[1:]
            hdr += 1
    # look-alike characters in a column of numbers ("]" or "l" for 1, "= =«77" for 77): corrected and logged
    # like any OCR correction, and still listed for checking
    fixed = {}

    def fix_number(v):
        c = re.sub(r"^[=«»~§\s]+(?=\S)", "", v)
        c2 = re.sub(r"[\]\[|lI]", "1", c)
        if re.fullmatch(r"[\d1]+", c2) and re.search(r"\d", v):
            c = c2
        elif re.fullmatch(r"[\]\[|lI]{1,3}", c):
            c = "1" * len(c)
        elif re.fullmatch(r"[_\-—–]*[\-—–][_\-—–]*", c):
            c = "—"
        return c if c != v and _CLEAN_NUMBER.fullmatch(c) else None
    for col in range(1, ncol):
        vals = [r[col] for r in rows if r[col]]
        if not vals or sum(bool(_CLEAN_NUMBER.fullmatch(v) or fix_number(v)) for v in vals) < 0.5 * len(vals):
            continue
        for ri, r in enumerate(rows):
            v = r[col]
            if not v or _CLEAN_NUMBER.fullmatch(v) or _kept(v):
                continue
            c = fix_number(v)
            if c:
                _log_change("OCR correction (look-alike characters)", v, c)
                fixed[(ri, col)] = v
                r[col] = c
    # a number that may be misread: an unsure word, or anything but a clean number or dash in a column of numbers
    labels = [r[0] for r in rows]
    suspects = []
    confirmed = _place_table.confirmed
    heads = {}
    for hrow in header_spans:
        for t, start, span in hrow:
            for k in range(start, start + span):
                heads[k] = (heads.get(k, "") + " " + t).strip()
    conf_of = {}
    for i, (w, c) in enumerate(words):
        conf_of[i] = c
    for col in range(1, ncol):
        vals = [r[col] for r in rows if r[col]]
        if not vals or sum(bool(_CLEAN_NUMBER.fullmatch(v)) for v in vals) < 0.5 * len(vals) and not any(
                (ri, col) in fixed for ri in range(len(rows))):
            continue
        for ri, r in enumerate(rows):
            v = r[col]
            cell = next((c for c in cells if c["row"] == ri + hdr and c["col"] == col), None)
            unsure = cell is not None and any(0 <= conf_of[i] < 60 for i in cell["ids"])
            if v and (not _CLEAN_NUMBER.fullmatch(v) or unsure or (ri, col) in fixed):
                # a second reading of the cell on its own that agrees with the value settles it
                second = _second_reading(crop, [tokens[i]["bbox"] for i in cell["ids"]]) if cell else None
                agrees = second is not None and _CLEAN_NUMBER.fullmatch(v) and (
                    second[0] == "dash" and re.fullmatch(r"[—–-]+", v)
                    or second[0] == "number" and second[1] == v and second[2] >= 80)
                if agrees:
                    confirmed[0] += 1
                    continue
                if cell and cell["ids"]:
                    bx = [tokens[i]["bbox"] for i in cell["ids"]]
                    at = (min(b["l"] for b in bx), min(b["t"] for b in bx), max(b["r"] for b in bx), max(b["b"] for b in bx))
                    TABLE_PNG[f"t{number}-r{ri}-c{col}"] = _cut(crop, at, 3 * (at[3] - at[1]), 0.35 * (at[3] - at[1]))
                suspects.append({"row": labels[ri], "column": heads.get(col, f"column {col + 1}"), "read_as": fixed.get((ri, col), v),
                                 "changed_to": v if (ri, col) in fixed else "", "page": inside[0]["page"],
                                 "key": f"t{number}-r{ri}-c{col}", "r": ri, "c": col})
    first = inside[0]
    at = next((i for i, L in enumerate(lines) if L["y0"] >= box[1] - 5 and L.get("figure") is None), len(lines))
    if here:
        at = min(at, lines.index(here[0]))
    if strip_title is not None:
        title, top = strip_title, at
    else:
        top = _table_title(lines, at)
        title = lines[top:at] if top is not None else []
    placeholder = {"text": "", "words": [], "conf": [100], "x0": box[0], "x1": box[2], "y0": box[1], "y1": box[3],
                   "h": first["h"], "page": first["page"], "half": 0 if tb.get("png") else first["half"],
                   "W": first["W"], "H": first["H"], "figure": b"",
                   "table": {"rows": rows, "header_spans": header_spans, "suspects": suspects,
                             "caption": " ".join(L["text"] for L in title)},
                   "table_lines": title + inside}
    gone = {id(L) for L in here + title}
    lines[:] = [L for L in lines if id(L) not in gone]
    ref = title[0]["y0"] if title else box[1]
    placeholder["y0"] = min(placeholder["y0"], ref)
    lines.insert(next((i for i, L in enumerate(lines) if L["y0"] >= ref and L.get("figure") is None), len(lines)),
                 placeholder)
    if gone_other:
        drop = {id(L) for L in gone_other}
        other[:] = [L for L in other if id(L) not in drop]
    return 1


def _body_height(lines) -> float:
    """The height of the running text's lines: of the long lines, or of any when none is long (a scan whose pages
    couldn't be read, or with a few words on them)."""
    hs = [L["h"] for L in lines if len(L["text"]) > 40] or [L["h"] for L in lines]
    return st.median(hs) if hs else 20


def build_document(path: str, source_name: str) -> Document:
    from . import scan_cache
    scan_cache.start(path)                                # the same PDF read before: its OCR is reused
    pages, spreads, npages = ocr_document(path)
    CORRECTIONS.clear(); DISPOSITIONS.clear(); TABLE_PNG.clear()
    unread_pages = unread.set_apart(list(getattr(ocr_document, "halves", {}).keys()), pages, ocr_document, _dispose)
    nmodel = _place_model_pictures(list(getattr(ocr_document, "halves", {}).keys()), pages)
    FORMULA_PNG.clear()
    if _read_formulas():
        _place_model_formulas(list(getattr(ocr_document, "halves", {}).keys()), pages)
    # a table's OCR'd lines are still the original text (now sorted into cells), so the content check sees them
    raw_lines = [(T["page"], T["y0"], T["y1"], T["H"], T["text"]) for p in pages for L in p
                 for T in (L.get("table_lines") or [L]) if T.get("text")]
    for p in pages:
        for L in p:
            if L.get("noise") and L.get("formula"):
                # OCR of a printed formula looks like noise: kept for the formula reader, which reads its picture
                # (pipeline.read_scan_math leaves it out again if the reading can't be used)
                L["noise"], L["formula_noise"] = False, True
            if L.get("noise"):
                _dispose("scanner noise or handwriting read as text (not printed text)", L)
    pages = [[L for L in p if not L.get("noise")] for p in pages]
    pages = [p for p in pages if p]
    notes = []
    if getattr(ocr_document, "rotated", 0):
        notes.append(f"Turned {ocr_document.rotated} sideways-scanned pages upright before OCR.")
    if getattr(ocr_document, "reread", 0):
        names = [language.NAMES.get(c, c) for c, t in language.TESSERACT.items()
                 if t in ocr_document.ocr_langs and t != "eng"] or ["English"]
        notes.append(f"Read {ocr_document.reread} page part(s) again with text recognition for {_and(names)}, "
                     f"because they have passages in {_and(names)}.")
    if getattr(ocr_document, "deskewed", 0):
        notes.append(f"Straightened {ocr_document.deskewed} tilted page images before OCR.")
    if spreads:
        notes.append(f"Split {spreads} two-page spreads into {2 * spreads} single book pages to fix reading order.")
    for p in pages:
        if _is_blank(p):
            for L in p:
                _dispose("scanner noise or handwriting read as text (not printed text)", L)
    pages = [p for p in pages if not _is_blank(p)]
    ntab = getattr(_place_model_pictures, "tables", [0])[0]
    if ntab:
        notes.append(f"Read {ntab} scanned table(s) into rows and columns with the table model (the words are "
                     "OCR’s own, none changed); numbers that may be misread are listed for checking.")
        nconf = getattr(_place_table, "confirmed", [0])[0]
        if nconf:
            notes.append(f"Read {nconf} doubtful table number(s) a second time on their own; the second reading "
                         "agreed, so they are not listed for checking.")
    if unread_pages:
        notes.append(f"Kept {len(unread_pages)} scanned page(s) as pictures because their text couldn’t be read; each "
                     "has a description to approve in Review Scanned Text.")
    if nmodel:
        notes.append(f"Kept {nmodel} picture(s) found by the layout model as images (any words OCR read inside them "
                     "were left out of the text and logged); alt text needs review.")
    nfig = _find_figures(pages, getattr(ocr_document, "halves", {}))
    if nfig:
        notes.append(f"Kept {nfig} figure(s) as images (their labels had been OCR’d as garbled text); alt text needs review.")

    # --- running heads & page numbers: top/bottom lines that repeat or are bare numbers
    tops = {}
    for p in pages:
        for L in p[:2] + p[-1:]:
            key = re.sub(r"[^a-z]", "", L["text"].lower())[:30]
            if len(key) > 8:
                tops[key] = tops.get(key, 0) + 1
    repeat_keys = {k for k, v in tops.items() if v >= 3}
    from difflib import SequenceMatcher

    def top_key(p):
        L = p[0]
        return re.sub(r"[^a-z]", "", L["text"].lower()) if len(L["text"]) < 60 else ""
    top_keys = [top_key(p) for p in pages]
    first_y = st.median([p[0]["y0"] / p[0]["H"] for p in pages]) if pages else 0

    from .verify import DOWNLOAD_STAMP_RE

    def runs_on(L, p):
        """A line at the edge of a page or column that is plainly part of the text, not a running head: it breaks off
        in the middle of a word, starts in the middle of a sentence, is a numbered section heading, or the next line
        carries it on at the ordinary distance (a caption that starts with its number, "4 The radiation counter on
        Pioneer III recorded two radi-")."""
        t = L["text"].strip()
        if re.match(r"\d{1,2}\.\s+[A-Z][A-Za-z]{2,}.*[A-Za-z]$", t):
            return True
        if len(p) < 2 or len(re.findall(r"[A-Za-z]{2,}", t)) < 4 or DOWNLOAD_STAMP_RE.search(t):
            return False
        if re.search(r"[a-z]{2,}-$", t) or re.match(r"[a-z]{2,}", t):
            return True
        if L is not p[0]:
            return False
        nxt = p[1]
        gap = nxt["y0"] - L["y1"]
        usual = st.median([b["y0"] - a["y1"] for a, b in zip(p[1:6], p[2:7])]) if len(p) > 3 else 0
        return bool(re.match(r"[a-z]", nxt["text"].strip()) or re.match(r"\d{1,2}\s+[A-Z]", t)) and 0.8 < nxt["h"] / max(1, L["h"]) < 1.25 \
            and gap <= max(usual, 0) + 0.35 * L["h"] and abs(nxt["x0"] - L["x0"]) < 4 * L["h"]

    def is_running_head(L, p):
        if L is not p[0] and L is not (p[1] if len(p) > 1 else None) and L is not p[-1]:
            return False
        if L.get("figure") is not None:                    # a picture at the top of a column, not a running head
            return False
        # an article's title under the journal line, read with the band across the first page: it repeats as
        # the running head on later pages but here it is the title
        if L.get("band") and L is not p[0]:
            return False
        # the second line of a page sitting well below the margin is text (a title's second line that matches
        # the running head of later pages: "YOUTH GROUPS AND CHARIVARIS IN" under "THE REASONS OF MISRULE:")
        if L is not p[0] and L is not p[-1] and L["y0"] / L["H"] > first_y + 0.06 and L["y1"] < 0.85 * L["H"]:
            return False
        # running heads live in the page margins; a chapter title lower on the page is kept even if it repeats
        if L is p[0] and L["y0"] / L["H"] > first_y + 0.08 and L["y1"] < 0.85 * L["H"]:
            return False
        key = re.sub(r"[^a-z]", "", L["text"].lower())[:30]
        if runs_on(L, p) and not any(SequenceMatcher(None, key, k).ratio() > 0.75 for k in repeat_keys):
            return False
        # misread running heads still resemble the heads on other pages ("A Mopbesrt PROPOSAL" ~ "A MODEST PROPOSAL")
        if L is p[0]:
            k = top_key(p)
            if len(k) >= 6 and sum(1 for o in top_keys if o and len(o) >= 6
                                   and SequenceMatcher(None, k, o).ratio() >= 0.5) >= 3:
                return True
        # a short margin line with a page number at either end ("A MODEST PROPOSAL * 299", even when misread)
        if len(L["text"]) < 60 and (L["y1"] / L["H"] < first_y + 0.06 or L["y0"] > 0.9 * L["H"]) and \
                re.search(r"(^\s*\d{1,3}\b|\b\d{1,3}\s*$)", L["text"]) and len(p) > 3:
            return True
        if any(SequenceMatcher(None, key, k).ratio() > 0.75 for k in repeat_keys):
            return True
        # one-off running head (e.g. previous chapter's): short first line, separated, small type
        if L is p[0] and len(p) > 3 and not re.match(r"(chapter|part|section)\b", L["text"], re.I):
            gap_below = p[1]["y0"] - L["y1"]
            gap_next = p[2]["y0"] - p[1]["y1"]
            if len(L["text"]) < 60 and gap_below > 1.8 * max(gap_next, 1) and L["h"] < 1.15 * p[1]["h"] \
                    and not _set_larger(L, p):
                return True
        return False

    def is_folio(L, p):
        if L is not p[0] and L is not p[-1] and L is not (p[1] if len(p) > 1 else None):
            return False
        return re.fullmatch(r"[\divxlcIl|!]{1,4}", L["text"].replace(" ", "")) is not None

    removed = 0
    clean = []
    RUNNING_HEADS.clear()
    for p in pages:
        keep = []
        for L in p:
            if is_running_head(L, p) or is_folio(L, p):
                _dispose("page header/footer/number (artifact)", L)
                if not is_folio(L, p):
                    RUNNING_HEADS.append(re.sub(r"[^a-z]", "", L["text"].lower()))
                removed += 1
                continue
            keep.append(L)
        if keep:
            clean.append(keep)
    notes.append(f"Removed {removed} running heads and page numbers that interrupted the text.")

    # --- footnotes: small type at the foot of the page, often in two columns; moved to a Notes section
    footnotes = []
    _bh = _body_height([L for p in clean for L in p])
    for p in clean:
        found = _take_footnotes(p, _bh)
        if found:
            footnotes += found
            del p[len(p) - found.nlines:]
    clean = [p for p in clean if p]
    if footnotes:
        notes.append(f"Moved {len(footnotes)} footnotes from the page bottoms into a Notes section so they no longer interrupt the text.")

    # --- body metrics
    allL = [L for p in clean for L in p]
    body_h = _body_height(allL)
    gaps = []
    for p in clean:
        for a, b in zip(p, p[1:]):
            gaps.append(b["y0"] - a["y1"])
    line_gap = st.median([g for g in gaps if g > 0]) if gaps else body_h * 0.4

    # --- group lines into paragraphs / heading candidates
    paras = []      # dicts: text, lines, kind, size, page
    # the running text's letter width: a short line in clearly wider letters is set in larger type (a heading),
    # even when its OCR box isn't taller (a bold title in capitals and small letters has no descenders)
    _bw = [_letter_width(X) for p in clean for X in p if len(X["text"]) > 30 and X.get("figure") is None]
    body_w = st.median(_bw) if _bw else 0
    for p in clean:
        lmargin = _fit_edge(p, "x0", body_h)
        rmargin = _fit_edge(p, "x1", body_h)
        prev = None
        for idx, L in enumerate(p):
            if L.get("figure") is not None:
                paras.append({"kind": "figure", "lines": [L], "size": 0, "page": L["page"]})
                prev = None
                continue
            if L.get("formula"):
                # a printed formula: a paragraph of its own (one per formula), never a heading
                cur = paras[-1] if paras else None
                if cur is not None and cur.get("formula") == L["formula"]:
                    cur["lines"].append(L)
                else:
                    paras.append({"kind": "para", "lines": [L], "size": L["h"], "page": L["page"],
                                  "formula": L["formula"], "noise": True})
                cur = paras[-1]
                cur["noise"] = cur["noise"] and bool(L.get("formula_noise"))
                prev = L
                continue
            margin, right = lmargin(L["y0"]), rmargin(L["y0"])
            width = max(right - margin, 1)
            gap_above = (L["y0"] - prev["y1"]) if prev else 999
            # wider letters alone make a heading only for a line set apart from the text above it
            # (OCR letter widths wander inside running text, and a paragraph must not split there)
            big = L["h"] > body_h * 1.18 or (len(L["text"]) < 100 and _title_shape(L["text"])
                                             and gap_above > line_gap * 1.3 and _set_larger(L, p, body_w))
            nxt = p[idx + 1] if idx + 1 < len(p) else None
            gap_below = (nxt["y0"] - L["y1"]) if nxt else 999
            short = (L["x1"] - L["x0"]) < 0.75 * width
            isolated = gap_above > line_gap * 2.2 and (gap_below > line_gap * 1.8 or (nxt and nxt["h"] > body_h * 1.1))
            no_term = not L["text"].rstrip().endswith(".") and (big or not L["text"].rstrip().endswith(","))
            heading_like = (big and no_term and len(L["text"]) < 100) or (isolated and short and no_term and len(L["text"]) < 90)
            caps_line = (L["text"].upper() == L["text"] and 2 <= len(L["text"].split()) <= 8 and no_term
                         and re.search(r"[A-Z]{3}", L["text"]) and gap_below > line_gap * 1.3)
            heading_like = heading_like or bool(caps_line)
            cur0 = paras[-1] if paras else None
            wraps = (cur0 is not None and cur0["kind"] == "heading" and prev is not None and cur0["page"] == L["page"]
                     and (cur0["lines"][-1]["text"].rstrip().endswith((",", ":"))
                          or cur0["size"] > body_h * 1.18
                          and (re.findall(r"[A-Za-z]+", cur0["lines"][-1]["text"]) or [""])[-1].lower() in _FUNC)
                     and gap_above < line_gap * 2.2 and len(L["text"]) < 60)
            if wraps and not heading_like and not cur0["lines"][-1]["text"].rstrip().endswith((",", ":")) \
                    and L["y1"] - L["y0"] >= 0.8 * (cur0["lines"][-1]["y1"] - cur0["lines"][-1]["y0"]):
                heading_like = big = True                  # a big title's second line ("regional identity")
            # a capitals title's next line ("THE REASONS OF MISRULE:" / "YOUTH GROUPS AND CHARIVARIS IN"): the
            # title above is left open and this line is set in the same capitals right under it
            caps_wrap = cur0 is not None and cur0["kind"] == "heading" and prev is not None \
                and cur0["page"] == L["page"] and cur0["lines"][-1] is prev \
                and (prev["text"].rstrip().endswith((",", ":"))
                     or (re.findall(r"[A-Za-z]+", prev["text"]) or [""])[-1].lower() in _FUNC) \
                and prev["text"].upper() == prev["text"] and L["text"].upper() == L["text"] \
                and len(L["text"].split()) >= 2 and re.search(r"[A-Z]{3}", L["text"]) and no_term \
                and gap_above < 1.2 * L["h"] and abs((L["y1"] - L["y0"]) - (prev["y1"] - prev["y0"])) < 0.25 * body_h
            if caps_wrap:
                heading_like = True
            if heading_like and not wraps and not caps_wrap and not L.get("figure") and not _heading_text_ok(L["text"], short, big):
                heading_like = False
            indent = L["x0"] - margin > body_h * 0.9
            if indent and prev is not None and abs(L["x0"] - prev["x0"]) < body_h * 0.5 and \
                    prev["x0"] - lmargin(prev["y0"]) > body_h * 0.9 and gap_above < line_gap * 2.0 and \
                    not prev["text"].rstrip().endswith(TERMINAL):
                indent = False                    # second line beside a drop cap (or a block quote's next line)
            cur = paras[-1] if paras else None
            if heading_like:
                if cur and cur["kind"] == "heading" and prev is not None and cur["page"] == L["page"] \
                        and ((gap_above < max(line_gap * 2.2, 1.2 * L["h"]) and abs(cur["size"] - L["h"]) < body_h * 0.25)
                             or (big and cur["size"] > body_h * 1.18 and gap_above < line_gap * 4)):
                    cur["lines"].append(L)          # multi-line heading
                else:
                    paras.append({"kind": "heading", "lines": [L], "size": L["h"], "page": L["page"]})
            else:
                start_new = (cur is None or cur["kind"] != "para" or indent or
                             (prev is not None and gap_above > line_gap * 2.0) or
                             (prev is not None and cur["kind"] == "para" and
                              cur["lines"][-1]["text"].rstrip().endswith(TERMINAL) and
                              (cur["lines"][-1]["x1"] - lmargin(cur["lines"][-1]["y0"])) < 0.85 * width))
                if prev is None and cur is not None and cur["kind"] == "para" and not indent \
                        and not cur["lines"][-1]["text"].rstrip().endswith(TERMINAL):
                    start_new = False                    # paragraph continues from previous page
                if cur is not None and cur.get("caption") and (prev is None or gap_above > line_gap * 1.5):
                    start_new = True                     # a figure caption never runs on into the next page's text
                if cur is not None and (cur["kind"] == "figure" or cur.get("formula")):
                    start_new = True
                if start_new:
                    paras.append({"kind": "para", "lines": [L], "size": L["h"], "page": L["page"],
                                  "caption": bool(cur is not None and cur["kind"] == "figure"
                                                  and re.match(r"(Figure|Fig\.|FIGURE)\s*\S+", L["text"]))})
                else:
                    cur["lines"].append(L)
            prev = L

    # --- heading levels by size rank (largest = H1)
    hs = [pp for pp in paras if pp["kind"] == "heading"]
    sizes = sorted({round(pp["size"] / (body_h * 0.15)) for pp in hs}, reverse=True)
    level_of = {s: min(i + 1, 3) for i, s in enumerate(sizes[:3])}
    blocks = []
    low_conf = []
    for pp in paras:
        if pp["kind"] == "figure" and pp["lines"][0].get("table"):
            t = pp["lines"][0]["table"]
            tb = Block("table", rows=t["rows"], header_rows=0, page=pp["page"],
                       needs_review=bool(t["suspects"]),
                       review_note=f"{len(t['suspects'])} number(s) in this scanned table may be misread" if t["suspects"] else "")
            tb.header_spans = t["header_spans"] or None
            if not t["header_spans"]:
                tb.header_rows = 1
            tb.scan_suspects = t["suspects"]
            if t.get("caption"):
                tb.caption = t["caption"]
            blocks.append(tb)
            continue
        if pp["kind"] == "figure":
            L = pp["lines"][0]
            if L.get("unread"):                           # a page no text could be read from (unread.py)
                fb = Block("figure", img_bytes=L["figure"], img_id=L["unread"]["key"], page=pp["page"])
                fb.unread = L["unread"]
                blocks.append(fb)
                continue
            fb = Block("figure", img_bytes=L["figure"], img_id=f"scanfig-{L['page']}-{L['half']}-{int(L['y0'])}",
                       page=pp["page"], needs_review=True, review_note="figure cropped from a scanned page")
            blocks.append(fb)
            continue
        text = _join_lines([L["text"] for L in pp["lines"]])
        for L in pp["lines"]:
            for w, c in zip(L["words"], L["conf"]):
                if 0 <= c < 55 and re.search(r"[A-Za-z]{3,}", w):
                    low_conf.append(w)
        if pp["kind"] == "heading":
            lvl = level_of.get(round(pp["size"] / (body_h * 0.15)), 3)
            if pp["size"] <= body_h * 1.18:
                lvl = max(lvl, len([s for s in sizes if s * body_h * 0.15 > body_h * 1.18]) + 1)
            hb = Block("heading", text=text, level=lvl, page=pp["page"])          # case kept as printed
            hb._size = pp["size"]
            blocks.append(hb)
        else:
            blocks.append(Block("para", text=text, page=pp["page"]))
            if pp.get("formula"):
                blocks[-1].scan_formula = pp["formula"]
                blocks[-1].scan_noise = [L["text"] for L in pp["lines"]] if pp.get("noise") else []
    for a, b in zip(blocks, blocks[1:]):
        if a.kind == "figure" and not getattr(a, "unread", None) and b.kind == "para" and re.match(r"(Figure|Fig\.|FIGURE)\s*\S+", b.text or ""):
            a.caption, b.kind = b.text, "drop"
    blocks = [b for b in blocks if b.kind != "drop"]
    if footnotes:
        nh = Block("heading", text="Notes", level=2, page=footnotes[0][2])
        nh.added = True                      # a label for the footnotes gathered from the page bottoms
        blocks.append(nh)
        items = []
        for n, t, _ in footnotes:
            raw = f"{n}. {t}"
            c = _scan_cleanup(raw)
            _log_change("OCR cleanup (specks, look-alike characters)", raw, c)
            items.append(c)
        blocks.append(Block("list", items=items, ordered=False, page=footnotes[0][2]))
    blocks = _join_page_breaks(blocks)
    for b in blocks:
        if b.kind in ("para", "heading") and b.text:
            c = _scan_cleanup(b.text)
            _log_change("OCR cleanup (specks, look-alike characters)", b.text, c)
            b.text = c
    blocks = _drop_caps(blocks)
    blocks = _merge_heading_leadins(blocks)
    blocks = _join_title_lines(blocks)
    blocks = _title_page(blocks)
    fixes = []
    for b in blocks:
        if not _english(b.text):
            continue                                  # look-alike rules use an English dictionary
        c = _ocr_correct(b.text, fixes)
        _log_change("OCR correction (look-alike characters)", b.text, c)
        b.text = c
    if fixes:
        notes.append(f"Auto-corrected {len(fixes)} OCR misreadings using look-alike character rules "
                     f"(e.g., {', '.join(sorted(set(fixes))[:6])}).")
    blocks = _join_split_caps_titles(blocks)
    blocks = _not_headings(blocks)
    blocks = _sentence_heads(blocks)
    blocks = _relevel(blocks)
    blocks = _normalize_heading_levels(blocks)
    _numbered_peers(blocks)
    blocks = _references_and_punct(blocks)
    blocks = _merge_chapter_label(blocks)

    hh = [b for b in blocks if b.kind == "heading"]
    title = hh[0].text if hh else source_name
    # main section = the level-2 heading followed by the most text (at least half of it); title it "Section — Book"
    vols, cur = {}, None
    for b in blocks:
        if b.kind == "heading" and b.level <= 2:
            cur = b
        elif cur is not None:
            vols[id(cur)] = vols.get(id(cur), 0) + len(b.text or " ".join(b.items))
    l2 = [b for b in hh if b.level == 2]
    if hh and hh[0].level == 1 and getattr(hh[0], "_from_running_head", False):
        l2 = []
    h1 = [b for b in hh if b.level == 1]
    if h1 and vols.get(id(h1[0]), 0) >= max([vols.get(id(b), 0) for b in l2] or [0]):
        title = h1[0].text                               # the H1 heads the main text (an essay or chapter)
    elif l2:
        main = max(l2, key=lambda b: vols.get(id(b), 0))
        if h1 and vols.get(id(main), 0) * 2 < sum(vols.values()):
            title = h1[0].text                           # several sections, none the main text: a report
        else:
            title = f"{main.text} — {hh[0].text}" if hh[0].level == 1 and hh[0] is not main else main.text
    doc = Document(title=title, lang=getattr(ocr_document, "lang", "en") or "en", blocks=blocks, source_name=source_name, source_kind="scanned", notes=notes)
    doc.low_conf_words = low_conf
    doc.raw_lines = raw_lines
    doc.dispositions = list(DISPOSITIONS)
    doc.corrections = list(CORRECTIONS)
    notes.append(f"Re-ran OCR on all {npages} scanned pages (cleaned, 2x upscaled) and discarded the "
                 "original garbled/duplicated text layer.")
    return doc


_FUNC = {"a", "an", "and", "the", "of", "to", "in", "on", "for", "with", "but", "or", "as", "at", "by", "was",
         "is", "are", "be", "that", "which", "their", "his", "her", "its", "from", "into", "than", "then"}


def _and(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else " and ".join(xs) if len(xs) == 2 else ", ".join(xs[:-1]) + ", and " + xs[-1]


def _english(text):
    """Is this passage in English? The OCR fixes that use an English dictionary are only for English text."""
    lang = language.detect(text or "") if len(text or "") >= 40 else None
    return (lang or getattr(ocr_document, "lang", "en") or "en") == "en"


def _scan_cleanup(t):
    """Specks and footnote markers that OCR reads as punctuation in running text."""
    from .audit import _SPELL
    t = re.sub(r"(?<=\s)\|(?=\s+[a-z])", "I", t)                        # "Next, | invite" -> "Next, I invite"
    t = re.sub(r"(?<=\s)[_©®°)|]+(?=\s)", "", t)                    # stray marks between words
    # (footnote markers misread as * ® ° ’ are content: left for the reviewer's fixes file, never deleted)
    # souls.in, set.up, girls:in, observed,-it -> a speck between two dictionary words; never inside a web
    # address, file name, or e-mail (www.isoc.org, brief.htm), which are printed that way
    def _speck(m):
        tok = m.group(0)
        if re.search(r"www|https?|@|/|\.(com|org|edu|net|gov|htm|html|pdf|uk|int)\b", tok, re.I):
            return tok
        sep = re.search(r"[.:,]-?|\.-", tok).group(0)
        parts = tok.split(sep, 1)
        if len(parts) == 2 and all(p.lower().strip("'’") in _SPELL for p in parts) and \
                parts[1].lower() not in ("com", "org", "edu", "net", "gov", "htm", "html"):
            return f"{parts[0]}, {parts[1]}" if sep.startswith(",") else " ".join(parts)   # a comma is kept
        return tok
    t = re.sub(r"\S*[a-z]{2}(?:[.:,]-?|\.-)[a-z]{2}\S*", _speck, t)
    t = re.sub(r"(?<=\w)\s+\.\s+(?=[a-z])", " ", t)                   # "the . addition"
    t = re.sub(r"([.!?])\s*\.(?=\s|$)", r"\1", t)                     # "curate. ."
    t = re.sub(r"\s+([,.;:])(?=\s|$)", r"\1", t)
    t = re.sub(r",\.(?=\s+[a-z])", ",", t)                             # "ideas,. and" -> "ideas, and"
    t = re.sub(r",\.(?=\s|$)", ".", t)
    t = re.sub(r"\s{2,}", " ", t)
    t = re.sub(r"(?:(?<=^)|(?<=[.!?]\s)|(?<=[.!?]”\s))[1T’|]\s+(?=[a-z])", "I ", t)   # T grant -> I grant
    t = re.sub(r"(?<=\s)[J\]|](?=\s+[a-z])", "I", t)                  # J am, ] can
    t = re.sub(r"(?<=\s)1(?=\s+(?:am|have|had|was|omit|think|grant|shall|will|do|did|can|could|confess|know)\b)", "I", t)

    def hy(m):
        a, b = m.group(1), m.group(2)
        if (a + b).lower() in _SPELL:
            return a + b
        return f"{a}-{b}" if a.lower() in _SPELL and b.lower() in _SPELL else m.group(0)
    t = re.sub(r"\b([A-Za-z]{2,})- ([a-z]{2,})\b", hy, t)               # despair- ing, equiva- lent
    t = re.sub(r"^[’'‘|]\s+", "", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def _join_page_breaks(blocks):
    """A paragraph cut by a page turn: the first part has no closing punctuation (or ends in a hyphen) and the
    next paragraph, on the following page, starts in lowercase. A picture printed between the two parts (at the
    top of the next column or page) does not stop the join: the paragraph is read whole, then the picture."""
    out = []
    for b in blocks:
        j = len(out) - 1
        while j >= 0 and out[j].kind == "figure" and len(out) - j <= 2:
            j -= 1
        a = out[j] if j >= 0 else None
        if a is not None and a.kind == "para" and b.kind == "para" and a.text and b.text and \
                not _formula(a) and not _formula(b) and \
                b.page in (a.page, a.page + 1) and re.match(r"^[\s‘'_.]*[a-z]", b.text) and \
                (not a.text.rstrip().endswith(TERMINAL) or a.text.rstrip().endswith("-")):
            nb = re.sub(r"^[\s‘'_.]+", "", b.text)
            _log_change("OCR cleanup (specks, look-alike characters)", b.text, nb)
            a.text = _join_lines([a.text, nb])
            continue
        out.append(b)
    return out


def _drop_caps(blocks):
    """A large initial letter is often missed by OCR ('magine you are' -> 'Imagine you are')."""
    from .audit import _SPELL
    for b in blocks:
        if b.kind != "para" or not b.text or not b.text[:1].islower():
            continue
        w = re.match(r"[a-z]+", b.text).group(0)
        if w in _SPELL and (len(w) > 1 or w == "a"):
            continue
        opts = [c for c in "IATOWHSBMNCDEFGLPRY" if (c + w).lower() in _SPELL]
        if opts:
            c = max(opts, key=lambda c: _SPELL.word_frequency[(c + w).lower()])   # "y uncle" -> "My", not "Ay"
            _log_change("OCR correction (drop cap the OCR missed)", b.text, c + b.text)
            b.text = c + b.text
    return blocks


_NOTE_START = re.compile(r"^\s*[‘'_.]?\s*(\d{1,2}|[lIt]|\d[lI])\s*[.,-]\s+\S")


class _Notes(list):
    nlines = 0


def _take_footnotes(p, body_h):
    """Footnotes: the run of small-type lines at the foot of the page that starts with a numbered line."""
    if body_h <= 0 or len(p) < 3:
        return None
    k = len(p)
    while k > 0 and p[k - 1]["h"] < 0.84 * body_h and not p[k - 1].get("figure"):
        k -= 1
    # the zone begins at its first numbered line
    while k < len(p) and not _NOTE_START.match(p[k]["text"]):
        k += 1
    if k >= len(p) or k == 0:
        return None
    zone = p[k:]
    # two-column notes: many lines have a word starting at the same x near the middle, after a gap
    lo = min(L["x0"] for L in p); hi = max(L["x1"] for L in p)
    starts = []
    for L in zone:
        wx = L.get("wx") or []
        for i in range(1, len(wx)):
            x = wx[i][0]
            if lo + 0.3 * (hi - lo) < x < lo + 0.7 * (hi - lo) and x - wx[i - 1][1] > 0.6 * L["h"]:
                starts.append(x)
    boundary = None
    # strongest cue: a note number ("7.") starting mid-line after a gap
    nums = []
    for L in zone:
        wx, ws = L.get("wx") or [], L["words"]
        for i in range(1, len(wx)):
            if re.fullmatch(r"\d{1,2}[.,-]", ws[i]) and wx[i][0] - wx[i - 1][1] > 0.4 * L["h"] and \
                    lo + 0.3 * (hi - lo) < wx[i][0] < lo + 0.7 * (hi - lo):
                nums.append(wx[i][0])
    if nums:
        # put the split in the clear channel just left of the numbers: the x crossed by the fewest words
        nx = min(nums)
        best = None
        for x in range(int(nx - 0.2 * (hi - lo)), int(nx) + 1, 4):
            cross = sum(1 for L in zone for a, b in (L.get("wx") or []) if a < x < b)
            if best is None or cross < best[0] or (cross == best[0] and x > best[1]):
                best = (cross, x)
        boundary = best[1]
    elif len(starts) >= 2:
        med = st.median(starts)
        if sum(1 for x in starts if abs(x - med) < 0.03 * (hi - lo)) >= 2:
            boundary = med - 0.02 * (hi - lo)
    cols = [[], []]
    for L in zone:
        wx, ws = L.get("wx") or [], L["words"]
        if not re.search(r"[A-Za-z]{3,}", L["text"]):
            _dispose("scanner noise or handwriting read as text (not printed text)", L)
            continue                                   # specks and stray marks below the notes
        if boundary is None or not wx:
            cols[0].append(" ".join(ws)); continue
        for w in ws:
            if re.fullmatch(r"_+", w):
                DISPOSITIONS.append({"category": "scanner specks in the notes", "text": w, "page": L.get("page")})
        ws = [w if not re.fullmatch(r"_+", w) else "" for w in ws]
        left = [w for w, x in zip(ws, wx) if x[0] < boundary and w]
        right = [w for w, x in zip(ws, wx) if x[0] >= boundary and w]
        if left:
            cols[0].append(" ".join(left))
        if right:
            cols[1].append(" ".join(right))
    out = _Notes()
    for col in cols:
        for t in col:
            t0 = t.strip()
            t = re.sub(r"\s*[_—-]\s*$", "-", t0) if re.search(r"\w-\s*[_]?\s*$", t) else re.sub(r"\s+[_.]$", "", t0)
            _log_change("OCR cleanup (specks, look-alike characters)", t0, t)
            t2 = re.sub(r"\s+_+(?=\s|$)", "", t)
            if t2 != t:
                DISPOSITIONS.append({"category": "scanner specks in the notes", "text": "_", "page": p[0]["page"]})
            t = t2
            if _NOTE_START.match(t) or not out:
                n = re.match(r"^\s*[‘'_.]?\s*(\S+?)\s*[.,-]\s+", t)
                num = n.group(1) if n else ""
                fixed = {"l": "1", "I": "1", "t": "1"}.get(num, num.replace("l", "1").replace("I", "1"))
                if fixed != num:
                    _log_change("OCR correction (note number)", num, fixed)
                num = fixed
                body = t[n.end():] if n else t
                out.append([num, body, p[0]["page"]])
            else:
                prev = out[-1][1]
                if prev.endswith("-") and t[:1].islower():
                    w1 = re.search(r"(\S+)-$", prev).group(1); w2 = re.match(r"\S+", t).group(0)
                    _log_change("line-break hyphen joined (layout)", f"{w1}- {w2}", w1 + w2)
                out[-1][1] = prev[:-1] + t if prev.endswith("-") and t[:1].islower() else prev + " " + t
    out.nlines = len(zone)
    return out


def _heading_text_ok(t, short, big=False):
    """Shape test for a heading candidate: OCR'd body lines that happen to look big or isolated are not headings."""
    from .audit import _SPELL
    t = t.strip()
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", t)
    if not words or t[:1].islower():
        return False
    # a caption ("Fig. 1. Communities visited"), a table's "Notes:", a copyright line, or a map's legend
    # ("@ Outside the culture region"): not headings (a title that leads to its subtitle, "THE REASONS OF
    # MISRULE:", still is)
    if t.endswith(":") and len(words) <= 1 or re.match(r"(Fig(ure)?\.?|Map|Plate|Table)\s*[\dIVX]+\b|Sources?:", t, re.I) or not (t[:1].isalnum() or t[:1] in "“\"‘'("):
        return False
    # larger type: a heading may wrap ("The Unlikely Formula: Big Science, Military Research,"; "The
    # Cajunization of French Louisiana: forging a" over "regional identity")
    if (words[-1].lower() in _FUNC and len(words) > 3 and not big) or (not short and len(words) > 8):
        return False
    long_w = [w for w in words if len(w) > 3]
    title_case = bool(long_w) and sum(1 for w in long_w if w[:1].isupper()) >= 0.7 * len(long_w)
    if t.endswith(("-", ";")) or (t.endswith(",") and not (big or title_case)):
        return False
    real = sum(1 for w in words if w.lower().strip("'’-") in _SPELL or w[:1].isupper() and len(w) > 3)
    return real >= 0.6 * len(words) and any(len(w) > 3 for w in words)


def _find_figures(pages, halves):
    """A 'Figure N' caption with garbled low-confidence lines just above (or below) it marks a picture:
    crop that band from the page image and drop the garbled lines."""
    from .audit import _SPELL
    n = 0

    def noise(L):
        # (a "formula" the layout model found just above a "Fig. N" caption may be the drawing itself: its
        # garbled lines go into the picture, as before formulas were read; Feynman's Fig. 4 was lost otherwise)
        if L.get("figure") is not None:
            return False
        ws = re.findall(r"[A-Za-z]{2,}", L["text"])
        real = sum(1 for w in ws if w.lower() in _SPELL)
        return st.mean(L["conf"]) < 70 or not ws or real < 0.5 * len(ws)
    for p in pages:
        for i, L in enumerate(list(p)):
            if not re.match(r"(Figure|Fig\.|FIGURE|Table)\s*[\dIl]", L["text"]):
                continue
            j = p.index(L)
            k = j
            while k > 0 and noise(p[k - 1]):
                k -= 1
            top = p[k - 1]["y1"] if k > 0 else 0
            bottom = L["y0"]
            if bottom - top < 3 * L["h"]:
                continue
            img = halves.get((L["page"], L["half"]))
            if img is None:
                continue
            sc = img.width / L["W"]
            xs = [M["x0"] for M in p] + [M["x1"] for M in p]
            box = (0, int((top + 8) * sc), img.width, int((bottom - 8) * sc))
            if box[3] - box[1] < 40:
                continue
            crop = img.crop(box)
            # trim to the dark marks: drops page margins and faint show-through from the other side of the leaf
            a = np.asarray(ImageOps.autocontrast(crop, cutoff=1))
            dark = a < 90
            border = np.where(dark.mean(axis=0) > 0.6)[0]          # scanner edge / binding shadow
            if len(border):
                right_b = border[border > crop.width * 0.5]
                left_b = border[border <= crop.width * 0.5]
                x0 = int(left_b.max()) + 1 if len(left_b) else 0
                x1 = int(right_b.min()) if len(right_b) else crop.width
                crop = crop.crop((x0, 0, x1, crop.height)); dark = dark[:, x0:x1]
            # the figure is the tallest run of inked rows; faint show-through above it is a separate run
            inked = dark.sum(axis=1) > max(2, 0.004 * dark.shape[1])
            runs, start, gap = [], None, 0
            for y, v in enumerate(inked):
                if v:
                    start = y if start is None else start; gap = 0; end = y
                elif start is not None:
                    gap += 1
                    if gap > 0.04 * len(inked):
                        runs.append((start, end)); start, gap = None, 0
            if start is not None:
                runs.append((start, end))
            top_px, bot_px = box[1], box[3]                 # the rows of the page that the saved picture shows
            if runs:
                r0, r1 = max(runs, key=lambda r: r[1] - r[0])
                dark = dark[r0:r1 + 1]; crop = crop.crop((0, r0, crop.width, r1 + 1))
                top_px, bot_px = box[1] + r0, box[1] + r1 + 1
            rows, cols = np.where(dark.sum(axis=1) > 2)[0], np.where(dark.sum(axis=0) > 2)[0]
            if len(rows) and len(cols):
                pad = 6
                y_a, y_b = max(0, rows[0] - pad), min(crop.height, rows[-1] + pad)
                crop = crop.crop((max(0, cols[0] - pad), y_a, min(crop.width, cols[-1] + pad), y_b))
                top_px, bot_px = top_px + y_a, top_px + y_b
            buf = io.BytesIO(); crop.save(buf, "PNG")
            # a line is one of the picture's labels only if the saved picture shows it; a line above or below the
            # drawing (an equation printed just above it) stays text (Feynman p10 lost one otherwise)
            above, below = [], []
            for M in p[k:j]:
                mid = (M["y0"] + M["y1"]) / 2 * sc
                if mid < top_px:
                    above.append(M)
                    continue
                if mid > bot_px:
                    below.append(M)
                    continue
                DISPOSITIONS.append({"category": "OCR of a picture’s labels (the picture is kept as an image)",
                                     "text": M["text"], "page": M.get("page")})
            fig = {"text": "", "words": [], "conf": [100], "x0": min(xs), "x1": max(xs), "y0": top + 1, "y1": bottom - 1,
                   "h": L["h"], "page": L["page"], "half": L["half"], "W": L["W"], "H": L["H"], "figure": buf.getvalue()}
            p[k:j] = above + [fig] + below
            n += 1
    return n


def _is_word(w):
    from .audit import _SPELL
    return w.lower() in _SPELL


def _join_lines(lines):
    out = ""
    for ln in lines:
        ln = ln.strip()
        if not out:
            out = ln
        elif re.search(r"[A-Za-z]-\s*[-_]?$", out) and re.sub(r"^[-_‘'\s]+", "", ln)[:1].islower():
            tail = re.search(r"(\S+-)\s*[-_]?$", out)
            m0 = re.match(r"[-_‘'\s]*\S+", ln)
            raw_first = m0.group(0) if m0 else ""
            out = out[:tail.start()] + tail.group(1)
            ln = re.sub(r"^[-_‘'\s]+", "", ln)
            a = tail.group(1)[:-1].split("-")[-1]
            first = ln.split()[0] if ln.split() else ""
            bm = re.match(r"[A-Za-z]+", ln)
            b = bm.group(0) if bm else ""
            # keep a real compound's hyphen (self-assemble, group-forming); drop a line-break hyphen (pub-lishing)
            keep = _is_word(a) and _is_word(b) and not _is_word(a + b) and len(a) > 2
            out = out + ln if keep else out[:-1] + ln
            joined = tail.group(1) + first if keep else tail.group(1)[:-1] + first
            _log_change("line-break hyphen joined (layout)", f"{tail.group(0)} {raw_first}" if raw_first else tail.group(0), joined)
        else:
            out += " " + ln
    out = out.replace("— ", "—").replace(" —", "—")
    return re.sub(r"\s+", " ", out).strip()


def _titlecase_if_caps(t):
    letters = [c for c in t if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.85 and len(t) > 3:
        return " ".join(w.capitalize() for w in t.split())
    return t


RUNNING_HEADS = []


def _normalize_heading_levels(blocks):
    # the chapter/essay title usually repeats in the running heads: prefer it as the H1
    from difflib import SequenceMatcher
    def rh_score(b):
        k = re.sub(r"[^a-z]", "", b.text.lower())
        return max((SequenceMatcher(None, k, r).ratio() for r in RUNNING_HEADS if len(r) >= 6), default=0)
    heads = [b for b in blocks if b.kind == "heading"]
    cands = [b for b in heads if len(b.text) > 5 and rh_score(b) >= 0.8]
    h1s = [b for b in heads if b.level == 1]
    # the title repeated in the most running heads wins over a journal name printed on a few pages
    # ("Simulating Physics with Computers" over "International Journal of Theoretical Physics")
    def repeats(b):
        k = re.sub(r"[^a-z]", "", b.text.lower())
        return sum(1 for r in RUNNING_HEADS if len(r) >= 6 and SequenceMatcher(None, k, r).ratio() >= 0.8)
    top = max(cands, key=lambda b: (repeats(b), -blocks.index(b))) if cands else None
    # (or over a heading on the pages before it that is in no running head: a misread cover or contents line)
    if top is not None and repeats(top) >= 3 and (
            top is not cands[0] and repeats(top) >= 2 * repeats(cands[0])
            or h1s and h1s[0] not in cands and blocks.index(h1s[0]) < blocks.index(top) and h1s[0].page < top.page):
        for b in heads:                 # the journal's name or a cover line above the title is not a heading
            if b is not top and blocks.index(b) < blocks.index(top) and (b in cands or b.page < top.page):
                b.kind, b.level = "para", 0
        cands, h1s = [top], []
        heads = [b for b in blocks if b.kind == "heading"]
    if cands and not any(b.level == 1 for b in cands) and \
            (not h1s or blocks.index(h1s[0]) > blocks.index(cands[0])):
        best = cands[0]
        for b in heads:
            if b.level == 1:
                b.level = 2
        best.level = 1
        best._from_running_head = True
    # one H1: keep the top-level heading followed by the most text, the others become H2
    h1 = [b for b in blocks if b.kind == "heading" and b.level == 1]
    if len(h1) > 1:
        vol, cur = {}, None
        for b in blocks:
            if b.kind == "heading" and b.level == 1:
                cur = b
            elif cur is not None and b.kind != "heading":
                vol[id(cur)] = vol.get(id(cur), 0) + len(b.text or "")
        keep = max(h1, key=lambda b: vol.get(id(b), 0))
        for b in h1:
            if b is not keep:
                b.level = 2
    heads = [b for b in blocks if b.kind == "heading"]
    h1 = [b for b in heads if b.level == 1]
    if h1 and heads[0].level == 2 and heads[0] is not h1[0] and \
            all(b.level >= 2 for b in heads[:heads.index(h1[0])]) and heads.index(h1[0]) == 1 \
            and not getattr(h1[0], "_from_running_head", False):
        # an author/section label right before the title (anthology: "Jonathan Swift" then "A Modest Proposal")
        heads[0].level, h1[0].level = 1, 2
    prev = 1 if any(b.kind == "heading" and b.level == 1 for b in blocks) else 0
    for b in blocks:
        if b.kind == "heading":
            if b.level > prev + 1:
                b.level = prev + 1
            prev = b.level
    return blocks


def _merge_chapter_label(blocks):
    out = []
    for b in blocks:
        if (b.kind == "heading" and out and out[-1].kind == "heading"
                and re.fullmatch(r"(chapter|part)\s+\w+", out[-1].text.strip(), re.I)):
            lab = out.pop()
            b.text = f"{lab.text}: {b.text}"
            b.level = min(b.level, lab.level)
        out.append(b)
    return out


def _title_page(blocks):
    """If page 1 is a title page (no body paragraphs), make its largest line the H1 and the rest plain text."""
    first = [b for b in blocks if b.page == blocks[0].page]
    if any(b.kind == "para" and len(b.text) > 120 for b in first):
        return blocks
    heads = [b for b in first if b.kind == "heading"]
    if not heads:
        return blocks
    top = max(getattr(b, "_size", 0) for b in heads)
    title_parts = [b for b in heads if getattr(b, "_size", 0) > 0.8 * top]
    out, placed = [], False
    for b in blocks:
        if b in title_parts:
            if not placed:
                out.append(Block("heading", text=" ".join(x.text for x in title_parts), level=1, page=b.page))
                out[-1]._size = top * 10
                placed = True
            continue
        if b in first and b.kind == "heading":
            b = Block("para", text=b.text, page=b.page)
        out.append(b)
    return out


def _sentence_heads(blocks):
    """A line of running text taken for a heading (the first line of a paragraph after a break, set apart at the
    top of a page): it carries on into the paragraph below in lower case ("... between childhood and adolescence"
    / "before the end of ..."), leaves a bracket open ("(like Guillaume" / "Paradin, ..."), or holds the end of
    one sentence and the start of the next ("Fools. Catholic reformers ..."). It goes back into its paragraph."""
    out = []
    first = True
    skip = set()
    for n, b in enumerate(blocks):
        if n in skip:
            continue
        if b.kind != "heading" or first:
            first = first and b.kind != "heading"
            out.append(b)
            continue
        t = (b.text or "").strip()
        nxt = blocks[n + 1] if n + 1 < len(blocks) else None
        runs_on = nxt is not None and nxt.kind == "para" and not _formula(nxt) and nxt.page in (b.page, b.page + 1) and \
            (nxt.text or "")[:1].islower() and not t.endswith((".", ":", "?", "!"))
        # a title-case heading stays a heading ("The Network is the Message"); a short lower-case line under it
        # on the same page is its second line ("Self-evolution of the Internet: Shaping the Network" / "by Using it")
        long_words = [w for w in t.split() if len(re.sub(r"\W", "", w)) >= 4]
        if runs_on and long_words and sum(w[:1].isupper() for w in long_words) >= 0.75 * len(long_words):
            if nxt.page == b.page and len(nxt.text.split()) <= 4 and not nxt.text.rstrip().endswith("."):
                b.text = t + " " + nxt.text.strip()
                skip.add(n + 1)
            out.append(b)
            continue
        open_paren = t.count("(") > t.count(")")
        two_sentences = re.search(r"[a-z]{2}[.?!][’”\"]? [A-Z]", t) is not None and len(t.split()) >= 5
        # a sentence's end ("... was entitled Charivari.1°°", its note number misread), or an author's
        # signature with their university ("University of Toronto Natalie Zemon Davis")
        sentence = re.search(r"[a-z]{2}[.!?]\s?[^\w\s]{0,4}\d{0,3}[^\w\s]{0,3}$", t) is not None \
            and len(t.split()) >= 4
        # a picture credit or citation ("Jean Tricou (Lyon, 1929), p. 6")
        sentence = sentence or re.search(r"\(.*\d{4}\),?\s*pp?\.\s*\d+\s*$", t) is not None
        signature = re.search(r"\b(Universit\w*|College|Institut\w*)\b", t) is not None and len(t.split()) <= 8
        # a formula line ("Prob(match)=f,,+f-. [spin y up]"), a journal's code line ("0020-7748 /R2 /0600-0489$03.00
        # ... Plenum Publishing Corporation"), or a run-in phrase leading into a quotation ("Mére Folle of Dijon:")
        other = "=" in t or re.match(r"\d{4}-\d{3}[\dX]\b", t) is not None \
            or (t.endswith(":") and t.upper() != t and nxt is not None and nxt.kind == "para")
        if runs_on or other or (open_paren and nxt is not None and nxt.kind == "para") or two_sentences or sentence or signature:
            if (runs_on or open_paren) and nxt is not None and nxt.kind == "para" and not _formula(nxt):
                nxt.text = t + " " + nxt.text.lstrip()
                continue
            out.append(Block("para", text=t, page=b.page))
            continue
        out.append(b)
    return out


def _relevel(blocks):
    """Assign levels: title-page H1 (if any), then by type size, body-size headings lowest."""
    heads = [b for b in blocks if b.kind == "heading"]
    sizes = sorted({round(getattr(b, "_size", 0), -1) for b in heads}, reverse=True)
    rank = {sz: i + 1 for i, sz in enumerate(sizes)}
    for b in heads:
        b.level = min(rank.get(round(getattr(b, "_size", 0), -1), 3), 3)
    return blocks


# OCR look-alike substitutions, applied only when they turn a non-word into a dictionary word.
_SUBS = [("[", "f"), ("[", "I"), ("|", "I"), ("l", "f"), ("1", "l"), ("1", "I"), ("0", "o"), ("ii", "i"),
         ("rn", "m"), ("ri", "n"), ("cf", "of"), ("tl", "d"), ("li", "h"), ("i", "f"), ("ol", "of"), ("c", "e"), ("e", "c"),
         ("S", "s"), ("$", "s"), ("5", "s"), ("£", "E"), ("]", "l"), ("}", "l"), ("m", "n"), ("i", "h")]


def _ocr_correct(text, fixes):
    from .audit import _SPELL

    LATIN = {"hoc", "etc", "et", "al", "ibid", "vs", "viz", "sic", "per", "se", "quo", "vice", "versa", "bona", "fide",
             "priori", "posteriori", "facto", "jure", "vitro", "vivo", "infra", "supra", "passim"}

    def known(w):
        return w.lower() in _SPELL or w.lower().strip("'") in _SPELL or w.lower() in LATIN

    # "10"/"1o"/"lo" used as the word "to" between words
    text2 = re.sub(r"(?<=[a-z,] )(?:10|1o|lo|ta)(?= [a-z])", lambda m: m.group(0) if _kept(m.group(0)) else "to", text)
    if text2 != text:
        fixes.append("10→to")
    text = re.sub(r"(?<=[.!?] )\|(?= )|(?<=, )\|(?= )|^\|(?= )", "I", text2)
    text = re.sub(r"(?<= )\[(?= [a-z])", "I", text)

    text = re.sub(r"\[(?=[A-Z]{2,})", "I", text)                 # [PTO -> IPTO, [BM -> IBM
    # speckles read as punctuation: "found in. ARPANET", "Licklider,.a", "was. to"
    ABBR = {"e.g", "i.e", "etc", "vs", "al", "cf", "ed", "eds", "pp", "vol", "no", "ca", "approx"}

    def _speck(m):
        return m.group(0) if m.group(1).lower() in ABBR else m.group(1) + " "
    text = re.sub(r"\b([A-Za-z][\w.]*?)\.\s+(?=(?:a|an|the|to|and|of|in|was|which|that|with|for|on|by|as|is)\b)",
                  _speck, text)
    text = re.sub(r",\.(?=\s|[a-z])", ", ", text)
    text = re.sub(r"(?<=[.!?] )1(?= [a-z])", "I", text)
    if not _kept("cf"):
        text = re.sub(r"(?<=[a-z] )cf(?= (?:the|a|an|its|their|this|these|computer)\b)", "of", text)

    def fix_token(m):
        pre, core = m.group(1), m.group(2)
        if len(core) < 2 or known(core) or _kept(core) or re.search(r"\d{2,}|[A-Z]{2,}|www|http", core):
            return m.group(0)
        subs = _SUBS if not core[:1].isupper() else \
            [x for x in _SUBS if not x[0].isalpha()] + [("ri", "n"), ("rn", "m"), ("ii", "i")]
        # every look-alike reading that makes a word; the most common word wins ("im" -> "in", not "fm";
        # "iad" -> "had", not "fad")
        cands = set()
        for a, b in subs:
            if a in core:
                for cand in (core.replace(a, b, 1), core.replace(a, b)):
                    if known(cand) and cand.lower() != core.lower():
                        cands.add(cand)
        if cands:
            cand = max(sorted(cands), key=lambda c: _SPELL.word_frequency[c.lower()])
            fixes.append(f"{core}\u2192{cand}")
            return pre + cand
        return m.group(0)

    return re.sub(r"(^|[\s(\"\u201c])([\[\]|$\u00a3\w'\u2019-]+?)(?=[\s.,;:)!?\"\u201d]|$)", fix_token, text)


def _fit_edge(lines, key, body_h):
    """Fit a (possibly skewed) left/right text edge as x = a*y + b, ignoring indents and short lines."""
    pts = [(L["y0"], L[key]) for L in lines if len(L["text"]) > 30]
    if len(pts) < 4:
        v = (min if key == "x0" else max)(L[key] for L in lines)
        return lambda y: v
    ys, xs = np.array([p[0] for p in pts], float), np.array([p[1] for p in pts], float)
    keep = np.ones(len(xs), bool)
    for _ in range(3):
        a, b = np.polyfit(ys[keep], xs[keep], 1)
        resid = xs - (a * ys + b)
        keep = (resid < 0.5 * body_h) if key == "x0" else (resid > -0.5 * body_h)
        if keep.sum() < 3:
            break
    return lambda y, a=a, b=b: a * y + b


_TITLE_LEADS = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "at", "from", "with", "by", "beyond", "into"}


def _join_title_lines(blocks):
    """A title set on stacked lines reads as one heading: "Wind From" + "The Sun", "Space Physics" + "And
    Astronomy". The next piece is short and either follows a word that leaves the title open ("From", "the") or
    starts with "And"/"Of". A chart's axis label in brackets ("(THOUSANDS OF KILOMETERS)") is not a heading."""
    out = []
    for b in blocks:
        if b.kind == "heading" and (re.fullmatch(r"\s*\(.*\)\s*", b.text or "")
                                    or re.search(r"\((?:[^)]{0,12})\)\s*$|\bMHz\b|%", b.text or "")):
            # a chart's axis label in brackets, or with its unit ("Log mass (g)", "WAVELENGTH (MICRONS)")
            b = Block("para", text=b.text, page=b.page)
        prev = out[-1] if out else None
        w = (b.text or "").split()
        if prev is not None and prev.kind == "heading" and b.kind in ("para", "heading") and prev.page == b.page \
                and not _formula(b) \
                and 1 <= len(w) <= 4 and w[0][:1].isupper() and len(prev.text.split()) <= 6 \
                and not re.search(r"[.:;!?]$", prev.text.strip()) \
                and (prev.text.split()[-1].lower() in _TITLE_LEADS or w[0].lower() in ("and", "of", "&")):
            prev.text = prev.text.rstrip() + " " + b.text.strip()
            continue
        # a long title left open on a small word ("... Louisiana: forging a") goes on in lower case on the next
        # line ("regional identity")
        if prev is not None and prev.kind == "heading" and b.kind in ("para", "heading") \
                and not any(x.kind == "heading" and x.page < prev.page for x in out[:-1]) \
                and prev.page == b.page and 1 <= len(w) <= 4 and w[0][:1].islower() \
                and not re.search(r"[.:;!?,]$", prev.text.strip()) and prev.text.split()[-1].lower() in _FUNC:
            prev.text = prev.text.rstrip() + " " + b.text.strip()
            continue
        out.append(b)
    return out


_CAPTION_NO = re.compile(r"^\s*\d{1,3}\s+[A-Z]")


def _join_split_caps_titles(blocks):
    """A numbered section title in capitals set over two lines, of which only one was read as a heading
    ("4. QUANTUM COMPUTERS—UNIVERSAL QUANTUM" over "SIMULATORS"; "5. CAN QUANTUM SYSTEMS BE PROBABILISTICALLY" over
    "SIMULATED BY A CLASSICAL COMPUTER?"): the two lines are one heading."""
    def caps(t):
        a = [c for c in t or "" if c.isalpha()]
        return len(a) >= 3 and sum(c.isupper() for c in a) > 0.9 * len(a)
    out = []
    for b in blocks:
        prev = out[-1] if out else None
        if prev is not None and prev.page == b.page and {prev.kind, b.kind} == {"heading", "para"} \
                and not _formula(prev) and not _formula(b) \
                and caps(prev.text) and caps(b.text) and re.match(r"^\s*\d{1,2}\.\s+[A-Z]", prev.text or "") \
                and not re.search(r"[.:;!?]$", prev.text.strip()) and len((prev.text + " " + b.text).split()) <= 14:
            head = prev if prev.kind == "heading" else b
            prev.kind, prev.level = "heading", head.level
            prev.text = prev.text.rstrip() + " " + b.text.strip()
            continue
        out.append(b)
    return out


def _numbered_peers(blocks):
    """Numbered section titles in capitals ("1. INTRODUCTION" ... "9. DISCUSSION") are peers: one that the page
    image made look larger ("4. QUANTUM COMPUTERS...") takes the level most of them have."""
    num = [b for b in blocks if b.kind == "heading" and re.match(r"^\s*\d{1,2}\.\s+[^a-z]+$", b.text or "")]
    if len(num) >= 3:
        from collections import Counter
        lvl = Counter(b.level for b in num).most_common(1)[0][0]
        for b in num:
            b.level = lvl


def _not_headings(blocks):
    """Headings that are not: the document's title printed again (on the title page, over the first chapter),
    and a chart's labels read beside the picture ("WAVELENGTH", "Satellite"): a short heading next to a short
    label (a few words without a full stop, or a unit "= 10-13 meters"), with a numbered caption nearby."""
    first = next((b for b in blocks if b.kind == "heading"), None)
    key = lambda t: re.sub(r"[^a-z0-9]", "", (t or "").lower())
    # (a unit legend read as one line, "= Angstrom unit = 10-3 x = x unit = 10-13 meters", counts too)
    labelish = lambda o: o is not None and o.kind == "para" and (
        len((o.text or "").split()) <= 8 or (o.text or "").count("=") >= 2 and len(o.text.split()) <= 16) \
        and not re.search(r"[.!?]$", (o.text or "").strip()) and not _CAPTION_NO.match(o.text or "")
    # a chart's scale or unit label: mostly numbers and signs ("-10 -5", "To 0.5", "Log mass (g)")
    scale = lambda o: o is not None and o.kind == "para" and len((o.text or "").split()) <= 4 and (
        len(re.findall(r"\d", o.text or "")) >= len(re.findall(r"[A-Za-z]", o.text or ""))
        or re.search(r"\([A-Za-z]{1,8}\)\s*$", o.text or ""))
    # the back cover repeats the front cover's lines ("National Aeronautics and Space Administration", the
    # series title): on the last page, a heading made only of words printed on the first pages is not a heading
    last = max((o.page for o in blocks), default=0)
    cover = "".join(key(o.text) for o in blocks if o.page <= 3 and o.kind in ("para", "heading"))
    out = []
    for i, b in enumerate(blocks):
        if b.kind == "heading" and b is not first:
            stacked = [o for o in blocks[i + 1:i + 4] if o.page == b.page and o.kind == "para"
                       and len((o.text or "").split()) <= 2 and not re.search(r"[.!?]$", (o.text or "").strip())]
            if first is not None and key(b.text) == key(first.text):
                b = Block("para", text=b.text, page=b.page)
            elif re.match(r"^\s*(Received|Accepted|Revised|Published)\b.*\d{4}\.?\s*$", b.text or ""):
                b = Block("para", text=b.text, page=b.page)      # an article's dates ("Received May 7, 1981")
            elif last > 3 and b.page == last and len(key(b.text)) >= 6 and key(b.text) in cover:
                b = Block("para", text=b.text, page=b.page)
            elif len((b.text or "").split()) <= 2 and len(stacked) == 3:
                # the first word of a title set one or two words to a line ("America" / "In" / "Space The" /
                # "First" / "Decade"): the words under it are text, so it is too
                b = Block("para", text=b.text, page=b.page)
            elif len((b.text or "").split()) <= 3:
                prev = blocks[i - 1] if i else None
                nxt = blocks[i + 1] if i + 1 < len(blocks) else None
                near = [o for o in blocks[max(0, i - 5):i + 6] if o.page == b.page]
                close = [o for o in (prev, nxt) if o is not None and o.page == b.page]
                if (any(labelish(o) for o in close)
                        and any(o.kind == "para" and _CAPTION_NO.match(o.text or "") for o in near)
                        or any(scale(o) for o in close)):
                    b = Block("para", text=b.text, page=b.page)
            elif (len(b.text.split()) >= 4 and i + 1 < len(blocks) and blocks[i + 1].kind == "para"
                  and blocks[i + 1].page == b.page and blocks[i + 1].text[:1].islower()
                  and sum(w[:1].islower() and w not in _TITLE_LEADS for w in b.text.split()) >= 2):
                # a sentence's first line read as a heading ("Scientists want to know what the" over
                # "primary cosmic ray flux looks like."): it joins the rest of its sentence
                blocks[i + 1].text = b.text.rstrip() + " " + blocks[i + 1].text
                continue
        out.append(b)
    return out


def _merge_heading_leadins(blocks):
    out = []
    for b in blocks:
        lead_words = out[-1].text.split() if out and out[-1].kind == "para" and not _formula(out[-1]) else []
        if (b.kind == "heading" and out and out[-1].kind == "para" and out[-1].page == b.page
                and ((len(out[-1].text) < 90 and out[-1].text.rstrip().endswith(",") and b.text[:1].islower())
                     # a title's first words on a line of their own ("At the" over "Fringes of Our Atmosphere")
                     or (1 <= len(lead_words) <= 3 and b.text[:1].isupper() and len(b.text.split()) <= 6
                         and (lead_words[-1].lower() in _TITLE_LEADS
                              # or every word capitalized, no end punctuation ("The Magnetic" over "Shell ...")
                              or all(x[:1].isupper() or x.lower() in _TITLE_LEADS for x in lead_words)
                              and lead_words[0][:1].isupper() and not re.search(r"[.:;,!?\d]", out[-1].text.rstrip().rstrip(".")))))):
            lead = out.pop()
            lt = lead.text.rstrip()
            if lt.endswith(".") and not re.search(r"[.:;,!?\d]", lt[:-1]):
                # (a speck read as a full stop after a title's first words: "The Magnetic." over "Shell ...")
                _log_change("OCR cleanup (specks, look-alike characters)", lead.text + " " + b.text, lt[:-1] + " " + b.text)
                lt = lt[:-1]
            b.text = lt + " " + b.text
        out.append(b)
    return out


REF_HEAD = re.compile(r"(reading links|e-links|references|bibliography|works cited|further reading|sources)\b", re.I)


def _references_and_punct(blocks):
    out = []
    in_refs = False
    for i, b in enumerate(blocks):
        if b.kind == "heading" and (b.text.count(",") >= 3 or re.search(r"www|http|\(\d{4}\)", b.text)):
            b = Block("para", text=b.text, page=b.page)          # not really a heading
        if b.kind == "heading":
            in_refs = bool(REF_HEAD.match(b.text.strip()))
            out.append(b)
            continue
        if b.kind == "para":
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            if b.text.endswith(",") and nxt is not None and (nxt.kind == "heading" or nxt.text[:1].isupper()) \
                    and not in_refs and len(b.text) > 120:
                _log_change("OCR correction (final period read as comma)", b.text, b.text[:-1] + ".")
                b.text = b.text[:-1] + "."                       # paragraph-final period read as comma
            if in_refs:
                if out and out[-1].kind == "list" and not re.search(r"[.)]$", out[-1].items[-1]):
                    out[-1].items[-1] = _join_lines_simple(out[-1].items[-1], b.text)
                elif out and out[-1].kind == "list":
                    out[-1].items.append(b.text)
                else:
                    out.append(Block("list", items=[b.text], page=b.page))
                continue
        out.append(b)
    return out


def _join_lines_simple(a, b):
    if re.search(r"[A-Za-z]-$", a) and b[:1].islower():
        return a[:-1] + b
    return a + " " + b
