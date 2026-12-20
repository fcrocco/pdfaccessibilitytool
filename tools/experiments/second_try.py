"""Experiment (not part of the tool): do display equations that fail the first model reading pass on a second try?

    python tools/experiments/second_try.py OUT_DIR file1.pdf [file2.pdf ...]

Uses the tool's own settings from the environment (MATH_READER=free, MATH_MODEL_GRANITE, MATH_MODEL_PYTHON_GRANITE).
arXiv is left off. For each PDF: the normal chain runs (rules, then the model); every numbered equation still a
picture is then read again from three other pictures of it: "wide" (more room around), "big" (300 dpi), and
"rows" (each printed row on its own, joined). A second reading counts only if it passes the tool's page check.
Writes OUT_DIR/<name>.second_try.json and prints one summary line per PDF. Env SECOND_TRY_LIMIT=N reads only the
first N failed equations; SECOND_TRY_SKIP_FIRST=1 skips the first model reading (for a dry run without a fast model)."""
import json, os, re, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault("MATH_READER", "free")
os.environ["MATH_ARXIV"] = "0"
os.environ["MATH_INLINE_MODEL"] = "0"
import pymupdf
from pdfa11y import extract_digital, formula_model as fm, math_reader as mr, pipeline

DPI = 200


def picture(pdf, b, fn, pad=0.0, dpi=DPI, clip=None):
    page = pdf[b.page - 1]
    r = pymupdf.Rect(b.eq_rect)
    r = pymupdf.Rect(r.x0 - 1 - pad, r.y0 - 1 - pad, r.x1 + pad, r.y1 + pad) & page.rect
    if clip is not None:
        r = pymupdf.Rect(r.x0, clip[0], r.x1, clip[1])
    pm = page.get_pixmap(clip=r, dpi=dpi, alpha=False)
    nr = getattr(b, "eq_num_rect", None)
    if nr and pymupdf.Rect(nr).intersects(r):
        pm.set_rect((pymupdf.Rect(nr) * pymupdf.Matrix(dpi / 72, dpi / 72)).irect & pm.irect, (255, 255, 255))
    pm.save(fn)


def rows_of(pdf, b, min_gap=4.5, min_rows=2):
    """The printed rows of the equation, as (top, bottom) in page points: bands of ink parted by white gaps of
    min_gap points or more (a fraction's bar or a sum's limits sit closer than that)."""
    page = pdf[b.page - 1]
    r = pymupdf.Rect(b.eq_rect) & page.rect
    pm = page.get_pixmap(clip=r, dpi=144, colorspace=pymupdf.csGRAY, alpha=False)
    nr = getattr(b, "eq_num_rect", None)
    if nr and pymupdf.Rect(nr).intersects(r):
        pm.set_rect((pymupdf.Rect(nr) * pymupdf.Matrix(2, 2)).irect & pm.irect, (255,))
    w, h, s = pm.width, pm.height, pm.samples
    ink = [any(v < 160 for v in s[y * pm.stride:y * pm.stride + w]) for y in range(h)]
    bands, start = [], None
    for y, v in enumerate(ink + [False]):
        if v and start is None:
            start = y
        elif not v and start is not None:
            bands.append([start, y]); start = None
    merged = []
    for a, c in bands:
        if merged and (a - merged[-1][1]) / 2 < min_gap:
            merged[-1][1] = c
        else:
            merged.append([a, c])
    merged = [m for m in merged if (m[1] - m[0]) / 2 >= 4]          # a stray dot or rule is not a row
    if len(merged) < min_rows:
        return []
    return [(r.y0 + a / 2 - 1.5, r.y0 + c / 2 + 1.5) for a, c in merged]


def tidy(t, num):
    t = fm.clean(t or "")
    t = re.sub(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*\\tag\*?\{[^}]*\}\s*$", "", t).strip()
    return re.sub(r"(?:\\[qQ]?quad|\\[,;:!]|~|\s)*\(\s*" + re.escape(num) + r"\s*\)\s*\.?\s*$", "", t).strip()


def unwrap(t):
    m = re.fullmatch(r"\\begin\{(aligned|array|split|gathered)\}(?:\s*\{[^{}]*\})?(.*)\\end\{\1\}", t.strip(), re.S)
    return m.group(2).strip() if m else t.strip()


