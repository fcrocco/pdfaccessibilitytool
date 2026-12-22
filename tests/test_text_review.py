"""Text the comparison with the original couldn't settle: what the tool puts back itself, what a person is asked about,
and how the answers reach the page (pdfa11y/text_review.py)."""
from pdfa11y import allowed_changes, text_review, verify


def lines(*texts, page=1):
    return [(page, 100 + 14 * i, 110 + 14 * i, 800, t) for i, t in enumerate(texts)]


def wrap(body):
    return f"<html><head><title>T</title></head><body><main>\n{body}\n</main></body></html>"


def test_page_parts_give_back_the_same_page():
    h = wrap('<p>One &amp; <em>two</em><br>three</p><!-- <p>no</p> --><ul><li>four</li></ul><script>if (a<b) {}</script>')
    page = text_review.Page(h)
    assert page.html() == h
    assert [r["text"] for r in page.runs] == ["One & two", "three", "four"]


def test_an_edit_changes_only_its_words_and_keeps_the_markup():
    page = text_review.Page(wrap("<p>The <em>quick</em> fox &amp; the dog\n runs home.</p>"))
    assert page.replace(page.runs[0], "fox & the dog runs", "red fox & the <old> dog walks")
    assert "<p>The <em>quick</em> red fox &amp; the &lt;old&gt; dog\n walks home.</p>" in page.html()


def test_missing_word_is_suggested_in_its_place_and_goes_in_once_approved():
    orig = lines("The report says that the measured value was", "far above the usual limit for this kind of sample.")
    html = wrap("<p>The report says that the value was far above the usual limit for this kind of sample.</p>")
    content = verify.content_check(orig, html)
    assert content["unexplained_count"] == 1
    item, = text_review.items(html, content)
    assert item["how"] == "edit" and item["page"] == 1
    assert "that the measured value was" in item["text"] and "measured" not in item["passage"]
    same, log = text_review.apply(html, [item], {})
    assert same == html and not log                                  # nothing changes until a person approves
    new, log = text_review.apply(html, [item], {item["id"]: {"text": item["text"], "approved": True}})
    assert verify.content_check(orig, new)["identical"] and len(log) == 1


def test_a_lost_line_is_offered_as_its_own_paragraph():
    orig = lines("The first paragraph ends here with a full stop.", "Bring a calculator to every laboratory session.",
                 "The last paragraph follows after that line.")
    html = wrap("<p>The first paragraph ends here with a full stop.</p><p>The last paragraph follows after that line.</p>")
    item, = text_review.items(html, verify.content_check(orig, html))
    assert item["how"] == "add" and item["text"] == "Bring a calculator to every laboratory session."
    new, _ = text_review.apply(html, [item], {item["id"]: {"text": item["text"], "approved": True}})
    assert "stop.</p>\n<p>Bring a calculator to every laboratory session.</p>" in new
    assert verify.content_check(orig, new)["identical"]
    left_out, log = text_review.apply(html, [item], {item["id"]: {"text": "", "approved": True}})
    assert left_out == html and not log


def test_form_label_and_cut_word_are_put_back_without_asking():
    orig = lines("Your occupation ", "The settlers had voyaged farther west", "than any others before them.")
    html = wrap('<div class="form-field"><input type="text" name="a" aria-label="Your occupation" title="Your occupation"></div>'
                "<p>The settlers had voyaged far-</p><p>A sidebar.</p><p>ther west than any others before them.</p>")
    orig += lines("A sidebar.", page=2)
    content = verify.content_check(orig, html)
    new, done = text_review.put_back(html, content)
    assert sorted(done) == ["Your occupation", "farther"]
    assert '<span class="field-label">Your occupation</span>' in new and "voyaged farther</p>" in new
    assert verify.content_check(orig, new)["identical"]


def test_changes_that_are_not_allowed_are_taken_back():
    html = wrap('<p>One.</p><p data-a11y="added">Not the <b>author’s</b> words.</p>'
                '<p><span data-a11y-original="five &amp; six">56</span> stay.</p>')
    bad = allowed_changes.check(html)
    assert len(bad["violations"]) == 2
    new = allowed_changes.undo(html, bad["violations"])
    assert "author’s" not in new and "five &amp; six stay." in new.replace("</p>", "")
    assert allowed_changes.check(new)["ok"]


def test_a_real_loss_is_never_called_moved_or_set_apart():
    orig = lines("The dose is 5 mg for a child and 50 mg for an adult.", "Never give more than two doses in one day.")
    gone = wrap("<p>The dose is 5 mg for a child and mg for an adult.</p><p>Never give more than two doses in one day.</p>")
    assert [u["token"] for u in verify.content_check(orig, gone)["unexplained"]] == ["50"]
    swapped = wrap("<p>The dose is 5 mg for a child and 50 mg for an adult.</p><p>Never give more than ten doses in one day.</p>")
    assert {u["token"] for u in verify.content_check(orig, swapped)["unexplained"]} == {"two", "ten"}


def test_map_letters_are_set_apart_but_a_formula_letter_is_not():
    words = "West Africa in the fourteenth century was home to many kingdoms and trading cities."
    html = wrap(f"<p>{words}</p>")
    cats = verify.content_check(lines("N", "W", "E", "S", words), html)
    assert cats["identical"] and cats["allowed_differences"][verify.SET_APART] == 4
    assert not verify.content_check(lines("= 2 × ", "V", words), html)["identical"]
