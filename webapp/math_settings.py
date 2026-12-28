"""The admin's two switches for math reading (pdfa11y/math_reader.py), saved in DATA_DIR/math_settings.json:
the article's own LaTeX from arXiv (pdfa11y/arxiv_source.py), and the free formula reader on this computer
(pdfa11y/math_rules.py and pdfa11y/formula_model.py). Both are off by default.

The free reader rebuilds formulas from the page's own letters, then reads the equations still shown as pictures
with free models (IBM Granite-Docling and CodeFormulaV2) when they are installed: MATH_MODEL_PYTHON,
MATH_MODEL_GRANITE, and MATH_MODEL_CODEFORMULA in .env (docs/SETUP-IT.md). Without them it still rebuilds what
the page's letters allow.
"""
from __future__ import annotations
import json
import os

from .config import settings


def _path():
    return os.path.join(settings.data_dir, "math_settings.json")


def saved() -> dict:
    try:
        with open(_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save(arxiv: bool, free: bool = False) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"arxiv": bool(arxiv), "free": bool(free)}, f)
    os.replace(tmp, _path())


def arxiv_on() -> bool:
    """The admin's arXiv switch."""
    return bool(saved().get("arxiv"))


def free_on() -> bool:
    """The admin's switch for the free formula reader."""
    return bool(saved().get("free"))


def models_installed() -> bool:
    """The free models are set up (without them the free reader uses the page's letters only)."""
    return bool(os.environ.get("MATH_MODEL_GRANITE", "").strip())


def any_on() -> bool:
    """Formulas are read at all: by the free reader, from arXiv, or both."""
    return free_on() or arxiv_on()


def env_for_jobs() -> dict:
    """MATH_READER "free" runs the free reader (and arXiv first when it's on); "arxiv" uses arXiv alone. The
    page's-letters rules run with either."""
    reader = "free" if free_on() else "arxiv" if arxiv_on() else "none"
    return {"MATH_READER": reader, "MATH_ARXIV": "1" if arxiv_on() else "0"}
