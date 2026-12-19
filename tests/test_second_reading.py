from PIL import Image, ImageDraw

from pdfa11y.extract_scan import _second_reading


def _cell(draw_fn, size=(60, 30)):
    img = Image.new("L", size, 255)
    draw_fn(ImageDraw.Draw(img))
    return img.convert("RGB")


def test_flat_stroke_is_a_dash():
    img = _cell(lambda d: d.rectangle((10, 14, 40, 16), fill=0))
    assert _second_reading(img, [{"l": 8, "t": 0, "r": 44, "b": 30}])[:2] == ("dash", "—")


def test_upright_stroke_is_a_one():
    img = _cell(lambda d: d.rectangle((25, 4, 29, 26), fill=0))
    assert _second_reading(img, [{"l": 20, "t": 2, "r": 34, "b": 28}])[:2] == ("number", "1")


def test_two_strokes_are_not_a_dash():
    img = _cell(lambda d: (d.rectangle((10, 10, 40, 11), fill=0), d.rectangle((10, 18, 40, 19), fill=0)))
    r = _second_reading(img, [{"l": 8, "t": 0, "r": 44, "b": 30}])
    assert r is None or r[0] != "dash"


def test_empty_cell():
    assert _second_reading(_cell(lambda d: None), [{"l": 5, "t": 5, "r": 50, "b": 25}]) is None
