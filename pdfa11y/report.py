"""Human-readable content-fidelity report for one or more remediated documents."""
import html, json, re
from collections import Counter, defaultdict
from bs4 import BeautifulSoup

LABELS = {"syllabus": "COM110 Syllabus", "sap_fi_ar": "SAP FI-AR Case Study", "molliq": "Servis 2022 JMolLiq (equations)",
          "castells": "Castells Ch. 1 (scan)", "shirky": "Shirky Ch. 2 (scan)", "modest": "Swift, A Modest Proposal (scan)"}


def additions(html_str):
    soup = BeautifulSoup(html_str, "lxml")
    c = Counter()
    for el in soup.select('[data-a11y="added"]'):
        cls = " ".join(el.get("class") or [])
        kind = {"caption": "table caption (derived from the text that introduces the table)",
                "details": "expandable image description", "nav": "navigation (contents list)",
                }.get(el.name)
        if kind is None:
            if "label" in cls:
                kind = f"label “{el.get_text().strip()}”"
            elif "sr-only" in cls:
                kind = "screen-reader cue for highlighted text"
            elif re.fullmatch(r"h\d", el.name):
                kind = "heading (added as a label)"
            else:
                kind = f"{el.name} (added)"
        c[kind] += 1
    for el in soup.select("[data-a11y-original]"):
        if el.name == "a":
            c["link text: raw web address replaced by a descriptive name (original kept for the check)"] += 1
        elif el.find_parent(class_="equation") or el.find("math") or el.find("img"):
            c["equation given as MathML / image with spoken text (original kept for the check)"] += 1
        else:
            c["contents entry: page number replaced by a link"] += 1
    c["image alt text (attribute, not visible text)"] = len(soup.select("img[alt]:not([alt=''])"))
    return c


def _allowed_table(ac):
    """The itemized list of allowed changes (pdfa11y/allowed_changes.py), with this document's counts."""
    if not ac:
        return ""
    from .allowed_changes import itemized
    ok = ac["ok"]
    rows = "".join(f"<tr><th scope='row'>{html.escape(d)}</th><td>{html.escape(src)}</td><td>{html.escape(q)}</td>"
                   f"<td>{ac['counts'].get(k, 0):,}</td></tr>" for k, d, src, q in itemized())
    viol = ac["violations"]
    out = ("<h3 id='accessibility-checklist'>Accessibility Changes</h3>"
           f"<p><strong>{'Passed: nothing outside this list was changed.' if ok else 'Failed: changes outside the list are shown below.'}</strong></p>"
           "<table aria-labelledby='accessibility-checklist'><thead><tr><th scope='col'>Change the tool may make</th>"
           f"<th scope='col'>Required by</th><th scope='col'>Rule</th><th scope='col'>Times in this document</th></tr></thead><tbody>{rows}</tbody></table>")
    if viol:
        out += "<h3>Changes Not on the List</h3><ul>" + "".join(
            f"<li>{html.escape(v['what'])}: “{html.escape(v['text'])}”</li>" for v in viol) + "</ul>"
    return out


def _attribution(at):
    if not at:
        return ""
    bits = [f"Title: “{html.escape(at['title'])}”." if at.get("title") else "",
            f"Author: {html.escape(at['author'])}." if at.get("author") else "",
            ("Copyright and permission notices kept: " + "; ".join(f"“{html.escape(n)}”" for n in at["notices"]) + ".")
            if at.get("notices") else ""]
    out = (f"<h3>Attribution: Title, Author, and Copyright Notices</h3><p><strong>{'Kept unchanged.' if at['ok'] else 'Failed.'}"
           f"</strong> {' '.join(b for b in bits if b)}</p>")
    if at.get("violations"):
        out += "<ul>" + "".join(f"<li>{html.escape(v['what'])}: “{html.escape(v['text'])}”</li>" for v in at["violations"]) + "</ul>"
    return out


