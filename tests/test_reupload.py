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


def _doc(blocks):
    from pdfa11y.model import Document
    return Document(title="t", lang="en", blocks=blocks, source_name="x.pdf", source_kind="born-digital")


def test_own_contents_list_and_table_names_are_not_read_twice():
    from pdfa11y.model import Block

    def H(t, lv=2):
        b = Block("heading", text=t, page=1)
        b.level = lv
        return b
    heads = ["Course description", "Grading", "Late work", "Tutoring", "Support", "Schedule"]
    blocks = [H("Syllabus", 1), H("Contents"), H("1 " + heads[0]),
              Block("para", text=" ".join(["2 " + heads[1]] + heads[2:]), page=1),
              H("1 " + heads[0]), Block("para", text="Words.", page=1)]
    blocks += [H("2 " + heads[1])] + [H(h) for h in heads[2:-1]]
    t = Block("table", rows=[["Week", "Topic"], ["1", "Intro"]], page=1)
    blocks += [H(heads[-1]), Block("para", text="Due on Sundays.", page=1), Block("para", text=heads[-1], page=1), t]
    doc = _doc(blocks)
    carried.drop_added(doc)
    kinds = [(b.kind, b.text) for b in doc.blocks]
    toc = [b for b in doc.blocks if b.kind == "toc"]
    assert len(toc) == 1 and toc[0].items == ["1 Course description", "2 Grading"] + heads[2:]
    assert kinds[1] == ("heading", "Contents") and kinds.count(("heading", "1 Course description")) == 1
    assert ("para", "Schedule") not in kinds and doc.blocks[-1] is t        # the table's name, made again
    assert [x["text"] for x in doc.dispositions] == ["Schedule"]

    # a table's title row printed above it as its name ("Armor")
    t2 = Block("table", rows=[["Armor", "", ""], ["Leather", "10 gp", "11"]], page=1)
    doc = _doc([H("Equipment"), Block("para", text="Text.", page=1), H("Armor", 4), t2])
    carried.drop_added(doc)
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["Equipment"]
