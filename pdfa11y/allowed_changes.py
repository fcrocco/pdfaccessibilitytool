"""The complete list of changes the tool may make to a document, each tied to the WCAG 2.1 AA success
criterion (or LMS-checker rule) that requires it, and the final check that rejects anything else.

`verify.content_check` proves that, once the marked accessibility changes are taken out, the copy says
exactly what the original says. This module closes the other half: it proves that every marked change is
one of the allowed kinds below, with the text that kind allows. Text marked as an "addition" that is not on
this list fails, so marking text can never be a way to slip a change past the content check.

The list is ALLOWED below; the report shows it with each document's counts.
"""
from __future__ import annotations
import re
from collections import Counter

# id -> (plain-language description, requirement). The order is the order of the report.
ALLOWED = {
    # structure and metadata: no change to the words
    "structure": ("Tags for headings, paragraphs, lists, tables (header cells and scope), figures, and links",
                  "WCAG 1.3.1 Info and Relationships"),
    "reading_order": ("Reading order fixed (for example two columns read one after the other)",
                      "WCAG 1.3.2 Meaningful Sequence"),
    "title": ("Document title set", "WCAG 2.4.2 Page Titled"),
    "language": ("Document language set", "WCAG 3.1.1 Language of Page"),
    "artifacts": ("Running headers and footers, page numbers, repeated table header rows, dot leaders, control codes "
                  "from math fonts, and "
                  "line-break hyphens treated as page layout instead of text", "Artifacts (also WCAG 1.3.1 / 1.3.2)"),
    # text added or replaced
    "alt_text": ("Alt text for images (not visible text)", "WCAG 1.1.1 Non-text Content"),
    "image_description": ("Longer image description under a complex image", "WCAG 1.1.1 Non-text Content"),
    "equation": ("Equation given as MathML or an image with spoken text; the original is kept for the check",
                 "WCAG 1.1.1 / 1.3.1"),
    "inline_math": ("Inline formula given as MathML (HTML) or a Formula tag with spoken text (PDF); it shows exactly "
                    "the printed characters, and the original is kept for the check", "WCAG 1.3.1 / 1.1.1"),
    "scan_math": ("Scans only: a printed formula read as MathML (HTML) or a Formula tag with spoken text (PDF) from "
                  "its picture; the OCR text is kept for the check, and each one is listed on Review Formulas for a "
                  "person to compare with the page", "WCAG 1.3.1 / 1.1.1"),
    "link_text": ("A raw web address used as link text renamed to a descriptive name; the original is kept",
                  "WCAG 2.4.4 Link Purpose (In Context)"),
    "email_links": ("Email addresses printed as plain text made into email links; the text is unchanged",
                    "PDF/UA (link text tagged as a link)"),
    "form_fields": ("Fill-in boxes of a fillable form kept fillable, each named by the text printed beside or above it",
                    "WCAG 4.1.2 Name, Role, Value"),
    "contents": ("Contents list linking to the document’s own headings", "WCAG 2.4.5 Multiple Ways"),
    "contents_links": ("Contents entries: page numbers replaced by links; the original is kept",
                       "WCAG 2.4.5 Multiple Ways (page numbers don’t exist in a reflowed page)"),
    "table_caption": ("Table caption taken from the sentence or heading that introduces the table",
                      "Table caption rule (also supports WCAG 1.3.1)"),
    "notes_heading": ("“Notes” heading over footnotes gathered from the page bottoms (scans)",
                      "WCAG 1.3.1 / 2.4.6 Headings and Labels"),
    "labels": ("“Margin note:”, “Handwritten note:” labels and the screen-reader cue “(highlighted)”",
               "WCAG 1.3.1 / 1.4.1 Use of Color"),
    "fair_use_notice": ("Optional cover page “About this accessible copy” (fair use notice), only when asked for",
                        "17 U.S.C. § 107; not part of the work"),
    "ocr_restoration": ("Scans only: OCR misreads corrected to what is printed on the page, each one listed "
                        "with its before and after for a person to check", "WCAG 1.1.1 (text alternative of a scanned page)"),
}

