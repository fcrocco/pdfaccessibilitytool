"""Settings, all from environment variables (see .env.example)."""
from __future__ import annotations
import os
from dataclasses import dataclass, field


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    data_dir: str = field(default_factory=lambda: os.path.abspath(os.environ.get("DATA_DIR", "data")))
    workers: int = field(default_factory=lambda: int(os.environ.get("WORKERS", "1")))
    job_timeout: int = field(default_factory=lambda: int(os.environ.get("JOB_TIMEOUT_SECONDS", "1800")))
    max_upload_mb: int = field(default_factory=lambda: int(os.environ.get("MAX_UPLOAD_MB", "100")))
    retention_days: int = field(default_factory=lambda: int(os.environ.get("RETENTION_DAYS", "30")))
    max_words: int = field(default_factory=lambda: int(os.environ.get("MAX_WORDS", "3000")))
    # AI is off for every document unless the uploader ticks the box, and the box only appears when the
    # server has an AI provider configured (pdfa11y/providers.py) and ALLOW_AI is not turned off.
    allow_ai: bool = field(default_factory=lambda: _bool(os.environ.get("ALLOW_AI"), True))
    username: str = field(default_factory=lambda: os.environ.get("PILOT_USERNAME", ""))
    password: str = field(default_factory=lambda: os.environ.get("PILOT_PASSWORD", ""))
    start_workers: bool = field(default_factory=lambda: _bool(os.environ.get("START_WORKERS"), True))
    site_name: str = field(default_factory=lambda: os.environ.get("SITE_NAME", "PDF Accessibility Remediation (pilot)"))

    @property
    def jobs_dir(self) -> str:
        return os.path.join(self.data_dir, "jobs")

    @property
    def db_path(self) -> str:
        return os.path.join(self.data_dir, "jobs.sqlite3")


settings = Settings()
