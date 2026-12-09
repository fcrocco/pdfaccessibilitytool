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

PROMPT_FIGURE = """You write alt text for one image in a university course document. A student who cannot see
the image will hear your text read aloud by a screen reader, right after the text around the image.
Context (the image's caption and/or the text near it): {ctx}

Reply with JSON only, no other words: {{"alt": "...", "description": "..."}}

"alt" - one plain sentence, ideally under 100 characters and NEVER over 120, ending with a period.
- Say what a sighted student learns from the image here (its purpose), not every visual detail.
- Do not start with "Image of", "Picture of", "Photo of", "Graphic of", "Screenshot of" or "This image shows": the
  screen reader already says "image". For a screenshot, start with the screen's name. Name the kind of image only
  for charts, diagrams and maps ("Bar chart:", "Map of").
- Do not repeat the caption. If the caption already names the image, add what the caption does not say.
- Copy any important words or numbers shown in the image exactly. Never invent values, names or labels you
  cannot read; do not guess who a person is unless the context names them.
- No opinions or styling words ("beautiful", "colorful", "blue box") unless the color or style carries meaning.
"description" - most images need none: use "" for photos, illustrations, logos, icons, symbols and simple
screens. Only for complex images, give the detail the alt text leaves out, in 1-4 sentences:
- Charts and graphs: chart type, what each axis measures (with units), each series, the key values and the trend.
- Diagrams, flowcharts, processes: the parts or steps in order and how they connect.
- Screenshots: the screen's name and the fields, values or buttons the surrounding text refers to.
- Maps, tables or text shown as a picture: the data or text a reader needs.
- Math inside an image: say it in words ("x squared plus 1").
If the image adds no information (a border, ornament, divider, background, or a logo already named in the text),
reply with the single word DECORATIVE instead of JSON. Never put DECORATIVE inside the JSON.

Examples (style only; they are not about this image):
{{"alt": "Line graph: U.S. median rent rose from about $600 in 2000 to about $1,300 in 2022.", "description":
"Line graph of median monthly rent in U.S. dollars (y-axis, 0 to 1,500) by year (x-axis, 2000 to 2022). Rent
rises steadily, dips slightly in 2009 and 2010, and climbs fastest after 2020."}}
{{"alt": "Create Sales Order screen with Customer 1000 and Order Type OR filled in.", "description": ""}}
{{"alt": "Water cycle diagram: evaporation, condensation, precipitation and collection in a loop.", "description":
"Diagram of the water cycle. Sun heats the ocean (evaporation), vapor rises and forms clouds (condensation),
rain and snow fall (precipitation), and water flows through rivers back to the ocean (collection)."}}
{{"alt": "Students working in pairs at laptops in a computer lab.", "description": ""}}"""

ALT_MAX = 120
# Reply length limits. Figures reply with JSON that can carry a 1-4 sentence description, and some
# self-hosted models are wordy, so they get room; icons answer in a few words. ALT_MAX_TOKENS overrides.
MAX_TOKENS = {"icon": 100, "figure": 800, "equation": 800}


def _max_tokens(kind):
    try:
        return int(os.environ["ALT_MAX_TOKENS"])
    except (KeyError, ValueError):
        return MAX_TOKENS.get(kind or "figure", 800)


class BadReply(Exception):
    pass


def _unfence(txt: str) -> str:
    """Drop Markdown code fences (```json ... ```) around a reply."""
    t = txt.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    return t.strip()


_CTRL = re.compile(r"[\x08\x0c]")      # backspace / form feed: what \beta or \frac turn into


def _repair_backslashes(t: str) -> str:
    r"""Models often put raw LaTeX (\sum, \frac, $\beta_0$) inside JSON strings without doubling the
    backslash. Double every lone backslash that isn't a valid escape we want to keep: \" \/ \uXXXX, and
    \n \t \r only when not followed by a letter (so \nu, \theta, \rho stay LaTeX). Pairs already written
    as \\ are left alone."""
    def fix(m):
        return m.group(0) if m.group(0) == "\\\\" else "\\\\"
    return re.sub(r'\\\\|\\(?!["/]|u[0-9a-fA-F]{4}|[ntr](?![A-Za-z]))', fix, t)


def _bad_values(js) -> bool:
    r"""True if parsing silently turned LaTeX into control characters (\frac -> form feed + "rac")."""
    vals = js.values() if isinstance(js, dict) else []
    return any(isinstance(v, str) and _CTRL.search(v) for v in vals) or \
        (isinstance(js, dict) and isinstance(js.get("latex"), str) and re.search(r"[\t\n\r]", js["latex"]))


