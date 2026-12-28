"""Speed: AI alt-text drafts are reused for the same PDF, and tiny text icons are named by their own words."""
import json


class Counting:
    name = "local"
    model = "test-model"

    def __init__(self):
        self.calls = 0

    def describe(self, png, prompt, max_tokens=300):
        self.calls += 1
        return json.dumps({"alt": "A bar chart of sales by month", "decorative": False})


def test_same_picture_is_not_sent_twice_for_the_same_pdf():
    from pdfa11y.alt_text import resolve
    p, reuse = Counting(), {}
    imgs = {"a": b"png-a", "b": b"png-b"}
    ctx = {"a": "Caption: Sales", "b": "Caption: Costs"}
    log1 = []
    first = resolve(imgs, None, ctx, {}, provider=p, ai_log=log1, reuse=reuse)
    assert p.calls == 2 and len(reuse) == 2 and first["a"]["source"] == "ai-draft"
    log2 = []
    second = resolve(imgs, None, ctx, {}, provider=p, ai_log=log2, reuse=reuse)
    assert p.calls == 2                                   # nothing sent the second time
    assert second["a"]["alt"] == first["a"]["alt"] and second["a"]["needs_review"]
    assert all(e.get("reused") for e in log2)
    # a different context (the picture moved) is a new request
    resolve({"a": b"png-a"}, None, {"a": "Caption: Other"}, {}, provider=p, ai_log=[], reuse=reuse)
    assert p.calls == 3


def test_icons_with_printed_words_skip_the_ai():
    from pdfa11y.alt_text import resolve
    p = Counting()
    out = resolve({"i1": b"x", "i2": b"y"}, None, {}, {"i1": "icon", "i2": "icon"}, provider=p, ai_log=[],
                  icon_text={"i1": "Post"})
    assert out["i1"] == {"alt": "Post", "decorative": False, "source": "icon-text", "needs_review": True}
    assert p.calls == 1                                   # only the icon without words went to the AI


def test_icon_words_reads_a_button_label():
    import io
    from PIL import Image, ImageDraw, ImageFont
    from pdfa11y.pipeline import icon_words
    im = Image.new("L", (60, 20), 255)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 13)
    except OSError:
        font = ImageFont.load_default()
    ImageDraw.Draw(im).text((6, 2), "Post", fill=0, font=font)
    b = io.BytesIO()
    im.save(b, "PNG")
    assert icon_words(b.getvalue()) == "Post"
    blank = io.BytesIO()
    Image.new("L", (20, 20), 255).save(blank, "PNG")
    assert icon_words(blank.getvalue()) == ""


def test_alt_cache_round_trip(tmp_path, monkeypatch):
    from pdfa11y.pipeline import alt_cache_get, alt_cache_put
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 test")
    monkeypatch.setenv("ALT_CACHE_DIR", str(tmp_path / "cache"))
    fp, drafts = alt_cache_get(str(src))
    assert drafts == {}
    alt_cache_put(fp, {"k": {"alt": "x"}})
    assert alt_cache_get(str(src)) == (fp, {"k": {"alt": "x"}})
    monkeypatch.delenv("ALT_CACHE_DIR")
    assert alt_cache_get(str(src))[1] is None


def test_leaked_latex_spoken_as_words():
    from pdfa11y.alt_text import _plain_speech
    assert _plain_speech("E equals m c^2") == "E equals m c squared"
    assert _plain_speech(r"\alpha_i plus \frac{1}{2}") == "alpha sub i plus fraction 1 2"


