"""The admin's switch for math reading (pdfa11y/math_reader.py), saved in DATA_DIR/math_settings.json.

Off by default. It needs the math-reading program (Marker) installed in its own Python environment, named in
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


def save(enabled: bool, arxiv: bool = True) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"enabled": bool(enabled), "arxiv": bool(arxiv)}, f)
    os.replace(tmp, _path())


def program() -> str:
    return os.environ.get("MATH_READER_CMD", "").strip()


def installed() -> bool:
    p = program()
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def switched_on() -> bool:
    return bool(saved().get("enabled"))


def enabled() -> bool:
    return switched_on() and installed()


def arxiv_on() -> bool:
    """Look for the article's own LaTeX on arXiv (on unless the admin turned it off)."""
    return bool(saved().get("arxiv", True))


def env_for_jobs() -> dict:
    return {"MATH_READER": "marker" if enabled() else "none", "MATH_ARXIV": "1" if arxiv_on() else "0"}
