"""End-to-end: audit -> remediate -> render -> verify -> report.

Usage:  python -m pdfa11y.pipeline input.pdf outdir [--alt reviewed.alt.json]
"""
from __future__ import annotations
import argparse
import shutil
import json
import os
import re
import hashlib
import time

from .audit import audit_pdf
from . import alt_text, carried, render, verify


def _table_name(b) -> str:
    """'TABLE II ‘What is a Cajun?’ ...' -> 'TABLE II'; a table without a numbered caption is named by its page."""
    m = re.match(r"(?:TABLE|Table)\s+[\w.-]+", b.caption or "")
    return m.group(0).rstrip(".") if m else f"Table on page {b.page}"


def apply_fixes(doc, fixes: dict) -> int:
    """Proofreading corrections for OCR misreads. Keys match literally on word boundaries where they start/end
    with a letter or digit."""
    import html as _h
    n = 0

    def sub(t):
        nonlocal n
        if not t:
            return t
        for wrong, right in fixes.items():
            if not isinstance(right, str):
                continue
            pat = (r"(?<![\w])" if wrong[:1].isalnum() else "") + re.escape(wrong) + (r"(?![\w])" if wrong[-1:].isalnum() else "")
            t, k = re.subn(pat, lambda m: right, t)
            if k:
                for _ in range(k):
                    doc.corrections.append({"category": "reviewer proofreading correction (restores printed text)",
                                            "before": wrong, "after": re.sub(r"\[\^(\w+)\]", r"\1", right)})
            n += k
        return t

    def sub_html(t):
        if not t:
            return t
        esc = {_h.escape(k, quote=False): _h.escape(v, quote=False) for k, v in fixes.items() if isinstance(v, str)}
        out = t
        for wrong, right in esc.items():
            pat = (r"(?<![\w])" if wrong[:1].isalnum() else "") + re.escape(wrong) + (r"(?![\w])" if wrong[-1:].isalnum() else "")
            out, k = re.subn(pat, lambda m: right, out)
            for _ in range(k):
                doc.corrections.append({"category": "reviewer proofreading correction (restores printed text)",
                                        "before": _h.unescape(wrong), "after": re.sub(r"\[\^(\w+)\]", r"\1", _h.unescape(right))})
        return out
    trans = fixes.pop("__transcriptions__", []) if isinstance(fixes, dict) else []
    fixes.pop("__keep_as_read__", None)             # used by extract_scan before this step
    # numbers in scanned tables the reviewer checked against the page, one cell at a time
    cells = fixes.pop("__table_cells__", {}) if isinstance(fixes, dict) else {}
    # what each of those cells read when the reviewer answered. A cell is known by its place (table, row, column),
    # and a later reading can put another number there: the answer goes only to a cell that still reads the same
    seen_as = fixes.pop("__table_read__", {}) if isinstance(fixes, dict) else {}
    if not isinstance(seen_as, dict):
        seen_as = {}
    for b in doc.blocks:
        for sp in getattr(b, "scan_suspects", None) or []:
            right = (cells.get(sp.get("key")) or "").strip() if isinstance(cells, dict) else ""
            if not right or sp["r"] >= len(b.rows) or sp["c"] >= len(b.rows[sp["r"]]):
                continue
            if sp.get("key") in seen_as and seen_as[sp["key"]] != sp.get("read_as"):
                sp["answer_for_other_reading"] = True      # asked again (webapp/jobs.py drops the answer)
                continue
            wrong = b.rows[sp["r"]][sp["c"]]
            if wrong != right:
                b.rows[sp["r"]][sp["c"]] = right
                doc.corrections.append({"category": "reviewer proofreading correction (restores printed text)",
                                        "before": wrong, "after": right})
                n += 1
            sp["checked_as"] = right
    for b in doc.blocks:
        b.text = sub(b.text)
        if getattr(b, "html", None):
            b.html = sub_html(b.html)
        if b.caption:
            b.caption = sub(b.caption)
        if b.items:
            b.items = [sub_html(x) for x in b.items]
    # handwriting OCR cannot read, typed in by the reviewer, placed before the paragraph it precedes on the page
    from .model import Block
    for t in trans:
        k = next((i for i, b in enumerate(doc.blocks) if b.text and t["before"] in b.text), None)
        if k is None:
            continue
        nb = Block("para", text=t["text"], page=doc.blocks[k].page)
        nb.label = t.get("label", "Handwritten note")
        doc.blocks.insert(k, nb)
        doc.corrections.append({"category": "reviewer transcription of handwriting OCR could not read",
                                "before": "", "after": t["text"]})
        n += 1
    return n


def source_metadata(src: str) -> dict:
    """The source PDF's author, subject and keywords: carried into the HTML and PDF unchanged."""
    import pymupdf
    try:
        m = pymupdf.open(src).metadata or {}
    except Exception:
        m = {}
    return {k: " ".join(str(m.get(k) or "").split()) for k in ("title", "author", "subject", "keywords")}


def keep_attribution(doc, orig_lines) -> list:
    """Copyright, licence and permission notices are attribution, not page furniture: one copy of each stays in
    the text even when it repeats in the page margin (verify.attribution_notices). A notice the extraction left
    out is added back, word for word, at the end of the document. Returns the notices."""
    from .model import Block
    norm = lambda t: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()
    have = norm(" ".join([b.text or "" for b in doc.blocks] + [x if isinstance(x, str) else "" for b in doc.blocks
                                                               for x in (b.items or [])]
                         + [str(c) for b in doc.blocks for r in (b.rows or []) for c in r]))
    notices = []
    for i in verify.attribution_notices(orig_lines):
        t = norm(orig_lines[i][4])
        notices.append(t)
        if t not in have:
            nb = Block("para", text=t, page=orig_lines[i][0])
            nb.attribution = True
            doc.blocks.append(nb)
            have += " " + t
    return notices


_DICTS: dict = {}


def _dictionary(lang: str):
    """The spelling dictionary for a passage's language (pyspellchecker has en, fr, es, de, it, pt, nl, ru, ar, and a
    few more), or None when there is none."""
    if lang not in _DICTS:
        try:
            from spellchecker import SpellChecker
            _DICTS[lang] = SpellChecker(language=lang)
        except Exception:                              # noqa: BLE001 - no dictionary for this language
            _DICTS[lang] = None
    return _DICTS[lang]


def proof_pictures(suspects, doc) -> dict:
    """What the scan prints where the reviewer has something to proofread, so nobody has to open the original:
    {"word:<as read>" | "fix:<as read>" | "table:<cell key>" | "formula:<id>": PNG}. Adds each suspect word's page to
    its entry."""
    from . import extract_scan
    fixed = list(dict.fromkeys([c["before"] for c in doc.corrections or []
                                if c.get("category") == "OCR correction (look-alike characters)" and c.get("before")]
                               + sorted(extract_scan.KEEP_AS_READ)))
    wanted = [(s["word"], s["context"]) for s in suspects] + [(max(w.split() or [""], key=len), "") for w in fixed]
    found = extract_scan.word_pictures(wanted)
    out = {f"table:{k}": png for k, png in extract_scan.TABLE_PNG.items()}
    out.update({f"formula:s{k}": png for k, png in extract_scan.FORMULA_PNG.items()})
    for s, hit in zip(suspects, found):
        if hit:
            s["page"], out["word:" + s["word"]] = hit
    out.update({"fix:" + w: hit[1] for w, hit in zip(fixed, found[len(suspects):]) if hit})
    return out


def suspect_words(doc, limit: int = 200):
    """Words OCR produced that are not in the dictionary: a proofreading list for the reviewer. A passage in
    another language (a French letter quoted in an English article) is checked against that language's
    dictionary, so its correct words aren't listed; with no dictionary for the language, it isn't listed. Short
    quotes inside English text ("la fête des fous") are too short to tell apart, so an English passage's unknown
    words with an accented letter or a typeset apostrophe ("c’est") are also checked against the dictionaries of
    the other languages found in the same document (a plain word like "connexion" stays an English question)."""
    from .audit import _SPELL
    from . import language
    # an elided word is checked by its parts ("d'août": "d" and "août")
    def known(w, sp):
        return all(len(x) < 2 or x in sp for x in re.split(r"['’]", w.lower()))
    passages, others = [], []
    for b in doc.blocks:
        if getattr(b, "from_scan", True) is False:       # a typed page of a mixed file: its text isn't OCR's
            continue
        txt = " ".join([b.text or ""] + [re.sub("<[^>]+>", " ", x) for x in (b.items or [])] + [b.caption or ""])
        found = []
        # whole words, accented letters included ("soufflé", "août" are one word each, not "souffl" and "ao")
        for m in re.finditer(r"[^\W\d_][^\W\d_'’]*(?:['’][^\W\d_]+)*", txt):
            if len(m.group(0)) < 2:
                continue
            w = m.group(0).strip("'’")
            lw = w.lower().replace("’", "'")
            if lw in _SPELL or (lw.endswith("'s") and lw[:-2] in _SPELL) or (w[:1].isupper() and len(w) > 3):
                continue
            found.append((w, m))
        if not found:
            continue
        lang = language.detect(txt) if len(txt) >= 40 else None
        if lang and lang != "en":
            sp = _dictionary(lang)
            if sp is None:
                continue
            if sp not in others:
                others.append(sp)
            found = [(w, m) for w, m in found if not known(w, sp)]
        passages.append((txt, found, lang and lang != "en"))
    seen = {}
    for txt, found, foreign in passages:
        for w, m in found:
            if not foreign and not w.isascii() and any(known(w, sp) for sp in others):
                continue
            seen.setdefault(w, txt[max(0, m.start() - 40):m.end() + 40].replace("\n", " "))
    return [{"word": w, "context": c} for w, c in list(seen.items())[:limit]]