# Text the tool itself writes for a label. Nothing else may appear in an added label.
FIXED_TEXT = {
    "labels": {"Margin note:", "Handwritten note:", "(highlighted)"},
    "notes_heading": {"Notes"},
    "image_description": {"Image description"},
    "contents": {"Contents"},
}

# What the remediation may report as rightly left out of the copy, and what it may report as corrected.
LAYOUT_DISPOSITIONS = {
    "page header/footer/number (artifact)",
    "table header row repeated after a page break",
    "scanner noise or handwriting read as text (not printed text)",
    "scanner specks in the notes",
    "OCR of a picture’s labels (the picture is kept as an image)",
    "text inside a figure (part of the picture)",
    "drop shadow (the same words printed again behind a title)",
    "added by the tool to its own copy, and added again (not read twice)",
}
SCAN_CORRECTIONS = {
    "OCR cleanup (specks, look-alike characters)",
    "OCR correction (look-alike characters)",
    "OCR correction (drop cap the OCR missed)",
    "OCR correction (note number)",
    "OCR correction (final period read as comma)",
    "line-break hyphen joined (layout)",
    "reviewer proofreading correction (restores printed text)",
    "reviewer transcription of handwriting OCR could not read",
}
# content_check categories that are layout or order, not content
_LAYOUT_CATS = {"page header/footer/number (artifact)", "dot leaders (layout)",
                "control characters from math fonts (not text)", "list bullet → list markup",
                "list number → <ol> numbering", "spacing or sub/superscript markup (layout)",
                "spacing, line-break hyphen, or script order (layout)", "moved (reading order)"}


NOTICE_HEADING = "About this accessible copy"
NOTICE_START = "This document has been made accessible"      # in every wording the cover page has had


def fair_use_notice() -> list:
    """The optional cover page's paragraphs, exactly as approved. The check accepts no other wording.
    Generic on purpose (owner, 12-11): it names no title or author; the work's own attribution stays in the copy."""
    return [
        "This document has been made accessible so that it can be read with screen readers and other assistive "
        "technology.",
        "The author’s text has not been changed. Only accessibility features were added: headings and other "
        "structure, descriptions of images, clearer names for some links, and navigation.",
        "Copyright in the original work remains with its author and publisher. This accessible copy is provided under "
        "the fair use provisions of U.S. copyright law (17 U.S.C. § 107). Please do not share, post, or sell it "
        "without permission.",
    ]


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").replace("\xa0", " ")).strip()


def _heading_texts(soups) -> set:
    out = set()
    for s in soups:
        for h in s.find_all(re.compile(r"^h[1-6]$")):
            out.add(_norm(h.get_text(" ")))
            out.add(_norm(h.get_text()))     # as a contents link shows it: "i3", not "i 3" (subscripts)
            if h.select("[data-a11y-original]"):
                # a formula read as math inside the heading: the contents entry shows the printed characters
                # ("U =", where the math reads "U=")
                import copy
                c = copy.copy(h)
                for m in c.select("[data-a11y-original]"):
                    m.replace_with(m["data-a11y-original"])
                out.add(_norm(c.get_text()))
                out.add(_norm(c.get_text(" ")))
    return out


def _body_text(soup) -> str:
    """The copy's own text (additions removed), to check that a derived caption quotes it."""
    import copy
    s = copy.copy(soup)
    for t in s.select('[data-a11y="added"]'):
        t.decompose()
    return _norm(s.get_text(" "))


def _same_marks(a: str, b: str) -> bool:
    """The same printed characters (letters, digits, symbols, accents), in any arrangement of scripts. Over-
    and underlines and root signs are often drawn rather than stored as characters, so they don't count."""
    from collections import Counter
    from .math_reader import BARS, fold

    def marks(t):         # three dots, centered or low, are one mark (the matcher treats them the same)
        f = "".join(c for ch in t for c in fold(ch) if c not in BARS and not c.isspace())
        return Counter(f.replace("⋅⋅⋅", "…").replace("...", "…"))
    fa, fb = marks(a), marks(b)
    return fa == fb


