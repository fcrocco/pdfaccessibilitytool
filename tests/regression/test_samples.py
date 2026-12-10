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
}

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
        "parts": len(r["parts"]),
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
    assert r["content_check"]["identical"], r["content_check"]["unexplained"][:10]
    if r["parts_content_check"] is not None:
        assert r["parts_content_check"]["identical"], r["parts_content_check"]["unexplained"][:10]
    assert r["pdf_text_check"]["identical"], r["pdf_text_check"]["differences"][:10]
    # 2b. every change is on the itemized list of allowed accessibility changes
    assert r["allowed_changes_check"]["ok"], r["allowed_changes_check"]["violations"][:10]
    if r["parts_allowed_changes_check"] is not None:
        assert r["parts_allowed_changes_check"]["ok"], r["parts_allowed_changes_check"]["violations"][:10]
    # 2c. title, author and copyright notices kept (text and metadata)
    assert r["attribution_check"]["ok"], r["attribution_check"]["violations"]
    # 3. WCAG 2.1 AA automated checks on the HTML, and reflow at 320 px
    assert "violations" in r["axe"], r["axe"]
    assert r["axe"]["violations"] == [], r["axe"]["violations"]
    assert r["axe"]["reflow"]["textOverflowing"] == 0
    for p in r["parts"]:
        assert p["axe_violations"] == 0, p
        assert not [f for f in p["lms"] if f["severity"] in ("major", "serious", "minor")], p["lms"]
    # 4. output PDF: clean re-audit, PDF/UA marker, title, language, alt on every figure
    left = [i for i in r["after_pdf"]["issues"] if i["check"] not in REVIEW_ITEMS.get(name, set())]
    assert left == [], left
    s = r["pdf_structure"]
    assert s["pdfua_identifier"] and s["title"] and s["lang"]
    assert s["figures_with_alt"] == s["figures"]
    # 5. LMS-checker rules: only the length advisory (handled by the parts) and source-carried review items
    assert {f["rule"] for f in r["lms"]} <= {"content-length", "invalid-mailto"}, r["lms"]
    # 6. nothing was sent to an AI model
    assert r["ai"]["requests"] == 0

    # 7. structure hasn't drifted from the accepted baseline
    got = metrics(r)
    base = _load_baseline()
    if os.environ.get("UPDATE_BASELINE"):
        base[name] = got
        with open(BASELINE, "w") as f:
            json.dump(base, f, indent=1, sort_keys=True)
        return
    assert name in base, "no baseline yet: run once with UPDATE_BASELINE=1"
    exp = base[name]
    assert got["issues_before"] == exp["issues_before"]
    assert got["parts"] == exp["parts"]
    assert got["images"] == exp["images"]
    if kind == "born-digital":
        assert got["blocks"] == exp["blocks"]
        assert got["original_tokens"] == exp["original_tokens"]
    else:  # OCR output can shift slightly between Tesseract versions
        assert abs(got["original_tokens"] - exp["original_tokens"]) <= 0.02 * exp["original_tokens"]
        for k in ("heading", "figure", "table"):
            assert abs(got["blocks"][k] - exp["blocks"][k]) <= max(1, 0.1 * exp["blocks"][k]), (k, got, exp)
