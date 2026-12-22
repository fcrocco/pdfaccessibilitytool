"""The proofreading list of possible OCR misreads (scans)."""
from pdfa11y.model import Block, Document
from pdfa11y.pipeline import suspect_words


def _doc(*texts):
    return Document(title="t", lang="en", blocks=[Block("para", text=t) for t in texts], source_name="x",
                    source_kind="scanned")


def test_accented_words_are_whole_words():
    words = [s["word"] for s in suspect_words(_doc("The harbor log mentions a soufflé and the old connexion."))]
    assert "souffl" not in words
    assert "connexion" in words                          # a plain unknown word is still a question


def test_french_quote_in_english_checked_against_french():
    french = ("Les chiffres du mois d’août me semblent justes, car le vent du sud a soufflé toute la semaine "
              "sur les marées du port, et la communauté le savait.")
    english = "The townsmen called it la fête du village, and the communauté joined the procession that year."
    words = [s["word"] for s in suspect_words(_doc(french, english))]
    assert "communauté" not in words and "fête" not in words
    words = [s["word"] for s in suspect_words(_doc(french, "The OCR read siécle where the page has another word."))]
    assert "siécle" in words                             # a wrong accent is a misread in any language


def test_word_pictures_show_the_word_where_it_was_read():
    """The reviewer sees the printed word itself, so nobody has to open the original."""
    import io
    from PIL import Image
    from pdfa11y import extract_scan
    page = Image.new("L", (800, 400), 255)
    page.paste(0, (300, 100, 380, 120))                       # "word" on the first line
    line = lambda y, words: {"page": 3, "half": 0, "W": 1600, "words": words, "noise": False, "y0": 2 * y, "y1": 2 * y + 40,
                             "wx": [(200 * k, 200 * k + 160) for k in range(len(words))]}
    before = getattr(extract_scan.ocr_document, "halves", {}), getattr(extract_scan.ocr_document, "read_lines", [])
    try:
        extract_scan.ocr_document.halves = {(3, 0): page}
        extract_scan.ocr_document.read_lines = [line(100, ["one", "two", "three", "worb,", "regional-"]),
                                                line(200, ["ization", "far", "away", "worb"])]
        hit, broken, gone = extract_scan.word_pictures([("worb", "two three worb regional"), ("regionalization", ""), ("zebra", "")])
    finally:
        extract_scan.ocr_document.halves, extract_scan.ocr_document.read_lines = before
    assert hit[0] == 3 and broken and gone is None
    shown = Image.open(io.BytesIO(hit[1])).convert("L")
    assert shown.width > shown.height and min(shown.getdata()) < 40      # the black mark, not the empty second line