def unique_equation_keys(doc) -> int:
    """A numbered equation is known by its printed number ("eq:12"), and a document can print a number twice
    (numbering that starts again in each chapter or in an appendix). The first keeps the plain name; each later one
    gets its page and order added, so two equations never share one spoken text or one review answer. Returns how
    many were renamed."""
    seen, n = set(), 0
    for b in doc.blocks:
        if b.kind != "equation" or not b.img_id:
            continue
        if b.img_id in seen:
            base, k = b.img_id, 2
            while f"{base}-p{b.page}-{k}" in seen:
                k += 1
            b.img_id = f"{base}-p{b.page}-{k}"
            n += 1
        seen.add(b.img_id)
    return n


def _block_text(b) -> str:
    if b.kind in ("para", "heading"):
        return b.text or ""
    if b.kind == "list":
        return " ".join(re.sub("<[^>]+>", " ", str(x)) for x in (b.items or []))
    return ""


def _nearby(blocks, i, step, limit=300) -> str:
    """Text of the nearest paragraph/heading/list before (step -1) or after (step 1) block i."""
    j = i + step
    while 0 <= j < len(blocks) and abs(j - i) <= 3:
        t = " ".join(_block_text(blocks[j]).split())
        if t:
            return t[-limit:] if step < 0 else t[:limit]
        if blocks[j].kind in ("figure", "table", "equation"):
            break
        j += step
    return ""


def image_words(png: bytes, limit: int = 300) -> str:
    """Words printed inside an image (OCR), so the AI can copy names and numbers exactly. Only words Tesseract
    is confident about (80+) are kept, read at normal and double size, whichever finds more. '' if none."""
    try:
        import io
        import pytesseract
        from PIL import Image
        img = Image.open(io.BytesIO(png)).convert("L")
        if img.width < 30 or img.height < 15:
            return ""
        best = []
        for f in (1, 2):
            im = img.resize((img.width * f, img.height * f)) if f > 1 else img
            d = pytesseract.image_to_data(im, config="--psm 11 --oem 1", output_type=pytesseract.Output.DICT)
            words = [w.strip() for w, c in zip(d["text"], d["conf"])
                     if w.strip() and float(c) >= 80 and re.search(r"[A-Za-z0-9]", w)]
            if len(words) > len(best):
                best = words
    except Exception:
        return ""
    return " ".join(best)[:limit] if len(best) >= 2 else ""


def icon_words(png: bytes) -> str:
    """The words printed on a small button or label ("Post", "Go back"), read by OCR with high confidence:
    1 to 4 plain words of letters. '' when the icon is a picture, not words, or the reading is unsure. A lone
    letter is not taken: OCR reads shapes as letters (a warning triangle as "A", a circle as "O"), so a one-letter
    icon goes to the picture description instead."""
    try:
        import io
        import pytesseract
        from PIL import Image
        img = Image.open(io.BytesIO(png)).convert("L")
        img = img.resize((img.width * 4, img.height * 4))
        d = pytesseract.image_to_data(img, config="--psm 7 --oem 1", output_type=pytesseract.Output.DICT)
        words = [(w.strip(), float(c)) for w, c in zip(d["text"], d["conf"]) if w.strip()]
    except Exception:                                  # noqa: BLE001 - no reading: the AI describes it
        return ""
    if not 1 <= len(words) <= 4 or any(c < 85 or not re.fullmatch(r"[A-Za-z][A-Za-z'’-]*[A-Za-z]", w)
                                       for w, c in words):
        return ""
    return " ".join(w for w, _ in words)


def _alt_cache_file(fp: str) -> str | None:
    d = os.environ.get("ALT_CACHE_DIR", "").strip()
    if not d or not re.fullmatch(r"[0-9a-f]{64}", fp or ""):
        return None
    return os.path.join(d, fp + ".json")


def alt_cache_get(src: str):
    """AI alt-text drafts from an earlier upload of the same PDF (same file bytes): (fingerprint, drafts).
    Drafts are reused only for the same picture, context, and model (alt_text.resolve)."""
    import hashlib
    h = hashlib.sha256()
    with open(src, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    fp = h.hexdigest()
    p = _alt_cache_file(fp)
    if not p:
        return fp, None
    try:
        with open(p, encoding="utf-8") as f:
            got = json.load(f).get("drafts") or {}
        os.utime(p)                    # kept while it is used; deleted after the retention period otherwise
        return fp, got
    except (OSError, ValueError, AttributeError):
        return fp, {}


def alt_cache_words(fp: str) -> dict | None:
    """The words read inside this PDF's pictures by an earlier upload (picture -> words), kept in the same file as its
    drafts, so reading them again (two OCR passes a picture) is skipped. None when nothing is kept here."""
    p = _alt_cache_file(fp)
    if not p:
        return None
    try:
        with open(p, encoding="utf-8") as f:
            got = json.load(f).get("words")
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def alt_cache_put(fp: str, drafts, words: dict | None = None) -> None:
    p = _alt_cache_file(fp)
    if not p or not (drafts or words):
        return
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fp, "drafts": drafts or {}, **({"words": words} if words else {})}, f)
        os.replace(tmp, p)
    except OSError:
        pass


def read_picture_words(pngs: list, reader=None, kept: dict | None = None, prefix: str = "") -> list:
    """reader (image_words by default) for each picture, in order. Words kept from an earlier upload of the same PDF
    (kept: picture -> words; new readings are added to it) are not read again, and the rest are read side by side:
    each reading is its own Tesseract program, so they don't wait for one another."""
    reader = reader or image_words
    names = [prefix + hashlib.sha1(png or b"").hexdigest() for png in pngs]
    todo = {n: png for n, png in zip(names, pngs) if kept is None or n not in kept}
    got = {}
    if len(todo) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2)) as pool:
            got = dict(zip(todo, pool.map(reader, todo.values())))
    elif todo:
        got = {n: reader(png) for n, png in todo.items()}
    if kept is not None:
        kept.update(got)
        got = kept
    return [got[n] for n in names]


def gather_images(doc, icons: dict, ocr: bool = False, words: dict | None = None):
    """Every image that needs alt text: key -> png, plus the context and kind (figure/equation/icon) sent to AI.

    A figure's context gives its caption, the text just before and after it, and (ocr=True, only worth it when
    AI will draft the alt text) the words printed inside it (words: those kept from an earlier upload)."""
    images, contexts, kinds = {}, {}, {}
    first = {}
    for b in doc.blocks:
        if b.kind == "figure" and not getattr(b, "unread", None):
            first.setdefault(b.img_id, b.img_bytes)
    inside = dict(zip(first, read_picture_words(list(first.values()), kept=words))) if ocr else {}
    for i, b in enumerate(doc.blocks):
        if getattr(b, "unread", None):            # a scanned page that couldn't be read: Review Scanned Text asks
            continue
        if b.kind == "figure":
            if b.img_id in images:                # the same image again (logo on every page): described once
                continue
            images[b.img_id] = b.img_bytes
            before = _nearby(doc.blocks, i, -1) or (b.review_note or "")
            after = _nearby(doc.blocks, i, 1)
            parts = [f"Caption: {b.caption}" if b.caption else "",
                     f"Text before the image: {before}" if before else "",
                     f"Text after the image: {after}" if after else ""]
            prior = " ".join(" ".join(_block_text(x).split()) for x in doc.blocks[max(0, i - 3):i])
            if b.review_note and " ".join(b.review_note.split())[:60] not in prior:
                parts.append(f"Note: {b.review_note}")
            if inside.get(b.img_id):
                parts.append(f"Words read from the image by OCR (may contain errors): {inside[b.img_id]}")
            contexts[b.img_id] = "\n".join(p for p in parts if p)
            kinds[b.img_id] = "figure"
        elif b.kind == "equation":
            images[b.img_id] = getattr(b, "preview_png", None) or b.img_bytes
            contexts[b.img_id] = f"Equation ({b.caption}); text layer reads: {b.text}"
            kinds[b.img_id] = "equation"
    for key, png in icons.items():
        images[key] = png
        kinds[key] = "icon"
        ctx = next((x.text for x in doc.blocks if x.html and f"\x00ICON:{key}\x00" in x.html), "")
        if not ctx:
            ctx = next((" ".join(str(c) for r in x.rows for c in r) for x in doc.blocks
                        if x.kind == "table" and any(f"\x00ICON:{key}\x00" in (c or "") for r in x.rows for c in r)), "")
        contexts[key] = ctx[:400]
    return images, contexts, kinds


