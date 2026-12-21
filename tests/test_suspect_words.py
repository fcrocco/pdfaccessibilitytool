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
