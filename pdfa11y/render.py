"""Render the document model to accessible HTML and to a tagged PDF/UA-1 (via WeasyPrint)."""
from __future__ import annotations
import base64
import html
import re
from datetime import date

from .model import Block, Document

ROW_HEADER_MAX = 120     # LMS checkers flag table header cells longer than this



def _nested(items: list, levels: list, tag: str) -> str:
    """List items ("<li>...</li>") with their levels as nested lists: a sub-item's list sits inside the item
    above it, as a screen reader announces it ("list of 3 items, nesting level 2")."""
    out, depth = [], 0
    for it, lv in zip(items, levels):
        lv = min(lv, depth + 1) if out else 0
        if lv > depth:
            out[-1] = out[-1][:-len("</li>")]           # the sub-list goes inside the item above
            out.append(f"<{tag}>" * (lv - depth))
        elif lv < depth:
            out.append(f"</{tag}></li>" * (depth - lv))
        depth = lv
        out.append(it)
    out.append(f"</{tag}></li>" * depth)
    return "".join(out)

def _plain(h):
    return html.unescape(re.sub(r"<[^>]+>", "", h or "")).strip()

CSS = """
:root { --ink:#1b1b1b; --muted:#4a4a4a; --accent:#0b5cad; --rule:#c9c9c9; --tint:#f3f6fa; --mark:#fff3a3; }
* { box-sizing: border-box; }
html { font-size: 100%; }
body { margin: 0; color: var(--ink); background: #fff; font-family: "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
       line-height: 1.55; }
/* Chinese, Japanese, and Korean drawn with their own forms of the shared characters */
:lang(zh) { font-family: "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", "WenQuanYi Zen Hei", sans-serif; }
:lang(ja) { font-family: "Noto Sans CJK JP", "Hiragino Sans", "Yu Gothic", sans-serif; }
:lang(ko) { font-family: "Noto Sans CJK KR", "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; }
.vec { font-family: "STIX Two Math", "STIX Two Text", "Cambria Math", "Noto Sans Math", "Latin Modern Math", serif; }
main { max-width: 50rem; margin: 0 auto; padding: 1.5rem 1.25rem 3rem; position: relative; }
h1 { font-size: 1.9rem; line-height: 1.2; margin: 0.5rem 0 1rem; }
h2 { font-size: 1.4rem; margin: 2rem 0 0.6rem; padding-top: .4rem; border-top: 1px solid var(--rule); }
h3 { font-size: 1.15rem; margin: 1.5rem 0 0.4rem; }
h4, h5, h6 { font-size: 1rem; margin: 1.2rem 0 0.3rem; }
p { margin: 0 0 0.85rem; }
a { color: var(--accent); text-decoration: underline; text-underline-offset: 2px; overflow-wrap: anywhere; }
a:focus, a:hover { outline: 3px solid #ffbf47; outline-offset: 2px; background: #fff7d6; }
mark { background: var(--mark); color: inherit; font-weight: 600; text-decoration: underline dotted; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
figure { margin: 1.1rem 0 1.4rem; }
figure img { max-width: 100%; height: auto; border: 1px solid var(--rule); }
figure img.decorative { border: 0; }
img.icon { height: 1.3em; width: auto; vertical-align: -0.3em; margin: 0 0.15em; }
span.decorative-icon { display: inline-block; height: 1.3em; vertical-align: -0.3em; margin: 0 0.15em; }
.table-wrap { overflow-x: auto; margin: 1rem 0 1.5rem; position: relative; }
.table-wrap:focus { outline: 3px solid #ffbf47; outline-offset: 2px; }
.equation:focus, .imath-block:focus { outline: 3px solid #ffbf47; outline-offset: 2px; }
table { border-collapse: collapse; width: 100%; font-size: 0.95rem; }
main { overflow-wrap: break-word; }
caption { text-align: left; font-weight: 600; padding-bottom: .3rem; }
th, td { border: 1px solid #8a8a8a; padding: 0.45rem 0.55rem; vertical-align: top; text-align: left; }
th { background: #e8eef6; }
td p, th p { margin: 0 0 .35rem; }
td ul, th ul { margin: 0; padding-left: 1.1rem; }
ul, ol { margin: 0 0 1rem; padding-left: 1.6rem; }
li { margin-bottom: 0.3rem; }
.margin-note { border-left: 4px solid var(--accent); background: var(--tint); padding: .35rem .7rem; font-size: .95rem; }
.margin-note .label { font-weight: 700; }
nav.toc ol { list-style: none; padding-left: 0; }
nav.contents { background: var(--tint); padding: .6rem 1rem .4rem; margin: 1rem 0 1.5rem; border-radius: 4px; }
nav.contents h2 { border: 0; margin: .2rem 0 .4rem; padding: 0; font-size: 1.1rem; }
/* one column (two columns read out of order in PDF checkers) and no list numbers: many headings carry their
   own ("1. Introduction"), and a numbered list would show and read "1. 1. Introduction" */
nav.contents ol { margin: 0 0 .4rem; list-style: none; padding-left: 0; }
ol.refs { list-style: none; padding-left: 0; font-size: .95rem; }
p.footnote { font-size: .9rem; margin-left: 1.5rem; }
div.form-field { margin: .25rem 0 .75rem; }
.field-label { display: block; }
span.form-field { display: inline-block; margin: .1rem .4rem; vertical-align: middle; }
td span.form-field { display: block; margin: 0; }
td .form-field input[type=text], td .form-field textarea { width: 100% !important; }
/* (a box alone in a table column with nothing else in it keeps a width: WeasyPrint gave it none; more would push
   wide form tables onto sideways pages) */
td > span.form-field:only-child input[type=text] { min-width: 1.2em; }
.form-field input[type=text], .form-field textarea, .form-field select { font: inherit; border: 1px solid #555; padding: .15rem .3rem; max-width: 100%; box-sizing: border-box; }
ul.notes { list-style: none; padding-left: 0; font-size: .95rem; }
.imath { white-space: nowrap; }
.imath.imath-long { white-space: normal; }
.imath-block { display: block; white-space: normal; overflow-x: auto; max-width: 100%; }
.equation { display: flex; align-items: center; gap: 1rem; margin: 1rem 0 1.2rem; overflow-x: auto; }
.equation math { flex: 1; font-size: 1.15em; }
.equation .eq-img { max-width: 100%; height: auto; }
.equation .eqno { margin-left: auto; color: var(--muted); }
figcaption { font-size: .92rem; color: var(--muted); margin-top: .4rem; }
details.imgdesc { margin-top: .35rem; font-size: .92rem; color: var(--ink); }
details.imgdesc summary { cursor: pointer; color: var(--accent); }
details.imgdesc p { margin: .3rem 0 0; }
@media print { details.imgdesc > p { display: block; } }
dl.meta { display: grid; grid-template-columns: max-content 1fr; gap: .25rem 1.25rem; margin: 1rem 0 1.5rem;
          padding: .8rem 1rem; background: var(--tint); border-radius: 4px; }
dl.meta dt { font-weight: 700; grid-column: 1; }
dl.meta dd { margin: 0; grid-column: 2; }
.doc-footer { max-width: 50rem; margin: 0 auto; padding: 1rem 1.25rem 2rem; color: var(--muted); font-size: .85rem; border-top: 1px solid var(--rule); }
@media (max-width: 600px) { table { min-width: 34rem; } }
@media print {
  .table-wrap { overflow: visible; }
  .table-wrap.keep { break-inside: avoid; }
  .table-wrap.wide { page: wide; break-before: page; break-after: page; }
  .table-wrap.wide { margin: 0; }
  .table-wrap.wide table { font-size: .75rem; line-height: 1.25; }
  .table-wrap.wide th, .table-wrap.wide td { padding: .15rem .3rem; }
  caption { break-after: avoid; }
  @page { size: letter; margin: 0.8in 0.8in 0.9in; }
  @page wide { size: letter landscape; margin: 0.5in 0.6in 0.6in; }
  main { max-width: none; padding: 0; }
  h2 { break-after: avoid; } h3 { break-after: avoid; }
  figure, tr { break-inside: avoid; }
  .doc-footer { padding: 1rem 0 0; }
}
.fair-use-notice { border: 2px solid var(--rule); background: var(--tint); padding: .25rem 1.25rem 1rem; margin: 0 0 2rem; }
.fair-use-notice h2 { border-top: 0; margin-top: .75rem; }
@media print { .fair-use-notice { break-after: page; border: 0; background: none; } }
"""


def _b64(png: bytes) -> str:
    mime = "image/svg+xml" if png.lstrip()[:1] == b"<" else "image/png"
    return f"data:{mime};base64," + base64.b64encode(png).decode()


def _slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:60] or "section"


def _mathml(latex: str, alttext: str) -> str | None:
    try:
        import latex2mathml.converter as conv
        # display style: limits go under big operators
        latex = re.sub(r"\\(sum|prod|max|min|lim)(?!\\limits)\s*_", r"\\\1\\limits_", latex)
        m = conv.convert(latex)
    except Exception:
        return None
    m = m.replace('display="inline"', 'display="block"', 1)
    return m.replace("<math ", f'<math alttext="{html.escape(alttext)}" ', 1)


SITE_NAMES = {"zoom.us": "Zoom", "youtube.com": "YouTube", "youtu.be": "YouTube", "docs.google.com": "Google Docs",
              "drive.google.com": "Google Drive", "forms.gle": "Google Forms", "teams.microsoft.com": "Microsoft Teams",
              "panopto.com": "Panopto", "yuja.com": "YuJa", "doi.org": "DOI", "sharepoint.com": "SharePoint"}


def _site(url):
    m = re.match(r"https?://([^/]+)", url)
    host = (m.group(1) if m else url).lower()
    host = re.sub(r"^www\.", "", host)
    for k, v in SITE_NAMES.items():
        if host == k or host.endswith("." + k):
            return v
    return host


