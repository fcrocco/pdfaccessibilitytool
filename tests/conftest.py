import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("CHROME", "/usr/bin/google-chrome")
# no arXiv lookups from tests (pdfa11y/arxiv_source.py is tested offline)
os.environ["MATH_ARXIV"] = "0"
# formulas rebuilt from the page's own letters (pdfa11y/math_rules.py) are on in the tool; tests turn them on themselves
os.environ["MATH_RULES"] = "0"

import pytest


@pytest.fixture(autouse=True)
def _forget_remembered_fixes():
    """Each test starts without reviewers' remembered fixes (the same test picture is approved in many tests)."""
    yield
    for d in {os.environ.get("DATA_DIR", "")} - {""}:
        try:
            os.remove(os.path.join(d, "remembered_fixes.json"))
        except OSError:
            pass
    os.environ.pop("REMEMBERED_FIXES", None)


def make_pdf(path, scanned=False):
    """A small born-digital test PDF: a title, two headings, paragraphs, a link and one image."""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 80), "Course Handout", fontsize=22)
    page.insert_text((72, 120), "Introduction", fontsize=15)
    y = 145
    for line in ["This handout explains the weekly reading schedule for the course.",
                 "Students should complete each reading before the class meeting.",
                 "Questions can be sent to the instructor at any time during the term."]:
        page.insert_text((72, y), line, fontsize=11)
        y += 16
    # an image (a filled rectangle rendered to PNG)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 80), 0)
    pix.clear_with(200)
    page.insert_image(pymupdf.Rect(72, 210, 252, 330), pixmap=pix)
    page.insert_text((72, 360), "Assignments", fontsize=15)
    page.insert_text((72, 385), "Each assignment is due at the start of class on its listed date.", fontsize=11)
    doc.set_metadata({"title": ""})
    doc.save(path)
    return path


def reload_webapp():
    """Load the web app again with the settings now in os.environ. Every module of it, not a chosen few: one left
    out (ai_settings, problems, ...) would keep the settings of the test file that loaded it first."""
    import importlib
    import sys
    import webapp.config
    importlib.reload(webapp.config)
    import webapp.main
    rest = sorted(n for n in sys.modules if n.startswith("webapp.") and n not in ("webapp.config", "webapp.main"))
    for _ in range(2):          # twice, so that each one ends up holding the new copy of the others
        for n in rest:
            importlib.reload(sys.modules[n])
    importlib.reload(webapp.main)
