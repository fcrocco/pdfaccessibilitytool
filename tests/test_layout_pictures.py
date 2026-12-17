"""Pictures found by the optional layout model on scanned pages (extract_scan._place_model_pictures).

The model itself is not needed here: these tests hand in the boxes it would return and check what happens
to the OCR'd lines around them."""
import io

from PIL import Image

from pdfa11y import extract_scan, layout_model


def _line(text, x0, y0, x1, y1, conf=90, page=1, half=0):
    words = text.split()
    return {"text": text, "words": words, "conf": [conf] * len(words), "x0": x0, "y0": y0, "x1": x1, "y1": y1,
            "h": 20, "page": page, "half": half, "W": 2000, "H": 3000}


def _png():
    b = io.BytesIO(); Image.new("L", (10, 10), 255).save(b, "PNG")
    return b.getvalue()


def _setup(monkeypatch, pictures, halves=None):
    monkeypatch.setattr(extract_scan.ocr_document, "pictures", pictures, raising=False)
    monkeypatch.setattr(extract_scan.ocr_document, "halves",
                        halves or {(1, 0): Image.new("L", (2000, 3000), 255)}, raising=False)
    extract_scan.DISPOSITIONS.clear()


def test_labels_inside_a_picture_are_left_out_and_logged(monkeypatch):
    lines = [_line("A paragraph of real text above the map here.", 100, 100, 1900, 140),
             _line("ALEXANDRIA", 600, 700, 800, 730),            # a map label
             _line("a®@ ~", 900, 900, 960, 930, conf=30),         # marks read as letters
             _line("Fig. 1. Communities visited in fieldwork", 100, 1300, 1500, 1340)]
    _setup(monkeypatch, {(1, 0): [{"box": (100, 600, 1900, 1200), "png": _png(), "also": []}]})
    n = extract_scan._place_model_pictures([(1, 0)], [lines])
    assert n == 1
    assert [L.get("text") for L in lines] == ["A paragraph of real text above the map here.", "",
                                             "Fig. 1. Communities visited in fieldwork"]
    assert lines[1]["figure"] and lines[1]["model_picture"]
    gone = [d["text"] for d in extract_scan.DISPOSITIONS]
    assert gone == ["ALEXANDRIA", "a®@ ~"]
    assert all(d["category"] == "OCR of a picture's labels (the picture is kept as an image)"
               for d in extract_scan.DISPOSITIONS)


def test_real_sentences_inside_a_box_stay_text(monkeypatch):
    lines = [_line("Space Physics and Astronomy for everyone", 200, 1000, 1000, 1040),
             _line("EP-51", 200, 200, 300, 230, conf=60)]
    lines.sort(key=lambda L: L["y0"])
    _setup(monkeypatch, {(1, 0): [{"box": (0, 0, 2000, 3000), "png": _png(), "also": []}]})
    extract_scan._place_model_pictures([(1, 0)], [lines])
    texts = [L["text"] for L in lines]
    assert "Space Physics and Astronomy for everyone" in texts
    assert "EP-51" not in texts


def test_a_box_that_is_mostly_print_is_not_a_picture(monkeypatch):
    lines = [_line(f"This is line {i} of an ordinary block of printed text", 100, 600 + 40 * i, 1900, 630 + 40 * i)
             for i in range(10)]
    before = [L["text"] for L in lines]
    _setup(monkeypatch, {(1, 0): [{"box": (100, 600, 1900, 1000), "png": _png(), "also": []}]})
    assert extract_scan._place_model_pictures([(1, 0)], [lines]) == 0
    assert [L["text"] for L in lines] == before


def test_one_line_of_big_type_is_not_a_picture(monkeypatch):
    lines = [_line("ASTRONOMY", 100, 600, 1900, 1000, conf=95)]
    _setup(monkeypatch, {(1, 0): [{"box": (100, 600, 1900, 1000), "png": _png(), "also": []}]})
    assert extract_scan._place_model_pictures([(1, 0)], [lines]) == 0


def test_a_picture_only_page_keeps_its_picture(monkeypatch):
    lines = []
    _setup(monkeypatch, {(1, 0): [{"box": (100, 100, 1900, 2900), "png": _png(), "also": []}]})
    assert extract_scan._place_model_pictures([(1, 0)], [lines]) == 1
    assert len(lines) == 1 and lines[0]["figure"]
    assert not extract_scan._is_blank(lines)


def test_a_photo_across_the_column_split_clears_both_columns(monkeypatch):
    left = [_line("Satellite", 1500, 500, 1700, 530)]
    right = [_line("antenna", 100, 600, 300, 630), _line("Real text in the right column goes on here.", 100, 2000, 1900, 2040)]
    halves = {(1, 0): Image.new("L", (2000, 3000), 255), (1, 1): Image.new("L", (2000, 3000), 255)}
    _setup(monkeypatch, {(1, 0): [{"box": (1000, 400, 2000, 1500), "png": _png(),
                                   "also": [(1, (0, 400, 900, 1500))]}]}, halves)
    assert extract_scan._place_model_pictures([(1, 0), (1, 1)], [left, right]) == 1
    assert [L["text"] for L in left] == [""]
    assert [L["text"] for L in right] == ["Real text in the right column goes on here."]


def test_small_scans_are_upscaled_before_ocr(monkeypatch):
    # a column narrower than 1,400 pixels is OCR'd at twice its size: the box must be doubled to match
    lines = [_line("label", 400, 400, 500, 430)]
    _setup(monkeypatch, {(1, 0): [{"box": (150, 150, 300, 300), "png": _png(), "also": []}]},
           {(1, 0): Image.new("L", (1000, 1500), 255)})
    assert extract_scan._place_model_pictures([(1, 0)], [lines]) == 1
    assert [L["text"] for L in lines] == [""]


def test_off_without_the_model(monkeypatch, tmp_path):
    monkeypatch.setenv("LAYOUT_MODEL_DIR", str(tmp_path))
    assert not layout_model.available()
    assert layout_model.find_regions(Image.new("L", (100, 100), 255)) == []
    monkeypatch.setenv("LAYOUT_MODEL", "off")
    assert not layout_model.available()


def test_a_cover_picture_keeps_its_clearly_printed_title(monkeypatch):
    lines = [_line("America", 200, 300, 500, 360, conf=93), _line("Space", 200, 400, 500, 460, conf=91),
             _line("Ma®~", 900, 2000, 1000, 2030, conf=40)]
    _setup(monkeypatch, {(1, 0): [{"box": (0, 0, 2000, 3000), "png": _png(), "also": []}]})
    extract_scan._place_model_pictures([(1, 0)], [lines])
    texts = [L["text"] for L in lines]
    assert "America" in texts and "Space" in texts and "Ma®~" not in texts


def test_a_paragraph_continues_past_a_picture_at_the_top_of_the_next_column():
    from pdfa11y.model import Block
    blocks = [Block("para", text="the neutrons would produce radi-", page=4),
              Block("figure", img_bytes=b"x", page=4),
              Block("para", text="ation peaks as it went.", page=4)]
    out = extract_scan._join_page_breaks(blocks)
    assert [b.kind for b in out] == ["para", "figure"]
    assert out[0].text.endswith("radiation peaks as it went.")