def fix_links(h):
    """LMS-checker link rules: merge pieces of one link split across lines; give raw-URL links a descriptive name."""
    prev = None
    while prev != h:                                      # <a href=X>a</a> <a href=X>b</a> -> <a href=X>a b</a>
        prev = h
        h = re.sub(r'<a href="([^"]+)">(.*?)</a>(\s*)<a href="\1">', r'<a href="\1">\2\3', h)
        # same target with only a few words between (a split reference, a formula inside a title): one link
        h = re.sub(r'<a href="([^"]+)">((?:(?!</a>).)*)</a>((?:(?!<a\b|</?(?:p|li|ul|ol|div|td|th|h\d)\b)[^\x00]){1,60}?)<a href="\1">',
                   lambda m: f'<a href="{m.group(1)}">{m.group(2)}{m.group(3)}'
                   if len(re.sub("<[^>]+>", "", m.group(3)).strip()) <= 30 else m.group(0), h, flags=re.S)
    h = re.sub(r'(<a href="[^"]+">)(\s+)', r"\2\1", h)   # move leading space outside the link text
    h = re.sub(r'\s+</a>', "</a> ", h)

    def describe(m):
        before, href, text = m.group(1), m.group(2), m.group(3)
        t = re.sub("<[^>]+>", "", text).strip()
        if not re.match(r"(https?://|www\.)", t, re.I):
            return m.group(0)
        label = re.search(r"(?:<strong>)?([A-Z][\w &/'-]{2,48}?)(?:\s+(?i:link|url|address))?:?\s*(?:</strong>)?\s*$",
                          re.sub(r"<(?!/?strong)[^>]+>", "", before))
        site = _site(href)
        doi = re.search(r"doi\.org/(10\.\S+)", href)
        if doi:
            return (f'{before}<a href="{href}" data-a11y-original="{html.escape(t)}">'
                    f'{html.escape("Online version (DOI " + doi.group(1).rstrip(".") + ")")}</a>')
        if label and not re.search(r"https?://", label.group(1)):
            name = f"{label.group(1).strip()} on {site}" if site.lower() not in label.group(1).lower() else label.group(1).strip()
        else:
            name = f"{site} page"
        return f'{before}<a href="{href}" data-a11y-original="{html.escape(t)}">{html.escape(name)}</a>'
    h = re.sub(r'(^|.{0,80}?)<a href="([^"]+)">(.*?)</a>', describe, h, flags=re.S)
    return _email_links(h)


_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9][\w.+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w@-])")


def _email_links(h):
    """An email address printed as plain text becomes an email link with the same text. PDF/UA checkers (PAC:
    "Link in text does not have a Link element") expect text that is an address to be a link, and a reader can
    then open it. Text already inside a link, or inside a tag, is left alone."""
    parts = re.split(r"(<a\b.*?</a>|<[^>]+>)", h, flags=re.S | re.I)
    for i in range(0, len(parts), 2):
        parts[i] = _EMAIL.sub(lambda m: f'<a href="mailto:{m.group(0)}" data-a11y="email-link">{m.group(0)}</a>',
                              parts[i])
    return "".join(parts)


def _toc_key(t):
    # NFKC: the contents' "𝑆1" and the heading's bold "𝑺1" are both "S1"
    import unicodedata
    return re.sub(r"\W+", " ", unicodedata.normalize("NFKC", t).lower()).strip()


def _numericish(t):
    t = re.sub("<[^>]+>", "", t or "").strip()
    return bool(t) and re.fullmatch(r"[\d.,\u2013\u2212\-+\u00d7%()\s]+", t) is not None


# Every MathML equation is reachable by Tab, so a wide one can be scrolled sideways (also where scripts are
# removed, as some course sites do). Where scripts run, only the equations that really overflow keep that stop.
TAB_STOPS_JS = ("(function(){function f(){document.querySelectorAll('.equation[tabindex],.imath-block[tabindex],"
                "[data-tab-stop]').forEach(function(e){e.setAttribute('data-tab-stop','');"
                "if(e.scrollWidth>e.clientWidth+1)e.setAttribute('tabindex','0');else e.removeAttribute('tabindex');});}"
                "f();window.addEventListener('resize',f);})();")


def _toc_math(label: str, head_html, math, extra: dict):
    """A contents entry shows the formulas of the heading it links to as math (MathML), as the heading does. The
    entry may print them in another style (italic 𝐶2, 𝛼 against the heading's bold 𝑪2,𝜶): characters are compared
    in their plain form, and the entry keeps its own printed characters as the original. Returns escaped HTML with
    placeholders; extra gets the entry's own formula records."""
    out = html.escape(label)
    if not head_html or not math:
        return out
    from .math_reader import PLACEHOLDER, PLACEHOLDER_RE, fold
    used = False
    for fid in dict.fromkeys(PLACEHOLDER_RE.findall(head_html)):
        f = math.get(int(fid)) or {}
        target = "".join(fold(c) for c in (f.get("orig_text") or ""))
        if not target or f.get("block"):
            continue
        folded = [(k, fold(c)) for k, c in enumerate(label)]
        hits = []
        for a in range(len(label)):
            if not folded[a][1] or label[a].isspace():
                continue
            acc, b = "", a
            while b < len(label) and len(acc) < len(target):
                acc += folded[b][1]
                b += 1
            if acc == target and (a == 0 or not label[a - 1].isalnum()) and (b == len(label) or not label[b].isalnum()):
                hits.append((a, b))
        if len(hits) != 1:
            continue
        a, b = hits[0]
        piece = label[a:b]
        new_id = 10 ** 6 + len(extra)
        extra[new_id] = dict(f, orig_text=piece, orig_html=html.escape(piece))
        label = label[:a] + f"\x01{new_id}\x01" + label[b:]
        used = True
    if not used:
        return out
    out = html.escape(label)
    return re.sub(r"\x01(\d+)\x01", lambda m: PLACEHOLDER.format(m.group(1)), out)


def _from_scan(doc, b) -> bool:
    """The block was read by text recognition (a scan, or a scanned page of a file of typed and scanned pages)."""
    return getattr(b, "from_scan", doc.source_kind == "scanned")


