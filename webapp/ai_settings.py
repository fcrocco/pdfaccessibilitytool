"""AI alt-text settings chosen on the app's AI settings page.

Saved in DATA_DIR/ai_settings.json (readable only by the app's user). When that file exists it wins over the
environment variables in .env; when it doesn't, the .env settings apply. IT can lock the page with
AI_SETTINGS_LOCKED=1 (then only .env counts) or turn AI off entirely with ALLOW_AI=0.
"""
from __future__ import annotations
import json
import os

from pdfa11y import providers

from .config import settings


def _path():
    return os.path.join(settings.data_dir, "ai_settings.json")


def locked() -> bool:
    return os.environ.get("AI_SETTINGS_LOCKED", "").strip().lower() in ("1", "true", "yes", "on")


def saved() -> dict | None:
    if locked():
        return None
    try:
        with open(_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save(cfg: dict) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, _path())


def effective() -> dict:
    """The settings in force: the page's saved settings, else .env."""
    if not settings.allow_ai:
        return {"provider": "none"}
    return saved() or providers.env_config()


def provider():
    return providers.from_config(effective())


def available() -> bool:
    return provider().name != "none"


def describe() -> dict:
    return providers.describe(provider())


def env_for_jobs() -> dict:
    """Environment for the engine subprocess, so it uses exactly these settings."""
    return providers.to_env(effective())


def masked_key(cfg: dict) -> str:
    k = cfg.get("api_key") or ""
    return ("•••• " + k[-4:]) if len(k) >= 8 else ("saved" if k else "")