def _math_shows_printed(math_el, original: str) -> bool:
    """A formula read as math shows the printed characters: the same marks, except marks a PDF draws instead
    of storing as characters (an accent over a letter, a big ∑ or ∫, a stretched bracket), which may be in
    the math and not in the printed text, and the pieces of a tall brace or a proof box, which may be printed
    and not in the math."""
    from collections import Counter
    from .math_reader import BARS, BIG_OPS, DRAWN_PIECES, QED, fold

    def marks(t):
        f = "".join(c for ch in t for c in fold(ch) if c not in BARS and not c.isspace())
        return Counter(f.replace("⋅⋅⋅", "…").replace("...", "…"))
    shown_text = math_el.get_text("")
    # an arrow or sign the page builds from pieces (⇐⇒ for ⟺, a tilde over = for ≅): the pieces count as the
    # one sign, only as often as the math has it (the same allowance as the page check, math_reader.ARROW_RUNS)
    from .math_reader import ARROW_RUNS
    pieces = "".join(c for ch in original for c in fold(ch) if not c.isspace())
    for _, run, arrow in ARROW_RUNS:
        if shown_text.count(arrow) > pieces.count(arrow):
            pieces = run.sub(arrow, pieces, count=shown_text.count(arrow) - pieces.count(arrow))
    shown = marks(shown_text)
    printed = Counter("".join(c for c in pieces if c not in BARS).replace("⋅⋅⋅", "…").replace("...", "…"))
    if shown == printed:
        return True
    for ch in DRAWN_PIECES | QED:
        printed.pop(ch, None)
    drawn = Counter()
    for mo in math_el.find_all("mo"):
        t = mo.get_text("")
        par = mo.parent
        is_accent = par is not None and par.name in ("mover", "munder") and mo is not par.find(True)
        if is_accent or t in BIG_OPS or (t and all(c in "()[]{}|⟨⟩" for c in t)):
            drawn.update(marks(t))
    arrows = Counter()
    if "↦" in shown:                                   # ↦ printed as a bar and an arrow
        arrows["→"] = shown["↦"]
    return not (printed - shown - arrows) and not ((shown - printed) - drawn)