def render_html(doc: Document, alt_map: dict, icons: dict, for_pdf: bool = False, toc: bool = True) -> str:
    """alt_map: image/icon key -> {"alt": str, "decorative": bool}"""
    out = []
    ids = {}
    heading_ids, heading_html = [], {}
    for b in doc.blocks:
        if b.kind == "heading":
            base = _slug(re.sub("<[^>]+>", "", b.text))
            n = ids.get(base, 0); ids[base] = n + 1
            b.anchor = base if n == 0 else f"{base}-{n}"
            heading_ids.append((re.sub("<[^>]+>", "", b.text).strip().lower(), b.anchor))
            heading_html[b.anchor] = b.html or ""

    def icon_sub(m):
        key = m.group(1)
        meta = alt_map.get(key, {})
        png = icons.get(key)
        if png is None:
            return ""
        if meta.get("decorative"):
            # CSS background, not <img alt="">: WeasyPrint would still tag an <img> as a Figure with no alt
            # in the PDF; a background is an Artifact, and hidden from screen readers in the HTML.
            from PIL import Image
            import io
            w, h = Image.open(io.BytesIO(png)).size
            return (f'<span class="icon decorative-icon" aria-hidden="true" style="width:{1.3 * w / max(h, 1):.2f}em;'
                    f'background:url({_b64(png)}) center / contain no-repeat"></span>')
        alt = meta.get("alt") or "icon (description needed)"
        return f'<img class="icon" src="{_b64(png)}" alt="{html.escape(alt)}">'

    def inline(h):
        h = fix_links(h)
        h = re.sub(r"\x00ICON:([^\x00]+)\x00", icon_sub, h)
        h = re.sub(r"<mark>(.*?)</mark>", r'<mark>\1</mark><span class="sr-only" data-a11y="added"> (highlighted)</span>', h)
        h = h.replace("<strong> </strong>", " ").replace("<em> </em>", " ")
        h = re.sub(r"\s+", " ", h).strip()
        if getattr(doc, "math", None):
            from .math_reader import render_inline
            h = render_inline(h, doc.math, for_pdf)
        return h

    last_heading = ""
    last_para = ""
    fig_n = [0]
    eq_n = [0]
    seq = []
    for b in doc.blocks:
        seq.append(b)
        for f in getattr(b, "fields", None) or []:     # a fillable form's boxes, right after the text they answer
            fb = Block("formfield", page=b.page)
            fb.field = f
            seq.append(fb)
    for b in seq:
        k = b.kind
        if k == "formfield":
            out.append(_form_field_html(b.field, len(out)))
            continue
        if k == "heading":
            last_heading = re.sub("<[^>]+>", "", b.text).strip()
            last_para = ""
            lvl = max(1, min(6, b.level))
            body = inline(b.html) if b.html else html.escape(b.text)
            body = re.sub(r"</?strong>", "", body).strip()
            added = ' data-a11y="added"' if getattr(b, "added", False) else ""
            out.append(f'<h{lvl} id="{b.anchor}"{added}>{body}</h{lvl}>')
        elif k == "para":
            ptxt = inline(b.html) if b.html else html.escape(b.text)
            ptxt = re.sub(r"\[\^(\w{1,3})\]", r"<sup>\1</sup>", ptxt)        # note references from a fixes file
            if getattr(b, "label", None):
                ptxt = f'<span class="label" data-a11y="added">{html.escape(b.label)}:</span> ' + ptxt
            cls = ' class="attribution"' if getattr(b, "attribution", False) else \
                ' class="footnote"' if getattr(b, "footnote", False) else ""
            out.append(f"<p{cls}>{ptxt}</p>")
            last_para = b.text or ""
        elif k == "aside":
            out.append(f'<p class="margin-note"><span class="label" data-a11y="added">Margin note:</span> {html.escape(b.text).replace(chr(10), "<br>")}</p>')
        elif k == "list":
            tag = "ol" if b.ordered else "ul"
            refs = all(re.match(r"^\s*(?:<[^>]+>)*\s*\[\d+\]", it) for it in b.items)
            if refs:
                tag = "ol"
            items = []
            # a numbered list that carries on after a break ("4. 四" after "1. 一 ... 3. 三") keeps its printed
            # numbers: the <ol> starts at its first item's number
            first = re.match(r"^\s*(?:<[^>]+>\s*)*(\d{1,2})(?:</[^>]+>)*[.)]", b.items[0]) if b.items else None
            start = int(first.group(1)) if b.ordered and first and not refs else 1
            for it in b.items:
                it = html.escape(it) if _from_scan(doc, b) else inline(it)
                if b.ordered and not refs:
                    # drop the printed number (the <ol> numbers the item) but keep the markup around it
                    # balanced: "<strong>1.</strong> Text" -> "Text", "<b>2</b>. Text" -> "Text"
                    it = re.sub(r"^\s*((?:<[^/][^>]*>)*)\s*\d{1,2}((?:</[^>]+>)*)[.)]((?:\s*</[^>]+>)*)\s*",
                                lambda m: m.group(1) + m.group(2) + m.group(3).replace(" ", ""), it)
                    it = re.sub(r"^((?:<(\w+)[^>]*>\s*</\2>)+)", "", it).lstrip()
                items.append(f"<li>{it}</li>")
            cls = ' class="refs"' if refs else ""
            if not refs and not b.ordered and all(re.match(r"\s*\d{1,2}\.\s", it) for it in b.items):
                cls = ' class="notes"'                    # numbered notes carry their own numbers
            st_attr = f' start="{start}"' if tag == "ol" and start > 1 else ""
            if tag == "ol" and not refs and all(re.fullmatch(r"<li>\s*</li>", x) for x in items):
                # numbers with no item words ("section" / "3." at a line break): not a list, the text as printed
                out.append("<p>" + " ".join(html.escape(it) if _from_scan(doc, b) else inline(it)
                                            for it in b.items) + "</p>")
                continue
            levels = getattr(b, "levels", None)
            if levels and len(levels) == len(items) and not refs:
                out.append(f"<{tag}{cls}{st_attr}>" + _nested(items, levels, tag) + f"</{tag}>")
            else:
                out.append(f"<{tag}{cls}{st_attr}>" + "".join(items) + f"</{tag}>")
        elif k == "dl":
            parts = []
            for term, vals in b.items:
                parts.append(f"<dt>{html.escape(term)}</dt>" + "".join(f"<dd>{inline(v)}</dd>" for v in vals))
            out.append('<dl class="meta">' + "".join(parts) + "</dl>")
        elif k == "toc":
            lis = []
            for it in b.items:
                label = re.sub(r"\s+– page \d+$", "", it).strip()
                # "1.1 Background" in the contents matches the heading "1.1. Background": compare words only
                key = _toc_key(label)[:30]
                target = next((a for t, a in heading_ids if key and _toc_key(t).startswith(key)), None)
                # page numbers mean nothing in a reflowed page; the entry becomes a link (original kept for the check)
                orig_t = re.sub(r"\s+– page (\d+)$", r" \1", it)
                orig = f' data-a11y-original="{html.escape(orig_t)}"' if label != orig_t else ""
                extra = {}
                # in the PDF the entry stays as printed: a Formula tag inside a Link tag is a nested link element,
                # which LMS checkers report as a reading-order problem (the heading it links to has the Formula)
                text = (html.escape(label) if for_pdf and target else
                        _toc_math(label, heading_html.get(target), getattr(doc, "math", None), extra))
                if extra:
                    from .math_reader import render_inline
                    text = render_inline(text, {**doc.math, **extra}, for_pdf)
                lis.append(f'<li><a href="#{target}"{orig}>{text}</a></li>' if target
                           else f"<li><span{orig}>{text}</span></li>")
            out.append('<nav class="toc" aria-label="Table of contents"><ol>' + "".join(lis) + "</ol></nav>")
        elif k == "table":
            rows = [r for r in b.rows if r]
            if not rows:                                  # nothing found in it: no table to write
                continue
            ncol = max(len(r) for r in rows)
            is_html = getattr(b, "html_cells", False)
            # drop columns that are empty everywhere
            keep = [c for c in range(ncol) if any(c < len(r) and (r[c] or "").strip() for r in rows)]
            # a title row printed across the top of the table ("Armor") names it better than the last heading
            first = [re.sub(r"<[^>]+>", "", c or "").strip() for c in rows[0]] if rows else []
            title_row = first[0] if len([c for c in first if c]) == 1 and first[0] and len(first[0]) <= 60 and len(rows) > 2 else ""
            title_row = html.unescape(title_row) if is_html else title_row
            label = (b.caption.split(".")[0] if b.caption else (title_row + " table") if title_row else
                     (_sentence(last_heading) + " table") if last_heading else "Data table")
            small = " keep" if len(rows) <= 24 else ""
            t = [f'<div class="table-wrap{small}" role="region" tabindex="0" aria-label="{html.escape(label)}"><table>']
            cap_text = b.caption or title_row or _intro_caption(last_para) or (_sentence(last_heading) if last_heading else "")
            if cap_text:
                added = "" if b.caption else ' data-a11y="added"'          # derived for the checker's caption rule
                # a short part title printed under the table's caption ("Table 2. Parameter values ...
                # Exogenous parameters") goes on its own line, as printed, instead of running on
                m = re.fullmatch(r"((?:Table|TABLE)\s+\w+[.:]?\s.*?[.:])\s+([A-Z][\w-]*(?:\s+[\w-]+){0,3})", cap_text.strip())
                cap_html = (f"{html.escape(m.group(1))}<br>{html.escape(m.group(2))}" if m else html.escape(cap_text))
                t.append(f"<caption{added}>{cap_html}</caption>")
            hs = getattr(b, "header_spans", None)
            if hs:
                keep = list(range(ncol))
                t.append("<thead>")
                for hrow in hs:
                    cells, col = [], 0
                    for txt, start, span in sorted(hrow, key=lambda c: c[1]):
                        if start > col:
                            cells.append(f'<td colspan="{start - col}"></td>' if start - col > 1 else "<td></td>")
                        sc = 'scope="colgroup"' if span > 1 else 'scope="col"'
                        cs = f' colspan="{span}"' if span > 1 else ""
                        cells.append(f"<th {sc}{cs}>{html.escape(txt)}</th>")
                        col = start + span
                    if col < ncol:
                        cells.append(f'<td colspan="{ncol - col}"></td>' if ncol - col > 1 else "<td></td>")
                    t.append("<tr>" + "".join(cells) + "</tr>")
                t.append("</thead>")
            elif b.header_rows:
                t.append("<thead><tr>" + "".join(
                    f'<th scope="col">{_cell(rows[0], c, is_html, inline)}</th>' for c in keep) + "</tr></thead>")
            t.append("<tbody>")
            if getattr(b, "pair_headers", False):
                # label/value pairs side by side (A | 93-100 | A- | 90-<93): headers/id, no invented text
                tid = f"t{abs(hash(id(b))) % 100000}"
                for ri, r in enumerate(rows):
                    cells = []
                    for ci, c in enumerate(r):
                        txt = _cell(r, ci, is_html, inline) if ci < len(r) else ""
                        if ci % 2 == 0 and not _plain(txt):
                            cells.append("<td></td>")    # nothing to label: an empty header cell is an error
                        elif ci % 2 == 0:
                            cells.append(f'<th scope="row" id="{tid}-{ri}-{ci}">{txt}</th>')
                        else:
                            lab = _cell(r, ci - 1, is_html, inline)
                            hd = f' headers="{tid}-{ri}-{ci - 1}"' if _plain(lab) else ""
                            cells.append(f'<td{hd}>{txt}</td>')
                    t.append("<tr>" + "".join(cells) + "</tr>")
                t.append("</tbody></table></div>")
                out.append("".join(t))
                continue
            rowh = getattr(b, "row_headers", False)
            body_rows = rows[b.header_rows:]
            if (b.header_rows or hs) and body_rows and not rowh:
                firsts = [r[0] for r in body_rows if r and r[0]]
                rest = [c for r in body_rows for c in r[1:] if c]
                if firsts and sum(not _numericish(c) for c in firsts) >= 0.8 * len(firsts) \
                        and rest and sum(_numericish(c) for c in rest) >= 0.6 * len(rest):
                    rowh = True
            if rowh and any(len(_plain(r[0])) > ROW_HEADER_MAX for r in body_rows if r):
                rowh = False        # LMS checkers fail header cells over 120 characters: long text is data, not a label
            # a form's table (it holds answer boxes): a cell printed across the columns after it stays one cell
            spans = is_html and any("\ue000" in (c or "") for r in rows for c in r)
            for r in rows[b.header_rows:]:
                cells = []          # [tag, attributes, content, columns spanned]
                for j, c in enumerate(keep):
                    if spans and cells and c < len(r) and r[c] is None:
                        cells[-1][3] += 1
                        continue
                    tag = "th" if rowh and j == 0 else "td"
                    sc = ' scope="row"' if tag == "th" else ""
                    cells.append([tag, sc, _cell(r, c, is_html, inline), 1])
                t.append("<tr>" + "".join(f'<{tg}{sc}{f" colspan={chr(34)}{n}{chr(34)}" if n > 1 else ""}>{v}</{tg}>'
                                          for tg, sc, v, n in cells) + "</tr>")
            t.append("</tbody></table></div>")
            out.append("".join(t))
        elif k == "equation":
            meta = alt_map.get(b.img_id, {})
            num = b.caption
            label = f"Equation {num}"
            speech = meta.get("alt") or b.text or ""
            # LaTeX drafted by AI is not shown to readers until a person approves it: an AI transcription
            # of an equation could differ from the author's. Until then the original typeset equation is shown.
            reviewed = meta.get("source") not in ("ai-draft", "remembered")   # suggestions too
            mm = None if for_pdf or not reviewed else (_mathml(meta["latex"], speech) if meta.get("latex") else None)
            dm = getattr(b, "math", None)                # read by the formula reader and proven against the page
            if dm and dm.get("speech"):
                speech = dm["speech"]
                if not for_pdf:
                    mm = re.sub(r'\s(display|alttext)="[^"]*"', "", dm["mathml"], count=2)
                    mm = re.sub(r"<math\b", f'<math display="block" alttext="{html.escape(speech)}"', mm, count=1)
            if mm:
                body = mm
            else:
                # PDF (and fallback): the original typeset equation as an image with spoken alt text
                # the name once ("Equation 20: ..."), even when the spoken text already starts with it
                alt = speech if speech.startswith(label) else label + ": " + speech
                img = b.img_bytes if for_pdf else (getattr(b, "preview_png", None) or b.img_bytes)
                # printed size (points) -> CSS pixels, so the equation reads at the size of the text around it
                es = getattr(b, "eq_size", None)
                size = f' style="width:{es[0] * 4 / 3:.0f}px"' if es else ""
                if len(alt) > 120 and not for_pdf:
                    # LMS checkers allow 120 characters of alt text: the image is named, the spoken text
                    # describes it (read right after the name). The PDF's Formula tag keeps it all as Alt.
                    eq_n[0] += 1
                    did = f"eqdesc-{eq_n[0]}"
                    body = (f'<img class="eq-img" src="{_b64(img)}"{size} alt="{html.escape(label)}" aria-describedby="{did}">'
                            f'<span class="sr-only" id="{did}">{html.escape(speech)}</span>')
                else:
                    body = f'<img class="eq-img" src="{_b64(img)}"{size} alt="{html.escape(alt)}">'
            body = f'<span data-a11y-original="{html.escape(b.text or "")}">{body}</span>'
            # a wide formula scrolls sideways inside its box: keyboard users reach it with Tab (WCAG 2.1.1)
            focus = ' tabindex="0"' if mm else ""
            out.append(f'<div class="equation" role="group" aria-label="{label}"{focus}>{body}'
                       f'<span class="eqno" aria-hidden="true">({html.escape(num)})</span></div>')
        elif k == "figure":
            meta = alt_map.get(b.img_id, {})
            if meta.get("decorative"):
                # decorative: CSS background -> no <img> in the a11y tree (HTML) and an Artifact (PDF)
                from PIL import Image
                import io
                w, h = Image.open(io.BytesIO(b.img_bytes)).size
                w, h = int(w * 0.65), int(h * 0.65)
                out.append(f'<div class="decorative-img" aria-hidden="true" style="width:{w}px;max-width:100%;height:{h}px;'
                           f'background:url({_b64(b.img_bytes)}) left top / contain no-repeat"></div>')
                if b.caption:
                    # the printed caption is text of the work: it stays even when its picture is decorative
                    cap_h = inline(getattr(b, "caption_html", "") or html.escape(b.caption))
                    out.append(f'<p class="caption">{cap_h}</p>')
            else:
                alt = meta.get("alt") or "Image (description needed)"
                cap_h = inline(getattr(b, "caption_html", "") or html.escape(b.caption)) if b.caption else ""
                desc = meta.get("description", "")
                fig_n[0] += 1
                did = f"imgdesc-{fig_n[0]}"
                det = (f'<details class="imgdesc" data-a11y="added"><summary>Image description</summary><p id="{did}">{html.escape(desc)}</p></details>'
                       if desc and desc.strip() != alt.strip() else "")
                desc_attr = f' aria-describedby="{did}"' if det else ""
                cap = f"<figcaption>{cap_h}{det}</figcaption>" if (b.caption or det) else ""
                out.append(f'<figure><img src="{_b64(b.img_bytes)}" alt="{html.escape(alt)}"{desc_attr}>{cap}</figure>')
    h2s = [b for b in doc.blocks if b.kind == "heading" and b.level == 2]
    # a printed contents (made into a linked list) already gives the second way through: no second list
    if toc and len(h2s) >= 6 and not any(b.kind == "toc" for b in doc.blocks):
        items = "".join(f'<li><a href="#{b.anchor}">{html.escape(_sentence(re.sub("<[^>]+>", "", b.text)))}</a></li>' for b in h2s)
        nav = f'<nav class="contents" data-a11y="added" aria-labelledby="contents-h"><h2 id="contents-h">Contents</h2><ol>{items}</ol></nav>'
        i1 = next((k for k, x in enumerate(out) if x.startswith("<h1")), -1)
        # after the H1 and the short front matter that follows it, before the first H2
        i2 = next((k for k, x in enumerate(out) if k > i1 and x.startswith("<h2")), i1 + 1)
        out.insert(i2, nav)
    if getattr(doc, "notice", None):
        # optional cover page, kept apart from the work: its own page in the PDF, a boxed note in the HTML
        from .allowed_changes import NOTICE_HEADING
        ps = "".join(f"<p>{html.escape(t)}</p>" for t in doc.notice)
        out.insert(0, f'<section class="fair-use-notice" data-a11y="added" aria-labelledby="notice-h">'
                      f'<h1 id="notice-h">{NOTICE_HEADING}</h1>{ps}</section>')
    body = "\n".join(_nest_headings(out))
    # passages in another language than the document's, and runs of Chinese, Japanese, or Korean characters, get
    # their own lang so screen readers switch voices (WCAG 3.1.2); only markup is added
    from . import language
    body, doc.lang_parts = language.mark_html(body, doc.lang or "en")
    if "\u20d7" in body:
        body = _vector_marks(body)
    if "\ue000" in body:
        # a fillable form's boxes, at the marks left next to their printed labels (once each; a copy of the text,
        # such as a Contents entry, gets no box)
        fields = {f["idx"]: f for f in getattr(doc, "form_fields", None) or []}
        done = set()

        def put(m):
            i = int(m.group(1))
            if i in done or i not in fields:
                return ""
            done.add(i)
            return _form_field_html(fields[i], i, inline=True)
        body = re.sub("\ue000(\\d+)\ue001", put, body)
    # provenance goes in a comment, not in the reader's text (no content is added that accessibility does not need)
    footer = f'<!-- Accessible version of "{html.escape(doc.source_name)}", remediated {date.today():%Y-%m-%d}. -->'
    if not for_pdf and 'tabindex="0"' in body:
        footer += "\n<script>" + TAB_STOPS_JS + "</script>"
    return (f'<!DOCTYPE html>\n<html lang="{doc.lang}">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{html.escape(doc.title)}</title>\n{_meta_tags(doc)}<style>{CSS}</style>\n</head>\n<body>\n<main>\n{body}\n</main>\n"
            f"{footer}\n</body>\n</html>\n")