def test_dividers_are_decorative_but_boxes_are_not():
    import io
    from PIL import Image
    from pdfa11y.alt_text import _is_rule

    def png(w, h, colour=128, text=False):
        im = Image.new("L", (w, h), colour)
        if text:
            for x in range(0, w, 7):
                im.putpixel((x, h // 2), 0)
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()
    assert _is_rule(png(400, 4))                 # thin line
    assert _is_rule(png(300, 40))                # flat colour bar
    assert not _is_rule(png(100, 80))            # flat colour box: may be a colour key
    assert not _is_rule(png(800, 30, 255, True))  # long banner with marks in it


def test_decorative_in_other_words():
    from pdfa11y.alt_text import parse_reply, _plain_speech
    assert parse_reply('{"alt": "Decorative zigzag divider."}', "figure")["decorative"]
    assert not parse_reply('{"alt": "Arrow bar showing the years 1400 to 1500"}', "figure")["decorative"]
    assert _plain_speech("x plus varepsilon") == "x plus epsilon"
    assert parse_reply('{"alt": "A purple and light blue decorative horizontal divider."}', "figure")["decorative"]
    assert not parse_reply('{"alt": "Map of the Americas with a decorative border"}', "figure")["decorative"]


class Wordy:
    name = "local"
    model = "test-model"

    def __init__(self, short):
        self.prompts, self.short = [], short

    def describe(self, png, prompt, max_tokens=300):
        self.prompts.append(prompt)
        if len(self.prompts) == 1:
            return json.dumps({"alt": "Line chart comparing monthly rainfall in Lafayette, Baton Rouge, and New Orleans "
                                      "from 2010 to 2020, with New Orleans highest in every summer month shown",
                               "description": ""})
        return self.short


def test_long_alt_gets_one_request_for_a_shorter_wording():
    from pdfa11y.alt_text import resolve, ALT_MAX
    p, log = Wordy("Rainfall in three Louisiana cities, 2010 to 2020: New Orleans wettest every summer"), []
    out = resolve({"a": b"png"}, None, {}, {}, provider=p, ai_log=log)["a"]
    assert len(p.prompts) == 2 and "at most 120" in p.prompts[1]
    assert out["alt"].startswith("Rainfall in three") and len(out["alt"]) <= ALT_MAX
    assert out["description"].startswith("Line chart comparing") and not out.get("auto_shortened")
    assert [e["kind"] for e in log] == ["figure", "shorten"]


def test_unusable_shorter_wording_falls_back_to_cutting():
    from pdfa11y.alt_text import resolve, ALT_MAX
    p, log = Wordy("x" * 300), []
    out = resolve({"a": b"png"}, None, {}, {}, provider=p, ai_log=log)["a"]
    assert len(out["alt"]) <= ALT_MAX and out["auto_shortened"] and "unusable" in log[-1]["note"]


def test_codes_follow_the_documents_spelling():
    from pdfa11y.alt_text import _context_codes as f
    assert f("Company code U500 selected", "Enter company code US00 and press Go") == "Company code US00 selected"
    assert f("Year 2020 total", "in 2O20") == "Year 2020 total"
    assert f("Code U500", "codes US00 and U5OO") == "Code U500"     # two ways to read it: left alone
    assert f("Amount 40000000 posted", "post 4000000 to account") == "Amount 4000000 posted"
    assert f("Amount 40000000 posted", "post 4000001 to account") == "Amount 40000000 posted"


def test_shortened_alt_keeps_its_full_wording_with_the_description():
    from pdfa11y.alt_text import _enforce_length
    e = {"alt": "A " + "very " * 30 + "long chart title", "description": "Bars rise each year."}
    _enforce_length(e, "figure")
    assert e["description"].startswith("A very") and e["description"].endswith("Bars rise each year.")


def test_blank_symbol_font_space_is_not_an_icon():
    import io
    from PIL import Image, ImageDraw
    from pdfa11y.extract_digital import _blank_png

    def png(draw):
        im = Image.new("RGB", (40, 50), "white")
        draw(ImageDraw.Draw(im))
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()
    assert _blank_png(png(lambda d: None))
    assert _blank_png(png(lambda d: d.line((38, 10, 38, 40), fill="black", width=2)))   # next symbol's edge only
    assert not _blank_png(png(lambda d: d.ellipse((10, 10, 30, 40), outline="black", width=3)))
    import io as _io
    narrow = Image.new("L", (9, 40), 255)
    for y in range(40):
        narrow.putpixel((0, y), 0); narrow.putpixel((1, y), 135)      # soft edge of the letter before
    b = _io.BytesIO(); narrow.save(b, "PNG")
    assert _blank_png(b.getvalue())


def test_a_set_of_the_same_kind_of_icon_is_treated_alike():
    import io
    from PIL import Image, ImageDraw
    from pdfa11y.alt_text import resolve

    def icon(n):
        im = Image.new("RGB", (60, 80), "white")
        ImageDraw.Draw(im).ellipse((10 + n, 10, 50, 70 - n), fill="black")
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()

    class P:
        name, model = "local", "m"

        def describe(self, png, prompt, max_tokens=300):
            return "DECORATIVE" if png in decor else json.dumps({"alt": "Battle axe icon", "description": ""})
    imgs = {f"i{n}": icon(n) for n in range(6)}
    decor = {imgs["i0"], imgs["i1"], imgs["i2"], imgs["i3"]}
    log = []
    out = resolve(imgs, None, {}, {}, provider=P(), ai_log=log)
    assert all(e["decorative"] for e in out.values())
    assert sum(e.get("kind") == "same-kind icon" for e in log) == 2
    decor = {imgs["i0"]}                            # most described: left as drafted
    out = resolve(imgs, None, {}, {}, provider=P(), ai_log=[])
    assert sum(e["decorative"] for e in out.values()) == 1


def test_one_icon_per_page_set_is_decorative_even_when_most_were_described():
    import io
    from PIL import Image, ImageDraw
    from pdfa11y.alt_text import resolve

    def icon(n):
        im = Image.new("RGB", (60, 80), "white")
        ImageDraw.Draw(im).rectangle((10 + n, 10, 50, 70 - n), fill="black")
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()

    class P:
        name, model = "local", "m"

        def describe(self, png, prompt, max_tokens=300):
            return json.dumps({"alt": "Raised fist icon", "description": ""})
    imgs = {f"i{n}": icon(n) for n in range(5)}
    out = resolve(imgs, None, {}, {}, provider=P(), ai_log=[], pages={f"i{n}": n + 8 for n in range(5)})
    assert all(e["decorative"] for e in out.values())
    out = resolve(imgs, None, {}, {}, provider=P(), ai_log=[], pages={f"i{n}": 3 for n in range(5)})
    assert not any(e["decorative"] for e in out.values())     # a row of symbols on one page: left as drafted


def test_one_per_page_set_takes_in_same_looking_pictures_on_its_pages():
    import io
    from PIL import Image, ImageDraw
    from pdfa11y.alt_text import resolve

    def icon(n):
        im = Image.new("RGB", (60, 80), "white")
        ImageDraw.Draw(im).rectangle((10 + n, 10, 50, 70 - n), fill="black")
        b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()

    class P:
        name, model = "local", "m"

        def describe(self, png, prompt, max_tokens=300):
            return json.dumps({"alt": "Two crossed swords above a paw print" if png == imgs["i9"] else "Fist icon",
                               "description": ""})
    imgs = {f"i{n}": icon(n) for n in range(4)}
    imgs["i9"] = icon(9)
    pages = {"i0": 8, "i1": 9, "i2": 11, "i3": 12, "i9": 10}
    out = resolve(imgs, None, {}, {}, provider=P(), ai_log=[], pages=pages)
    assert all(e["decorative"] for e in out.values())


def test_one_letter_icon_name_is_not_used():
    """A warning triangle read or described as "A" names nothing: a person writes that icon's name."""
    import pytest
    from pdfa11y.alt_text import BadReply, parse_reply
    with pytest.raises(BadReply):
        parse_reply("A", "icon")
    assert parse_reply("Warning", "icon")["alt"] == "Warning"


def test_an_unreadable_reply_is_asked_again_once():
    from pdfa11y.alt_text import resolve

    class Flaky:
        name, model = "local", "m"

        def __init__(self, replies):
            self.replies, self.calls = list(replies), 0

        def describe(self, png, prompt, max_tokens=300):
            self.calls += 1
            return self.replies.pop(0)
    good = json.dumps({"latex": "a=b", "speech": "a equals b"})
    p, log = Flaky(["{ not json at all", good]), []
    out = resolve({"e": b"eq"}, None, {}, {"e": "equation"}, provider=p, ai_log=log)
    assert p.calls == 2 and out["e"]["alt"] == "a equals b" and out["e"]["source"] == "ai-draft"
    assert len(log) == 2 and "error" in log[0] and "Asked again" in log[1]["note"] and "error" not in log[1]
    assert log[0]["reply"] == "{ not json at all" and "reply" not in log[1]   # kept, to see why next time
    # two unreadable replies: left for a person, no third request
    p, log = Flaky(["nope", "still nope"]), []
    out = resolve({"e": b"eq"}, None, {}, {"e": "equation"}, provider=p, ai_log=log)
    assert p.calls == 2 and out["e"]["source"] == "missing" and "error" in log[1]


def test_equation_replies_that_are_nearly_json_are_read():
    from pdfa11y.alt_text import parse_reply
    # a line break inside the LaTeX of a two-line equation
    r = parse_reply('{"latex": "a &= b \\\\\\\\\n c &= d", "speech": "a equals b, c equals d"}', "equation")
    assert r["alt"] == "a equals b, c equals d" and r["latex"].startswith("a &= b")
    # a bare quotation mark in the LaTeX
    r = parse_reply('{"latex": "\\\\text{"x"} = 1", "speech": "x equals 1"}', "equation")
    assert r["alt"] == "x equals 1" and r["latex"] == '\\text{"x"} = 1'


def test_font_commands_in_spoken_equations_are_said_as_styles():
    from pdfa11y.alt_text import _plain_speech
    assert _plain_speech("the mathscr L of x") == "the script L of x"
    assert _plain_speech("\\mathcal{F} sub k") == "script F sub k"
    assert _plain_speech("mathbb R to the n") == "double-struck R to the n"
    assert _plain_speech("mathematics") == "mathematics"


def test_review_entries_of_pictures_that_are_gone_are_set_aside_and_come_back(monkeypatch):
    from webapp import jobs
    store = {"alts": {"fig-a": {"alt": "A chart", "approved": True}, "fig-old": {"alt": "A map", "approved": False}}}
    monkeypatch.setattr(jobs, "load_review", lambda job_id: store)
    monkeypatch.setattr(jobs, "save_review", lambda job_id, review: None)
    # this build cuts the second picture differently: its old entry no longer waits for an approval
    review = jobs.merge_result_into_review("j", {"alts": {"fig-a": {"alt": "x"}, "fig-new": {"alt": "A map, redrawn"}}})
    assert list(review["alts"]) == ["fig-a", "fig-new"] and review["alts"]["fig-a"]["alt"] == "A chart"
    assert review["alts_set_aside"] == {"fig-old": {"alt": "A map", "approved": False}}
    assert all(k in review["alts"] for k in ("fig-a", "fig-new"))
    # a later build has the old picture again: it comes back with what the person wrote
    review = jobs.merge_result_into_review("j", {"alts": {"fig-a": {"alt": "x"}, "fig-old": {"alt": "y"}}})
    assert review["alts"]["fig-old"]["alt"] == "A map" and review["alts_set_aside"] == {"fig-new": review["alts_set_aside"]["fig-new"]}


def test_words_inside_pictures_are_read_once_and_kept(tmp_path, monkeypatch):
    from pdfa11y import pipeline
    calls = []

    def reader(png):
        calls.append(png)
        return "words of " + png.decode()
    kept = {}
    assert pipeline.read_picture_words([b"a", b"b", b"a"], reader, kept) == ["words of a", "words of b", "words of a"]
    assert sorted(calls) == [b"a", b"b"] and len(kept) == 2
    # the same PDF again: nothing is read, and the words are the same
    assert pipeline.read_picture_words([b"b", b"a"], reader, kept) == ["words of b", "words of a"] and len(calls) == 2
    # an icon's words are kept apart from the words of the same bytes as a picture
    assert pipeline.read_picture_words([b"a"], lambda png: "Post", kept, "icon:") == ["Post"]
    # kept in the PDF's own file of drafts, which is deleted with the document
    monkeypatch.setenv("ALT_CACHE_DIR", str(tmp_path))
    fp = "0" * 64
    assert pipeline.alt_cache_words(fp) == {}
    pipeline.alt_cache_put(fp, {}, kept)
    assert pipeline.alt_cache_words(fp) == kept and pipeline.alt_cache_get.__doc__
    pipeline.alt_cache_put(fp, {"k": {"alt": "x"}}, kept)
    import json
    assert set(json.load(open(tmp_path / (fp + ".json")))) == {"fingerprint", "drafts", "words"}
