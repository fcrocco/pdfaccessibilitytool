"""Regression suite: the pilot sample PDFs must keep passing every check.

The sample PDFs are copyrighted course materials, so they are NOT in this repository. Put them in a folder
and point SAMPLES_DIR at it:

    SAMPLES_DIR=/path/to/samples python -m pytest tests/regression -v

Without SAMPLES_DIR these tests are skipped. Each sample takes from 10 seconds (born-digital) to a few
minutes (scans). To accept new numbers after an intended change: UPDATE_BASELINE=1 (then review the diff
of baseline.json before committing it).
"""
import glob
import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SAMPLES_DIR = os.environ.get("SAMPLES_DIR")
BASELINE = os.path.join(os.path.dirname(__file__), "baseline.json")
SIDE = os.path.join(ROOT, "samples")

# name -> (file name pattern in SAMPLES_DIR, alt sidecar, fixes file, kind)
SAMPLES = {
    "syllabus": ("COM 110 002 Syllabus*.pdf", "syllabus.alt.json", None, "born-digital"),
    "sap_fi_ar": ("Intro_S4HANA_Using_Global_Bike_Case_Study_FI-AR*.pdf", "sap_fi_ar.alt.json", None, "born-digital"),
    "molliq": ("1-s2.0-S0167732221024685-main*.pdf", "molliq.alt.json", None, "born-digital"),
    "castells": ("castells_manuel2002_ocr*.pdf", None, None, "scanned"),
    "shirky": ("shirky_ch2_2008a*.pdf", "shirky.alt.json", "shirky.fixes.json", "scanned"),
    "modest": ("A Modest Proposal*.pdf", None, "modest.fixes.json", "scanned"),
    # Microsoft Publisher layout: two justified columns ~4 pt apart, tables touching each other, Symbol bullets
    "ez6": ("5.0-ez6*.pdf", None, None, "born-digital"),
    # math article (132 pages): thousands of inline formulas in math fonts; math reading isn't run here
    "calabi_yau": ("complex_structure_degenerations_and_collapsing_of_calabi_yau*.pdf", None, None, "born-digital"),
}

# Samples whose text doesn't yet match word for word. The count of unexplained differences is kept in the
# baseline and may not grow. Calabi-Yau: words that sit inside or next to inline formulas (math reading, which
# fixes most of these, needs the math-reading program and isn't run here).
KNOWN_TEXT_DIFFERENCES = {"calabi_yau"}

# "Needs a person" review items a sample keeps by design (a person signs them off in the app)
REVIEW_ITEMS = {
    "ez6": {"image-of-text-review"},    # the cover is a full-page picture with text in it
}

pytestmark = pytest.mark.skipif(not SAMPLES_DIR, reason="set SAMPLES_DIR to the folder with the sample PDFs")


def _find(pattern):
    hits = sorted(glob.glob(os.path.join(SAMPLES_DIR or "", pattern)))
    if not hits:
        pytest.skip(f"sample not found in SAMPLES_DIR: {pattern}")
    return hits[0]


def metrics(r):
    return {
        "kind": r["kind"],
        "blocks": r["blocks"],
        "original_tokens": r["content_check"]["original_tokens"],
        "images": len(r["alts"]),
        "issues_before": sorted({i["check"] for i in r["before"]["issues"]}),
    }


def _load_baseline():
    if os.path.exists(BASELINE):
        with open(BASELINE) as f:
            return json.load(f)
    return {}


@pytest.mark.parametrize("name", list(SAMPLES))
def test_sample(name, tmp_path):
    from pdfa11y.pipeline import remediate
    pattern, alt, fixes, kind = SAMPLES[name]
    src = _find(pattern)
    r = remediate(src, str(tmp_path), alt_json=os.path.join(SIDE, alt) if alt else None, name=name,
                  fixes_json=os.path.join(SIDE, fixes) if fixes else None, ai=False)

    # 1. the right extractor ran
    assert r["kind"] == kind
    # 2. content fidelity: the text is unchanged, apart from allowed accessibility changes
    if name in KNOWN_TEXT_DIFFERENCES:
        n_unexplained = len(r["content_check"]["unexplained"])
        limit = _load_baseline().get(name, {}).get("unexplained")
        assert os.environ.get("UPDATE_BASELINE") or (limit is not None and n_unexplained <= limit), \
            (n_unexplained, limit, r["content_check"]["unexplained"][:10])
    else:
        assert r["content_check"]["identical"], r["content_check"]["unexplained"][:10]
    assert r["pdf_text_check"]["identical"], r["pdf_text_check"]["differences"][:10]
    # 2b. every change is on the itemized list of allowed accessibility changes
    assert r["allowed_changes_check"]["ok"], r["allowed_changes_check"]["violations"][:10]
    # 2c. title, author, and copyright notices kept (text and metadata)
    assert r["attribution_check"]["ok"], r["attribution_check"]["violations"]
    # 2d. every picture from the original reaches both copies unchanged (or is an allowed page-layout difference)
    assert r["image_check"]["ok"], r["image_check"]["missing"]
    # 3. WCAG 2.1 AA automated checks on the HTML, and reflow at 320 px
    assert "violations" in r["axe"], r["axe"]
    assert r["axe"]["violations"] == [], r["axe"]["violations"]
    assert r["axe"]["reflow"]["textOverflowing"] == 0
    # 4. output PDF: clean re-audit, PDF/UA marker, title, language, alt on every figure
    left = [i for i in r["after_pdf"]["issues"] if i["check"] not in REVIEW_ITEMS.get(name, set())]
    assert left == [], left
    s = r["pdf_structure"]
    assert s["pdfua_identifier"] and s["title"] and s["lang"]
    assert s["figures_with_alt"] == s["figures"]
    # 4b. what YuJa Panorama reports: empty tags, a first heading that isn't H1, skipped levels, reading order
    assert s["empty_tags"] == 0 and s["heading_order_problems"] == 0, s
    assert [j for j in s["reading_order_jumps"] if not j["in_table"]] == [], s["reading_order_jumps"][:5]
    assert s["mcid_order_pages"] == [], s["mcid_order_pages"]
    assert s["nested_link_pages"] == [], s["nested_link_pages"]
    # 5. LMS-checker rules: only source-carried review items
    assert {f["rule"] for f in r["lms"]} <= {"invalid-mailto"}, r["lms"]
    # 6. nothing was sent to an AI model
    assert r["ai"]["requests"] == 0

    # 7. structure hasn't drifted from the accepted baseline
    got = metrics(r)
    if name in KNOWN_TEXT_DIFFERENCES:
        got["unexplained"] = len(r["content_check"]["unexplained"])
    base = _load_baseline()
    if os.environ.get("UPDATE_BASELINE"):
        base[name] = got
        with open(BASELINE, "w") as f:
            json.dump(base, f, indent=1, sort_keys=True)
        return
    assert name in base, "no baseline yet: run once with UPDATE_BASELINE=1"
    exp = base[name]
    assert got["issues_before"] == exp["issues_before"]
    assert got["images"] == exp["images"]
    if kind == "born-digital":
        assert got["blocks"] == exp["blocks"]
        assert got["original_tokens"] == exp["original_tokens"]
    else:  # OCR output can shift slightly between Tesseract versions
        assert abs(got["original_tokens"] - exp["original_tokens"]) <= 0.02 * exp["original_tokens"]
        for k in ("heading", "figure", "table"):
            assert abs(got["blocks"][k] - exp["blocks"][k]) <= max(1, 0.1 * exp["blocks"][k]), (k, got, exp)
