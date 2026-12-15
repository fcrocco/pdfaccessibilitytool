"""Audit false positives: short reflowed pages and full-page figures that have alt text."""
import base64
import io

import pymupdf
import pytest
from PIL import Image, ImageDraw

from pdfa11y.audit import audit_pdf


def _png(w=850, h=1100, text="CHARACTER SHEET"):
    im = Image.new("RGB", (w, h), (245, 240, 230))
    d = ImageDraw.Draw(im)
    d.rectangle((40, 40, w - 40, h - 40), outline=(0, 0, 0), width=6)
    d.text((80, 80), text, fill=(0, 0, 0))
    b = io.BytesIO(); im.save(b, "PNG")
    return b.getvalue()


def checks(path):
    return {i["check"]: i for i in audit_pdf(path)["issues"]}


def test_short_reflowed_last_page_is_not_flagged(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "A long first page of ordinary text that a screen reader can read. " * 2, fontsize=10)
    doc.new_page().insert_text((72, 72), "9. England.", fontsize=11)   # what reflowing leaves on the last page
    path = str(tmp_path / "short.pdf"); doc.save(path)
    assert "no-text-layer" not in checks(path)


def test_untagged_full_page_scan_is_still_flagged(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_image(p.rect, stream=_png())
    path = str(tmp_path / "scan.pdf"); doc.save(path)
    c = checks(path)
    assert c["no-text-layer"]["severity"] == "critical"
    assert c["image-of-text"]["severity"] == "serious"


def test_full_page_figure_with_alt_text_is_an_advisory(tmp_path):
    from weasyprint import HTML
    src = "data:image/png;base64," + base64.b64encode(_png()).decode()
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Sheet</title>
    <style>@page {{ size: Letter; margin: 0 }} body {{ margin: 0 }} img {{ display: block; width: 8.5in; height: 11in }}</style>
    </head><body><figure style="margin:0"><img src="{src}" alt="Character sheet form with name, class and level fields">
    </figure></body></html>"""
    path = str(tmp_path / "figure.pdf")
    HTML(string=html).write_pdf(path, pdf_variant="pdf/ua-1")
    c = checks(path)
    assert "no-text-layer" not in c and "image-of-text" not in c
    assert c["image-of-text-review"]["severity"] == "minor"
    assert "Needs a person" in c["image-of-text-review"]["message"]
    info = audit_pdf(path)["info"]
    assert info["figure_pages"] == [1] and info["scanned_pages"] == 1     # routing unchanged


def test_equation_copied_as_vector_only_inside_its_box(monkeypatch):
    import pymupdf
    from pdfa11y import extract_digital as ed
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Words above the equation", fontsize=11)
    page.insert_text((150, 200), "x = y + 1", fontsize=11)
    box = pymupdf.Rect(140, 185, 260, 206)
    monkeypatch.setenv("EQUATION_IMAGES", "vector")
    svg = ed.equation_image(page, box)
    assert svg.lstrip().startswith(b"<svg") and b"<use" in svg       # drawn letters, no text
    full = page.get_svg_image(text_as_path=True).encode()
    assert len(svg) < len(full)                                        # the words above were left out
    assert ed._preview(page, box, svg)[:4] == b"\x89PNG"              # a picture for review and the web page
    monkeypatch.setenv("EQUATION_IMAGES", "light")
    assert ed.equation_image(page, box)[:4] == b"\x89PNG"