def form_fields(src) -> dict:
    """The fill-in boxes of a fillable form (text boxes, check boxes, and the like), counted by kind. The copies keep
    the boxes that are printed on the page (extract_digital._place_form_fields); the report says how many, so the
    person checks their names."""
    import pymupdf
    kinds, xfa = {}, None
    try:
        with pymupdf.open(src) as d:
            for pg in d:
                for w in pg.widgets() or []:
                    k = (w.field_type_string or "Other").lower()
                    kinds[k] = kinds.get(k, 0) + 1
            # an XFA form (made in Adobe LiveCycle or Designer): "static" ones also carry ordinary fields and
            # pages, which the copies keep; "dynamic" ones draw their pages only in Adobe Acrobat or Reader, and
            # every other program shows a "Please wait..." page instead, so there is nothing to make accessible
            cat = d.pdf_catalog()
            af = d.xref_get_key(cat, "AcroForm")
            has_xfa = af[0] != "null" and "/XFA" in (d.xref_object(int(af[1].split()[0])) if af[0] == "xref"
                                                     else af[1])
            if has_xfa:
                first = d[0].get_text() if len(d) else ""
                dynamic = d.xref_get_key(cat, "NeedsRendering")[1] == "true" or (
                    not kinds and re.search(r"Please wait|not eventually replaced|PDF viewer may not be able",
                                            first, re.I) is not None)
                xfa = "dynamic" if dynamic else "static"
    except Exception:                                 # noqa: BLE001 - a damaged form just isn't counted
        pass
    return {"count": sum(kinds.values()), "kinds": kinds, "xfa": xfa}


def start_math_reading(src, outdir, math_json, scanned):
    """Look up the article's own LaTeX on arXiv (MATH_ARXIV, on by default; pdfa11y/arxiv_source.py) at once, so it
    runs alongside extraction, alt text, and the rest; read_math() waits for it before the formulas are placed.
    Returns a handle for read_math(), or None when no formulas are read here. Which pages have math and the PDF's
    fingerprint are worked out first, in this thread (the PDF library isn't safe to share between threads)."""
    import threading
    from . import arxiv_source, math_reader
    if scanned or not math_reader.enabled() or (math_json and os.path.exists(math_json)):
        return None
    h = {"fingerprint": "", "arxiv": None}
    try:
        pages = math_reader.pages_with_math(src)
        if not pages:
            return h
        h["fingerprint"] = key = math_reader.fingerprint(src, pages)
        if not arxiv_source.enabled():
            return h
        saved = math_reader.cache_get(key)
        if saved and isinstance(saved.get("arxiv"), dict):
            # the same PDF was looked up before: its arXiv reading (or that it isn't on arXiv) is saved
            h["arxiv"] = saved["arxiv"]
            h["arxiv_log"] = [{"arxiv_lookup": "reused from an earlier upload of this PDF",
                               "id": saved["arxiv"].get("id", "")}]
            return h
        front = arxiv_source.prepare(src)
    except Exception as e:                           # noqa: BLE001 - reported, the document still goes on
        h["error"] = str(e)[:500]
        return h

    alog = h["arxiv_log"] = []

    def look_up():
        # {"id": ""} when it isn't on arXiv: saved too, so the same PDF isn't looked up again
        h["arxiv"] = arxiv_source.read(front, alog) or {"id": ""}
        if arxiv_source.settled(alog) and not h.get("given_up"):     # (read_math went on without it, and saves its own)
            math_reader.cache_update(key, arxiv=h["arxiv"])
    h["thread"] = threading.Thread(target=look_up, name="arxiv-source", daemon=True)
    h["thread"].start()
    return h


def place_readings(doc, info, src: str | None = None, workdir: str | None = None) -> dict:
    """Put the formulas in: the article's own LaTeX from arXiv first (ids "a..."), when there is one, then the
    formulas rebuilt from the page's own letters (ids "r..."), then the free models' readings of the equations still
    shown as pictures (Granite "g...", then CodeFormula "c..."). All go through the same page check. Counts are all of them together, with each reading's own under "by_reading"."""
    from . import formula_model
    readings = []
    if info.get("carried"):
        # the tool's own copy uploaded again: the formulas its first reading placed, carried in the copy (carried.py)
        readings.append(("carried", "k", info["carried"]))
    if (info.get("arxiv") or {}).get("pages"):
        readings.append(("arxiv", "a", {int(k): v for k, v in info["arxiv"]["pages"].items()}))
    from . import math_rules
    if math_rules.enabled():
        readings.append(("rules", "r", None))      # read from the text as it stands after the readings before it
    if info.get("pages"):
        # a document read by Marker, an earlier version's formula reader: its saved reading, so a rebuild keeps its
        # formulas and the person's answers about them
        readings.append(("marker", "", {int(k): v for k, v in info["pages"].items()}))
    if src:
        readings += [(name, prefix, None) for name, prefix in formula_model.readers()]
    # the layout check (math_layout): each text is lined up with the page once, before any formula is placed
    layout = None
    from . import math_layout
    if src and os.path.exists(src) and math_layout.enabled():
        try:
            layout = math_layout.Review(doc, src)
        except Exception:                          # noqa: BLE001  without the page, formulas are checked as before
            layout = None
    layout_ok = info.get("layout_ok") or []
    try:
        total = _place(doc, info, src, workdir, readings, layout, layout_ok)
    finally:
        if layout is not None:
            layout.close()
    return total


def _place(doc, info, src, workdir, readings, layout, layout_ok) -> dict:
    from . import formula_model, math_reader, math_rules
    total, by, hold, where, pictured, own_lines = None, {}, {}, {}, set(), set()
    for n, (name, prefix, pages_md) in enumerate(readings):
        if pages_md is None:                       # read now, from the document as the readings before left it
            if name == "rules":
                notes = {}
                reader = None
                if src and formula_model.inline_on():
                    def reader(items):
                        try:
                            return formula_model.read_inline(src, items, info.setdefault("log", []), workdir)
                        except Exception as e:     # noqa: BLE001  a model failure leaves them as styled text
                            info.setdefault("model_errors", []).append(str(e)[:300])
                            return {}
                pages_md = math_rules.read(doc, src, notes, reader, lined=layout)
                pictured = {f"{prefix}{p}.{k}" for p, k in notes.get("pictures", [])}
                own_lines = {f"{prefix}{p}.{k}" for p, k in notes.get("lines", [])}
                hold = {f"{prefix}{p}.{k}": math_rules.HOLD_WHY[w] for (p, k), w in notes.get("holds", {}).items()}
                where = {f"{prefix}{p}.{k}": w for (p, k), w in notes.get("where", {}).items()}
            else:
                try:
                    pages_md = formula_model.read(doc, src, name, info.setdefault("log", []), workdir)
                except Exception as e:             # noqa: BLE001  a model failure leaves the equations as pictures
                    info.setdefault("model_errors", []).append(str(e)[:300])
                    pages_md = {}
            readings[n] = (name, prefix, pages_md)
        if info.get("answered"):
            carry_answers(info, prefix, pages_md)
            layout_ok = info["layout_ok"]
        # carried formulas were checked against the original's page when they were first placed; the copy's page is
        # the tool's own layout, so the layout check doesn't apply to them
        lay = None if name == "carried" else layout
        c = math_reader.apply(doc, pages_md, info["edits"], info["keep_text"], prefix=prefix, more=n > 0,
                              hold=hold if name == "rules" else None, where=where if name == "rules" else None,
                              lines=own_lines if name == "rules" else (), layout=lay, layout_ok=layout_ok,
                              near=info.get("carried_near") if name == "carried" else None)
        c["display"] = math_reader.apply_display(doc, pages_md, info["edits"], info["keep_text"], prefix=prefix,
                                                 by_content=name in ("arxiv", "carried"), layout=lay,
                                                 layout_ok=layout_ok)
        by[name] = {"inline_used": c["used"] + by.get(name, {}).get("inline_used", 0),
                    "display_used": c["display"]["used"]}
        if name == "rules" and pictured:
            # the held formulas Granite read from their pictures count as Granite's
            n_pic = sum(1 for f in doc.math.values() if f.get("id") in pictured)
            by[name]["inline_used"] -= n_pic
            by["granite"] = {"inline_used": n_pic, "display_used": 0}
        if total is None:
            total = c
        else:
            for k in ("used", "kept_as_text", "held", "layout"):
                total[k] = total.get(k, 0) + c.get(k, 0)
            for k in ("used", "kept_as_text", "unnumbered", "layout"):
                total["display"][k] = total["display"].get(k, 0) + c["display"].get(k, 0)
    if len(readings) > 1:
        # a formula the first reading couldn't place but the second did is not a miss: only the last reading's
        # misses are listed (a person's own "leave as text" choices are always kept)
        last = readings[-1][1]
        # the free models read only display equations: inline misses are the last reading before them
        last_inline = next((r[1] for r in reversed(readings) if r[1] not in formula_model.PREFIXES), last)
        # (and a display equation an earlier reading got right by its characters but not by its layout, when no
        # later reading took it: it is still a picture, and a person can look at it)
        still = {getattr(b, "math_off_place", None) for b in doc.blocks if not getattr(b, "math", None)} - {None}
        # ... and a formula in a text that an earlier reading had right by its characters but not by its layout,
        # when no later reading read those characters: it is still as printed, and listed for a person to judge
        turn = {r[1]: k for k, r in enumerate(readings)}
        squeeze = lambda t: "".join((t or "").split())
        taken = {(turn.get(_reading_of(f.get("id")), 0), f.get("page"), squeeze(f.get("orig_text")))
                 for f in doc.math.values()}
        for u in doc.math_unmatched:
            if u.get("layout") and not u.get("display"):
                mine = turn.get(_reading_of(u["id"]), 0)
                if not any(k > mine and pg == u.get("page") and t == squeeze(u.get("orig_text")) for k, pg, t in taken):
                    still.add(u["id"])
        keep = [u for u in doc.math_unmatched if u.get("kept")
                or _reading_of(u["id"]) == (last if u.get("display") else last_inline)
                or (u.get("layout") and u["id"] in still)]
        total["not_matched"] = sum(1 for u in keep if not u.get("kept") and not u.get("display")
                                   and not u.get("held"))
        total["display"]["not_matched"] = sum(1 for u in keep if not u.get("kept") and u.get("display")
                                             and str(u["id"]).lstrip("kar" + "".join(formula_model.PREFIXES)).startswith("d"))
        doc.math_unmatched = keep
    total["by_reading"] = by
    total["style_fixed"] = math_reader.fix_styles(doc)
    return total


