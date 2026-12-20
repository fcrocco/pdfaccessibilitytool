"""Experiment (not part of the tool): which failed first readings does a second picture rescue?

    python tools/experiments/retry_predictor.py FIRST_PICTURE_DIR SECOND_TRY_DIR

Joins <name>.first_picture.json (the tight reading, and whether the wide or grown picture passed) with
<name>.second_try.json (the page's text of each failed equation). For every equation whose tight reading failed,
measures how far that reading is from the page (marks the page has and the reading lacks, and the reverse), and
prints how many in each group a second picture rescued. No model is run."""
import glob, json, os, sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from pdfa11y import math_reader as mr


def marks(text):
    return Counter(ch for ch in mr._dots("".join(mr.fold(c) for c in mr._whole_signs(text or ""))) if not ch.isspace())


def main(first_dir, second_dir):
    rows = []
    for f in sorted(glob.glob(os.path.join(first_dir, "*.first_picture.json"))):
        name = os.path.basename(f)[:-len(".first_picture.json")]
        first = json.load(open(f))
        sf = os.path.join(second_dir, name + ".second_try.json")
        printed = {e["id"]: e["printed"] for e in json.load(open(sf))["equations"]} if os.path.exists(sf) else {}
        for e in first["equations"]:
            if e["tight"]:
                continue
            rows.append({"doc": name, "id": e["id"], "reading": (e.get("readings") or {}).get("tight", ""),
                         "printed": printed.get(e["id"]), "rescued": bool(e["wide"] or e["grown"]), "wide": bool(e["wide"])})
    texts = sorted({r["reading"] for r in rows if r["reading"]})
    conv = dict(zip(texts, mr.convert(texts))) if texts else {}
    for r in rows:
        c = conv.get(r["reading"]) or {}
        if not r["reading"]:
            r["group"] = "no reading"
        elif "mathml" not in c:
            r["group"] = "reading does not convert"
        elif r["printed"] is None:
            r["group"] = "page text not known"
        else:
            try:
                shown = Counter(ch for ch in mr._dots(mr._whole_signs("".join(mr.mathml_chars(c["mathml"])[0][0]))) if not ch.isspace())
            except Exception:
                r["group"] = "reading does not convert"; continue
            page = marks(r["printed"])
            lack, extra = sum((page - shown).values()), sum((shown - page).values())
            r["page_only"], r["reading_only"], r["page_marks"] = lack, extra, sum(page.values())
            tot = lack + extra
            r["long"] = len(r["reading"]) > 6 * max(20, sum(page.values()))
            r["group"] = ("0-3 marks apart" if tot <= 3 else "4-8 marks apart" if tot <= 8 else
                          "9-20 marks apart" if tot <= 20 else "over 20 marks apart")
            r["side"] = "page has more" if lack > 2 * extra + 2 else "reading has more" if extra > 2 * lack + 2 else "mixed"
    def table(key, title):
        print("==", title)
        g = Counter(r.get(key, "-") for r in rows)
        for k in sorted(g, key=str):
            sub = [r for r in rows if r.get(key, "-") == k]
            print(f"  {k!s:28} failed {len(sub):3}  rescued {sum(r['rescued'] for r in sub):3}  (by wide {sum(r['wide'] for r in sub)})")
    print("failed first readings:", len(rows), "rescued by a second picture:", sum(r["rescued"] for r in rows), "by wide:", sum(r["wide"] for r in rows))
    table("group", "by distance between the first reading and the page")
    table("side", "by which side has the extra marks")
    table("long", "first reading much longer than the page text (runaway)")
    table("doc", "by document")
    json.dump(rows, open(os.path.join(first_dir, "retry_predictor.json"), "w"), ensure_ascii=False, indent=1)
    print("-- rescued ones:")
    for r in rows:
        if r["rescued"]:
            print("  ", r["doc"], r["id"], r["group"], r.get("side"), "page-only", r.get("page_only"), "reading-only", r.get("reading_only"), "of", r.get("page_marks"))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
