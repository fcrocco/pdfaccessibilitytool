"""Compare the alt-text instructions (prompts) in this checkout with those of an earlier version.

Every image in the given PDFs is sent to the AI model twice, once with the earlier prompts and once with the
current ones, and the results are written side by side to an HTML page (plus JSON). Where a reviewed sidecar
in samples/ has human-approved alt text for the same image, it is shown too, for reference.

    ALT_PROVIDER=openai-compatible ALT_BASE_URL=http://localhost:11434/v1 ALT_MODEL=gemma4:12b \\
        python tools/compare_alt_prompts.py --baseline-ref origin/main --out compare/ sample1.pdf sample2.pdf

The output contains images from the PDFs: keep it out of the repository (never commit course materials).
"""
from __future__ import annotations

import argparse
import base64
import glob
import html
import json
import os
import subprocess
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pdfa11y import alt_text, pipeline  # noqa: E402
from pdfa11y.audit import audit_pdf  # noqa: E402
from pdfa11y.providers import Truncated, from_env  # noqa: E402


_BASELINE_SCRIPT = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from pdfa11y import alt_text, pipeline
from pdfa11y.audit import audit_pdf
pdf = sys.argv[2]
out = {"prompts": {"figure": alt_text.PROMPT_FIGURE, "icon": alt_text.PROMPT_ICON,
                   "equation": alt_text.PROMPT_EQUATION}, "contexts": {}, "kinds": {}}
if pdf:
    info = audit_pdf(pdf)["info"]
    if info.get("scanned_pages", 0) >= 0.5 * info["pages"]:
        from pdfa11y import extract_scan
        doc, icons = extract_scan.build_document(pdf, "x.pdf"), {}
    else:
        from pdfa11y import extract_digital
        extract_digital.ICON_STORE.clear()
        doc = extract_digital.build_document(pdf, "x.pdf")
        icons = dict(extract_digital.ICON_STORE)
    _, out["contexts"], out["kinds"] = pipeline.gather_images(doc, icons)
