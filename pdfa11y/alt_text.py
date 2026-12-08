"""Alternative text for figures and inline icons.

Resolution order for each image key:
  1. Reviewed sidecar JSON (<name>.alt.json) – human-approved text always wins.
  2. An AI provider (see providers.py: Claude API, or a self-hosted model behind an
     OpenAI-compatible endpoint), only when the document is allowed to use AI. Every draft is
     flagged for human review, and every request is logged.
  3. Placeholder – "description needed", flagged as a blocking review item.
"""
from __future__ import annotations
import json
import os
import re

PROMPT_FIGURE = """You are writing alt text for an image in a course document that must meet WCAG 2.1 AA.
Context (text just before the image, or its caption): {ctx}
Reply with JSON only: {{"alt": "...", "description": "..."}}
- "alt": the image's PURPOSE in this context, at most 120 characters (LMS checkers flag longer alt text).
  Screenshots: name the screen and the key value or highlighted element. Charts: the main finding. No "Image of".
- "description": only for complex images (charts, diagrams, data-dense screens) - the full detail a reader needs,
  1-4 sentences; otherwise "".
If the image is purely decorative (logo repeated, ornament), reply exactly: DECORATIVE"""

ALT_MAX = 120


def short_alt(text: str, limit: int = ALT_MAX) -> str:
    """Shorten alt text at a natural boundary (label before ':' / first sentence / last clause that fits)."""
    t = " ".join(text.split())
    if len(t) <= limit:
        return t
    m = re.match(r"^(.{25,%d}?)[.:;](\s|$)" % (limit - 1), t)
    if m:
        return m.group(1).strip() + "."
    cut = t[:limit - 1]
    for sep in ("; ", ", ", " "):
        k = cut.rfind(sep)
        if k > 40:
            return cut[:k].rstrip(",;") + "\u2026"
    return cut + "\u2026"

PROMPT_ICON = """This small image is an inline icon/button inside a sentence of software instructions:
"{ctx}"
Reply with ONLY the short accessible name a screen reader should announce in that sentence (1-4 words,
e.g. "Go button", "Value help", "Save"). If it is purely decorative, reply exactly: DECORATIVE"""


PROMPT_EQUATION = """This image is a numbered display equation from a scientific article. Context: "{ctx}"
Reply with JSON only: {{"latex": "<LaTeX for the equation, without the equation number>",
"speech": "<how a screen reader should say it in plain English, e.g. 'a equals 1 over n times n minus 1, ...'>"}}"""


def load_sidecar(path):
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def resolve(images: dict, sidecar_path: str | None, contexts: dict | None = None, kinds: dict | None = None,
            provider=None, ai_log: list | None = None):
    """images: key -> png bytes. Returns key -> {"alt", "decorative", "source", "needs_review"}.

    provider: an object from pdfa11y.providers (or None for no AI). Every request sent to it is
    recorded in ai_log (what was sent, never the reply's content), so a reviewer can see exactly what
    left the server for each document.
    """
    contexts, kinds = contexts or {}, kinds or {}
    side = load_sidecar(sidecar_path)
    if provider is None:
        from .providers import from_env
        provider = from_env()            # command-line use: honours ALT_PROVIDER / ANTHROPIC_API_KEY
    out = {}
    for key, png in images.items():
        if key in side:
            e = side[key]
            out[key] = {"alt": e.get("alt", ""), "decorative": bool(e.get("decorative")),
                        "source": e.get("source", "reviewer"), "needs_review": bool(e.get("needs_review", False))}
            if e.get("latex"):
                out[key]["latex"] = e["latex"]
            if e.get("description"):
                out[key]["description"] = e["description"]
            if e.get("approved"):
                out[key]["approved"] = True
            _enforce_length(out[key], kinds.get(key))
            continue
        if provider is not None and getattr(provider, "name", "none") != "none":
            kind = kinds.get(key)
            prompt = (PROMPT_ICON if kind == "icon" else PROMPT_EQUATION if kind == "equation" else PROMPT_FIGURE
                      ).format(ctx=contexts.get(key, "")[:600])
            if ai_log is not None:
                import datetime
                ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                               "provider": provider.name, "model": getattr(provider, "model", ""),
                               "image_key": key, "kind": kind or "figure", "image_bytes": len(png or b""),
                               "context_sent": contexts.get(key, "")[:600]})
            try:
                txt = provider.describe(png, prompt, max_tokens=300).strip()
                if kind == "equation":
                    js = json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
                    out[key] = {"alt": js["speech"], "latex": js["latex"], "decorative": False,
                                "source": "ai-draft", "needs_review": True}
                    continue
                dec = txt.upper().startswith("DECORATIVE")
                alt, desc = txt, ""
                if not dec and "{" in txt and kind != "icon":
                    try:
                        js = json.loads(txt[txt.index("{"):txt.rindex("}") + 1])
                        alt, desc = js.get("alt", ""), js.get("description", "")
                    except Exception:
                        pass
                out[key] = {"alt": "" if dec else alt, "decorative": dec, "source": "ai-draft", "needs_review": True}
                if desc:
                    out[key]["description"] = desc
                _enforce_length(out[key], kind)
                continue
            except Exception as e:  # network/API failure -> placeholder
                if ai_log is not None:
                    ai_log[-1]["error"] = str(e)[:300]
        out[key] = {"alt": "", "decorative": False, "source": "missing", "needs_review": True}
    return out


def _enforce_length(entry, kind):
    """Alt text over the LMS limit keeps its full text as a long description and gets a shortened alt."""
    if kind == "equation" or entry.get("decorative"):
        return
    alt = entry.get("alt") or ""
    if len(alt) > ALT_MAX:
        entry.setdefault("description", alt)
        entry["alt"] = short_alt(alt)
        entry["needs_review"] = True
        entry["auto_shortened"] = True