def check(html_str, dispositions: list | None = None, corrections: list | None = None,
          scanned: bool = False, content: dict | None = None,
          notice: list | None = None) -> dict:
    """Every change in the copy must be one of ALLOWED, with the text that kind allows.

    html_str: the remediated page (or a list of pages). content: the content_check result, for the counts of layout changes.
    notice: the cover page's paragraphs when one was asked for (fair_use_notice); otherwise a cover page fails.
    Returns {"ok", "counts": {allowed id: n}, "violations": [{"what", "text"}]}."""
    from bs4 import BeautifulSoup
    htmls = html_str if isinstance(html_str, list) else [html_str]
    soups = [BeautifulSoup(h, "lxml") for h in htmls]
    headings = _heading_texts(soups)
    # Added navigation may show a heading in sentence case ("COURSE DESCRIPTION" -> "Course description");
    # the heading itself is unchanged, so names in added navigation are compared without case.
    lower = {h.lower() for h in headings}

    def is_heading(t):
        return t.lower() in lower
    counts, bad = Counter(), []

    def violation(what, el_or_text, el=None):
        el = el_or_text if el is None and not isinstance(el_or_text, str) else el
        txt = el_or_text if isinstance(el_or_text, str) else _norm(el_or_text.get_text(" "))
        # mark: which of the page's marked elements it is, counted from the first (undo takes it back)
        bad.append({"what": what, "text": txt[:200], **({"mark": marked[id(el)]} if el is not None and id(el) in marked else {})})

    for soup in soups:
        marked = {id(el): n for n, el in enumerate(soup.select("[data-a11y], [data-a11y-original]"))}
        body = _body_text(soup)
        if soup.find("title") and _norm(soup.find("title").get_text()):
            counts["title"] += 1
        if soup.find("html") and soup.find("html").get("lang"):
            counts["language"] += 1
        counts["structure"] += len(soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "figure"]))
        counts["alt_text"] += len([i for i in soup.find_all("img") if (i.get("alt") or "").strip()])
        counts["form_fields"] += len(soup.select(".form-field"))

        # 1. text marked as added
        for el in soup.select('[data-a11y="added"]'):
            if el.find_parent(attrs={"data-a11y": "added"}):
                continue                                         # judged with its added parent
            txt = _norm(el.get_text(" "))
            cls = el.get("class") or []
            if el.name == "details" and "imgdesc" in cls:
                summ = el.find("summary")
                if summ and _norm(summ.get_text()) in FIXED_TEXT["image_description"] and (
                        el.find_parent("figure") or el.find_previous_sibling(["img", "figure"]) or el.find_previous("img")):
                    counts["image_description"] += 1
                else:
                    violation("image description not attached to an image", el)
            elif el.name == "section" and "fair-use-notice" in cls:
                h = el.find(re.compile(r"^h[1-6]$"))
                paras = [_norm(p.get_text(" ")) for p in el.find_all("p")]
                if notice is not None and h is not None and _norm(h.get_text()) == NOTICE_HEADING \
                        and paras == [_norm(x) for x in notice]:
                    counts["fair_use_notice"] += 1
                else:
                    violation("cover page whose wording is not the approved notice, or that wasn’t asked for", el)
            elif el.name == "nav" and "contents" in cls:
                links = [_norm(a.get_text(" ")) for a in el.find_all("a")]
                h2 = el.find(re.compile(r"^h[1-6]$"))
                ok = (h2 is None or _norm(h2.get_text()) in FIXED_TEXT["contents"]) and all(
                    is_heading(t) for t in links)
                if ok:
                    counts["contents"] += 1
                else:
                    violation("contents entry that is not a heading of the document",
                              next((t for t in links if not is_heading(t)), txt), el)
            elif re.fullmatch(r"h[1-6]", el.name):
                if txt in FIXED_TEXT["notes_heading"]:
                    counts["notes_heading"] += 1
                else:
                    violation("added heading that is not “Notes”", el)
            elif el.name == "span" and txt in FIXED_TEXT["labels"]:
                counts["labels"] += 1
            elif el.name == "caption":
                quote = _norm(txt.rstrip(":")).lower()       # the first letter may be capitalized
                if quote and (quote in body.lower() or is_heading(quote)):
                    counts["table_caption"] += 1
                else:
                    violation("table caption that doesn’t quote the document", el)
            else:
                violation(f"added {el.name} that is not on the list of allowed changes", el)

        # 1b. plain-text email addresses made into links: the link text must be the address itself
        for el in soup.select('a[data-a11y="email-link"]'):
            if (el.get("href") or "").lower() == "mailto:" + _norm(el.get_text()).lower():
                counts["email_links"] += 1
            else:
                violation("email link whose text is not its address", el)

        # 2. text replaced, with the original kept
        for el in soup.select("[data-a11y-original]"):
            orig = _norm(el["data-a11y-original"])
            shown = _norm(el.get_text(" "))
            is_math = "imath" in (el.get("class") or []) and el.find("math")
            if el.find_parent("nav", class_="toc") and el.name in ("a", "span") and not is_math:
                if el.select("[data-a11y-original]"):
                    # a formula inside the entry (checked on its own below) counts as its printed text
                    import copy
                    c = copy.copy(el)
                    for inner in c.select("[data-a11y-original]"):
                        inner.replace_with(inner["data-a11y-original"])
                    shown = _norm(c.get_text())
                if shown and orig.startswith(shown):          # same entry, only the page number dropped
                    counts["contents_links"] += 1
                else:
                    violation("contents entry renamed", el)
            elif el.name == "a" and el.get("href") and re.match(r"(https?://|www\.)", orig, re.I):
                counts["link_text"] += 1
            elif is_math and scanned and "imath-scan" in (el.get("class") or []):
                # a scanned page has no characters to compare with: the reading is listed for a person instead
                counts["scan_math"] += 1
            elif is_math:
                # an inline formula read as math: its MathML must show exactly the printed characters. One whose LaTeX
                # a person typed from the page's picture and approved is theirs: often it was asked for because the
                # page's stored characters aren't the ones it shows
                if "imath-reviewed" in (el.get("class") or []) or _math_shows_printed(el.find("math"), el["data-a11y-original"]):
                    counts["inline_math"] += 1
                else:
                    violation("inline formula whose math doesn’t show the printed characters", el)
            elif el.find_parent(class_="equation") and (el.find("math") or el.find("img")):
                counts["equation"] += 1
            else:
                violation("replaced text that is not a raw web address, contents entry, or equation", el)

    # 3. what the remediation reports as left out, and as corrected
    for d in dispositions or []:
        if d.get("category") in LAYOUT_DISPOSITIONS:
            counts["artifacts"] += 1
        else:
            violation(f"text left out for a reason not on the list: {d.get('category')}", d.get("text", ""))
    for c in corrections or []:
        if scanned and c.get("category") in SCAN_CORRECTIONS:
            counts["ocr_restoration"] += 1
        else:
            violation(f"text correction not allowed here: {c.get('category')}",
                      f"{c.get('before', '')} → {c.get('after', '')}")
    if content:
        for cat, n in (content.get("allowed_differences") or {}).items():
            if cat == "moved (reading order)":
                counts["reading_order"] += n
            elif cat in _LAYOUT_CATS:
                counts["artifacts"] += n
    return {"ok": not bad, "counts": {k: counts[k] for k in ALLOWED if counts[k]}, "violations": bad[:200],
            "violation_count": len(bad)}