def carry_answers(info, prefix: str, pages_md: dict) -> None:
    """Before a reading is placed: a person's answers (their LaTeX, "leave as text", and a layout they let through) go to
    the formula they were given for. An answer can change how many formulas an earlier reading places, and with it the
    numbers in this one. info["answered"]: {id: {"page", "latex"}} of the formulas as they were read when a person
    answered; info["moved"]: {id: its id now, or None when the formula isn't there any more}."""
    from . import math_reader
    now = {f"{prefix}{p}.{n}": (int(p), latex) for p in pages_md for n, latex in enumerate(math_reader.inline_formulas(pages_md[p]))}
    number = lambda fid: int(fid.rsplit(".", 1)[1])
    mine = [i for i in info["answered"] if re.fullmatch(re.escape(prefix) + r"\d+\.\d+", i)]
    was = {i: (int(info["answered"][i]["page"] or 0), info["answered"][i]["latex"]) for i in mine}
    stay = {i for i in mine if now.get(i) == was[i]}
    moved, taken = {}, set(stay)
    for i in sorted(set(mine) - stay, key=lambda i: (was[i][0], number(i))):
        spots = [j for j, w in now.items() if w == was[i] and j not in taken]
        moved[i] = min(spots, key=lambda j: abs(number(j) - number(i)), default=None)
        taken.add(moved[i])
    if not moved:
        return
    edits = info["edits"]
    info["edits"] = {moved.get(i, i): v for i, v in edits.items() if moved.get(i, i)}
    for k in ("keep_text", "layout_ok"):
        info[k] = sorted({moved.get(i, i) for i in info[k] if moved.get(i, i)})
    info.setdefault("moved", {}).update(moved)


def _reading_of(fid) -> str:
    from .formula_model import PREFIXES
    f = str(fid)
    return f[0] if f[:1] and f[:1] in ("k", "a", "r") + PREFIXES else ""


def _runaway(latex: str) -> bool:
    """A reading that went on repeating itself ("0 0 0 0 ..."): the model lost its place."""
    t = latex.split()
    for n in (1, 2, 3, 4):
        run = 1
        for i in range(n, len(t) - n + 1, n):
            run = run + 1 if t[i:i + n] == t[i - n:i] else 1
            if run >= 10:
                return True
    return False


def scan_reading_ok(latex: str, ocr: str) -> str:
    """Why a picture reading of a scanned formula can't be used ("" when it can). A scan has no characters to
    prove a reading against, so this only stops the readings that are plainly wrong: the model repeating itself,
    or a reading far longer than the printed line. (OCR of a printed formula is too garbled to compare letters
    with: on Feynman's scan that turned away right readings.)"""
    if not latex.strip():
        return "nothing was read"
    if _runaway(latex) or len(latex) > 10 * len(ocr) + 300:
        return "the reader lost its place"
    if _words_lost(latex, ocr):
        return "the words printed in it were misread"
    return ""


_TEXT_GROUP = re.compile(r"(?:\\(?:operatorname|text|mathrm)\s*\{[^{}]*\}\s*)+")


def _letters(s: str) -> str:
    return "".join(c for c in s.lower() if "a" <= c <= "z")


def _words_lost(latex: str, ocr: str) -> bool:
    """Words printed in a formula ("Prob(first index is +)") that the reader spelled wrong: an English word OCR
    read there that the reading lacks, or a word the reader wrote (in \\text or \\operatorname) that is neither
    on the page nor a word ("P B O" for "Prob"). Math letters are not checked: OCR garbles them."""
    from .audit import _SPELL
    page = _letters(ocr)
    read = _letters(re.sub(r"\\[A-Za-z]+", " ", latex))
    for w in re.findall(r"[A-Za-z]{5,}", ocr):          # (OCR of math makes short words: "pate", "Peal")
        if w.lower() in _SPELL and w.lower() not in read:
            return True
    for m in _TEXT_GROUP.finditer(latex):
        inner = " ".join(re.findall(r"\{([^{}]*)\}", m.group(0)))
        run = _letters(inner)
        if len(run) < 3 or run in page:
            continue
        if not all(t.lower() in _SPELL for t in re.findall(r"[A-Za-z]{3,}", inner)) or \
                not re.search(r"[A-Za-z]{3,}", inner):
            return True
    return False