def _vector_marks(body: str) -> str:
    """A letter with a vector arrow over it (combining U+20D7, as in F⃗ = ma⃗) is set in a math font: the page's
    own fonts have no such arrow, and browsers draw a box in its place. Only text between tags changes (never an
    attribute, never MathML); the characters stay as they are."""
    parts = re.split(r"(<math\b.*?</math>|<[^>]*>)", body, flags=re.S)
    for i in range(0, len(parts), 2):
        if "\u20d7" in parts[i]:
            parts[i] = re.sub("([^\\s\u20d7])(\u20d7+)", r'<span class="vec">\1\2</span>', parts[i])
    return "".join(parts)


def _form_field_html(f: dict, n: int, inline: bool = False) -> str:
    """One fill-in box of a fillable form, kept fillable: an HTML form control named by the printed text it
    answers (aria-label for screen readers, title for WeasyPrint, which makes it a PDF form field with that
    spoken name). It adds no visible text."""
    lab = html.escape(f["label"])
    name = html.escape(f["name"])
    named = f'name="{name}" aria-label="{lab}" title="{lab}"'
    kind = f["kind"]
    if kind == "checkbox":
        on = " checked" if f.get("value") not in ("", "Off", None, False) else ""
        ctl = f'<input type="checkbox" {named}{on}>'
    elif kind == "radio":
        on = " checked" if f.get("value") == f.get("on") else ""
        ctl = f'<input type="radio" {named} value="{html.escape(str(f.get("on", "Yes")))}"{on}>'
    elif kind == "select":
        opts = "".join(f'<option{" selected" if o == f.get("value") else ""}>{html.escape(o)}</option>'
                       for o in f.get("options", []))
        ctl = f'<select {named}>{opts}</select>'
    else:
        width = max(4.0, min(36.0, f.get("width", 200) / 7.5))       # the printed box width, in characters
        maxlen = f' maxlength="{f["maxlen"]}"' if f.get("maxlen") else ""
        if f.get("lines", 1) > 1:
            ctl = (f'<textarea {named} rows="{min(12, f["lines"])}" style="width:{width:.0f}em"{maxlen}>'
                   f'{html.escape(f.get("value") or "")}</textarea>')
        else:
            ctl = (f'<input type="text" {named} value="{html.escape(f.get("value") or "")}"'
                   f' style="width:{width:.0f}em"{maxlen}>')
    return f'<span class="form-field">{ctl}</span>' if inline else f'<div class="form-field">{ctl}</div>'