def _json_obj(txt: str) -> dict:
    t = _unfence(txt)
    if "{" not in t or "}" not in t:
        raise BadReply("the reply wasn't the JSON that was asked for")
    raw = t[t.index("{"):t.rindex("}") + 1]
    js = None
    try:
        js = json.loads(raw)
    except ValueError:
        pass
    if js is None or _bad_values(js):
        try:
            js = json.loads(_repair_backslashes(raw))
        except ValueError:
            raise BadReply("the reply's JSON couldn't be read")
        if isinstance(js, dict):    # outside LaTeX, "\nThe" was a line break, not \nu
            js = {k: re.sub(r"\\n(?=[A-Z\s]|$)", "\n", v) if isinstance(v, str) and k != "latex" else v
                  for k, v in js.items()}
    if not isinstance(js, dict):
        raise BadReply("the reply's JSON wasn't an object")
    return js


def _salvage_alt(partial: str) -> str:
    """From a cut-off JSON reply, the "alt" value if it was complete before the cut."""
    m = re.search(r'"alt"\s*:\s*"((?:[^"\\]|\\.)*)"', _unfence(partial))
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"').strip()
    except ValueError:
        return ""


def parse_reply(txt: str, kind: str | None, truncated: bool = False) -> dict:
    """Turn a model reply into an alt-text entry, or raise BadReply. Never stores raw JSON or fences as alt text."""
    t = _unfence(txt)
    if kind == "equation":
        if truncated:
            raise BadReply("the reply was cut off before the equation was complete")
        js = _json_obj(t)
        if not js.get("speech") or not js.get("latex"):
            raise BadReply("the reply was missing the equation's spoken form or LaTeX")
        return {"alt": str(js["speech"]).strip(), "latex": str(js["latex"]).strip(), "decorative": False}
    if t.upper().startswith("DECORATIVE"):
        return {"alt": "", "decorative": True}
    if kind == "icon":
        if truncated or "{" in t or "\n" in t or len(t) > 80:
            raise BadReply("the reply wasn't a short name for the icon")
        return {"alt": t.strip(' "\''), "decorative": False}
    looks_json = t.startswith("{") or '"alt"' in t
    if truncated:
        alt = _salvage_alt(t) if looks_json else ""
        if not alt:
            raise BadReply("the reply was cut off at the length limit")
        return {"alt": alt, "decorative": False, "note": "reply was cut off; description dropped"}
    if looks_json:
        js = _json_obj(t)
        alt = str(js.get("alt") or "").strip()
        if not alt:
            raise BadReply("the reply had no alt text")
        if alt.upper().rstrip(".") == "DECORATIVE":
            return {"alt": "", "decorative": True}
        out = {"alt": alt, "decorative": False}
        desc = str(js.get("description") or "").strip()
        if desc and desc.upper().rstrip(".") not in ("DECORATIVE", "NONE", "N/A"):
            out["description"] = str(js["description"]).strip()
        return out
    if "```" in t or len(t) > 600:
        raise BadReply("the reply wasn't in the expected form")
    return {"alt": t, "decorative": False}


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

PROMPT_ICON = """This small image is an icon or button that appears inside a sentence of software instructions:
"{ctx}"
Reply with ONLY the name a screen reader should say in place of the icon, so the sentence still makes sense
(1-4 words, no period, no quotes). If the button shows a word, use that word exactly. Otherwise name what it
does, not what it looks like ("Search", not "Magnifying glass").
Examples: Go button / Value help / Save / Search / Expand menu
If it is purely decorative (adds nothing to the sentence), reply exactly: DECORATIVE"""


PROMPT_EQUATION = """This image is a numbered display equation from a scientific article.
Context: "{ctx}"
The text layer may garble symbols; trust the image, and use the text layer only to confirm letters and numbers.
Reply with JSON only: {{"latex": "...", "speech": "..."}}
- "latex": the equation in standard LaTeX, without $ signs and without the equation number. In JSON, write each
  backslash twice (\\\\frac, \\\\sum).
- "speech": how a screen reader should say it, in plain English, read left to right, so a listener can write it
  down. Say "sub" for subscripts, "squared" / "to the power of" for exponents, "over" for fractions (use "the
  quantity ... end quantity" only when the grouping would otherwise be unclear), and Greek letters by name. Keep the
  article's variable names. Do not explain what the equation means.
Example: {{"latex": "v_f^2 = v_0^2 + 2 a \\\\Delta x", "speech": "v sub f squared equals v sub 0 squared plus 2 a delta x."}}"""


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
                from .providers import Truncated
                try:
                    entry = parse_reply(provider.describe(png, prompt, max_tokens=_max_tokens(kind)), kind)
                except Truncated as t:
                    entry = parse_reply(t.text, kind, truncated=True)
                note = entry.pop("note", None)
                if note and ai_log is not None:
                    ai_log[-1]["note"] = note
                out[key] = {**entry, "source": "ai-draft", "needs_review": True}
                _enforce_length(out[key], kind)
                continue
            except Exception as e:  # network/API failure, cut-off or unreadable reply -> placeholder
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