def build(results, out_path):
    rows, sections = [], []
    for name, r in results:
        cc, pt = r["content_check"], r["pdf_text_check"]
        ac = r.get("allowed_changes_check")
        at = r.get("attribution_check")
        ic = r.get("image_check")
        ok = cc["identical"] and pt["identical"] and (ic is None or ic["ok"]) \
            and (ac is None or ac["ok"]) and (at is None or at["ok"])
        rows.append(f"<tr><th scope='row'>{html.escape(LABELS.get(name, name))}</th>"
                    f"<td>{'Identical' if cc['identical'] else 'CHANGED'}</td>"
                    f"<td>{'Matches' if pt['identical'] else 'DIFFERS'}</td>"
                    f"<td>{cc['original_tokens']:,}</td><td>{'Pass' if ok else 'Fail'}</td></tr>")
        h = open(r["html"]).read() if r.get("html") else ""
        add = additions(h)
        allowed = "".join(f"<li>{html.escape(k)}: {v:,}</li>" for k, v in
                          list(cc["allowed_differences"].items()) + list(((ic or {}).get("allowed") or {}).items()))
        addl = "".join(f"<li>{html.escape(k)}: {v}</li>" for k, v in add.items() if v)
        sec = [f"<h2>{html.escape(LABELS.get(name, name))}</h2>",
               f"<p><strong>Result:</strong> {'the remediated text and images match the original, apart from the accessibility changes listed below.' if ok else 'differences found — see below.'}</p>",
               f"<h3>Accessibility Additions and Replacements</h3><ul>{addl}</ul>",
               _allowed_table(ac), _attribution(at),
               f"<h3>Allowed Differences</h3><ul>{allowed}</ul>"]
        if ic:
            sec.append(f"<h3>Images</h3><p>{ic['kept']} image{'' if ic['kept'] == 1 else 's'} found unchanged in the HTML page "
                       f"and the PDF.</p>" + ("<ul>" + "".join(
                           f"<li>Page {m['page']}: an image of {html.escape(m['size'])} is missing or changed in "
                           f"{html.escape(m['where'])}.</li>" for m in ic["missing"]) + "</ul>" if ic["missing"] else ""))
        boxes = (r.get("form_fields") or {}).get("boxes") or []
        if boxes:
            why = {"none": "no printed words were found next to it", "form": "named only by the form program",
                   "number": "named only by a number or code", "same": "another box on the page has the same name"}
            doubt = [b for b in boxes if b.get("flag")]
            sec.append(f"<h3>Form Fill-In Boxes</h3><p>{len(boxes)} box{'' if len(boxes) == 1 else 'es'} kept "
                       f"fillable, each named for screen readers by the words printed beside or above it."
                       + (f" {len(doubt)} name{' was' if len(doubt) == 1 else 's were'} uncertain when the tool made this version:</p><ul>" + "".join(
                           f"<li>Page {b['page']}: “{html.escape(b['label'])}” ({why.get(b['flag'], '')})</li>"
                           for b in doubt) + "</ul>" if doubt else "</p>"))
        if cc["unexplained"]:
            sec.append("<h3>Unexplained Differences</h3><ul>" + "".join(
                f"<li>{html.escape(u['type'])}: “{html.escape(u['token'])}” — {html.escape(u['context'])}</li>" for u in cc["unexplained"]) + "</ul>")
        if r.get("kind") == "scanned":
            corr = defaultdict(list)
            for c in r.get("corrections", []):
                corr[c["category"]].append(c)
            sec.append("<h3>OCR Corrections</h3>"
                       "<p>For a scan, “the original” is the text the OCR read from the page. Each change below "
                       "restores what is printed.</p>")
            for cat, items in corr.items():
                if "hyphen" in cat:
                    sec.append(f"<details><summary>{html.escape(cat)} ({len(items)})</summary><ul>" + "".join(
                        f"<li>{html.escape(c['before'])} → {html.escape(c['after'])}</li>" for c in items) + "</ul></details>")
                else:
                    sec.append(f"<h4>{html.escape(cat)} ({len(items)})</h4><ul>" + "".join(
                        f"<li>“{html.escape(c['before'])}” → “{html.escape(c['after'])}”</li>" for c in items) + "</ul>")
        disp = defaultdict(list)
        for d in r.get("dispositions", []):
            disp[d["category"]].append(d)
        if disp:
            sec.append("<h3>Text Left Out Because It Is Page Layout, Not Content</h3>")
        for cat, items in disp.items():
            sec.append(f"<details><summary>Removed — {html.escape(cat)} ({len(items)})</summary><ul>" + "".join(
                f"<li>p. {d.get('page', '')}: {html.escape(d['text'])}</li>" for d in items) + "</ul></details>")
        sections.append("\n".join(sec))
    heading = ("Accessibility Report: " + LABELS.get(results[0][0], results[0][0])) if len(results) == 1 \
        else "Accessibility Report: Remediated Documents"
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(heading)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#1a1a1a}}
table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #999;padding:.4rem .6rem;text-align:left}}
caption{{text-align:left;font-weight:600;margin-bottom:.4rem}}details{{margin:.3rem 0}}h2{{margin-top:2.5rem;border-top:2px solid #333;padding-top:1rem}}</style></head>
<body><main><h1>{html.escape(heading)}</h1>
<p>Rule: a remediated copy carries the original’s text unchanged. Text may be added or replaced only where an
accessibility requirement needs it (alt text, image descriptions, table captions, descriptive link names, navigation),
and every such change is marked in the HTML so it can be checked. Page headers and footers, page numbers, dot leaders,
list bullets, and line-break hyphens are page layout, not content. Every other difference fails the check.</p>
<p>A final check then confirms that every change is on the itemized list of allowed accessibility changes
(each tied to a WCAG 2.1 AA success criterion); anything else fails.</p>
<p>The check compares every word and punctuation mark, case included, of the original PDF (for scans, the OCR text of
the page images) with the remediated HTML page and the remediated PDF.</p>
<table><caption>Summary</caption><thead><tr><th scope="col">Document</th><th scope="col">HTML single page</th>
<th scope="col">PDF vs. HTML</th><th scope="col">Words and marks compared</th>
<th scope="col">Result</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
{''.join(sections)}
<p>Automated checks may not be 100% accurate. A manual review of the accessible document is always recommended.</p>
</main></body></html>"""
    open(out_path, "w").write(page)