# Where each allowed change's requirement comes from, for the report's Source column
SOURCE = {"table_caption": "LMS checkers", "artifacts": "PDF/UA", "email_links": "PDF/UA",
          "fair_use_notice": "Copyright law"}


def undo(html_str: str, violations: list) -> str:
    """The page without the changes that aren't allowed: text the tool added is taken out, and text it replaced is put
    back as the original has it. (What it left out or corrected for a reason that isn't allowed is not explained to
    the text comparison, so it comes up there and goes to the text review.)"""
    parts = re.split(r"(<!--.*?-->|<[^>]*>)", html_str, flags=re.S)
    marks = {v["mark"] for v in violations if "mark" in v}
    n, k = -1, 1
    while marks and k < len(parts):
        m = re.match(r"<([a-zA-Z][\w-]*)[^>]*\sdata-a11y(?:-original)?=", parts[k])
        if m:
            n += 1
        if m and n in marks:
            depth, e = 1, k
            while depth and e + 2 < len(parts):
                e += 2
                t = re.match(r"<(/?)" + m.group(1) + r"\b", parts[e], re.I)
                depth += 0 if not t or parts[e].endswith("/>") else -1 if t.group(1) else 1
                n += e > k and re.match(r"<[a-zA-Z][^>]*\sdata-a11y(?:-original)?=", parts[e]) is not None
            orig = re.search(r'data-a11y-original="([^"]*)"', parts[k])
            link = 'data-a11y="email-link"' in parts[k]
            if not link:
                parts[k:e + 1] = ["", orig.group(1) if orig else "", ""]       # (still escaped, as the attribute had it)
            else:
                parts[k] = parts[e] = ""
        k += 2
    return "".join(parts)


def itemized() -> list:
    """The allowed changes as rows for a report: (id, description, source, requirement). The source is WCAG 2.1 AA
    unless SOURCE says otherwise; a "WCAG " prefix on the requirement is dropped since the source names it."""
    return [(k, d, SOURCE.get(k, "WCAG 2.1 AA"), r[5:] if r.startswith("WCAG ") else r)
            for k, (d, r) in ALLOWED.items()]


def meaningful_title(title: str) -> bool:
    """A title in the PDF's details that names the work (not a file name or a garbled encoding)."""
    title = _norm(title)
    return len(title) >= 4 and not re.search(r"[Œ�]|^microsoft (word|powerpoint)|\.(docx?|pptx?|indd|pdf)$|^untitled",
                                             title, re.I)


