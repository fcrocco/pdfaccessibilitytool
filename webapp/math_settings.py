"""Formula reading (pdfa11y/math_reader.py). The free reader on this computer (pdfa11y/math_rules.py and
pdfa11y/formula_model.py) always runs for documents uploaded with AI allowed, unless ALLOW_AI=0. The admin has one
switch, off by default and saved in DATA_DIR/math_settings.json: the article's own LaTeX from arXiv
(pdfa11y/arxiv_source.py).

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


def save(arxiv: bool) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"arxiv": bool(arxiv)}, f)
    os.replace(tmp, _path())


def arxiv_on() -> bool:
    """The admin's arXiv switch."""
    return settings.allow_ai and bool(saved().get("arxiv"))


def models_installed() -> bool:
    """The free models are set up (without them the free reader uses the page's letters only)."""
    return bool(os.environ.get("MATH_MODEL_GRANITE", "").strip())


def any_on() -> bool:
    """Formulas are read in documents uploaded with AI allowed: always, unless IT turned AI off (ALLOW_AI=0)."""
    return settings.allow_ai


def env_for_jobs() -> dict:
    """MATH_READER "free" runs the free reader, with arXiv first when it's on."""
    return {"MATH_READER": "free" if any_on() else "none", "MATH_ARXIV": "1" if arxiv_on() else "0"}