def _nest_headings(out: list) -> list:
    """Heading levels as checkers (and screen reader users) expect them: the first heading is level 1 and a
    level is never skipped (H1 -> H3). Relative order is kept: a heading under another one stays under it,
    siblings stay siblings. Only the tag's level changes, never its text."""
    stack = []      # (level in the source, level written)

    def repl(m):
        lvl = int(m.group(1))
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        new = min(stack[-1][1] + 1, 6) if stack else 1
        stack.append((lvl, new))
        return f"<h{new}{m.group(2)}</h{new}>"

    # opening and closing tags of one heading are rewritten together; headings never nest in each other
    return [re.sub(r"<h([1-6])(\b[^>]*>.*?)</h\1>", repl, x, flags=re.S) for x in out]


def _meta_tags(doc) -> str:
    """The source's author, subject and keywords, unchanged (WeasyPrint copies them into the PDF's metadata)."""
    m = getattr(doc, "meta", None) or {}
    out = ""
    for name, key in (("author", "author"), ("description", "subject"), ("keywords", "keywords")):
        if m.get(key):
            out += f'<meta name="{name}" content="{html.escape(m[key])}">\n'
    return out


def _intro_caption(t):
    """'Below you will first find an overview of all affected invoices/postings.' ->
    'Overview of all affected invoices/postings' (a sentence that introduces the table makes the best caption)."""
    t = " ".join((t or "").split())
    if not t or len(t) > 200:
        return ""
    last = re.split(r"(?<=[.!?])\s+", t)[-1]
    m = re.search(r"\b(?:find|see|shows?|lists?|summari[sz]es|gives?|provides?|contains?|is|are)\s+(?:an?|the)?\s*"
                  r"((?:overview|summary|list|table|breakdown|schedule|comparison)\b.*?)[.:]?$", last, re.I)
    if m:
        c = m.group(1).strip()
        return c[:1].upper() + c[1:]
    if re.search(r"\b(following|below)\b", last, re.I) and last.endswith(":"):
        return last.rstrip(":")
    return ""


def _sentence(t):
    t = re.sub("<[^>]+>", "", t or "").strip()
    if t and sum(c.isupper() for c in t if c.isalpha()) > 0.8 * max(1, sum(c.isalpha() for c in t)):
        t = t[:1] + t[1:].lower()
        t = re.sub(r"\b(cuny|sps|ai|mrp|lms|ztc|nace|apa|fall|spring|summer)\b",
                   lambda m: m.group(1).upper() if m.group(1).lower() not in ("fall", "spring", "summer")
                   else m.group(1).title(), t, flags=re.I)
    return t


def _cell(row, c, is_html, inline):
    v = row[c] if c < len(row) else ""
    v = v or ""
    return inline(v) if is_html else html.escape(v)


def _tag_inline_formulas():
    """WeasyPrint tags every <span> as a Span. An inline formula (math reading) is a span carrying
    data-formula-alt: tag it as a Formula whose Alt is the spoken text (PDF/UA, Matterhorn 17), keeping the
    printed characters inside it."""
    from weasyprint.pdf import tags
    import pydyf
    if getattr(tags, "_pdfa11y_formulas", False):
        return
    build = tags._build_box_tree

    def build_with_formulas(box, parent, pdf, *rest):
        for el in build(box, parent, pdf, *rest):
            b = getattr(box, "_box", box)
            elem = getattr(b, "element", None)
            alt = elem.get("data-formula-alt") if elem is not None and hasattr(elem, "get") else None
            if alt and el.get("S") == "/Span":
                el["S"] = "/Formula"
                el["Alt"] = pydyf.String(alt)
            yield el
    tags._build_box_tree = build_with_formulas
    tags._pdfa11y_formulas = True


def _svg_as_one_drawing():
    """WeasyPrint draws an SVG picture straight into the page, command by command. A vector equation is
    thousands of commands, and the tag clean-up after it (_fix_tags) reads every one, page by page. Drawn as
    one self-contained drawing (a Form XObject) instead, the page holds a single command for it; it looks
    exactly the same."""
    from weasyprint import images
    if getattr(images.SVGImage, "_pdfa11y_group", False):
        return
    draw = images.SVGImage.draw

    def draw_grouped(self, stream, concrete_width, concrete_height, style):
        group = stream.add_group(0, 0, concrete_width, concrete_height)
        draw(self, group, concrete_width, concrete_height, style)
        stream.draw_x_object(group.id)
    images.SVGImage.draw = draw_grouped
    images.SVGImage._pdfa11y_group = True


# the fingerprint of the original PDF, kept in the copy's document details: an upload of the tool's own copy is
# recognized and sent back to the document it was made from (webapp/jobs.own_copy_of)
SOURCE_KEY = "/PDFA11ySource"


def stamped_source(data: bytes) -> tuple[str, bool]:
    """(the original's fingerprint stamped in a PDF this tool made, or "";
    whether the PDF could be the tool's own: WeasyPrint, the tool's PDF maker, named as its producer)."""
    import io
    import pikepdf
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            v = str(pdf.docinfo.get(SOURCE_KEY, ""))
            ours = str(pdf.docinfo.get("/Producer", "")).startswith("WeasyPrint")
    except Exception:
        return "", False
    return (v, True) if re.fullmatch(r"[0-9a-f]{64}", v) else ("", ours)


def render_pdf(html_str: str, out_path: str, title: str, source_fp: str = "", reading: dict | None = None):
    import weasyprint
    if "data-formula-alt" in html_str:
        _tag_inline_formulas()
    if "image/svg+xml" in html_str:
        _svg_as_one_drawing()
    # a fillable form's boxes stay fillable: WeasyPrint makes each <input> a PDF form field, named by its title
    forms = bool(re.search(r"<(input|select|textarea)\b", html_str))
    doc = weasyprint.HTML(string=html_str).render(pdf_variant="pdf/ua-1", pdf_forms=forms)
    wide = _overflowing_tables(doc)
    if wide:
        # a table too wide for a portrait page would run off its right edge: print it on a landscape page
        html_str = _mark_wide_tables(html_str, wide)
        doc = weasyprint.HTML(string=html_str).render(pdf_variant="pdf/ua-1", pdf_forms=forms)
    doc.write_pdf(out_path, pdf_variant="pdf/ua-1", pdf_forms=forms)
    _fix_tags(out_path, source_fp, reading)


def _overflowing_tables(doc) -> set:
    """Indexes (in document order) of the tables whose laid-out width runs past a page's right margin."""
    seen, out = [], set()
    for page in doc.pages:
        pb = page._page_box
        right = pb.margin_width() - pb.margin_right + 1
        stack = [pb]
        while stack:
            b = stack.pop()
            el = getattr(b, "element", None)
            if type(b).__name__ == "TableBox" and el is not None:
                if el not in seen:
                    seen.append(el)
                if b.position_x + b.margin_width() > right:
                    out.add(seen.index(el))
            stack.extend(reversed(getattr(b, "children", []) or []))
    return out


def _mark_wide_tables(html_str: str, wide: set) -> str:
    """Adds "wide" to the wrapper of each listed table (every document table sits in one wrapper, in order)."""
    n = -1

    def sub(m):
        nonlocal n
        n += 1
        return f'<div class="table-wrap{m.group(1)} wide"' if n in wide and "wide" not in m.group(1) else m.group(0)
    return re.sub(r'<div class="table-wrap([^"]*)"', sub, html_str)


# table cells stay even when empty: removing one would shift the cells after it into the wrong column
_KEEP_EMPTY = {"/TD", "/TH", "/TR"}


# content-stream operators that put something on the page
_PAINT = {"Tj", "TJ", "'", '"', "Do", "sh", "f", "F", "f*", "B", "B*", "b", "b*", "S", "s", "BI", "INLINE IMAGE"}


def _drop_empty_marked_content(pdf, apply=True):
    """WeasyPrint opens a tagged span for runs of spaces (between italic words, at line ends) and draws
    nothing in it (BT ET). Checkers such as YuJa Panorama count each tag that points only at such a span as
    "The tag is empty". The span markers are taken out of the page and the tags stop pointing at them.
    Returns {(page objgen, mcid)} of what was dropped (apply=False: only finds them, for the final check)."""
    import pikepdf
    dropped = set()
    for page in pdf.pages:
        ops = list(pikepdf.parse_content_stream(page))
        stack = []          # [index of BDC/BMC, mcid or None, painted?]
        drop = set()
        for n, (operands, op) in enumerate(ops):
            o = str(op)
            if o in ("BDC", "BMC"):
                mcid = None
                if o == "BDC" and len(operands) > 1 and isinstance(operands[1], pikepdf.Dictionary) \
                        and "/MCID" in operands[1]:
                    mcid = int(operands[1].MCID)
                stack.append([n, mcid, False])
            elif o == "EMC" and stack:
                start, mcid, painted = stack.pop()
                if mcid is not None and not painted:
                    drop.update((start, n))
                    dropped.add((page.objgen, mcid))
                if painted and stack:
                    stack[-1][2] = True
            elif o in _PAINT:
                if stack:
                    stack[-1][2] = True
        if drop and apply:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(
                [x for n, x in enumerate(ops) if n not in drop]))
    if dropped and apply:
        pt = pdf.Root.StructTreeRoot.get("/ParentTree")
        by_page = {}
        for page in pdf.pages:
            if "/StructParents" in page:
                by_page[page.objgen] = int(page.StructParents)
        if pt is not None:
            tree = pikepdf.NumberTree(pt)
            for og, mcid in dropped:
                sp = by_page.get(og)
                if sp is not None and sp in tree:
                    arr = tree[sp]
                    if isinstance(arr, pikepdf.Array) and mcid < len(arr):
                        arr[mcid] = None
    return dropped