def restore_attribution(html_str: str, doc, notices: list) -> tuple:
    """Before anyone reviews the copy: a copyright notice, title, or author the page lost is put back from the
    original, word for word. A notice goes at the end of the document; the title and author go in the page's
    details, which the PDF's come from. Returns (html, what was put back). Nothing is guessed: every word comes
    from the source's own lines or details."""
    import html as H
    # quick look first, without parsing the page: nearly every document has nothing to put back
    squash = lambda t: re.sub(r"\s+", "", H.unescape(re.sub(r"<[^>]+>", "", t)))
    head, _, body = html_str.partition("</head>")
    meta = {k: _norm(v) for k, v in (getattr(doc, "meta", None) or {}).items()}
    text = squash(body)
    if all(re.sub(r"\s+", "", n) in text for n in notices) \
            and all(not meta.get(k) or f'content="{H.escape(meta[k])}"' in head for k in ("author", "subject", "keywords")) \
            and (not meaningful_title(meta.get("title", "")) or squash(meta["title"]).lower() in (squash(head) + text).lower()):
        return html_str, []
    check = attribution_check("", doc, html_str, None, notices)
    done = []
    for v in check["violations"]:
        what, value = v["what"], v["text"]
        if "notice" in what:
            at = max(html_str.rfind("</main>"), 0) or html_str.rfind("</body>")
            html_str = html_str[:at] + f'<p class="attribution">{H.escape(value)}</p>\n' + html_str[at:]
            done.append("copyright notice")
        elif "title" in what:
            html_str = re.sub(r"<title>.*?</title>", lambda m: f"<title>{H.escape(value)}</title>", html_str, count=1, flags=re.S)
            doc.title = value
            done.append("title")
        else:
            key = what.split()[0]
            name = {"author": "author", "subject": "description", "keywords": "keywords"}[key]
            head, _, rest = html_str.partition("</head>")
            head = re.sub(rf'<meta name="{name}"[^>]*>\n?', "", head)
            html_str = head + f'<meta name="{name}" content="{H.escape(value)}">\n</head>' + rest
            done.append(key)
    return html_str, done


def attribution_check(src: str, doc, html_str: str, pdf_path: str | None, notices: list, pdf_same: bool = False) -> dict:
    """Attribution is never stripped or altered: the source's author (and subject and keywords) reach the HTML and
    PDF metadata unchanged, its title is still the copy's title or text, and every copyright, licence or
    permission notice (verify.attribution_notices) is in the copy's text. pdf_same: the PDF was already found to hold
    exactly the page's text, so a notice on the page is in the PDF too, however its lines are broken there.
    Returns {"ok", "author", "title", "notices", "violations"}."""
    from bs4 import BeautifulSoup
    meta = getattr(doc, "meta", None) or {}
    soup = BeautifulSoup(html_str, "lxml")
    bad = []
    pdf_meta, pdf_text = {}, ""
    if pdf_path:
        import pymupdf
        with pymupdf.open(pdf_path) as p:
            pdf_meta = p.metadata or {}
            pdf_text = _norm(" ".join(pg.get_text() for pg in p))
    # keywords are a list: "a,b" and "a, b" are the same keywords (the PDF writer puts a space after each comma)
    same = lambda key, a, b: (re.sub(r"\s*([,;])\s*", r"\1", a) == re.sub(r"\s*([,;])\s*", r"\1", b)
                              if key == "keywords" else a == b)
    for key, name in (("author", "author"), ("subject", "description"), ("keywords", "keywords")):
        want = _norm(meta.get(key, ""))
        if not want:
            continue
        el = soup.find("meta", attrs={"name": name})
        if not el or not same(key, _norm(el.get("content", "")), want):
            bad.append({"what": f"{key} missing or changed in the HTML", "text": want,
                        "found": _norm(el.get("content", "")) if el else ""})
        if pdf_path and not same(key, _norm(pdf_meta.get(key, "")), want):
            bad.append({"what": f"{key} missing or changed in the PDF’s metadata", "text": want,
                        "found": _norm(pdf_meta.get(key, ""))})
    title = _norm(meta.get("title", ""))
    meaningful = meaningful_title(title)
    text = _norm(soup.get_text(" "))
    if meaningful:
        shown = _norm(soup.title.get_text()) if soup.title else ""
        if title.lower() not in shown.lower() and title.lower() not in text.lower():
            bad.append({"what": "the source’s title is neither the copy’s title nor in its text", "text": title,
                        "found": shown})
    squash = lambda t: re.sub(r"\s+", "", t)
    for n in notices:
        if squash(n) not in squash(text):
            bad.append({"what": "copyright or permission notice missing from the HTML", "text": n})
        elif pdf_path and not pdf_same and squash(n) not in squash(pdf_text):
            bad.append({"what": "copyright or permission notice missing from the PDF", "text": n})
    return {"ok": not bad, "author": meta.get("author", ""), "title": title if meaningful else "",
            "notices": notices, "violations": bad}
