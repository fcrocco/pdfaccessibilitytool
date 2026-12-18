"""Document and passage languages (pdfa11y/language.py) and the language-aware fixes around them."""
import pytest

from pdfa11y import language
from pdfa11y.model import Block
from pdfa11y.verify import tokens

FR = ("La femme apparaît dans l'œuvre de Gilbert Durand sous le signe de la dualité, entre la mère "
      "nourricière et la figure inquiétante qui menace le héros.")
ES = ("En Las ruinas, Luis Cernuda desarrolla y complica su actitud hacia la religión y la historia de "
      "España, a través de una reescritura del pasado.")
EN = ("The Cajun identity changed quickly after the creation of the council, as respondents learned to call "
      "themselves Cajuns and to be proud of it.")

needs_detector = pytest.mark.skipif(not language.available(), reason="Lingua is not installed")


@needs_detector
def test_passages_are_detected():
    assert language.detect(FR) == "fr"
    assert language.detect(ES) == "es"
    assert language.detect(EN) == "en"
    assert language.detect("Table 2") is None                     # too short to tell
    assert language.main_language([FR, FR, EN]) == "fr"


@needs_detector
def test_other_language_passages_get_their_own_lang():
    body = f"<h1>Title</h1>\n<p>{EN}</p>\n<p>{FR}</p>\n<ul><li>{ES}</li></ul>"
    out, counts = language.mark_html(body, "en")
    assert f'<p lang="fr">{FR}</p>' in out and f'<li lang="es">{ES}</li>' in out
    assert f"<p>{EN}</p>" in out and counts == {"fr": 1, "es": 1}


def test_chinese_runs_are_marked_by_script():
    out, counts = language.mark_html('<p>Lesson 1: Hello! 第一课：你好！ <a href="#x">link 中文</a></p>', "en")
    assert '<span lang="zh">第一课：你好！</span>' in out and '<a href="#x">link <span lang="zh">中文</span></a>' in out
    out, _ = language.mark_html("<p>她是中國人。</p>", "en")
    assert out == '<p lang="zh">她是中國人。</p>'
    out, _ = language.mark_html("<p>한국어 문장</p>", "en")
    assert out == '<p lang="ko">한국어 문장</p>'
    # the text itself never changes
    from bs4 import BeautifulSoup
    src = "<p>Read 你好 aloud.</p>"
    assert BeautifulSoup(language.mark_html(src, "en")[0], "lxml").get_text() == "Read 你好 aloud."


def test_cjk_characters_are_one_token_each():
    # a line may break after any character, so the HTML and the PDF are compared character by character
    assert tokens("今天我很忙 hello") == ["今", "天", "我", "很", "忙", "hello"]


@needs_detector
def test_split_words_are_rejoined_only_in_english():
    from pdfa11y.extract_digital import _rejoin_split_words
    es = Block("para", text="Esta cita del autor " + ES)
    en = Block("para", text="The h omepage of the council " + EN)
    _rejoin_split_words([es, en], "es")
    assert "cita del" in es.text                                    # not "citadel"
    assert "homepage" in en.text


def test_o_sub_bullet_counts_as_a_bullet():
    from pdfa11y.verify import content_check
    lines = [(1, 0, 10, 800, "Rules:"), (1, 20, 30, 800, "o an unpronounced i is added to the syllable")]
    html = "<html><body><p>Rules:</p><ul><li>an unpronounced i is added to the syllable</li></ul></body></html>"
    assert content_check(lines, html)["unexplained_count"] == 0