def read_scan_math(doc, outdir, name, prev, adding=False) -> dict | None:
    """Scanned pages: the formulas the layout model found (each a paragraph of its own, extract_scan) are read
    from their pictures by the free formula model, and placed as math with the OCR'd text kept as the original.
    There are no printed characters to prove a reading against, so each one is marked for a person to look at
    on Review Formulas ("scanned"), and plainly wrong readings stay as text (scan_reading_ok). A rebuild reuses the
    saved readings, with the reviewer's edits and "leave as text" choices.
    adding=True (a file of typed and scanned pages): the typed pages' formulas are already placed; these are added
    to them, and the reading is returned under "_info" for read_mixed_math to save with the typed one."""
    import html as _html
    from . import extract_scan, formula_model, math_reader
    blocks = [b for b in doc.blocks if b.kind == "para" and getattr(b, "scan_formula", None)
              and b.scan_formula in extract_scan.FORMULA_PNG]
    if not adding:
        doc.math, doc.math_unmatched = {}, []
    first_unmatched = len(doc.math_unmatched)
    info = {"engine": "scan", "scan_readings": dict(prev.get("scan_readings") or {}),
            "edits": prev.get("edits") or {}, "keep_text": prev.get("keep_text") or [], "log": []}
    counts = {"used": 0, "not_matched": 0, "not_converted": 0, "kept_as_text": 0, "held": 0,
              "display": {"used": 0, "not_matched": 0, "kept_as_text": 0, "unnumbered": 0}, "by_reading": {}}
    fid_of = {id(b): "s" + b.scan_formula for b in blocks}
    todo = [b for b in blocks if fid_of[id(b)] not in info["scan_readings"]]
    reader = formula_model.readers()[0][0]
    if todo:
        folder = os.path.join(outdir, "scan_formulas")
        os.makedirs(folder, exist_ok=True)
        items = []
        for b in todo:
            fn = os.path.join(folder, fid_of[id(b)] + ".png")
            with open(fn, "wb") as f:
                f.write(extract_scan.FORMULA_PNG[b.scan_formula])
            items.append({"id": fid_of[id(b)], "png": fn})
        try:
            got = formula_model.run_model(reader, items, info["log"])
            info["log"][-1]["scanned"] = True
        except Exception as e:                       # noqa: BLE001  a model failure leaves them as text
            info["error"] = str(e)[:500]
            got = {}
        info["scan_readings"].update({k: v for k, v in got.items() if isinstance(v, str)})
    edits, keep = info["edits"], set(info["keep_text"])
    plan, guesses = [], []
    for b in blocks:
        fid = fid_of[id(b)]
        read = info["scan_readings"].get(fid)
        if read is None:
            continue
        latex = edits.get(fid, read)
        if fid not in edits and "&" in latex and "\\begin" not in latex:
            latex = " ".join(latex.replace("&", " ").split())    # alignment marks with no table to align: noise
        entry = {"id": fid, "page": b.page, "latex": latex, "read_latex": read, "display": True,
                 "orig_text": b.text or ""}
        why = "" if fid in edits else scan_reading_ok(latex, b.text or "")
        if why:
            counts["not_matched"] += 1
            doc.math_unmatched.append(entry | {"why": why})
            guesses.append(doc.math_unmatched[-1])
        elif fid in keep:
            counts["kept_as_text"] += 1
            counts["display"]["kept_as_text"] += 1
            doc.math_unmatched.append(entry | {"why": "you chose to leave it as styled text", "kept": True})
        else:
            plan.append((b, entry))
    uniq = sorted({e["latex"] for _, e in plan} | {u["latex"] for u in guesses if len(u["latex"]) < 1000})
    try:
        conv = dict(zip(uniq, math_reader.convert(uniq)))
    except Exception as e:                           # noqa: BLE001
        info["error"] = str(e)[:500]
        conv = {}
    for u in guesses:                                # shown to the person who is asked for the formula
        if "mathml" in (conv.get(u["latex"]) or {}):
            u.update(mathml=math_reader._compact(conv[u["latex"]]["mathml"]), speech=conv[u["latex"]].get("speech", ""))
    for b, entry in plan:
        c = conv.get(entry["latex"]) or {}
        if "mathml" not in c or not c.get("speech"):        # no spoken text: no Formula tag could carry it
            counts["not_converted"] += 1
            doc.math_unmatched.append(entry | {"why": "could not be read as LaTeX"})
            continue
        mid = max((k for k in doc.math if isinstance(k, int)), default=-1) + 1
        doc.math[mid] = entry | {"block": True, "scanned": True, "mathml": math_reader._compact(c["mathml"]),
                                 "speech": c.get("speech", ""), "orig_html": _html.escape(b.text or ""),
                                 "edited": entry["id"] in edits,
                                 "check": sorted(set(math_reader.unchecked(c["mathml"]) + ["scanned"]))}
        b.html = math_reader.PLACEHOLDER.format(mid)
        counts["used"] += 1
        counts["display"]["used"] += 1
        counts["display"]["unnumbered"] += 1
    # a formula whose OCR looked like scanner noise was left out before; unless its reading is used (or a person
    # chose to keep it as text), it is left out again, as before
    keep_blocks = {id(b) for b in blocks if b.html and math_reader.PLACEHOLDER_RE.search(b.html)}
    gone = [b for b in blocks if getattr(b, "scan_noise", None) and id(b) not in keep_blocks
            and fid_of[id(b)] not in keep]
    for b in gone:
        for t in b.scan_noise:
            doc.dispositions.append({"category": "scanner noise or handwriting read as text (not printed text)",
                                     "text": t, "page": b.page})
    if gone:
        drop = {id(b) for b in gone}
        doc.blocks = [b for b in doc.blocks if id(b) not in drop]
    counts["by_reading"][reader] = {"inline_used": 0, "display_used": counts["used"]}
    if info["log"]:
        info["log"][-1]["used"] = counts["used"]
    info["counts"] = counts
    info["formulas"] = [{k: f.get(k) for k in ("id", "page", "latex", "read_latex", "speech", "orig_text",
                                               "mathml", "edited", "check", "display")} for f in doc.math.values()
                        if f.get("scanned")]
    info["unmatched"] = doc.math_unmatched[first_unmatched:]
    if blocks:
        doc.notes.append(f"Read {counts['used']} of {len(blocks)} formulas on the scanned pages as math, from their "
                         "pictures. A scan has no printed characters to compare them with, so each is listed on "
                         "Review Formulas for a person to look at; the rest stay as the scanned text.")
    out = {"counts": counts if blocks else None, "error": info.get("error"),
           "reading": {"this_run": bool(todo)}, "models": info["log"][-1:], "arxiv": {"id": None, "log": []}}
    if adding:
        return out | {"_info": info}
    with open(os.path.join(outdir, f"{name}_math.json"), "w") as f:
        json.dump(info, f, indent=1, ensure_ascii=False)
    return out


def read_mixed_math(src, doc, outdir, name, math_json, started=None, carried_pages=None, carried_near=None):
    """A file of typed and scanned pages: the typed pages' formulas are read from their printed characters (src is
    the copy with only the typed pages), then the formulas the layout model found on the scanned pages are read
    from their pictures, and both are saved in one <name>_math.json (a rebuild reuses each part)."""
    from . import extract_scan, formula_model, math_reader
    typed = read_math(src, doc, outdir, name, math_json, False, started=started, carried_pages=carried_pages,
                      carried_near=carried_near)
    if not any(b.kind == "para" and getattr(b, "scan_formula", None) in extract_scan.FORMULA_PNG
               for b in doc.blocks) or not (math_reader.enabled() and formula_model.readers()):
        return typed
    prev = json.load(open(math_json)) if math_json and os.path.exists(math_json) else {}
    if not hasattr(doc, "math"):
        doc.math, doc.math_unmatched = {}, []
    scan = read_scan_math(doc, outdir, name, prev, adding=True)
    sinfo = scan.pop("_info")
    path = os.path.join(outdir, f"{name}_math.json")
    info = json.load(open(path)) if os.path.exists(path) else {"fingerprint": "", "pages": {},
                                                               "edits": sinfo["edits"], "keep_text": sinfo["keep_text"],
                                                               "log": []}
    info["scan_readings"] = sinfo["scan_readings"]
    info["log"] = (info.get("log") or []) + sinfo["log"]
    info["formulas"] = (info.get("formulas") or []) + sinfo["formulas"]
    info["unmatched"] = (info.get("unmatched") or []) + sinfo["unmatched"]
    if sinfo.get("error"):
        info["error"] = info.get("error") or sinfo["error"]
    sc = sinfo["counts"]
    if (typed or {}).get("counts"):
        c = info["counts"]
        for k in ("used", "not_matched", "not_converted"):
            c[k] = c.get(k, 0) + sc.get(k, 0)
        c["kept_as_text"] = c.get("kept_as_text", 0) + sc["kept_as_text"]
        for k in ("used", "not_matched", "kept_as_text", "unnumbered"):
            c["display"][k] = c["display"].get(k, 0) + sc["display"].get(k, 0)
        for r, v in sc["by_reading"].items():
            got = c.setdefault("by_reading", {}).setdefault(r, {"inline_used": 0, "display_used": 0})
            got["display_used"] = got.get("display_used", 0) + v["display_used"]
    else:
        info["counts"] = sc
    with open(path, "w") as f:
        json.dump(info, f, indent=1, ensure_ascii=False)
    out = dict(typed or {"reading": {"this_run": False}, "models": [], "arxiv": {"id": None, "log": []}})
    out["counts"] = info["counts"]
    out["error"] = out.get("error") or scan.get("error")
    out["models"] = (out.get("models") or []) + scan["models"]
    out["reading"] = dict(out.get("reading") or {}) | {"this_run": (out.get("reading") or {}).get("this_run")
                                                        or scan["reading"]["this_run"]}
    return out


