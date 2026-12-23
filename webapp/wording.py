"""House style for the app's wording (see CLAUDE.md): headings and page titles use title case."""
import re

# Short articles, conjunctions, and prepositions stay lowercase unless they start the heading or follow a colon.
SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "per", "the", "to", "vs.", "via"}


def title_case(text: str) -> str:
    """'What the tool found and fixed' -> 'What the Tool Found and Fixed'. Words that already hold a capital
    letter (PDF, OCR, iPhone) are left as they are."""
    if not text:
        return text
    out, start = [], True
    for tok in re.split(r"(\s+)", text):
        if not tok or tok.isspace():
            out.append(tok)
            continue
        m = re.match(r"^([(“\"']*)(.*?)([)”\"'.,:;?!]*)$", tok)
        pre, word, post = m.groups()
        if word and (start or word not in SMALL):
            word = "-".join(p if any(c.isupper() for c in p) else p[:1].upper() + p[1:] for p in word.split("-"))
        out.append(pre + word + post)
        start = post.endswith(":") or post.endswith("?")
    return "".join(out)


# The checks' own names for differences they allow (pdfa11y/verify.py and allowed_changes.py) -> what the accessibility
# report calls them. Several names can share one; a name that isn't here is shown as it is.
_PLAIN = {
    "Put in reading order": ["moved (reading order)"],
    "Page headers, footers, and numbers left out": ["page header/footer/number (artifact)"],
    "Spacing, hyphens, and list marks": [
        "spacing or sub/superscript markup (layout)", "spacing, line-break hyphen, or script order (layout)",
        "line-break hyphen joined (layout)", "dot leaders (layout)", "list bullet → list markup",
        "list number → <ol> numbering", "control characters from math fonts (not text)"],
    "Text inside images, kept in the image": ["text inside a figure (part of the picture)",
                                              "OCR of a picture’s labels (the picture is kept as an image)"],
    "Repeated text left out": ["table header row repeated after a page break",
                               "drop shadow (the same words printed again behind a title)",
                               "added by the tool to its own copy, and added again (not read twice)"],
    "Scanner marks left out": ["scanner noise or handwriting read as text (not printed text)", "scanner specks in the notes"],
    "Scanned text corrected": [
        "OCR cleanup (specks, look-alike characters)", "OCR correction (look-alike characters)",
        "OCR correction (drop cap the OCR missed)", "OCR correction (note number)",
        "OCR correction (final period read as comma)", "reviewer proofreading correction (restores printed text)",
        "reviewer transcription of handwriting OCR could not read"],
    "Scanned pages replaced by their text": ["Scanned page image, replaced by its text"],
    "Logos and page decoration left out": ["Logo or decoration repeated on many pages, left out as page layout",
                                           "Picture in the page header or footer area, left out as page layout"],
    "Images too small to see left out": ["Picture too small to see (under 3 points)"],
    "Pieces of an image joined": [
        "Part of a figure kept whole as one picture (panels, colour bars, and labels together)",
        "Slice of a picture stored in pieces, put back together (plain page colour between pictures left out)"],
}
_PLAIN_OF = {name: plain for plain, names in _PLAIN.items() for name in names}


# The report's Changes Made: what each allowed change (allowed_changes.ALLOWED) is called there.
CHANGES = {
    "structure": "Headings, paragraphs, lists, tables, images, and links marked for screen readers",
    "reading_order": "Reading order fixed", "title": "Document title set", "language": "Document language set",
    "artifacts": "Page headers, footers, numbers, and other page layout hidden from screen readers",
    "alt_text": "Alt text for images", "image_description": "Longer image descriptions",
    "equation": "Equations readable as math", "inline_math": "Formulas in the text readable as math",
    "scan_math": "Scanned formulas readable as math", "link_text": "Web addresses given descriptive link names",
    "email_links": "Email addresses made into links", "form_fields": "Form boxes given spoken names",
    "contents": "Contents list that links to the headings",
    "contents_links": "Page numbers in the contents list replaced by links",
    "table_caption": "Table captions taken from the text", "notes_heading": "“Notes” heading above the footnotes",
    "labels": "Labels for margin notes, handwritten notes, and highlighted text",
    "fair_use_notice": "Fair use cover page", "ocr_restoration": "Scanned text corrected",
}


def allowed_differences(counts: dict) -> list:
    """[(plain name, count)] for the report's table, most frequent first."""
    total = {}
    for name, n in (counts or {}).items():
        plain = _PLAIN_OF.get(name, name)
        total[plain] = total.get(plain, 0) + n
    return sorted(total.items(), key=lambda kv: -kv[1])


def lost_details(result: dict) -> list:
    """Details stored in the file itself (its properties, not the pages) that were lost or changed, one row each for
    the report's table of differences. They are reported, and don't lock the files."""
    rows = {}
    for v in (result.get("attribution_check") or {}).get("violations") or []:
        what = v["what"]
        if "notice" in what:
            continue
        name = ("Title" if "title" in what else "Author" if what.startswith("author")
                else "Description" if what.startswith("subject") else "Keywords")
        row = rows.setdefault(name, {"original": f"{name}: {v['text']}", "found": v.get("found"), "pdf_only": True})
        row["pdf_only"] = row["pdf_only"] and "PDF" in what
    out = []
    for name, r in rows.items():
        # older results didn't keep what the accessible version says
        text = "Missing or changed" if r["found"] is None else f"{name}: {r['found']}" if r["found"] else "Missing"
        out.append({"where": "File properties", "original": r["original"],
                    "accessible": text + (", in the PDF only" if r["pdf_only"] else "")})
    return out


def lost_images(result: dict) -> list:
    """The images that are missing or changed, as rows of the same table."""
    return [{"where": f"Page {m['page']}", "original": f"Image ({m['size']})", "accessible": f"Missing or changed in {m['where']}"}
            for m in (result.get("image_check") or {}).get("missing") or []]


def lost_notices(result: dict) -> list:
    """The copyright and permission notices that didn't reach the accessible version, as rows of the same table.
    These also lock the files."""
    rows = {}
    for v in (result.get("attribution_check") or {}).get("violations") or []:
        if "notice" in v["what"]:
            rows.setdefault(v["text"], "Missing from the PDF" if v["what"].endswith("PDF") else "Missing")
    return [{"where": "Copyright notice", "original": text, "accessible": gone} for text, gone in rows.items()]


def lock_reason(result: dict) -> str:
    """Why the files are locked, in one plain sentence: a copyright notice was lost, or the tool made a change it isn't
    allowed to make. '' when nothing locks them."""
    if lost_notices(result):
        return "The copyright notice is missing from the accessible version."
    if not (result.get("allowed_changes_check") or {"ok": True}).get("ok"):
        return "The tool changed something in the document that it isn’t allowed to change."
    return ""
