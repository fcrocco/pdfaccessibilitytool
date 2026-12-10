"""Render the document model to accessible HTML and to a tagged PDF/UA-1 (via WeasyPrint)."""
from __future__ import annotations
import base64
import copy
import html
import re
from datetime import date

from .model import Document

CSS = """
:root { --ink:#1b1b1b; --muted:#4a4a4a; --accent:#0b5cad; --rule:#c9c9c9; --tint:#f3f6fa; --mark:#fff3a3; }
* { box-sizing: border-box; }
html { font-size: 100%; }
body { margin: 0; color: var(--ink); background: #fff; font-family: "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
       line-height: 1.55; }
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
nav.contents ol { margin: 0 0 .4rem; columns: 2 16rem; }
nav.parts { border: 1px solid var(--rule); padding: .5rem 1rem; margin: 0 0 1.2rem; font-size: .95rem; }
nav.parts ol { margin: .2rem 0; }
ol.refs { list-style: none; padding-left: 0; font-size: .95rem; }
ul.notes { list-style: none; padding-left: 0; font-size: .95rem; }
.equation { display: flex; align-items: center; gap: 1rem; margin: 1rem 0 1.2rem; overflow-x: auto; }
.equation math { flex: 1; font-size: 1.15em; }
.equation .eq-img { max-width: 100%; height: auto; max-height: 4.2rem; }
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
  caption { break-after: avoid; }
  @page { size: letter; margin: 0.8in 0.8in 0.9in; }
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
    return "data:image/png;base64," + base64.b64encode(png).decode()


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
    return re.sub(r'(^|.{0,80}?)<a href="([^"]+)">(.*?)</a>', describe, h, flags=re.S)


def _numericish(t):
    t = re.sub("<[^>]+>", "", t or "").strip()
    return bool(t) and re.fullmatch(r"[\d.,\u2013\u2212\-+\u00d7%()\s]+", t) is not None


def render_html(doc: Document, alt_map: dict, icons: dict, for_pdf: bool = False, toc: bool = True,
                part_nav: str = "") -> str:
    """alt_map: image/icon key -> {"alt": str, "decorative": bool}"""
    out = []
    ids = {}
    heading_ids = []
    for b in doc.blocks:
        if b.kind == "heading":
            base = _slug(re.sub("<[^>]+>", "", b.text))
            n = ids.get(base, 0); ids[base] = n + 1
            b.anchor = base if n == 0 else f"{base}-{n}"
            heading_ids.append((re.sub("<[^>]+>", "", b.text).strip().lower(), b.anchor))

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
        return re.sub(r"\s+", " ", h).strip()

    last_heading = ""
    last_para = ""
    fig_n = [0]
    for b in doc.blocks:
        k = b.kind
        if k == "heading":
            last_heading = re.sub("<[^>]+>", "", b.text).strip()
            last_para = ""
            lvl = max(1, min(6, b.level))
            body = inline(b.html) if b.html else html.escape(b.text)
            body = re.sub(r"</?strong>", "", body).strip()
            if getattr(b, "continued", False):
                body = re.sub(r"\s*\(continued\)$", "", body) + '<span data-a11y="added"> (continued)</span>'
            added = ' data-a11y="added"' if getattr(b, "added", False) or getattr(b, "continued", False) else ""
            out.append(f'<h{lvl} id="{b.anchor}"{added}>{body}</h{lvl}>')
        elif k == "para":
            ptxt = inline(b.html) if b.html else html.escape(b.text)
            ptxt = re.sub(r"\[\^(\w{1,3})\]", r"<sup>\1</sup>", ptxt)        # note references from a fixes file
            if getattr(b, "label", None):
                ptxt = f'<span class="label" data-a11y="added">{html.escape(b.label)}:</span> ' + ptxt
            cls = ' class="attribution"' if getattr(b, "attribution", False) else ""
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
            for it in b.items:
                it = html.escape(it) if doc.source_kind == "scanned" else inline(it)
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
            out.append(f"<{tag}{cls}>" + "".join(items) + f"</{tag}>")
        elif k == "dl":
            parts = []
            for term, vals in b.items:
                parts.append(f"<dt>{html.escape(term)}</dt>" + "".join(f"<dd>{inline(v)}</dd>" for v in vals))
            out.append('<dl class="meta">' + "".join(parts) + "</dl>")
        elif k == "toc":
            lis = []
            for it in b.items:
                label = re.sub(r"\s+– page \d+$", "", it).strip()
                target = next((a for t, a in heading_ids if t.startswith(label.lower()[:30])), None)
                # page numbers mean nothing in a reflowed page; the entry becomes a link (original kept for the check)
                orig_t = re.sub(r"\s+– page (\d+)$", r" \1", it)
                orig = f' data-a11y-original="{html.escape(orig_t)}"' if label != orig_t else ""
                lis.append(f'<li><a href="#{target}"{orig}>{html.escape(label)}</a></li>' if target
                           else f"<li><span{orig}>{html.escape(label)}</span></li>")
            out.append('<nav class="toc" aria-label="Table of contents"><ol>' + "".join(lis) + "</ol></nav>")
        elif k == "table":
            rows = b.rows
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
                t.append(f"<caption{added}>{html.escape(cap_text)}</caption>")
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
                        if ci % 2 == 0:
                            cells.append(f'<th id="{tid}-{ri}-{ci}">{txt}</th>')
                        else:
                            cells.append(f'<td headers="{tid}-{ri}-{ci - 1}">{txt}</td>')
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
            for r in rows[b.header_rows:]:
                cells = []
                for j, c in enumerate(keep):
                    tag = "th" if rowh and j == 0 else "td"
                    sc = ' scope="row"' if tag == "th" else ""
                    cells.append(f"<{tag}{sc}>{_cell(r, c, is_html, inline)}</{tag}>")
                t.append("<tr>" + "".join(cells) + "</tr>")
            t.append("</tbody></table></div>")
            out.append("".join(t))
        elif k == "equation":
            meta = alt_map.get(b.img_id, {})
            num = b.caption
            speech = meta.get("alt") or f"Equation {num}: {b.text}"
            label = f"Equation {num}"
            # LaTeX drafted by AI is not shown to readers until a person approves it: an AI transcription
            # of an equation could differ from the author's. Until then the original typeset equation is shown.
            reviewed = meta.get("source") != "ai-draft"
            mm = None if for_pdf or not reviewed else (_mathml(meta["latex"], speech) if meta.get("latex") else None)
            if mm:
                body = mm
            else:
                # PDF (and fallback): the original typeset equation as an image with spoken alt text
                body = f'<img class="eq-img" src="{_b64(b.img_bytes)}" alt="{html.escape(label + ": " + speech)}">'
            body = f'<span data-a11y-original="{html.escape(b.text or "")}">{body}</span>'
            out.append(f'<div class="equation" role="group" aria-label="{label}">{body}'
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
    if toc and len(h2s) >= 6:
        items = "".join(f'<li><a href="#{b.anchor}">{html.escape(_sentence(re.sub("<[^>]+>", "", b.text)))}</a></li>' for b in h2s)
        nav = f'<nav class="contents" data-a11y="added" aria-labelledby="contents-h"><h2 id="contents-h">Contents</h2><ol>{items}</ol></nav>'
        i1 = next((k for k, x in enumerate(out) if x.startswith("<h1")), -1)
        # after the H1 and the short front matter that follows it, before the first H2
        i2 = next((k for k, x in enumerate(out) if k > i1 and x.startswith("<h2")), i1 + 1)
        out.insert(i2, nav)
    if part_nav:
        out.insert(1 if out and out[0].startswith("<h1") else 0, part_nav)
    if getattr(doc, "notice", None):
        # optional cover page, kept apart from the work: its own page in the PDF, a boxed note in the HTML
        from .allowed_changes import NOTICE_HEADING
        ps = "".join(f"<p>{html.escape(t)}</p>" for t in doc.notice)
        out.insert(0, f'<section class="fair-use-notice" data-a11y="added" aria-labelledby="notice-h">'
                      f'<h2 id="notice-h">{NOTICE_HEADING}</h2>{ps}</section>')
    body = "\n".join(out)
    # provenance goes in a comment, not in the reader's text (no content is added that accessibility does not need)
    footer = f'<!-- Accessible version of "{html.escape(doc.source_name)}", remediated {date.today():%Y-%m-%d}. -->'
    return (f'<!DOCTYPE html>\n<html lang="{doc.lang}">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f"<title>{html.escape(doc.title)}</title>\n{_meta_tags(doc)}<style>{CSS}</style>\n</head>\n<body>\n<main>\n{body}\n</main>\n"
            f"{footer}\n</body>\n</html>\n")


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


def render_pdf(html_str: str, out_path: str, title: str):
    import weasyprint
    weasyprint.HTML(string=html_str).write_pdf(out_path, pdf_variant="pdf/ua-1")
    _retag_formulas(out_path)


def _retag_formulas(path):
    """PDF/UA: equations belong in <Formula> elements (with Alt), not <Figure>."""
    import pikepdf
    pdf = pikepdf.open(path, allow_overwriting_input=True)
    root = pdf.Root.get("/StructTreeRoot")
    if root is None:
        return
    n = 0
    seen = set()

    def rec(e):
        nonlocal n
        if isinstance(e, pikepdf.Array):
            for x in e:
                rec(x)
            return
        if not isinstance(e, pikepdf.Dictionary) or "/S" not in e:
            return
        try:
            if e.objgen in seen:
                return
            seen.add(e.objgen)
        except Exception:
            pass
        if str(e.S) == "/Figure" and str(e.get("/Alt", "")).startswith("Equation "):
            e.S = pikepdf.Name("/Formula")
            n += 1
        if "/K" in e:
            rec(e.K)
    rec(root.K)
    if n:
        pdf.save(path)
    pdf.close()


def split_parts(doc: Document, max_words: int = 3000, alt_map=None):
    """Split at H2 boundaries into parts of at most max_words (LMS checkers flag longer pages).
    Returns a list of (part_title, blocks) or [] when no split is needed."""
    def words(b):
        t = b.text or ""
        if b.kind in ("list", "toc"):
            t = " ".join(b.items) if b.kind != "dl" else ""
        if b.kind == "table":
            t = " ".join(c or "" for r in b.rows for c in r) + " " + " ".join(x[0] for r in (getattr(b, "header_spans", None) or []) for x in r)
        if b.kind == "dl":
            t = " ".join(k + " " + " ".join(v) for k, v in b.items)
        if b.kind in ("figure", "table", "equation"):
            t += " " + (b.caption or "")
        if b.kind in ("figure", "equation") and alt_map and getattr(b, "img_id", None):
            meta = alt_map.get(b.img_id) or {}
            if isinstance(meta, dict) and not meta.get("decorative"):
                # checkers count alt text and the expandable image description too
                t += " " + (meta.get("alt") or "") + " " + (meta.get("description") or "")
        return len(re.sub("<[^>]+>", " ", t).split())
    total = sum(words(b) for b in doc.blocks)
    if total <= max_words:
        return []
    sections, cur = [], []
    for b in doc.blocks:
        if b.kind == "heading" and b.level <= 2 and cur:
            sections.append(cur); cur = []
        cur.append(b)
    sections.append(cur)
    budget = max_words - 120                         # room for the part title and navigation
    # a few stray lines before the first heading (the end of the previous chapter) ride along with the next section
    merged = []
    for sec in sections:
        if merged and sum(words(b) for b in merged[-1]) < 0.05 * max_words and \
                not any(b.kind == "heading" for b in merged[-1]):
            merged[-1] = merged[-1] + sec
        else:
            merged.append(sec)
    sections = merged
    # a section that is too long on its own is divided at its subsection (H3) headings
    fine = []
    for sec in sections:
        if sum(words(b) for b in sec) <= budget:
            fine.append(sec); continue
        sub = []
        for b in sec:
            if b.kind == "heading" and b.level == 3 and sub:
                fine.append(sub); sub = []
            sub.append(b)
        fine.append(sub)
    # a subsection still too long is divided between paragraphs, its heading repeated as "(continued)"
    finer = []
    for sec in fine:
        if sum(words(b) for b in sec) <= budget:
            finer.append(sec); continue
        head = next((b for b in sec if b.kind == "heading"), None)
        chunk, n = [], 0
        for b in sec:
            w = words(b)
            if chunk and n + w > budget:
                finer.append(chunk)
                chunk, n = [], 0
                if head is not None:
                    cont = copy.copy(head)
                    cont.text = head.text + " (continued)"
                    cont.continued = True
                    chunk.append(cont)
            chunk.append(b); n += w
        if chunk:
            finer.append(chunk)
    sections = finer
    parts, cur, n = [], [], 0
    for sec in sections:
        w = sum(words(b) for b in sec)
        if cur and n + w > budget:
            parts.append(cur); cur, n = [], 0
        cur.extend(sec); n += w
    if cur:
        parts.append(cur)
    out = []
    for blocks in parts:
        h2 = [_sentence(re.sub("<[^>]+>", "", b.text)) for b in blocks if b.kind == "heading" and b.level == 2] or \
             [_sentence(re.sub("<[^>]+>", "", b.text)) for b in blocks if b.kind == "heading" and b.level == 3]
        anyh = [_sentence(re.sub("<[^>]+>", "", b.text)) for b in blocks if b.kind == "heading"]
        if not h2 and anyh:
            name = anyh[0]
        elif not h2 and out:
            name = re.sub(r" \(continued\)$", "", out[-1][0]) + " (continued)"
        elif not h2:
            name = "Introduction"
        elif len(h2) == 1:
            name = h2[0]
        else:
            name = f"{h2[0]} to {h2[-1][:1].lower() + h2[-1][1:] if not re.match(r'[A-Z]{2}', h2[-1]) else h2[-1]}"
        out.append((name, blocks))
    return out