def read_math(src, doc, outdir, name, math_json, scanned, started=None, carried_pages=None,
              carried_near=None) -> dict | None:
    """Place the formulas the math-reading step read (started by start_math_reading, or an earlier reading of the
    same document from math_json, with any reviewer edits). Writes <name>_math.json for the review screen and the
    next rebuild. A failure leaves the formulas as styled text and is reported; it never stops the document."""
    from . import arxiv_source, math_reader
    prev = json.load(open(math_json)) if math_json and os.path.exists(math_json) else {}
    if scanned:
        from . import formula_model
        if not (math_reader.enabled() and formula_model.readers()):
            return None
        return read_scan_math(doc, outdir, name, prev)
    if not math_reader.enabled():
        return None
    # "fingerprint" first: the web app reads it from the top of the file when a document is deleted
    info = {"fingerprint": prev.get("fingerprint", ""),
            "pages": prev.get("pages") or {}, "edits": prev.get("edits") or {},
            "keep_text": prev.get("keep_text") or [], "layout_ok": prev.get("layout_ok") or [],
            "log": prev.get("log") or [], "arxiv": prev.get("arxiv"),
            "arxiv_log": prev.get("arxiv_log") or []}
    carried_pages = carried_pages or {int(k): v for k, v in (prev.get("carried") or {}).items()}
    if carried_pages:
        info["carried"] = carried_pages
        info["carried_near"] = carried_near or prev.get("carried_near") or {}
    if prev.get("answered"):
        info["answered"] = prev["answered"]
    # a document whose formulas a person has reviewed keeps the reading they reviewed: another look at arXiv (busy or
    # switched off the first time) would replace the formulas they approved with a second reading of the same ones
    settled = prev.get("reviewed") and prev.get("counts")
    if not settled and not info["pages"] and not (info["arxiv"] or {}).get("pages"):
        h = started if started is not None else start_math_reading(src, outdir, None, scanned)
        if h is not None:
            info["fingerprint"] = h["fingerprint"]
            equations = sum(1 for b in doc.blocks if b.kind == "equation" and b.caption)
            if h.get("thread") and not arxiv_source.wait_for(h["thread"], h["arxiv_log"], equations):
                # arXiv is slow and there is little to gain here; the lookup isn't saved, so the next upload asks again
                h["given_up"] = True
                info["arxiv"] = {"id": ""}
                info["arxiv_log"] = list(h["arxiv_log"]) + [{"arxiv_lookup": "arXiv was slow, so it wasn’t waited for"}]
            else:
                info["arxiv"] = h.get("arxiv")
                info["arxiv_log"] = h.get("arxiv_log") or []
            if h.get("error"):
                info["error"] = h["error"]
                doc.notes.append("Math reading didn’t finish, so formulas stay as styled text: " + h["error"][:200])
    from . import formula_model, math_rules
    if info["pages"] or (info["arxiv"] or {}).get("pages") or info.get("carried") or math_rules.enabled() \
            or formula_model.readers():
        # the free models' readings of the same pictures are saved with the PDF's entry (and reused on a rebuild)
        if not info["fingerprint"]:
            try:
                info["fingerprint"] = math_reader.fingerprint(src, math_reader.pages_with_math(src))
            except Exception:                        # noqa: BLE001
                pass
        formula_model.CACHE_KEY = info["fingerprint"]
        try:
            counts = place_readings(doc, info, src, outdir)
        except Exception as e:                       # noqa: BLE001
            info["error"] = str(e)[:500]
            counts = None
        finally:
            formula_model.CACHE_KEY = ""
        if counts:
            info["counts"] = counts
            info["formulas"] = [{k: f.get(k) for k in ("id", "page", "latex", "read_latex", "speech", "orig_text",
                                                       "near", "mathml", "edited", "check", "display", "style_fixed", "rect")}
                                for f in doc.math.values()]
            info["unmatched"] = doc.math_unmatched
            if counts["used"]:
                doc.notes.append(f"Read {counts['used']} inline formulas as math (MathML in the HTML, Formula tags "
                                 f"with spoken text in the PDF). {counts['not_matched']} didn’t match the printed "
                                 "characters exactly and stay as styled text.")
            dsp = counts["display"]
            off = (counts.get("layout") or 0) + (dsp.get("layout") or 0)
            if off:
                doc.notes.append(f"{off} formula{'' if off == 1 else 's'} matched the printed characters, but "
                                 "the parts sit somewhere else on the page than the reading says (a raised or "
                                 "lowered part, a fraction, an accent, or a bar). They stay as printed and are "
                                 "listed first on Review Formulas.")
            if dsp["used"]:
                doc.notes.append(f"Read {dsp['used']} numbered display equations as math. {dsp['not_matched']} didn’t "
                                 "match the printed characters exactly and stay as a picture with spoken text.")
    with open(os.path.join(outdir, f"{name}_math.json"), "w") as f:
        json.dump(info, f, indent=1, ensure_ascii=False)
    out = {k: info.get(k) for k in ("counts", "error")}
    models = [x for x in info["log"] if str(x.get("program", "")).startswith("free model")]
    # a document read by Marker, an earlier version's formula reader, before this run
    earlier = [x for x in info["log"] if not str(x.get("program", "")).startswith("free model")]
    out["reading"] = (earlier[-1] if earlier else {}) | {"this_run": False}
    out["models"] = models[-2:] if models else []
    out["arxiv"] = {"id": (info.get("arxiv") or {}).get("id"), "log": info.get("arxiv_log") or []}
    return out


