"""The tool's own accessible copy uploaded again, its original gone (pdfa11y/carried.py)."""
import json

from pdfa11y import carried, pipeline
from pdfa11y.render import stamped_source
from pdfa11y.scan_cache import fingerprint

from .conftest import make_pdf


def test_own_copy_carries_its_reading_and_is_read_back(tmp_path):
    src = make_pdf(str(tmp_path / "handout.pdf"))
    side = tmp_path / "alts.json"
    first = pipeline.remediate(src, str(tmp_path / "one"), name="h", ai=False, notice=True)
    key = next(iter(first["alts"]))
    side.write_text(json.dumps({key: {"alt": "Gray placeholder box", "source": "reviewer", "approved": True}}))
    first = pipeline.remediate(src, str(tmp_path / "one"), alt_json=str(side), name="h", ai=False, notice=True)
    copy = first["outputs"]["pdf"]
    assert stamped_source(open(copy, "rb").read()) == (fingerprint(src), True)
    reading = carried.read(copy)
    assert reading["notice"] and [p["alt"] for p in reading["pictures"]] == ["Gray placeholder box"]
    assert reading["pictures"][0]["approved"]

    again = pipeline.remediate(copy, str(tmp_path / "two"), name="h", ai=False, notice=True)
    html = open(again["outputs"]["html"]).read()
    assert html.count("About this accessible copy") == 1            # our cover is left out, a new one added
    assert again["content_check"]["unexplained_count"] == 0
    a = next(iter(again["alts"].values()))
    assert a["alt"] == "Gray placeholder box" and a["source"] == "carried" and a.get("approved")
    assert any("own accessible copy" in n for n in again["notes"])
    assert not (tmp_path / "two" / ".h_without_cover.pdf").exists()

    # without the cover page asked for, the copy is read without one
    none = pipeline.remediate(copy, str(tmp_path / "three"), name="h", ai=False, notice=False)
    assert "About this accessible copy" not in open(none["outputs"]["html"]).read()


def test_picture_match_needs_a_close_and_single_look_alike():
    from PIL import Image
    import io

    def png(color, box=None):
        im = Image.new("L", (64, 48), color)
        if box:
            im.paste(255 - color, box)
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()
    a, b = png(30, (0, 0, 32, 48)), png(30, (32, 0, 64, 48))
    reading = {"pictures": [{"hash": f"{carried.picture_hash(a):016x}", "alt": "left dark"}]}
    assert carried.picture(reading, a)["alt"] == "left dark"
    assert carried.picture(reading, b) is None