print(json.dumps(out))
"""


class Baseline:
    """The engine at an earlier git ref, run in a separate process: its prompts, and the context it would send."""

    def __init__(self, ref: str):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="alt_baseline_")
        archive = subprocess.run(["git", "-C", ROOT, "archive", ref, "pdfa11y"], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", self.dir], input=archive, check=True)

    def run(self, pdf: str = "") -> dict:
        res = subprocess.run([sys.executable, "-c", _BASELINE_SCRIPT, self.dir, pdf], check=True,
                             capture_output=True, text=True)
        return json.loads(res.stdout.strip().splitlines()[-1])


def current_prompts() -> dict:
    return {"figure": alt_text.PROMPT_FIGURE, "icon": alt_text.PROMPT_ICON, "equation": alt_text.PROMPT_EQUATION}


def reviewed_alts() -> dict:
    out = {}
    for path in glob.glob(os.path.join(ROOT, "samples", "*.alt.json")):
        with open(path) as f:
            for k, v in json.load(f).items():
                if v.get("source", "reviewer") != "ai-draft":
                    out[k] = v
    return out


def images_of(pdf: str, ocr: bool = True):
    before = audit_pdf(pdf)
    scanned = before["info"].get("scanned_pages", 0) >= 0.5 * before["info"]["pages"]
    if scanned:
        from pdfa11y import extract_scan
        doc, icons = extract_scan.build_document(pdf, os.path.basename(pdf)), {}
    else:
        from pdfa11y import extract_digital
        extract_digital.ICON_STORE.clear()
        doc = extract_digital.build_document(pdf, os.path.basename(pdf))
        icons = dict(extract_digital.ICON_STORE)
    return pipeline.gather_images(doc, icons, ocr=ocr)


def ask(provider, png, prompt, kind) -> dict:
    t0 = time.time()
    try:
        try:
            entry = alt_text.parse_reply(provider.describe(png, prompt, max_tokens=alt_text._max_tokens(kind)), kind)
        except Truncated as t:
            entry = alt_text.parse_reply(t.text, kind, truncated=True)
        entry.pop("note", None)
        alt_text._enforce_length(entry, kind)
    except Exception as e:
        entry = {"error": str(e)[:300]}
    entry["seconds"] = round(time.time() - t0, 1)
    return entry


def cell(e: dict) -> str:
    if "error" in e:
        return f'<p class="err">No usable answer: {html.escape(e["error"])}</p>'
    if e.get("decorative"):
        return "<p><em>Marked decorative (no alt text)</em></p>"
    out = f'<p>{html.escape(e.get("alt", ""))}</p>'
    if e.get("auto_shortened"):
        out += '<p class="note">(too long, shortened automatically)</p>'
    if e.get("latex"):
        out += f'<p class="small">LaTeX: <code>{html.escape(e["latex"])}</code></p>'
    if e.get("description"):
        out += f'<p class="small">Long description: {html.escape(e["description"])}</p>'
    return out + f'<p class="note">{len(e.get("alt", ""))} characters, {e["seconds"]} s</p>'


def write_html(rows, path, model):
    body = []
    doc = None
    for r in rows:
        if r["doc"] != doc:
            doc = r["doc"]
            body.append(f"<h2>{html.escape(doc)}</h2>")
        ref = r.get("reviewed")
        body.append(
            "<table><tr><th scope='col'>Image</th><th scope='col'>Old instructions</th>"
            "<th scope='col'>New instructions</th><th scope='col'>Reviewed (approved earlier)</th></tr><tr>"
            f"<td><img src='data:image/png;base64,{r['png_b64']}' alt=''><p class='note'>{html.escape(r['kind'])}; "
            f"context sent with the new version: {html.escape(r['context'][:500])}</p></td>"
            f"<td>{cell(r['old'])}</td><td>{cell(r['new'])}</td>"
            f"<td>{html.escape(ref.get('alt', '')) if ref else '<span class=note>none</span>'}</td></tr></table>")
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Alt text: old vs new instructions</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1200px;margin:1rem auto;padding:0 1rem;color:#1a1a1a}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}th,td{{border:1px solid #999;padding:.5rem;vertical-align:top;
width:25%}}img{{max-width:100%;max-height:220px}}.note{{color:#555;font-size:.85rem}}.small{{font-size:.9rem}}
.err{{color:#a00000}}</style></head><body><h1>Alt text: old vs new instructions</h1>
<p>Model: {html.escape(model)}. Each image was sent twice, once per set of instructions.</p>{''.join(body)}</body></html>"""
    with open(path, "w") as f:
        f.write(page)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("--baseline-ref", default="origin/main")
    ap.add_argument("--out", default="compare_alt")
    ap.add_argument("--max-icons", type=int, default=15, help="icons per document (they are many and alike)")
    a = ap.parse_args()
    provider = from_env()
    if provider.name == "none":
        sys.exit("No AI provider configured (set ALT_PROVIDER etc.).")
    base = Baseline(a.baseline_ref)
    old, new = base.run()["prompts"], current_prompts()
    reviewed = reviewed_alts()
    os.makedirs(a.out, exist_ok=True)
    rows = []
    for pdf in a.pdfs:
        t0 = time.time()
        images, contexts, kinds = images_of(pdf)
        print(f"{os.path.basename(pdf)}: {len(images)} images, gathered in {time.time() - t0:.1f} s "
              "(includes reading words in images)", flush=True)
        old_ctx = base.run(pdf)["contexts"]
        n_icons = 0
        for key, png in images.items():
            kind = kinds.get(key) or "figure"
            if kind == "icon":
                n_icons += 1
                if n_icons > a.max_icons:
                    continue
            ctx = contexts.get(key, "")[:alt_text.CTX_MAX]
            octx = old_ctx.get(key, ctx)[:600]
            row = {"doc": os.path.basename(pdf), "key": key, "kind": kind, "context": ctx, "old_context": octx,
                   "png_b64": base64.b64encode(png).decode(), "reviewed": reviewed.get(key),
                   "old": ask(provider, png, old[kind].format(ctx=octx), kind),
                   "new": ask(provider, png, new[kind].format(ctx=ctx), kind)}
            rows.append(row)
            print(f"{row['doc'][:30]} {key} {kind}: old {row['old'].get('alt', row['old'].get('error'))!r} | "
                  f"new {row['new'].get('alt', row['new'].get('error'))!r}", flush=True)
    model = f"{provider.name} {getattr(provider, 'model', '')}"
    with open(os.path.join(a.out, "results.json"), "w") as f:
        json.dump({"model": model, "rows": [{k: v for k, v in r.items() if k != "png_b64"} for r in rows]},
                  f, indent=1)
    write_html(rows, os.path.join(a.out, "comparison.html"), model)
    print("wrote", os.path.join(a.out, "comparison.html"))


if __name__ == "__main__":
    main()
