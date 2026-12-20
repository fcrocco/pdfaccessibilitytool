"""Experiment (not part of the tool): which FIRST picture of an equation reads best?

    python tools/experiments/first_picture.py OUT_DIR file1.pdf [file2.pdf ...]

For each PDF the rules read what they can (arXiv off); every numbered equation left is then read by the model from
three pictures: "tight" (the tool's picture today), "wide" (5 points more room on every side), and "grown" (the
tight picture, each side moved out a point at a time, up to 8, while ink still touches that side). Each reading
is checked with the tool's page check. Writes OUT_DIR/<name>.first_picture.json and prints one line per PDF."""
import json, os, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import second_try as st                                   # sets the environment and the import path
import pymupdf
from pdfa11y import extract_digital, formula_model as fm, pipeline


def _ink_sides(page, r, nr):
    """Which sides of the picture have ink on their outermost point: (left, top, right, bottom)."""
    pm = page.get_pixmap(clip=r, dpi=144, colorspace=pymupdf.csGRAY, alpha=False)
    if nr and pymupdf.Rect(nr).intersects(r):
        pm.set_rect((pymupdf.Rect(nr) * pymupdf.Matrix(2, 2)).irect & pm.irect, (255,))
    w, h, s, sd = pm.width, pm.height, pm.samples, pm.stride
    dark = lambda x, y: s[y * sd + x] < 160
    e = 2
    return (any(dark(x, y) for x in range(min(e, w)) for y in range(h)),
            any(dark(x, y) for y in range(min(e, h)) for x in range(w)),
            any(dark(x, y) for x in range(max(0, w - e), w) for y in range(h)),
            any(dark(x, y) for y in range(max(0, h - e), h) for x in range(w)))


def grown_rect(pdf, b, most=8):
    page = pdf[b.page - 1]
    r = pymupdf.Rect(b.eq_rect)
    r = pymupdf.Rect(r.x0 - 1, r.y0 - 1, r.x1, r.y1) & page.rect
    nr = getattr(b, "eq_num_rect", None)
    first = _ink_sides(page, r, nr)
    moved = [0, 0, 0, 0]
    for _ in range(most):
        sides = _ink_sides(page, r, nr)
        if not any(sides):
            break
        for k, on in enumerate(sides):
            if on and moved[k] < most:
                moved[k] += 1
        r = pymupdf.Rect(b.eq_rect)
        r = pymupdf.Rect(r.x0 - 1 - moved[0], r.y0 - 1 - moved[1], r.x1 + moved[2], r.y1 + moved[3]) & page.rect
    return r, first, moved


def one(src, out):
    name = os.path.basename(src)[:-4]
    extract_digital.ICON_STORE.clear()
    doc = extract_digital.build_document(src, os.path.basename(src))
    numbered = [b for b in doc.blocks if b.kind == "equation" and b.caption]
    keep = os.environ.get("MATH_READER")
    os.environ["MATH_READER"] = "none"                    # rules only; the model's readings are compared below
    pipeline.place_readings(doc, {"arxiv": None, "edits": {}, "keep_text": [], "pages": {}}, src)
    os.environ["MATH_READER"] = keep or "free"
    pend = fm._pending(doc)
    limit = int(os.environ.get("SECOND_TRY_LIMIT", "0"))
    if limit:
        pend = pend[:limit]
    res = {"name": name, "numbered": len(numbered), "for_model": len(pend), "equations": []}
    if pend:
        with tempfile.TemporaryDirectory() as tmp, pymupdf.open(src) as pdf:
            items, info = [], {}
            for k, b in enumerate(pend):
                page = pdf[b.page - 1]
                st.picture(pdf, b, os.path.join(tmp, f"t{k}.png")); items.append({"id": f"tight|{k}", "png": os.path.join(tmp, f"t{k}.png")})
                st.picture(pdf, b, os.path.join(tmp, f"w{k}.png"), pad=5); items.append({"id": f"wide|{k}", "png": os.path.join(tmp, f"w{k}.png")})
                r, first, moved = grown_rect(pdf, b)
                info[k] = {"ink_at_edge": list(first), "moved": moved}
                if any(moved):
                    pm = page.get_pixmap(clip=r, dpi=st.DPI, alpha=False)
                    nr = getattr(b, "eq_num_rect", None)
                    if nr and pymupdf.Rect(nr).intersects(r):
                        pm.set_rect((pymupdf.Rect(nr) * pymupdf.Matrix(st.DPI / 72, st.DPI / 72)).irect & pm.irect, (255, 255, 255))
                    pm.save(os.path.join(tmp, f"g{k}.png")); items.append({"id": f"grown|{k}", "png": os.path.join(tmp, f"g{k}.png")})
            got, secs = {}, {}
            for kind in ("tight", "wide", "grown"):
                part = [it for it in items if it["id"].startswith(kind)]
                if not part:
                    secs[kind] = {"seconds": 0, "pictures": 0}; continue
                t1 = time.time(); lg = []
                got.update(fm._run_model("granite", part, lg))
                secs[kind] = {"seconds": round(time.time() - t1, 1), "pictures": len(part)}
        cands = {}
        for k, b in enumerate(pend):
            for kind in ("tight", "wide", "grown"):
                if f"{kind}|{k}" in got or kind != "grown":
                    cands[(kind, k)] = (st.tidy(got.get(f"{kind}|{k}"), b.caption), b.text or "")
        ok = st.passes(cands)
        for k, b in enumerate(pend):
            e = {"id": f"{b.page}.{b.caption}", "tight": ("tight", k) in ok, "wide": ("wide", k) in ok,
                 "grown": (("grown", k) in ok) if ("grown", k) in cands else ("tight", k) in ok, **info[k]}
            e["readings"] = {kind: cands[(kind, k)][0] for kind in ("tight", "wide", "grown") if (kind, k) in cands
                             and not (e["tight"] and e["wide"] and e["grown"])}
            res["equations"].append(e)
        res["model"] = secs
    E = res["equations"]
    res["pass"] = {kind: sum(e[kind] for e in E) for kind in ("tight", "wide", "grown")}
    res["pass_wide_where_edge_ink_else_tight"] = sum((e["wide"] if any(e["ink_at_edge"]) else e["tight"]) for e in E)
    res["with_edge_ink"] = sum(any(e["ink_at_edge"]) for e in E)
    res["pass_any"] = sum(e["tight"] or e["wide"] or e["grown"] for e in E)
    json.dump(res, open(os.path.join(out, name + ".first_picture.json"), "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != "equations"}), flush=True)


if __name__ == "__main__":
    os.makedirs(sys.argv[1], exist_ok=True)
    for f in sys.argv[2:]:
        try:
            one(f, sys.argv[1])
        except Exception as e:
            print(json.dumps({"name": os.path.basename(f), "error": repr(e)[:300]}), flush=True)