def _fix_tags(path, source_fp="", reading=None):
    """Tidy WeasyPrint's tag tree:
    - PDF/UA: equations belong in <Formula> elements (with Alt), not <Figure>.
    - Empty tags go: WeasyPrint leaves tags with no content where an inline element (an <em> word, a <sup>)
      breaks across lines, and tags that point only at spaces it never draws. Checkers such as YuJa Panorama
      report each one ("The tag is empty and contains no content"), and a screen reader may announce an
      empty group. Nothing on the page refers to them."""
    import pikepdf
    pdf = pikepdf.open(path, allow_overwriting_input=True)
    if source_fp:
        pdf.docinfo[SOURCE_KEY] = source_fp      # saved with the tidied tags below (one save)
    if reading:
        from .carried import write
        write(pdf, reading)                      # what a later upload of this copy reuses (carried.py)
    root = pdf.Root.get("/StructTreeRoot")
    if root is None:
        if source_fp or reading:
            pdf.save(path)
        pdf.close()
        return
    empty_mc = _drop_empty_marked_content(pdf)
    changed = len(empty_mc) + bool(source_fp) + bool(reading)
    seen = set()

    def has_content(e, pg=None):
        """Visit e (a struct element); drop its empty children; True if anything is left in it."""
        nonlocal changed
        try:
            if e.objgen in seen:
                return True
            seen.add(e.objgen)
        except Exception:
            pass
        pg = e.get("/Pg", pg)
        if str(e.get("/S", "")) == "/Figure" and str(e.get("/Alt", "")).startswith("Equation "):
            e.S = pikepdf.Name("/Formula")
            changed += 1
        if "/K" not in e:
            return False
        k = e.K
        kids = list(k) if isinstance(k, pikepdf.Array) else [k]
        keep = []
        for x in kids:
            if isinstance(x, pikepdf.Dictionary) and "/S" in x and str(x.get("/Type", "/StructElem")) == "/StructElem":
                if has_content(x, pg) or str(x.S) in _KEEP_EMPTY or "/Alt" in x or "/ActualText" in x:
                    keep.append(x)
                else:
                    changed += 1
            elif isinstance(x, int):
                if pg is None or (pg.objgen, int(x)) not in empty_mc:
                    keep.append(x)
            elif isinstance(x, pikepdf.Dictionary) and str(x.get("/Type", "")) == "/MCR":
                mpg = x.get("/Pg", pg)
                if mpg is None or (mpg.objgen, int(x.MCID)) not in empty_mc:
                    keep.append(x)
            else:
                keep.append(x)          # OBJR (a link annotation): real content
        if len(keep) != len(kids):
            if not keep:
                del e["/K"]
            elif isinstance(k, pikepdf.Array):
                e.K = pikepdf.Array(keep)
            else:
                e.K = keep[0]
        return bool(keep)

    has_content(root)
    if "/K" not in root:                             # nothing tagged at all (a document with no text or pictures)
        if changed:
            pdf.save(path)
        pdf.close()
        return
    changed += _merge_line_spans(pdf)
    changed += _unwrap_single_child_groups(pdf)
    changed += _heading_text_in_heading_tag(pdf)
    changed += _link_text_in_link_tag(pdf)
    changed += _loose_spans_in_paragraphs(pdf)
    changed += _block_placement(pdf)
    changed += _table_header_links(pdf)
    changed += _renumber_mcids_in_tag_order(pdf)
    if changed:
        pdf.save(path)
    pdf.close()


def _kids(e) -> list:
    import pikepdf
    if not isinstance(e, pikepdf.Dictionary) or "/K" not in e:
        return []
    return list(e.K) if isinstance(e.K, pikepdf.Array) else [e.K]


def _is_elem(x) -> bool:
    import pikepdf
    return isinstance(x, pikepdf.Dictionary) and "/S" in x \
        and str(x.get("/Type", "/StructElem")) == "/StructElem"


def _walk_elems(pdf):
    """Every structure element once, parents before children."""
    seen = set()
    stack = list(reversed(_kids(pdf.Root.StructTreeRoot)))
    while stack:
        e = stack.pop()
        if not _is_elem(e):
            continue
        try:
            if e.objgen in seen:
                continue
            seen.add(e.objgen)
        except Exception:
            pass
        yield e
        stack.extend(reversed(_kids(e)))


# grouping tags that should hold paragraphs and other blocks, not bare text
_GROUPS = {"/Caption", "/Div", "/NonStruct", "/Part", "/Sect", "/Art", "/Document", "/BlockQuote"}


# tags that hold a line of text: a NonStruct or Div inside one is part of the sentence (an <em> or <sub> in
# inline math), not a block, and its spans stay as they are
_TEXT_HOLDERS = {"/P", "/Span", "/Link", "/Lbl", "/LBody", "/TD", "/TH", "/Quote", "/Code", "/Reference",
                 "/BibEntry", "/Note", "/Formula", "/Figure", "/H", "/H1", "/H2", "/H3", "/H4", "/H5", "/H6"}


def _inside_text(e) -> bool:
    """True if e sits (at any depth) inside a tag that holds a line of text."""
    p, n = e.get("/P"), 0
    while _is_elem(p) and n < 100:
        if str(p.S) in _TEXT_HOLDERS:
            return True
        p, n = p.get("/P"), n + 1
    return False


def _loose_spans_in_paragraphs(pdf) -> int:
    """WeasyPrint leaves some text as a bare <Span> straight inside a grouping tag: figure caption lines
    (inside Caption), the "Image description" label (inside the NonStruct of <details>), and equation numbers
    (inside the Div next to a Formula). A Span is inline text that belongs in a paragraph, and PAC (axes4)
    warns "Possibly inappropriate use of a Span structure element" for each one. Each run of such spans is
    put inside one new P tag. A NonStruct inside a line of text (the <em> and <sub> of inline math in a P) is
    part of that sentence and is left alone: wrapping it would put a paragraph inside a paragraph. Text,
    reading order, and marked content are unchanged. Returns spans moved."""
    import pikepdf
    moved = 0
    for e in list(_walk_elems(pdf)):
        if str(e.S) not in _GROUPS or _inside_text(e):
            continue
        kids = _kids(e)
        if not any(_is_elem(x) and str(x.S) == "/Span" for x in kids):
            continue
        out, run = [], []

        def flush():
            nonlocal moved
            if not run:
                return
            p = pdf.make_indirect(pikepdf.Dictionary(
                Type=pikepdf.Name("/StructElem"), S=pikepdf.Name("/P"), P=e, K=pikepdf.Array(run)))
            pg = run[0].get("/Pg", None)
            if pg is not None:
                p.Pg = pg
            for s in run:
                s.P = p
            moved += len(run)
            out.append(p)
            run.clear()

        for x in kids:
            if _is_elem(x) and str(x.S) == "/Span":
                run.append(x)
            else:
                flush()
                out.append(x)
        flush()
        e.K = pikepdf.Array(out) if len(out) > 1 else out[0]
    return moved


# tags a picture or equation can sit inside as part of a line of text
_INLINE_PARENTS = {"/P", "/Span", "/Link", "/Lbl", "/Quote", "/Code", "/Reference", "/BibEntry", "/Note",
                   "/H", "/H1", "/H2", "/H3", "/H4", "/H5", "/H6"}


def _block_placement(pdf) -> int:
    """PDF treats Figure and Formula as inline unless told otherwise. A picture or display equation on its
    own line needs the layout attribute Placement /Block, or PAC (axes4) warns "Possibly inappropriate use of
    a Figure (Formula) structure element". WeasyPrint writes only the bounding box. Returns tags changed."""
    import pikepdf
    n = 0
    for e in _walk_elems(pdf):
        if str(e.S) not in ("/Figure", "/Formula"):
            continue
        parent = e.get("/P")
        if _is_elem(parent) and str(parent.S) in _INLINE_PARENTS:
            continue
        a = e.get("/A")
        dicts = [x for x in (list(a) if isinstance(a, pikepdf.Array) else [a])
                 if isinstance(x, pikepdf.Dictionary)] if a is not None else []
        layout = next((d for d in dicts if str(d.get("/O", "")) == "/Layout"), None)
        if layout is None:
            layout = pikepdf.Dictionary(O=pikepdf.Name("/Layout"))
            if a is None:
                e.A = layout
            elif isinstance(a, pikepdf.Array):
                a.append(layout)
            else:
                e.A = pikepdf.Array([a, layout])
        if str(layout.get("/Placement", "")) != "/Block":
            layout.Placement = pikepdf.Name("/Block")
            n += 1
    return n


def _table_attr(cell):
    """The cell's /Table attribute dictionary (created if missing)."""
    import pikepdf
    a = cell.get("/A")
    for x in (list(a) if isinstance(a, pikepdf.Array) else [a]) if a is not None else []:
        if isinstance(x, pikepdf.Dictionary) and str(x.get("/O", "")) == "/Table":
            return x
    t = pikepdf.Dictionary(O=pikepdf.Name("/Table"))
    if a is None:
        cell.A = t
    elif isinstance(a, pikepdf.Array):
        a.append(t)
    else:
        cell.A = pikepdf.Array([a, t])
    return t


