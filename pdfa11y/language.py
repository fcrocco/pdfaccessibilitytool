"""Which language a document, and each passage in it, is written in, so screen readers pronounce it right
(WCAG 3.1.1 Language of Page, 3.1.2 Language of Parts). Only markup is added: the text never changes.

The optional detector is Lingua (lingua-language-detector, Apache 2.0, offline, about 300 MB). Without it, a
small stop-word count (audit.guess_language) names English, French, German, or Spanish. Runs of Chinese,
Japanese, or Korean characters are found by their script, which needs no detector.
"""
from __future__ import annotations

import html as _html
import re
import threading

# the languages the detector chooses from: a short list keeps it from naming a rare language for odd text
# (pinyin read as Yoruba, a line of numbers as Latin)
CODES = ["en", "fr", "es", "de", "it", "pt", "nl", "la", "zh", "ja", "ko", "ar", "he", "hi", "ru", "uk", "el",
         "pl", "vi", "tr"]
NAMES = {"en": "English", "fr": "French", "es": "Spanish", "de": "German", "it": "Italian", "pt": "Portuguese",
         "nl": "Dutch", "la": "Latin", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "ar": "Arabic",
         "he": "Hebrew", "hi": "Hindi", "ru": "Russian", "uk": "Ukrainian", "el": "Greek", "pl": "Polish",
         "vi": "Vietnamese", "tr": "Turkish"}
# Tesseract's names for the OCR language packs
TESSERACT = {"en": "eng", "fr": "fra", "es": "spa", "de": "deu", "it": "ita", "pt": "por", "nl": "nld", "la": "lat",
             "zh": "chi_sim", "ja": "jpn", "ko": "kor", "ar": "ara", "he": "heb", "hi": "hin", "ru": "rus",
             "uk": "ukr", "el": "ell", "pl": "pol", "vi": "vie", "tr": "tur"}

_lock = threading.Lock()
_detector = None


def _load():
    global _detector
    with _lock:
        if _detector is None:
            try:
                from lingua import IsoCode639_1, LanguageDetectorBuilder
                codes = [getattr(IsoCode639_1, c.upper()) for c in CODES]
                _detector = LanguageDetectorBuilder.from_iso_codes_639_1(*codes).build()
            except Exception:
                _detector = False
        return _detector


def available() -> bool:
    return bool(_load())


def _code(lang) -> str:
    return lang.iso_code_639_1.name.lower()


def detect(text: str, min_chars: int = 40, min_conf: float = 0.75) -> str | None:
    """The language of one passage, or None when it is too short or the detector isn't sure."""
    t = " ".join(_plain(text).split())
    letters = sum(ch.isalpha() for ch in t)
    if letters < min_chars and not _cjk_share(t) > 0.5:
        return None
    det = _load()
    if not det:
        from .audit import guess_language
        return guess_language(t)
    vals = det.compute_language_confidence_values(t)
    if not vals:
        return None
    best = vals[0]
    return _code(best.language) if best.value >= min_conf else None


def main_language(texts: list[str], default: str = "en") -> str:
    """The language most of the document's text is in (by characters), or the default."""
    count = {}
    for t in texts:
        lang = detect(t, min_chars=60, min_conf=0.6)
        if lang:
            count[lang] = count.get(lang, 0) + len(t)
    if not count:
        from .audit import guess_language
        return guess_language(" ".join(texts)) or default
    return max(count, key=count.get)


# ---------------------------------------------------------------- scripts
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\u3000-\u303f\uff00-\uffef]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
# a run of CJK characters, with the CJK punctuation and spaces inside it
_CJK_RUN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]"
                      r"(?:[\u3000-\u303f\uff00-\uffef\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af ]*"
                      r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af\u3000-\u303f\uff00-\uffef])?")


def _cjk_share(t: str) -> float:
    letters = [ch for ch in t if ch.isalpha()]
    return sum(bool(_CJK.match(ch)) for ch in letters) / len(letters) if letters else 0.0


def _script_lang(run: str, main: str) -> str:
    if _HANGUL.search(run):
        return "ko"
    if _KANA.search(run):
        return "ja"
    return "ja" if main == "ja" else "zh"


def _plain(h: str) -> str:
    h = re.sub(r"<(math|script|style)\b.*?</\1>", " ", h, flags=re.S)
    return _html.unescape(re.sub(r"<[^>]+>", " ", h))


# ---------------------------------------------------------------- marking the HTML
_ELEMENT = re.compile(r"<(p|h[1-6]|td|th|caption|figcaption|li|dt|dd|blockquote)(\s[^>]*)?>(.*?)</\1>", re.S)


def mark_html(body: str, main: str) -> tuple[str, dict]:
    """Add lang="..." to each paragraph, heading, cell, or list item written in another language than the
    document, and wrap runs of Chinese, Japanese, or Korean characters in <span lang="..."> inside text in
    another script. Returns the body and a count of passages per language."""
    counts = {}
    has_cjk = bool(_CJK.search(_plain(body)))

    def element(m):
        tag, attrs, inner = m.group(1), m.group(2) or "", m.group(3)
        if "lang=" in attrs or "<li" in inner or "<p" in inner:
            return m.group(0)
        text = _plain(inner)
        lang = None
        latin = len(re.findall(r"[A-Za-z\u00c0-\u024f]", text))
        cjk = len(_CJK.findall(text))
        if cjk and latin <= 0.1 * (latin + cjk):
            lang = _script_lang(text, main)               # all in Chinese, Japanese, or Korean characters
        elif cjk:
            lang = None                                   # mixed: only the CJK runs are marked, below
        elif len(text.strip()) >= 40:
            lang = detect(text)
            if lang == "vi" and has_cjk and main != "vi":
                lang = None                               # pinyin's tone marks look Vietnamese to the detector
        if lang and lang != main:
            counts[lang] = counts.get(lang, 0) + 1
            attrs += f' lang="{lang}"'
        here = lang or main
        if here not in ("zh", "ja", "ko"):
            inner = _wrap_cjk(inner, here, counts)
        return f"<{tag}{attrs}>{inner}</{tag}>"
    return _ELEMENT.sub(element, body), counts


def _wrap_cjk(inner: str, here: str, counts: dict) -> str:
    """Runs of CJK characters in the text between tags (not in attributes, math, or scripts)."""
    if not _CJK.search(inner):
        return inner
    parts = re.split(r"(<math\b.*?</math>|<[^>]+>)", inner, flags=re.S)
    for i in range(0, len(parts), 2):
        def run(m):
            lang = _script_lang(m.group(0), here)
            counts[lang] = counts.get(lang, 0) + 1
            return f'<span lang="{lang}">{m.group(0)}</span>'
        parts[i] = _CJK_RUN.sub(run, parts[i])
    return "".join(parts)
