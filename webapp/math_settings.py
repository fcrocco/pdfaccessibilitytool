"""The admin's three switches for math reading (pdfa11y/math_reader.py), saved in DATA_DIR/math_settings.json:
the article's own LaTeX from arXiv (pdfa11y/arxiv_source.py), the free formula reader on this computer
(pdfa11y/math_rules.py and pdfa11y/formula_model.py), and the Marker model on this computer. All are off by default.
With Marker and the free reader both on, Marker is used.

The free reader rebuilds formulas from the page's own letters, then reads the equations still shown as pictures
with free models (IBM Granite-Docling and CodeFormulaV2) when they are installed: MATH_MODEL_PYTHON,
MATH_MODEL_GRANITE, and MATH_MODEL_CODEFORMULA in .env (docs/SETUP-IT.md). Without them it still rebuilds what
the page's letters allow.

Marker needs the math-reading program (Marker) installed in its own Python environment, named in
.env as MATH_READER_CMD (with any extra arguments in MATH_READER_ARGS). Marker's model weights are free for
research and personal use; other use needs a license from its maker, so the admin decides when to turn it on.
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


def save(marker: bool, arxiv: bool, free: bool = False) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        # "enabled" is the older name for the Marker switch, kept so an older copy of the tool reads it the same way
        json.dump({"marker": bool(marker), "arxiv": bool(arxiv), "free": bool(free), "enabled": bool(marker)}, f)
    os.replace(tmp, _path())


def program() -> str:
    return os.environ.get("MATH_READER_CMD", "").strip()


def installed() -> bool:
    p = program()
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def switched_on() -> bool:
    """The admin's Marker switch (saved as "enabled" before the two switches were separate)."""
    cfg = saved()
    return bool(cfg.get("marker", cfg.get("enabled")))


def enabled() -> bool:
    """Marker can read formulas: switched on, and installed."""
    return switched_on() and installed()


def arxiv_on() -> bool:
    """The admin's arXiv switch. Settings saved before it existed had it on whenever math reading was on."""
    cfg = saved()
    return bool(cfg.get("arxiv", cfg.get("enabled", False)))


def free_on() -> bool:
    """The admin's switch for the free formula reader."""
    return bool(saved().get("free"))


def models_installed() -> bool:
    """The free models are set up (without them the free reader uses the page's letters only)."""
    return bool(os.environ.get("MATH_MODEL_GRANITE", "").strip())


def any_on() -> bool:
    """Formulas are read at all: by Marker, by the free reader, from arXiv, or a mix."""
    return enabled() or free_on() or arxiv_on()


def env_for_jobs() -> dict:
    """MATH_READER "marker" runs Marker (and arXiv when MATH_ARXIV is on); "free" the free reader (and arXiv
    first when it's on); "arxiv" uses arXiv alone. The page's-letters rules run with any of them."""
    reader = "marker" if enabled() else "free" if free_on() else "arxiv" if arxiv_on() else "none"
    return {"MATH_READER": reader, "MATH_ARXIV": "1" if arxiv_on() else "0"}