def _table_header_links(pdf) -> int:
    """Tell every table cell which header cells describe it (Headers, by ID) and every header which way it
    reads (Scope). WeasyPrint gets this wrong in ways PAC (axes4) reports as "Table header cell has no
    associated subcells", and that screen readers feel:
    - it links only data cells (TD) to headers, so a header above a column of row labels (TH), such as a
      corner "Sample" header, describes nothing;
    - a header spanning several columns is linked only to the first of them;
    - it writes header IDs without the ID tree that lets a reader find them, and no Scope at all.
    Header cells in THead read down (Column); TH cells in the body read across (Row). Each cell lists the
    column headers above it in all its columns, then the row headers to its left. Returns cells changed."""
    import pikepdf
    tables = [e for e in _walk_elems(pdf) if str(e.S) == "/Table"]
    if not tables:
        return 0
    root = pdf.Root.StructTreeRoot
    ids = {}            # ID string -> element, for the ID tree
    if "/IDTree" in root:
        for k, v in pikepdf.NameTree(root.IDTree).items():
            ids[str(k)] = v
    n = 0
    for ti, table in enumerate(tables, 1):
        rows = []       # (TR, in_thead)
        for x in _kids(table):
            if not _is_elem(x):
                continue
            s = str(x.S)
            if s == "/TR":
                rows.append((x, False))
            elif s in ("/THead", "/TBody", "/TFoot"):
                rows += [(r, s == "/THead") for r in _kids(x) if _is_elem(r) and str(r.S) == "/TR"]
        # place cells on a grid, honoring RowSpan and ColSpan
        taken = set()
        cells = []      # (cell, row, col, rowspan, colspan, scope)
        for ri, (tr, in_head) in enumerate(rows):
            col = 0
            for c in _kids(tr):
                if not (_is_elem(c) and str(c.S) in ("/TH", "/TD")):
                    continue
                while (ri, col) in taken:
                    col += 1
                t = _table_attr(c)
                rs, cs = int(t.get("/RowSpan", 1)), int(t.get("/ColSpan", 1))
                for dr in range(rs):
                    for dc in range(cs):
                        taken.add((ri + dr, col + dc))
                scope = None
                if str(c.S) == "/TH":
                    scope = "/Column" if in_head else "/Row"
                cells.append((c, ri, col, rs, cs, scope))
                col += cs
        # IDs for every header
        for c, ri, ci, rs, cs, scope in cells:
            if scope is None:
                continue
            cid = str(c.get("/ID", "")) or f"t{ti}-r{ri}-c{ci}"
            while cid in ids and ids[cid].objgen != c.objgen:
                cid += "x"
            c.ID = pikepdf.String(cid)
            ids[cid] = c
        for c, ri, ci, rs, cs, scope in cells:
            heads = []
            for h, hr, hc, hrs, hcs, hscope in cells:
                if h is c or hscope is None:
                    continue
                cols_overlap = hc < ci + cs and ci < hc + hcs
                rows_overlap = hr < ri + rs and ri < hr + hrs
                if hscope == "/Column" and cols_overlap and hr + hrs <= ri:
                    heads.append((0, hr, hc, h))          # column headers above, top first
                elif hscope == "/Row" and rows_overlap and hc + hcs <= ci and scope != "/Column":
                    heads.append((1, hc, hr, h))          # row headers to the left
            t = _table_attr(c)
            new = pikepdf.Array([pikepdf.String(str(h.ID)) for *_, h in sorted(heads, key=lambda x: x[:3])])
            old = [str(x) for x in t.get("/Headers", [])]
            if scope is not None:
                t.Scope = pikepdf.Name(scope)
            if [str(x) for x in new] != old or scope is not None:
                if len(new):
                    t.Headers = new
                elif "/Headers" in t:
                    del t["/Headers"]
                n += 1
    if ids:
        root.IDTree = pikepdf.NameTree.new(pdf).obj
        tree = pikepdf.NameTree(root.IDTree)
        for k in sorted(ids):
            tree[k] = ids[k]
    return n


_PLAIN_SPAN_KEYS = {"/K", "/S", "/Type", "/P", "/Pg"}
_WRAPPERS = {"/NonStruct", "/Span", "/Div"}


def tag_order_mcids(pdf) -> dict:
    """{page objgen: [mcid, ...]} in the order the tags read them (the structure tree, depth first)."""
    import pikepdf
    out = {}
    seen = set()

    def walk(e, pg):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x, pg)
            return
        if isinstance(e, int):
            if pg is not None:
                out.setdefault(pg.objgen, []).append(int(e))
            return
        if not isinstance(e, pikepdf.Dictionary):
            return
        if "/S" not in e:
            if str(e.get("/Type", "")) == "/MCR":
                mpg = e.get("/Pg", pg)
                if mpg is not None:
                    out.setdefault(mpg.objgen, []).append(int(e.MCID))
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        if "/K" in e:
            walk(e.K, e.get("/Pg", pg))

    walk(pdf.Root.StructTreeRoot.K, None)
    return out


def _renumber_mcids_in_tag_order(pdf) -> int:
    """WeasyPrint numbers a page's marked content in drawing order, and it draws pictures after the text, so a
    picture read first has the highest number on its page. YuJa Panorama reports a page whose numbers don't
    go up in tag order as "Check reading order". Each page's marked content is renumbered to follow the tags:
    the page content, the tags and the ParentTree change together. Nothing moves on the page.
    Returns how many pages were renumbered."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    order = tag_order_mcids(pdf)
    tree = pikepdf.NumberTree(root.ParentTree) if "/ParentTree" in root else None
    pages_done = 0
    news = {}                            # page -> {old MCID: new}: the tags are updated in one pass at the end
    for page in pdf.pages:
        seq = order.get(page.objgen, [])
        if seq == sorted(seq) or len(set(seq)) != len(seq):
            continue                     # already in order (or an MCID used twice: leave it alone)
        new = {old: i for i, old in enumerate(seq)}
        ops = list(pikepdf.parse_content_stream(page))
        used = set()
        for operands, op in ops:
            if str(op) == "BDC" and len(operands) > 1 and isinstance(operands[1], pikepdf.Dictionary) \
                    and "/MCID" in operands[1]:
                used.add(int(operands[1].MCID))
        extra = sorted(used - set(new))      # marked content no tag points at keeps a number after the rest
        for m in extra:
            new[m] = len(new)
        for operands, op in ops:
            if str(op) == "BDC" and len(operands) > 1 and isinstance(operands[1], pikepdf.Dictionary) \
                    and "/MCID" in operands[1]:
                operands[1].MCID = new[int(operands[1].MCID)]
        page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(ops))
        news[page.objgen] = new
        if tree is not None and "/StructParents" in page and int(page.StructParents) in tree:
            sp = int(page.StructParents)
            arr = tree[sp]
            if isinstance(arr, pikepdf.Array):
                fresh = [None] * len(new)
                for old, nw in new.items():
                    if old < len(arr):
                        fresh[nw] = arr[old]
                tree[sp] = pdf.make_indirect(pikepdf.Array(fresh)) if arr.is_indirect else pikepdf.Array(fresh)
        pages_done += 1
    if news:
        _renumber_tags_all(pdf, news)
    return pages_done


def _renumber_tags(pdf, page, new):
    """Point the tags of one page at their marked content's new numbers."""
    _renumber_tags_all(pdf, {page.objgen: new})


def _renumber_tags_all(pdf, news):
    """Point the tags at their marked content's new numbers, for every renumbered page in one walk of the tag
    tree. news: {page objgen: {old MCID: new MCID}}."""
    import pikepdf
    seen = set()

    def walk(e, pg):
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        pg = e.get("/Pg", pg)
        if "/K" not in e:
            return
        k = e.K
        kids = list(k) if isinstance(k, pikepdf.Array) else [k]
        out = []
        new = news.get(pg.objgen) if pg is not None else None
        for x in kids:
            if isinstance(x, int) and new is not None:
                out.append(new.get(int(x), int(x)))
            elif isinstance(x, pikepdf.Dictionary) and "/S" not in x and str(x.get("/Type", "")) == "/MCR":
                mpg = x.get("/Pg", pg)
                mnew = news.get(mpg.objgen) if mpg is not None else None
                if mnew is not None:
                    x.MCID = mnew.get(int(x.MCID), int(x.MCID))
                out.append(x)
            else:
                walk(x, pg)
                out.append(x)
        e.K = pikepdf.Array(out) if isinstance(k, pikepdf.Array) else out[0]

    root = pdf.Root.StructTreeRoot
    for x in (list(root.K) if isinstance(root.K, pikepdf.Array) else [root.K]):
        walk(x, None)


_HEADINGS = {"/H1", "/H2", "/H3", "/H4", "/H5", "/H6"}


