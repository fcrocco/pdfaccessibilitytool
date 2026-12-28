"""Tables on scanned pages, read by the optional table model (extract_scan._place_table).

The model itself is not needed here: a stand-in sorts the OCR'd words into cells by position, as the model
would, and these tests check what happens to the lines, the words, and the numbers to check."""
import pytest
from PIL import Image

from pdfa11y import extract_scan, layout_model, pipeline
from pdfa11y.model import Block, Document

from .test_webapp import app_env  # noqa: F401  (shared fixture)


@pytest.fixture(autouse=True)
def _no_second_look(monkeypatch):
    """The count of numbers settled by a second reading, which reading a whole file starts."""
    monkeypatch.setattr(extract_scan._place_table, "confirmed", [0], raising=False)


def _line(text, x0, y0, x1, y1, conf=90, page=1, half=0, cols=None):
    words = text.split()
    wx = cols or [(x0 + i * 10, x0 + i * 10 + 8) for i in range(len(words))]
    return {"text": text, "words": words, "conf": [conf] * len(words), "wx": wx, "x0": x0, "y0": y0, "x1": x1,
            "y1": y1, "h": 20, "page": page, "half": half, "W": 2000, "H": 3000}


def _row(words, y, conf=90):
    """A table row: one word in each of the columns that start at x = 100, 700, and 1300."""
    xs = [100, 700, 1300][:len(words)]
    return _line(" ".join(words), 100, y, xs[-1] + 100, y + 30, conf=conf,
                 cols=[(x, x + 100) for x in xs])


def _fake_reader(header_rows=1):
    def read(img, tokens):
        tops = sorted({round(t["bbox"]["t"]) for t in tokens})
        cells = {}
        for t in tokens:
            r = tops.index(round(t["bbox"]["t"]))
            c = 0 if t["bbox"]["l"] < 600 else 1 if t["bbox"]["l"] < 1200 else 2
            cells.setdefault((r, c), []).append(t["id"])
        return [{"row": r, "col": c, "rows": 1, "cols": 1, "header": r < header_rows, "ids": ids}
                for (r, c), ids in sorted(cells.items())]
    return read


def _table():
    return {"box": (50, 500, 1500, 800), "scale": 1}


def test_table_words_go_into_cells_and_lookalikes_are_listed(monkeypatch):
    extract_scan.CORRECTIONS.clear()
    monkeypatch.setattr(layout_model, "read_table", _fake_reader())
    lines = [_line("Some text of the article above the table.", 100, 100, 1900, 140),
             _line("TABLE 1", 900, 420, 1050, 450),
             _line("Votes by town", 850, 455, 1100, 485),
             _row(["Town", "Yes", "No"], 520),
             _row(["Alpha", "12", "]"], 580),
             _row(["Beta", "7", "«40"], 640),
             _row(["Gamma", "3", "9"], 700, conf=40),
             _line("Text after the table goes on here.", 100, 900, 1900, 940)]
    img = Image.new("L", (2000, 3000), 255)
    assert extract_scan._place_table(lines, _table(), 1, img) == 1
    assert [L["text"] for L in lines] == ["Some text of the article above the table.", "",
                                         "Text after the table goes on here."]
    t = lines[1]["table"]
    assert t["caption"] == "TABLE 1 Votes by town"
    assert t["header_spans"] == [[("Town", 0, 1), ("Yes", 1, 1), ("No", 2, 1)]]
    # "]" for 1 and a speck before 40 are corrected and logged; the words are otherwise the OCR's own
    assert t["rows"] == [["Alpha", "12", "1"], ["Beta", "7", "40"], ["Gamma", "3", "9"]]
    assert {"category": "OCR correction (look-alike characters)", "before": "]", "after": "1"} in extract_scan.CORRECTIONS
    # every corrected or unsure number is listed to check against the page
    got = {(s["row"], s["column"], s["read_as"], s["changed_to"]) for s in t["suspects"]}
    assert ("Alpha", "No", "]", "1") in got and ("Beta", "No", "«40", "40") in got
    assert ("Gamma", "Yes", "3", "") in got and ("Gamma", "No", "9", "") in got       # low OCR confidence
    assert ("Alpha", "Yes", "12", "") not in got
    # the OCR'd lines are still the original text for the content check
    assert [L["text"] for L in lines[1]["table_lines"]][:3] == ["TABLE 1", "Votes by town", "Town Yes No"]


def test_lines_stay_when_the_model_misses_a_word(monkeypatch):
    monkeypatch.setattr(layout_model, "read_table", lambda img, tokens: None)
    lines = [_row(["Town", "Yes", "No"], 520), _row(["Alpha", "12", "4"], 580), _row(["Beta", "7", "5"], 640)]
    before = [L["text"] for L in lines]
    assert extract_scan._place_table(lines, _table(), 1, Image.new("L", (2000, 3000), 255)) == 0
    assert [L["text"] for L in lines] == before


def test_unit_labels_row_joins_the_header(monkeypatch):
    monkeypatch.setattr(layout_model, "read_table", _fake_reader())
    lines = [_row(["Place", "Lafayette", "Total"], 520), _row(["Definition", "N", "%"], 560),
             _row(["Alpha", "12", "40"], 600), _row(["Beta", "7", "23"], 640), _row(["Gamma", "3", "9"], 680)]
    assert extract_scan._place_table(lines, _table(), 1, Image.new("L", (2000, 3000), 255)) == 1
    t = lines[0]["table"]
    assert len(t["header_spans"]) == 2 and t["header_spans"][1][0] == ("Definition", 0, 1)
    assert t["rows"][0] == ["Alpha", "12", "40"]