def passes(cands):
    """{key: latex} -> {key: passing latex} with the tool's own page check (look-alike variants and page repairs)."""
    texts = {k: v for k, v in cands.items() if v[0]}
    allv = sorted({v[0] for v in texts.values()} | {x for v in texts.values() for x in mr.lookalike_variants(v[0])})
    conv = dict(zip(allv, mr.convert(allv))) if allv else {}
    ok = {}
    for k, (t, printed) in texts.items():
        for v in [t] + mr.lookalike_variants(t):
            if "mathml" in (conv.get(v) or {}) and mr.display_matches(v, conv[v]["mathml"], printed):
                ok[k] = v; break
    rest = [k for k in texts if k not in ok]
    try:
        fixed = fm.repair([texts[k] for k in rest])
        for i, k in enumerate(rest):
            if i in fixed:
                ok[k] = fixed[i]
    except Exception as e:                                           # the repair step is optional here
        print("repair skipped:", e, file=sys.stderr)
    return ok


def one(src, out):
    name = os.path.basename(src)[:-4]
    t0 = time.time()
    extract_digital.ICON_STORE.clear()
    doc = extract_digital.build_document(src, os.path.basename(src))
    numbered = [b for b in doc.blocks if b.kind == "equation" and b.caption]
    log = []
    if os.environ.get("SECOND_TRY_SKIP_FIRST"):
        os.environ["MATH_READER"] = "none"
    info = {"arxiv": None, "edits": {}, "keep_text": [], "pages": {}}
    pipeline.place_readings(doc, info, src)
    first_s = time.time() - t0
    pend = fm._pending(doc)
    limit = int(os.environ.get("SECOND_TRY_LIMIT", "0"))
    if limit:
        pend = pend[:limit]
    res = {"name": name, "numbered": len(numbered), "failed_first": len(pend), "first_seconds": round(first_s, 1), "equations": []}
    if pend:
        with tempfile.TemporaryDirectory() as tmp, pymupdf.open(src) as pdf:
            items, rowcount = [], {}
            for k, b in enumerate(pend):
                picture(pdf, b, os.path.join(tmp, f"w{k}.png"), pad=5); items.append({"id": f"wide|{k}", "png": os.path.join(tmp, f"w{k}.png")})
                picture(pdf, b, os.path.join(tmp, f"b{k}.png"), dpi=300); items.append({"id": f"big|{k}", "png": os.path.join(tmp, f"b{k}.png")})
                rows = rows_of(pdf, b)
                rowcount[k] = len(rows)
                for j, (y0, y1) in enumerate(rows):
                    fn = os.path.join(tmp, f"r{k}_{j}.png")
                    picture(pdf, b, fn, clip=(y0, y1)); items.append({"id": f"row|{k}|{j}", "png": fn})
            got, secs = {}, {}
            for kind in ("wide", "big", "row"):
                part = [it for it in items if it["id"].startswith(kind)]
                if not part:
                    secs[kind] = 0; continue
                t1 = time.time(); lg = []
                got.update(fm._run_model("granite", part, lg))
                secs[kind] = {"seconds": round(time.time() - t1, 1), "pictures": len(part), "load_seconds": lg[-1].get("load_seconds")}
        cands = {}
        for k, b in enumerate(pend):
            p = b.text or ""
            cands[("wide", k)] = (tidy(got.get(f"wide|{k}"), b.caption), p)
            cands[("big", k)] = (tidy(got.get(f"big|{k}"), b.caption), p)
            if rowcount[k]:
                rr = [unwrap(tidy(got.get(f"row|{k}|{j}"), b.caption)) for j in range(rowcount[k])]
                cands[("rows", k)] = ("\\begin{aligned} " + " \\\\ ".join(rr) + " \\end{aligned}" if all(rr) else "", p)
        ok = passes(cands)
        for k, b in enumerate(pend):
            res["equations"].append({"id": f"{b.page}.{b.caption}", "printed": p if False else (b.text or ""), "rows": rowcount[k],
                                     "passed": [kind for kind in ("wide", "big", "rows") if (kind, k) in ok],
                                     "readings": {kind: cands[(kind, k)][0] for kind in ("wide", "big", "rows") if (kind, k) in cands}})
        res["second_try"] = secs
    res["rescued"] = {kind: sum(kind in e["passed"] for e in res["equations"]) for kind in ("wide", "big", "rows")}
    res["rescued_any"] = sum(bool(e["passed"]) for e in res["equations"])
    res["multi_row_failures"] = sum(e["rows"] >= 2 for e in res["equations"])
    json.dump(res, open(os.path.join(out, name + ".second_try.json"), "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "equations"}), flush=True)


if __name__ == "__main__":
    os.makedirs(sys.argv[1], exist_ok=True)
    for f in sys.argv[2:]:
        try:
            one(f, sys.argv[1])
        except Exception as e:
            print(json.dumps({"name": os.path.basename(f), "error": repr(e)[:300]}), flush=True)