def _heading_text_in_heading_tag(pdf) -> int:
    """WeasyPrint puts a heading's text in a <Span> inside the <H1>..<H6> tag. YuJa Panorama reports a heading
    whose only content is such a span holding one piece of text as "The tag is empty and contains no content"
    (it matched every Panorama report we have). The heading's text goes directly into the heading tag, as
    Word and Acrobat tag headings: the plain spans (no attributes of their own) are taken out and their
    marked content is the heading's own. Nothing on the page changes. Returns how many headings changed."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    sp_of = {p.objgen: int(p.StructParents) for p in pdf.pages if "/StructParents" in p}
    tree = pikepdf.NumberTree(root.ParentTree) if "/ParentTree" in root else None
    n = 0
    seen = set()

    def plain_span(x):
        return (isinstance(x, pikepdf.Dictionary) and str(x.get("/S", "")) == "/Span"
                and set(x.keys()) <= _PLAIN_SPAN_KEYS and "/K" in x
                and all(isinstance(m, int) for m in (x.K if isinstance(x.K, pikepdf.Array) else [x.K])))

    def visit(e, pg):
        nonlocal n
        if isinstance(e, pikepdf.Array):
            for x in e:
                visit(x, pg)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        pg = e.get("/Pg", pg)
        if "/K" not in e:
            return
        kids = list(e.K) if isinstance(e.K, pikepdf.Array) else [e.K]
        if str(e.S) in _HEADINGS and kids and all(plain_span(x) for x in kids):
            pages = {x.get("/Pg", pg).objgen for x in kids if x.get("/Pg", pg) is not None}
            if len(pages) == 1:                      # MCIDs without an MCR need one page per tag
                spg = kids[0].get("/Pg", pg)
                mcids = [int(m) for x in kids for m in (x.K if isinstance(x.K, pikepdf.Array) else [x.K])]
                e.K = pikepdf.Array(mcids)
                if "/Pg" not in e or e.Pg.objgen != spg.objgen:
                    e.Pg = spg
                sp = sp_of.get(spg.objgen)
                if tree is not None and sp is not None and sp in tree:
                    arr = tree[sp]
                    for m in mcids:
                        if m < len(arr):
                            arr[m] = e
                n += 1
            return
        for x in kids:
            visit(x, pg)

    visit(root.K, None)
    return n


def _link_text_in_link_tag(pdf) -> int:
    """A raised or lowered piece of text inside a link (<sub>/<sup>, e.g. "UO₂²⁺" in a reference) gets its own
    Span (or NonStruct) tag nested inside the Link tag. YuJa Panorama reports such a link as "Check reading order"
    (confirmed with test copies of the journal article: the link passed once its text sat directly in the Link
    tag). The nested plain tags are taken out: their marked content and link annotations become the Link's own.
    Nothing on the page changes. Returns how many links changed."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    if "/ParentTree" not in root:
        return 0
    sp_of = {p.objgen: int(p.StructParents) for p in pdf.pages if "/StructParents" in p}
    tree = pikepdf.NumberTree(root.ParentTree)
    links, seen = [], set()

    def walk(e):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        if str(e.S) == "/Link":
            links.append(e)
        if "/K" in e:
            walk(e.K)

    walk(root.K)

    def plain(x):
        return (isinstance(x, pikepdf.Dictionary) and str(x.get("/S", "")) in ("/Span", "/NonStruct")
                and set(x.keys()) <= _PLAIN_SPAN_KEYS)

    def kids_of(x):
        if "/K" not in x:
            return []
        return list(x.K) if isinstance(x.K, pikepdf.Array) else [x.K]

    n = 0
    for L in links:
        kids = kids_of(L)
        if not any(plain(k) for k in kids):
            continue
        pg = L.get("/Pg")
        flat, ok = [], True

        def add(x, xpg):
            nonlocal pg, ok
            if isinstance(x, int):
                if pg is None:
                    pg = xpg
                if xpg is None or pg is None or xpg.objgen != pg.objgen:
                    ok = False                      # content from another page: leave this link alone
                flat.append(x)
            elif plain(x):
                for k in kids_of(x):
                    add(k, x.get("/Pg", xpg))
            elif isinstance(x, pikepdf.Dictionary) and "/S" in x:
                ok = False                          # a real tag inside the link (e.g. a Figure): leave it
            else:
                flat.append(x)                      # link annotation reference (OBJR) or MCR

        for k in kids:
            add(k, L.get("/Pg"))
        if not ok or pg is None or pg.objgen not in sp_of:
            continue
        arr = tree[sp_of[pg.objgen]]
        for x in flat:
            if isinstance(x, int):
                arr[int(x)] = L
            elif isinstance(x, pikepdf.Dictionary) and str(x.get("/Type", "")) == "/OBJR" and "/StructParent" in x.Obj:
                tree[int(x.Obj.StructParent)] = L
        L.Pg = pg
        L.K = pikepdf.Array(flat)
        n += 1
    return n


def _unwrap_single_child_groups(pdf) -> int:
    """WeasyPrint wraps each picture (<img> in a <figure>) and equation in one or two grouping tags
    (NonStruct, Span) that hold nothing but the Figure or Formula. A grouping tag with no text of its own
    reads as empty to checkers such as YuJa Panorama ("The tag is empty and contains no content"). Such a
    wrapper (no attributes, exactly one child tag, no content of its own) is replaced by its child."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    n = 0
    seen = set()

    def unwrap(x):
        nonlocal n
        while (isinstance(x, pikepdf.Dictionary) and str(x.get("/S", "")) in _WRAPPERS
               and set(x.keys()) <= _PLAIN_SPAN_KEYS and "/K" in x):
            k = x.K
            kids = list(k) if isinstance(k, pikepdf.Array) else [k]
            if len(kids) != 1 or not (isinstance(kids[0], pikepdf.Dictionary) and "/S" in kids[0]):
                break
            child = kids[0]
            if "/P" in x:
                child.P = x.P
            if "/Pg" not in child and "/Pg" in x:
                child.Pg = x.Pg
            x = child
            n += 1
        return x

    def visit(e):
        if not isinstance(e, pikepdf.Dictionary) or "/K" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        k = e.K
        if isinstance(k, pikepdf.Array):
            new = [unwrap(x) for x in k]
            for i, x in enumerate(new):
                if x is not k[i]:
                    if isinstance(x, pikepdf.Dictionary) and "/S" in x:
                        x.P = e
            e.K = pikepdf.Array(new)
            for x in new:
                visit(x)
        elif isinstance(k, pikepdf.Dictionary):
            x = unwrap(k)
            if "/S" in x and x.objgen != k.objgen:
                x.P = e
                e.K = x
            visit(x)

    visit(root)
    return n


def _merge_line_spans(pdf) -> int:
    """WeasyPrint tags each line of text as its own <Span>. When text in a table cell wraps, the next cell's
    first line sits higher on the page than this cell's last line, and checkers that compare tags by position
    (YuJa Panorama: "Check reading order") take that for text read out of order. Plain line spans next to each
    other in one element (no language, alt or other attribute of their own, same page) become one span, so a
    paragraph or cell is one piece of text covering all its lines. Reading order and words are unchanged.
    Returns how many spans were merged."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    sp_of = {p.objgen: int(p.StructParents) for p in pdf.pages if "/StructParents" in p}
    tree = pikepdf.NumberTree(root.ParentTree) if "/ParentTree" in root else None
    merged = 0
    seen = set()

    def plain(x):
        return (isinstance(x, pikepdf.Dictionary) and str(x.get("/S", "")) == "/Span"
                and set(x.keys()) <= _PLAIN_SPAN_KEYS and "/K" in x
                and all(isinstance(m, int) for m in (x.K if isinstance(x.K, pikepdf.Array) else [x.K])))

    def mcids(x):
        return list(x.K) if isinstance(x.K, pikepdf.Array) else [x.K]

    def visit(e, pg=None):
        nonlocal merged
        if isinstance(e, pikepdf.Array):
            for x in e:
                visit(x, pg)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        pg = e.get("/Pg", pg)
        if isinstance(e.get("/K"), pikepdf.Array):
            out, first = [], None
            for x in e.K:
                xpg = x.get("/Pg", pg) if isinstance(x, pikepdf.Dictionary) else None
                if plain(x) and first is not None and xpg is not None \
                        and first.get("/Pg", pg) is not None and first.get("/Pg", pg).objgen == xpg.objgen:
                    ms = mcids(x)
                    first.K = pikepdf.Array(mcids(first) + ms)
                    sp = sp_of.get(xpg.objgen)
                    if tree is not None and sp is not None and sp in tree:
                        arr = tree[sp]
                        for m in ms:
                            if m < len(arr):
                                arr[m] = first
                    merged += 1
                    continue
                first = x if plain(x) else None
                out.append(x)
            if len(out) != len(e.K):
                e.K = pikepdf.Array(out) if len(out) > 1 else out[0]
        if "/K" in e:
            visit(e.K, pg)

    visit(root.K)
    return merged + _join_line_marks(pdf)


def _join_line_marks(pdf) -> int:
    """Within one tag, a line's marked content that ends just where the next line's begins (EMC then BDC)
    becomes one piece of marked content. YuJa Panorama compares the positions of marked content one by one
    ("Check reading order"), so a wrapped table cell now counts as one block and the next cell, which starts
    at the top of the row, is no longer "above" the text read before it. Nothing on the page changes."""
    import pikepdf
    root = pdf.Root.StructTreeRoot
    sp_of = {p.objgen: int(p.StructParents) for p in pdf.pages if "/StructParents" in p}
    tree = pikepdf.NumberTree(root.ParentTree) if "/ParentTree" in root else None
    holders = {}        # page objgen -> [(tag, [mcids])] for tags holding only MCIDs, two or more, on one page
    seen = set()

    def walk(e, pg):
        if isinstance(e, pikepdf.Array):
            for x in e:
                walk(x, pg)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        pg = e.get("/Pg", pg)
        if "/K" not in e:
            return
        kids = list(e.K) if isinstance(e.K, pikepdf.Array) else [e.K]
        if pg is not None and len(kids) > 1 and all(isinstance(x, int) for x in kids):
            holders.setdefault(pg.objgen, []).append((e, [int(x) for x in kids]))
        for x in kids:
            walk(x, pg)

    walk(root.K, None)
    joined = 0
    for page in pdf.pages:
        hs = holders.get(page.objgen)
        if not hs:
            continue
        ops = list(pikepdf.parse_content_stream(page))
        where, closes, stack = {}, {}, []
        for n, (operands, op) in enumerate(ops):
            o = str(op)
            if o in ("BDC", "BMC"):
                mcid = None
                if o == "BDC" and len(operands) > 1 and isinstance(operands[1], pikepdf.Dictionary) \
                        and "/MCID" in operands[1]:
                    mcid = int(operands[1].MCID)
                    where[mcid] = n
                stack.append(mcid)
            elif o == "EMC" and stack:
                closes[n] = stack.pop()          # which MCID this EMC ends
        drop, gone = set(), set()
        for tag, ms in hs:
            keep = [ms[0]]
            for prev, m in zip(ms, ms[1:]):
                b = where.get(m)
                if b and closes.get(b - 1) == prev:
                    drop.update((b - 1, b))      # "EMC BDC" between two lines of one tag
                    gone.add(m)
                    joined += 1
                else:
                    keep.append(m)
            if len(keep) != len(ms):
                tag.K = pikepdf.Array(keep)
        if drop:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(
                [x for n, x in enumerate(ops) if n not in drop]))
            sp = sp_of.get(page.objgen)
            if tree is not None and sp is not None and sp in tree:
                arr = tree[sp]
                for m in gone:
                    if m < len(arr):
                        arr[m] = None
    return joined
