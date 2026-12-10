"""The image part of the Document Integrity Check: every picture from the original must reach both copies unchanged."""
import base64
import io

import pymupdf
from PIL import Image, ImageDraw, ImageOps

from pdfa11y import verify


def _picture(seed=0, size=(300, 200)):
    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    for i in range(12):
        x = (37 * i + seed * 11) % size[0]
        d.rectangle([x, 10 + 13 * i, x + 60, 40 + 13 * i], fill=((40 * i) % 255, 90, (200 - 15 * i) % 255))
    d.ellipse([20, 120, 120, 190], fill=(200, 30, 30))
    return im


def _png(im):
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def _source(tmp_path, pages=4):
    """A body figure on page 1 and a small logo in the header of every page."""
    doc = pymupdf.open()
    fig, logo = _png(_picture(1)), _png(_picture(5, (120, 40)))
    for p in range(pages):
        page = doc.new_page()
        page.insert_image(pymupdf.Rect(40, 10, 160, 50), stream=logo)
        page.insert_text((72, 120), f"Page {p + 1} text")
        if p == 0:
            page.insert_image(pymupdf.Rect(72, 200, 372, 400), stream=fig)
    path = str(tmp_path / "src.pdf")
    doc.save(path)
    return path


def _copy(tmp_path, pictures, name="out.pdf"):
    """An output HTML string and PDF holding these pictures (as the renderer would, re-encoded as PNG)."""
    html = "".join(f'<img src="data:image/png;base64,{base64.b64encode(_png(p)).decode()}">' for p in pictures)
    doc = pymupdf.open()
    page = doc.new_page()
    for i, p in enumerate(pictures):
        page.insert_image(pymupdf.Rect(40, 40 + 220 * i, 340, 240 + 220 * i), stream=_png(p))
    path = str(tmp_path / name)
    doc.save(path)
    return html, path


def _rendered_figure(src):
    page = pymupdf.open(src)[0]
    r = page.get_image_info()[-1]["bbox"]
    return Image.open(io.BytesIO(page.get_pixmap(clip=pymupdf.Rect(r), dpi=110, alpha=False).tobytes("png"))).convert("RGB")


def test_unchanged_pictures_pass_and_repeated_logo_is_allowed(tmp_path):
    src = _source(tmp_path)
    html, pdf = _copy(tmp_path, [_rendered_figure(src)])
    r = verify.image_check(src, html, pdf)
    assert r["ok"] and r["kept"] == 1 and r["missing"] == []
    assert sum(r["allowed"].values()) == 4          # the header logo on each of the 4 pages


def test_missing_picture_fails(tmp_path):
    src = _source(tmp_path)
    html, pdf = _copy(tmp_path, [])
    r = verify.image_check(src, html, pdf)
    assert not r["ok"] and r["missing"][0]["page"] == 1 and r["missing"][0]["where"] == "both copies"


def test_altered_picture_fails(tmp_path):
    src = _source(tmp_path)
    flipped = ImageOps.mirror(_rendered_figure(src))
    html, pdf = _copy(tmp_path, [flipped])
    assert not verify.image_check(src, html, pdf)["ok"]


def test_picture_in_one_copy_only_fails(tmp_path):
    src = _source(tmp_path)
    html, _ = _copy(tmp_path, [_rendered_figure(src)])
    _, pdf = _copy(tmp_path, [], name="empty.pdf")
    r = verify.image_check(src, html, pdf)
    assert not r["ok"] and r["missing"][0]["where"] == "the PDF"


def test_different_picture_in_its_place_fails(tmp_path):
    src = _source(tmp_path)
    other = _picture(7).resize(_rendered_figure(src).size)
    html, pdf = _copy(tmp_path, [other])
    assert not verify.image_check(src, html, pdf)["ok"]


def test_copy_cut_slightly_wider_still_passes(tmp_path):
    src = _source(tmp_path)
    page = pymupdf.open(src)[0]
    r = pymupdf.Rect(page.get_image_info()[-1]["bbox"]) + (-2, -2, 2, 2)
    wider = Image.open(io.BytesIO(page.get_pixmap(clip=r, dpi=110, alpha=False).tobytes("png"))).convert("RGB")
    html, pdf = _copy(tmp_path, [wider])
    assert verify.image_check(src, html, pdf)["ok"]


def test_scan_page_images_are_allowed(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, stream=_png(_picture(2, (612, 792))))
    src = str(tmp_path / "scan.pdf")
    doc.save(src)
    html, pdf = _copy(tmp_path, [])
    r = verify.image_check(src, html, pdf, scanned=True)
    assert r["ok"] and r["allowed"] == {verify.IMAGE_ALLOWED["scan"]: 1}