def remediate(src: str, outdir: str, alt_json: str | None = None, name: str | None = None,
              fixes_json: str | None = None, ai: bool = True, notice: bool = False,
              math_json: str | None = None) -> dict:
    """ai=False keeps the document entirely on this server: no image or text is sent to any AI model,
    and images without reviewed alt text get a placeholder that a person must fill in."""
    os.makedirs(outdir, exist_ok=True)
    name = name or os.path.splitext(os.path.basename(src))[0]
    t0 = time.time()
    steps, _lap_at = {}, [time.time()]

    def lap(step):
        # seconds each step took (result "step_seconds"): where a long document spends its time
        now = time.time()
        steps[step] = round(steps.get(step, 0) + now - _lap_at[0], 1)
        _lap_at[0] = now
    # the tool's own accessible copy, uploaded again with its original gone (carried.py): its cover page is left
    # out (a new one is added only if asked for), its form boxes keep the names they carry, and its pictures and
    # formulas take what the first reading knew
    upload = src
    own = carried.read(src)
    without_cover = None
    drop = carried.cover_pages(src) if own is not None or carried.made_here(src) else []
    # (a copy made before the carried reading was added is still known by its cover page)
    ours = own is not None or bool(drop)
    if ours:
        if drop:
            import pikepdf
            without_cover = os.path.join(outdir, f".{name}_without_cover.pdf")
            with pikepdf.open(src) as p_:
                for i in sorted(drop, reverse=True):
                    del p_.pages[i]
                p_.save(without_cover)
            src = without_cover
    from . import extract_digital
    extract_digital.OWN_COPY = ours
    alt_text.CARRIED = own
    # (the same file checked by the same code gives the same answer: a rebuild after review takes the saved one)
    from . import audit as _audit, model as _model, scan_cache, symbols as _symbols
    if without_cover is None:
        before = scan_cache.memo_pdf("audit of the original", src, scan_cache.code_stamp(_audit, _symbols, _model),
                                     lambda: audit_pdf(src))
    else:           # a working copy without its cover page: not the uploaded file, so nothing is kept for it
        before = audit_pdf(src)
    lap("check the original")
    scanned = before["info"].get("scanned_pages", 0) >= 0.5 * before["info"]["pages"]
    # a file of typed pages and scanned pages (a JSTOR article's typed cover before the scans) is read page by
    # page, each page by the reader that fits it (pdfa11y/mixed.py); a file of one kind is read as before
    from . import extract_scan, mixed
    # scans with no hidden text behind them, in a file that is otherwise typed (the tool's own copy uploaded again
    # keeps its pictures: a person has already described them)
    found = set() if scanned or ours else mixed.text_scans(src, before["info"])
    extract_scan.WHOLE_PAGES = found
    beside = mixed.typed_beside(src, found) if found else {}
    split = mixed.split_pages(src, before["info"], scanned, found, beside)
    if found and not split:
        scanned = True                     # no typed pages beside them: read as a scan
    lap("look for scanned pages")
    math_src, math_scanned, typed_copy = src, scanned, None
    if split:
        typed_pages, scan_pages = split
        typed_copy = mixed.only_pages(src, typed_pages, os.path.join(mixed.scratch(outdir), "typed-pages.pdf"),
                                      beside)
        typed_lines = verify.original_pdf_lines(typed_copy)
        # formulas are read on both kinds of pages: the typed pages' from their printed characters (on the copy
        # with only those pages), then the scanned pages' from their pictures (read_mixed_math)
        math_scanned, math_src = False, typed_copy

    # the math-reading program takes minutes: start it now, alongside everything else
    math_started = start_math_reading(math_src, outdir, math_json, math_scanned)

    fixes = json.load(open(fixes_json)) if fixes_json else {}
    # names the reviewer gave a form's fill-in boxes (Review Form Boxes page), by box
    field_labels = fixes.pop("__field_labels__", {}) if isinstance(fixes, dict) else {}
    # the reviewer's descriptions of scanned pages that couldn't be read (Review Scanned Text), by picture
    unread_answers = fixes.pop("__unread_pages__", {}) if isinstance(fixes, dict) else {}
    text_answers = fixes.pop("__text_review__", {}) if isinstance(fixes, dict) else {}      # text_review.apply
    scan_raw_lines = None
    if split:
        from . import extract_digital, extract_scan
        extract_scan.KEEP_AS_READ = set(fixes.get("__keep_as_read__", []) or [])
        extract_scan.SKIP_PAGES = set(typed_pages)
        try:
            sdoc = extract_scan.build_document(src, os.path.basename(src))
        finally:
            extract_scan.SKIP_PAGES = set()
        scan_raw_lines = list(sdoc.raw_lines)
        extract_digital.ICON_STORE.clear()
        extract_digital.FIELD_LABELS = dict(field_labels) if isinstance(field_labels, dict) else {}
        tdoc = extract_digital.build_document(typed_copy, os.path.basename(src), outdir)
        icons = dict(extract_digital.ICON_STORE)
        doc = mixed.merge(sdoc, tdoc, typed_pages, scan_pages, beside, typed_lines)
        scanned = True                     # it has scanned pages: proofreading, and the scan rules of the checks
    elif scanned:
        from . import extract_scan
        # reviewer said "keep as OCR read" for these: no automatic look-alike correction
        extract_scan.KEEP_AS_READ = set(fixes.get("__keep_as_read__", []) or [])
        doc = extract_scan.build_document(src, os.path.basename(src))
        icons = {}
    else:
        from . import extract_digital
        extract_digital.ICON_STORE.clear()
        extract_digital.FIELD_LABELS = dict(field_labels) if isinstance(field_labels, dict) else {}
        doc = extract_digital.build_document(src, os.path.basename(src), outdir)
        icons = dict(extract_digital.ICON_STORE)
    unique_equation_keys(doc)
    if ours:
        carried.drop_added(doc)          # its contents list and table names: added again, not read twice
    lap("read the original")

    # ---- reviewer corrections ("wrong": "right"), applied as whole-text replacements
    applied_fixes = apply_fixes(doc, fixes) if fixes else 0
    if applied_fixes:
        doc.notes.append(f"Applied {applied_fixes} proofreading corrections from the reviewer’s fixes file.")
    suspects = suspect_words(doc) if scanned else []
    printed = proof_pictures(suspects, doc) if scanned else {}

    # ---- attribution: author/subject/keywords from the source, and copyright notices kept in the text
    if own is not None:
        back = carried.restore_equations(doc, own, src)
        total = sum(1 for f in own.get("formulas") or [] if f.get("display") and f.get("num"))
        if back:
            doc.notes.append(f"Put back {back} of {total} numbered display equation{'' if total == 1 else 's'} that "
                             f"the copy draws as pictures beside their numbers.")
        if back < total:
            found = {id(b.carried_eq) for b in doc.blocks if getattr(b, "carried_eq", None)}
            left = [f["num"] for f in own.get("formulas") or [] if f.get("display") and f.get("num") and id(f) not in found]
            doc.notes.append(f"{total - back} numbered display equation{' was' if total - back == 1 else 's were'} "
                             f"not found in the copy and {'is' if total - back == 1 else 'are'} left as "
                             f"{'its number' if total - back == 1 else 'their numbers'} only: "
                             f"({'), ('.join(left[:30])}){', and more' if len(left) > 30 else ''}. Check "
                             f"{'it' if total - back == 1 else 'them'} against the original.")
    if split:
        orig_lines = mixed.lines_in_page_order(typed_lines, scan_raw_lines, typed_pages, beside)
        doc.raw_lines = orig_lines
    else:
        orig_lines = doc.raw_lines if scanned else verify.original_pdf_lines(src)
    doc.meta = source_metadata(src)
    from . import allowed_changes
    if scanned and allowed_changes.meaningful_title(doc.meta.get("title", "")):
        doc.title = doc.meta["title"]          # the work's own title, as its PDF names it (attribution)
    notices = keep_attribution(doc, orig_lines)
    lap("independent reading for the checks")
    # optional cover page "About this accessible copy" (fair use notice), only when asked for
    doc.notice = allowed_changes.fair_use_notice() if notice else None
    if ours:
        doc.notes.append("This file is this tool’s own accessible copy of an earlier upload, whose original is no "
                         "longer here. Its cover page was left out"
                         + (" (a new one was added, as asked)" if notice else "")
                         + ", and its form boxes"
                         + (", picture descriptions, and formulas were" if own is not None else " were")
                         + " taken from the copy.")

    # ---- math reading first (admin switch): inline formulas proven against the page become MathML / Formula tags.
    # It runs beside extraction; the AI waits for it, because the owner's Mac can't hold the math reader and the
    # picture model in memory at once (pictures sent while it ran failed, 12-17). Then only the display equations
    # math reading couldn't read go to the AI: one read as math is spoken from its own math (owner's choice).
    math_info = (read_mixed_math if split else read_math)(
        math_src, doc, outdir, name, math_json, **({} if split else {"scanned": math_scanned}),
        started=math_started, carried_pages=carried.math_pages(own), carried_near=carried.math_near(own))
    lap("formulas")

    # ---- alt text
    from .providers import NoAI, from_env
    provider = from_env() if ai else NoAI()
    on = provider.name != "none"
    fp, reuse = alt_cache_get(src) if on else ("", None)
    words = alt_cache_words(fp) if on else None
    images, contexts, kinds = gather_images(doc, icons, ocr=on, words=words)
    read_as_math = {b.img_id for b in doc.blocks if b.kind == "equation" and (getattr(b, "math", None) or {}).get("speech")}
    images = {k: v for k, v in images.items() if k not in read_as_math}
    ai_log: list = []
    small = [k for k, png in images.items() if on and kinds.get(k) == "icon" and len(png or b"") < 2048]
    icon_text = {k: w for k, w in zip(small, read_picture_words([images[k] for k in small], icon_words, words, "icon:")) if w}
    # codes printed in the document's own text (company codes, account numbers: letters with digits, or long
    # numbers), used only to check a draft's spelling of them after the reply; never sent anywhere
    from collections import Counter
    seen = Counter(w for b in doc.blocks for w in re.findall(r"(?<![A-Za-z0-9])[A-Za-z0-9]{3,}(?![A-Za-z0-9])",
                                                              _block_text(b) or "")
                   if re.search(r"\d", w) and (re.search(r"[A-Za-z]", w) or len(w) >= 5))
    doc_codes = " ".join(w for w, n in seen.items() if n >= 2)
    alts = alt_text.resolve(images, alt_json, contexts, kinds, provider=provider, ai_log=ai_log, reuse=reuse,
                            icon_text=icon_text, doc_codes=doc_codes,
                            pages={b.img_id: b.page for b in doc.blocks if b.kind == "figure" and getattr(b, "img_id", None)})
    for b in doc.blocks:
        e = getattr(b, "carried_eq", None) if b.kind == "equation" else None
        a = alts.get(b.img_id) if e else None
        if a is not None and e.get("speech") and not a.get("alt"):
            # an equation put back from the tool's own copy: the spoken text it had there (approval carries over)
            alts[b.img_id] = {"alt": e["speech"], "decorative": False, "source": "carried",
                              "needs_review": not e.get("approved")}
            if e.get("approved"):
                alts[b.img_id]["approved"] = True
    # scanned pages that couldn't be read: described in Review Scanned Text, never by the AI
    from . import unread
    unread_pages, spoken = [], {}
    for b in doc.blocks:
        if getattr(b, "unread", None):
            said = unread.description(b.unread["page"], b.unread["side"])
            text = " ".join(str((unread_answers or {}).get(b.img_id) or "").split()) or said
            unread_pages.append(dict(b.unread, filled_in=said, alt=text))
            printed[b.img_id] = b.img_bytes
            spoken[b.img_id] = {"alt": text, "decorative": False, "source": "tool" if text == said else "reviewer",
                                "needs_review": False}
    if on:
        alt_cache_put(fp, reuse, words)
    with open(os.path.join(outdir, f"{name}_ai_log.json"), "w") as f:
        # "alt_fingerprint" first: the web app reads it from the top of the file when a document is deleted
        json.dump({"alt_fingerprint": fp if (reuse or words) else "", "ai_allowed": ai, "provider": provider.name,
                   "model": getattr(provider, "model", ""), "requests": ai_log,
                   "icons_named_by_their_words": len(icon_text),
                   "equations_read_as_math_not_sent": len(read_as_math)}, f, indent=1)
    lap("picture descriptions")
    if math_info:                     # math reading is AI too: it goes in the AI use log
        p = os.path.join(outdir, f"{name}_ai_log.json")
        log = json.load(open(p))
        r = math_info["reading"]
        # "model": only for a document read by Marker, an earlier version's formula reader
        log["math_reading"] = {"model": "Marker with the Surya formula model" if r.get("program") else None,
                               "where": "this server",
                               "pages": r.get("pages"), "seconds": r.get("seconds"), "this_run": r.get("this_run"),
                               "reused_saved": bool(r.get("reused")) and not r.get("this_run"),
                               "counts": math_info.get("counts"), "error": math_info.get("error")}
        if math_info.get("models"):
            names = {"free model: granite": "IBM Granite-Docling-258M (Apache 2.0)",
                     "free model: granite2": "IBM Granite-Docling-258M, second copy for its misses (Apache 2.0)",
                     "free model: codeformula": "IBM CodeFormulaV2 (CDLA-Permissive 2.0)"}
            log["math_reading"]["free_models"] = {
                "what": "Free models that read the pictures of display equations, and of formulas inside a line of "
                        "text that have a root, a fraction, or an overline, as LaTeX, on this server",
                "runs": [{"model": names.get(x.get("program"), x.get("program")), "formulas": x.get("formulas"),
                          "of": "formulas inside a line of text" if x.get("inline") else
                                "formulas on scanned pages" if x.get("scanned") else "display equations",
                          "used": x.get("used"),
                          "seconds": x.get("seconds"), "repaired_from_page": x.get("repaired_from_page"),
                          "error": x.get("error")} for x in math_info["models"]]}
        ax = math_info.get("arxiv") or {}
        if ax.get("log"):
            # not AI, but sent outside: the arXiv number or the title (never the PDF or its text) went to arXiv
            log["math_reading"]["arxiv_source"] = {
                "what": "The article’s own LaTeX source, looked up on arXiv (arxiv.org) by its title or arXiv number",
                "id": ax.get("id"), "steps": ax["log"]}
        with open(p, "w") as f:
            json.dump(log, f, indent=1)

    # ---- render
    html_str = render.render_html(doc, {**alts, **spoken}, icons)
    # the tool fixes what it finds wrong before a person sees it: a lost notice, title, or author is put back
    html_str, restored = allowed_changes.restore_attribution(html_str, doc, notices)
    if restored:
        doc.notes.append(f"Put back from the original: {', '.join(dict.fromkeys(restored))}.")
    from . import language
    lang_note = f"Marked the document’s language as {language.NAMES.get(doc.lang, doc.lang)}"
    parts = getattr(doc, "lang_parts", {}) or {}
    if parts:
        lang_note += (", and " + ", ".join(f"{n} passage{'s' if n != 1 else ''} in {language.NAMES.get(c, c)}"
                                            for c, n in sorted(parts.items(), key=lambda x: -x[1]))
                      + " with their own language, so screen readers pronounce them right")
    doc.notes.append(lang_note + ".")
    lap("build the web page")
    html_path = os.path.join(outdir, f"{name}_accessible.html")
    pdf_path = os.path.join(outdir, f"{name}_accessible.pdf")
    has_math = any(b.kind == "equation" for b in doc.blocks) or bool(getattr(doc, "math", None))
    pdf_html = render.render_html(doc, {**alts, **spoken}, icons, for_pdf=True) if has_math else html_str
    if has_math and restored:
        pdf_html, _ = allowed_changes.restore_attribution(pdf_html, doc, notices)
    # ---- content fidelity: the copy must say what the original says (see verify.content_check), and every change is
    # on the itemized list of allowed accessibility changes. What isn't, the tool puts right itself; what it can't
    # goes to a person, one place at a time (text_review)
    from . import text_review
    explained = [d for d in doc.dispositions if d.get("category") in allowed_changes.LAYOUT_DISPOSITIONS]
    corrected = [c for c in doc.corrections if scanned and c.get("category") in allowed_changes.SCAN_CORRECTIONS]

    def compare():
        return verify.content_check(orig_lines, html_str, explained, corrected)

    def judge():
        return allowed_changes.check(html_str, explained, corrected, scanned, content, notice=doc.notice)
    content = compare()
    html_str, put_back = text_review.put_back(html_str, content)
    if put_back:
        if has_math:
            pdf_html, _ = text_review.put_back(pdf_html, content)
        doc.notes.append(f"Put back from the original: {', '.join(put_back)}.")
        content = compare()
    lap("content check")
    allowed = judge()
    if not allowed["ok"]:
        undone = [v["text"] for v in allowed["violations"] if "mark" in v]
        html_str = allowed_changes.undo(html_str, allowed["violations"])
        if has_math:
            pdf_html = allowed_changes.undo(pdf_html, allowed_changes.check(
                pdf_html, explained, corrected, scanned, None, notice=doc.notice)["violations"])
        if undone:
            doc.notes.append("Took back changes that aren’t allowed: " + "; ".join(undone) + ".")
            content = compare()
            allowed = judge()
    # what is left for a person, with a picture of each place; approved answers go into both files
    to_review = text_review.items(html_str, content)
    printed.update(text_review.pictures(src, to_review))
    html_str, edited = text_review.apply(html_str, to_review, text_answers)
    if has_math:
        pdf_html, _ = text_review.apply(pdf_html, to_review, text_answers)
    else:
        pdf_html = html_str
    for d in content["differences"]:
        d.pop("spot", None)
    for it in to_review:
        it.pop("lines", None)
        it["formulas_page"] = it["formula"] and any(u.get("page") == it["page"] for u in (math_info or {}).get("unmatched") or [])
    content["review_items"], content["edited"] = to_review, edited
    with open(html_path, "w") as f:
        f.write(html_str)
    lap("allowed-changes check")
    from .scan_cache import fingerprint
    render.render_pdf(pdf_html, pdf_path, doc.title, fingerprint(upload),
                      carried.build(doc, {**alts, **spoken}, {**images, **printed}, notice))
    lap("build the PDF")
    pdf_text = verify.pdf_matches_html(pdf_path, pdf_html)
    lap("PDF text check")
    attribution = allowed_changes.attribution_check(src, doc, html_str, pdf_path, notices, pdf_text["identical"])
    # every picture on the original's pages is in both copies, unchanged (or an allowed page-layout difference)
    images_kept = verify.image_check(src, html_str, pdf_path, set(scan_pages) if split else scanned,
                                     getattr(doc, "composite_figures", ()), {u["page"] for u in unread_pages})
    lap("picture check")

    # ---- verify (independent of the remediation code paths)
    axe = verify.axe_html(html_path, os.path.join(outdir, f"{name}_axe.json"), os.path.join(outdir, f"{name}_html_view.png"))
    lap("web page accessibility check (axe)")
    after = audit_pdf(pdf_path, own_output=True)
    struct = verify.pdf_structure_check(pdf_path)
    # (an early, rougher comparison of the text that nothing reads any more: content_check replaced it. The entry
    # stays in the result so that older readers of the file still find it)
    fid = None
    from .audit import ocr_quality
    ocr_after = ocr_quality(verify.html_visible_text(html_str)) if scanned else None
    lap("PDF structure checks")

    result = {
        "name": name, "source": os.path.basename(upload), "title": doc.title, "kind": doc.source_kind,
        "before": before, "after_pdf": after, "axe": axe, "pdf_structure": struct, "fidelity": fid,
        "ocr_before": before["info"].get("word_validity"), "ocr_after": ocr_after,
        "form_fields": dict(form_fields(src), kept=len(getattr(doc, "form_fields", None) or []),
                            boxes=[{k: f.get(k) for k in ("key", "idx", "page", "kind", "label", "source", "flag", "rect")}
                                   for f in getattr(doc, "form_fields", None) or []]),
        "language": {"main": doc.lang, "parts": getattr(doc, "lang_parts", {}) or {}},
        "table_suspects": [dict(sp, table=_table_name(b))
                           for b in doc.blocks for sp in (getattr(b, "scan_suspects", None) or [])],
        "notes": doc.notes, "alts": {k: {kk: vv for kk, vv in v.items()} for k, v in alts.items()},
        "alt_kinds": kinds, "contexts": contexts,
        "low_conf_words": getattr(doc, "low_conf_words", [])[:80],
        "unreadable_pages": unread_pages,
        "ocr_suspects": suspects, "fixes_applied": applied_fixes,
        "content_check": content, "pdf_text_check": pdf_text, "image_check": images_kept,
        "allowed_changes_check": allowed,
        "attribution_check": attribution,
        "corrections": doc.corrections, "dispositions": doc.dispositions, "html": html_path,
        "low_conf_count": len(getattr(doc, "low_conf_words", [])),
        "outputs": {"html": html_path, "pdf": pdf_path},
        "lms": verify.lms_checks(html_str),
        "html_counts": verify.html_counts(html_str),
        "seconds": round(time.time() - t0, 1),
        "step_seconds": steps,
        "ai": {"allowed": ai, "provider": provider.name, "requests": sum(1 for q in ai_log if not q.get("reused"))},
        "math": math_info,
        "blocks": {k: sum(1 for b in doc.blocks if b.kind == k) for k in
                   ("heading", "para", "list", "table", "figure", "aside", "toc")},
    }
    if split:
        result["page_readers"] = {"typed": sorted(typed_pages), "scanned": sorted(scan_pages),
                                  "scanned_words": mixed.page_list(scan_pages)}
        shutil.rmtree(os.path.dirname(typed_copy), ignore_errors=True)
    with open(os.path.join(outdir, f"{name}_result.json"), "w") as f:
        json.dump(result, f, indent=1, default=str)
    # images as files, for the review screen (key -> file name in images/)
    imgdir = os.path.join(outdir, "images")
    os.makedirs(imgdir, exist_ok=True)
    manifest = {}
    for key, png in {**images, **printed}.items():
        if not png:
            continue
        fn = hashlib.sha1(key.encode()).hexdigest()[:16] + ".png"
        with open(os.path.join(imgdir, fn), "wb") as f:
            f.write(png)
        manifest[key] = fn
    with open(os.path.join(imgdir, "index.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    if without_cover:
        os.remove(without_cover)
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf"); ap.add_argument("outdir"); ap.add_argument("--alt"); ap.add_argument("--name")
    ap.add_argument("--fixes", help="JSON of proofreading corrections {\"misread\": \"correct\"}")
    ap.add_argument("--no-ai", action="store_true", help="never send anything to an AI model for this document")
    ap.add_argument("--notice", action="store_true", help="add the optional fair use cover page")
    ap.add_argument("--math", help="an earlier <name>_math.json (the math reading, with reviewer edits) to reuse")
    a = ap.parse_args()
    r = remediate(a.pdf, a.outdir, a.alt, a.name, a.fixes, ai=not a.no_ai, notice=a.notice, math_json=a.math)
    print(json.dumps({k: r[k] for k in ("name", "title", "blocks", "seconds")}, indent=1))