def test_reviewer_types_the_printed_number(monkeypatch):
    b = Block("table", rows=[["Alpha", "12", "1"], ["Beta", "7", "40"]], header_rows=0, page=7)
    b.scan_suspects = [{"row": "Alpha", "column": "No", "read_as": "]", "changed_to": "1", "page": 7,
                        "key": "t1-r0-c2", "r": 0, "c": 2}]
    doc = Document(title="t", lang="en", blocks=[b], source_name="x", source_kind="scanned")
    n = pipeline.apply_fixes(doc, {"__table_cells__": {"t1-r0-c2": "11"}})
    assert n == 1 and b.rows[0][2] == "11"
    assert doc.corrections[-1] == {"category": "reviewer proofreading correction (restores printed text)",
                                   "before": "1", "after": "11"}
    assert b.scan_suspects[0]["checked_as"] == "11"


# ---------------------------------------------------------------- web app
def test_job_and_review_pages_list_numbers_to_check(app_env):  # noqa: F811
    import json
    import os
    import re
    from .conftest import make_pdf
    from .test_webapp import csrf, upload
    client, webapp, pdfdir = app_env
    pdf = make_pdf(str(pdfdir / "tables.pdf"))
    job_id = upload(client, pdf).headers["location"].split("/jobs/")[1].split("?")[0]
    assert webapp.db.claim_next() == job_id
    webapp.worker.run_job(job_id)
    job = webapp.db.get(job_id)
    p = os.path.join(webapp.jobs.run_dir(job_id, job["run_no"]), f"{job['short_name']}_result.json")
    r = json.load(open(p))
    r["kind"] = "scanned"
    r["table_suspects"] = [{"table": "TABLE II", "row": "Genealogical", "column": "Lafayette N", "read_as": "]",
                            "changed_to": "1", "page": 8, "key": "t2-r1-c3", "r": 1, "c": 3}]
    json.dump(r, open(p, "w"))
    page = client.get(f"/jobs/{job_id}").text
    assert "1 table number that may be misread" in page and "changed to 1" in client.get(f"/jobs/{job_id}/scanned").text
    assert "Found in This Document" not in client.get(f"/jobs/{job_id}/report").text       # it's in the review step
    review = client.get(f"/jobs/{job_id}/scanned").text
    assert "Check Numbers in Scanned Tables" in review and 'name="table_key_0" value="t2-r1-c3"' in review
    tok = csrf(client)
    form = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', review))
    form.update({"csrf": tok, "table_fix_0": "11"})
    for action in ("approve_all", "save"):
        client.post(f"/jobs/{job_id}/scanned", data={**form, "action": action})
    assert webapp.jobs.load_review(job_id)["table_fixes"] == {"t2-r1-c3": "11"} and webapp.db.get(job_id)["status"] == "review"
    # the printed number goes into a rebuild once the last step is saved
    alts = {k: v for i, key in enumerate(webapp.jobs.load_review(job_id)["alts"]) for k, v in ((f"key_{i}", key), (f"alt_{i}", "A picture"))}
    for action in ("approve_all", "save"):
        client.post(f"/jobs/{job_id}/review", data={"csrf": tok, **alts, "action": action})
    assert webapp.db.get(job_id)["status"] == "queued"


# ---------------------------------------------------------------- answers stay with the reading they were given for
def _table_with_suspect(read_as="1"):
    from pdfa11y import pipeline  # noqa: F401
    from pdfa11y.model import Block, Document
    b = Block("table", rows=[["Acadia", "9", read_as]], page=1)
    b.scan_suspects = [{"key": "t1-r0-c2", "r": 0, "c": 2, "read_as": read_as, "row": "Acadia", "column": "1990", "page": 1}]
    return Document("t", "en", [b], "t.pdf", "scanned"), b


def test_a_checked_number_is_not_given_to_a_cell_that_reads_differently_now():
    from pdfa11y import pipeline
    # the reviewer saw "1" in this cell and typed 11; a later reading puts another number in the same place
    doc, b = _table_with_suspect("47")
    n = pipeline.apply_fixes(doc, {"__table_cells__": {"t1-r0-c2": "11"}, "__table_read__": {"t1-r0-c2": "1"}})
    assert n == 0 and b.rows[0][2] == "47" and "checked_as" not in b.scan_suspects[0]
    # the same reading: the answer is used, as before
    doc, b = _table_with_suspect("1")
    n = pipeline.apply_fixes(doc, {"__table_cells__": {"t1-r0-c2": "11"}, "__table_read__": {"t1-r0-c2": "1"}})
    assert n == 1 and b.rows[0][2] == "11"


def test_stale_table_answers_are_dropped_and_asked_again():
    from webapp import jobs
    review = {"table_fixes": {"t1-r0-c2": "11", "t1-r1-c2": "5", "t9-r0-c1": "3"}}
    jobs.note_table_reads(review, {"table_suspects": [{"key": "t1-r0-c2", "read_as": "1"}, {"key": "t1-r1-c2", "read_as": "S"},
                                                      {"key": "t9-r0-c1", "read_as": "8"}]})
    assert review["table_read"] == {"t1-r0-c2": "1", "t1-r1-c2": "S", "t9-r0-c1": "8"}
    # the next build: one cell reads the same, one reads differently, one table is gone
    gone = jobs.drop_stale_table_answers(review, {"table_suspects": [{"key": "t1-r0-c2", "read_as": "1"},
                                                                     {"key": "t1-r1-c2", "read_as": "6"}]})
    assert sorted(gone) == ["t1-r1-c2", "t9-r0-c1"]
    assert review["table_fixes"] == {"t1-r0-c2": "11"} and review["table_read"] == {"t1-r0-c2": "1"}
