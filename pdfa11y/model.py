"""Shared data model: audit issues and the intermediate document model."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Optional

SEVERITY_ORDER = {"critical": 0, "serious": 1, "moderate": 2, "minor": 3}


@dataclass
class Issue:
    check: str            # machine id, e.g. "figure-alt"
    wcag: str             # e.g. "1.1.1 Non-text Content (A)"
    severity: str         # critical | serious | moderate | minor
    message: str          # human-readable finding
    count: int = 1
    pages: list = field(default_factory=list)
    detail: str = ""

    def to_dict(self):
        return asdict(self)


# ---------- Intermediate document model (what remediation builds) ----------

@dataclass
class Block:
    kind: str                       # heading | para | list | table | figure | aside | toc
    text: str = ""
    level: int = 0                  # heading level
    items: list = field(default_factory=list)       # list items (str) or toc entries
    ordered: bool = False
    rows: list = field(default_factory=list)        # table rows: list[list[str]]
    header_rows: int = 0
    caption: str = ""
    img_bytes: Optional[bytes] = None
    img_ext: str = "png"
    img_id: str = ""
    alt: str = ""
    alt_source: str = ""            # ai | reviewer | caption | decorative | missing
    decorative: bool = False
    page: int = 0                   # source page (1-based)
    needs_review: bool = False
    review_note: str = ""
    html: str = ""                  # paragraph text with inline markup (links, bold, inline icons)


@dataclass
class Document:
    title: str
    lang: str
    blocks: list
    source_name: str
    source_kind: str                # born-digital | scanned
    notes: list = field(default_factory=list)   # remediation notes for the report
    dispositions: list = field(default_factory=list)  # original text rightly absent from the copy, with the reason
    corrections: list = field(default_factory=list)   # OCR corrections (scans): {"category","before","after"}
    raw_lines: list = field(default_factory=list)     # scans: raw OCR lines, the "original" for the content check
