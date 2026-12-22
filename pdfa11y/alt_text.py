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
from . import remembered

# the reading carried in the tool's own copy, when that copy is uploaded again (pipeline, carried.py)
CARRIED: dict | None = None

PROMPT_FIGURE = """You are writing alt text for an image in a course document that must meet WCAG 2.1 AA.
Context from the document:
{ctx}
Reply with JSON only: {{"alt": "...", "description": "..."}}
- "alt": the image's PURPOSE in this context, one sentence of at most 120 characters (LMS checkers flag longer).
  Screenshots: start with the screen's name, then the key values or the highlighted/selected element the text
  refers to. Charts: the main finding, naming what is compared. Logos, badges, banners, and title or label graphics:
  the words they show, exactly (not their shape or colour, and never "buttons" unless they are buttons on a screen).
  Copy names, numbers and words exactly as they appear in the image or context; never invent or guess them.
  Codes and IDs (company codes, account numbers) are spelled in the context's text: where small print in the image
  could be read two ways (S or 5, O or 0, I or 1, how many zeros), use the context's spelling.
  OCR words, when given, help you read small print exactly, but trust the image where they disagree.
  Use the nearby text only to identify what the image shows (which screen, which character, which data);
  describe the image itself, not the rules or explanations around it.
  Never write "decorative" in the alt: if the image is decorative, reply DECORATIVE as below.
  Never start with "Image of", "Picture of", "Photo of" or "Screenshot of".
- "description": only for complex images (charts, diagrams, data-dense screens) - the full detail a reader needs,
  1-4 sentences; otherwise "".
If the image is purely decorative (ornament, divider, background), reply with the single word DECORATIVE
instead of JSON. An icon or small illustration that only repeats what the heading or text beside it already
says (a symbol for a character class, a subject, or a chapter, with no words or data of its own) is decorative too.
A chart, diagram, or map, including an empty chart of boxes or columns for students to fill in, is never decorative;
a page frame, border, torn-paper band, or background panel is decorative."""

ALT_MAX = 120
CTX_MAX = 1200     # caption, nearby text and words read from the image
# Reply length limits. Figures reply with JSON that can carry a 1-4 sentence description, and some
# self-hosted models are wordy, so they get room; icons answer in a few words. ALT_MAX_TOKENS overrides.
MAX_TOKENS = {"icon": 100, "figure": 800, "equation": 800}


PROMPT_VERSION = 3      # change when the prompts change, so earlier drafts are not reused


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
        raise BadReply("the reply wasn’t the JSON that was asked for")
    raw = t[t.index("{"):t.rindex("}") + 1]
    js = None
    try:
        js = json.loads(raw, strict=False)        # (a line break written inside a string: a multi-line equation)
    except ValueError:
        pass
    if js is None or _bad_values(js):
        try:
            js = json.loads(_repair_backslashes(raw), strict=False)
        except ValueError:
            js = _salvage_fields(raw)
            if js is None:
                raise BadReply("the reply’s JSON couldn’t be read")
        if isinstance(js, dict):    # outside LaTeX, "\nThe" was a line break, not \nu
            js = {k: re.sub(r"\\n(?=[A-Z\s]|$)", "\n", v) if isinstance(v, str) and k != "latex" else v
                  for k, v in js.items()}
    if not isinstance(js, dict):
        raise BadReply("the reply’s JSON wasn’t an object")
    return js


def _salvage_fields(raw: str):
    r"""The string fields of a reply that is JSON in shape but can't be read as JSON (a quotation mark left bare in
    the LaTeX, a missing comma): each "name": "value" pair, read up to the quote that ends it (the one followed by
    a comma or the closing brace). None when nothing can be read."""
    out = {}
    for m in re.finditer(r'"(\w+)"\s*:\s*"(.*?)"\s*(?=,\s*"\w+"\s*:|\s*}\s*$)', raw, re.S):
        v = m.group(2)
        try:
            v = json.loads('"' + _repair_backslashes(v) + '"', strict=False)
        except ValueError:
            v = v.replace('\\"', '"').replace("\\\\", "\\")
        out[m.group(1)] = v
    for m in re.finditer(r'"(\w+)"\s*:\s*(true|false)\b', raw):
        out.setdefault(m.group(1), m.group(2) == "true")
    return out or None


def _salvage_alt(partial: str) -> str:
    """From a cut-off JSON reply, the "alt" value if it was complete before the cut."""
    m = re.search(r'"alt"\s*:\s*"((?:[^"\\]|\\.)*)"', _unfence(partial))
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"').strip()
    except ValueError:
        return ""


_TEX_WORDS = {"cdot": "times", "times": "times", "pm": "plus or minus", "infty": "infinity", "partial": "partial",
              "sum": "sum", "int": "integral", "sqrt": "square root of", "frac": "fraction", "leq": "less than or equal to",
              "geq": "greater than or equal to", "neq": "not equal to", "approx": "approximately", "to": "to",
              "rightarrow": "goes to", "in": "in", "ldots": "and so on", "dots": "and so on", "cdots": "and so on"}


def _plain_speech(t: str) -> str:
    """The spoken form must be words a screen reader can say: LaTeX code that leaked into it (backslash
    commands, braces, dollar signs) is turned into plain words; "\\alpha" becomes "alpha"."""
    t = re.sub(r"(?<![A-Za-z])var(epsilon|theta|phi|rho|sigma|pi|kappa)(?![A-Za-z])", r"\1", t)
    # font commands said as words ("mathscr L"): the letter's style, as a screen reader names it
    t = re.sub(r"\\?\bmath(scr|cal|frak|bb)\s*(?:\{\s*([A-Za-z])\s*\}|([A-Za-z])\b)",
               lambda m: {"scr": "script", "cal": "script", "frak": "fraktur", "bb": "double-struck"}[m.group(1)]
               + " " + (m.group(2) or m.group(3)), t)
    if not re.search(r"\\[A-Za-z]+|\$|[{}]|\^|_", t):
        return t
    t = t.replace("$", "")
    t = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg|mathrm|mathbf|mathit|text|operatorname)\b", "", t)
    t = re.sub(r"\\([A-Za-z]+)", lambda m: " " + _TEX_WORDS.get(m.group(1), m.group(1)) + " ", t)
    t = re.sub(r"\^\s*\{?\s*2\s*\}?", " squared ", t)
    t = re.sub(r"\^", " to the power ", t)
    t = re.sub(r"_", " sub ", t)
    t = re.sub(r"[{}\\]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


_DECOR = re.compile(r"^(?:a |an )?[\w\s,-]{0,40}?\bdecorative\b[\w\s,-]{0,60}\b(?:divider|line|rule|border|bar|ornament|flourish|"
                    r"separator|frame|pattern|zigzag|stripe|swirl|band|banner|banner background)s?\.?$", re.I)


def _says_decorative(alt: str) -> bool:
    """A short reply that names the picture as a decorative divider, border, or ornament ("Decorative divider
    line") is the model saying it is decorative in other words."""
    a = alt.strip()
    head = a[:a.lower().find("decorative")].lower()
    # "Map of the Americas with a decorative border" is a map: words before "decorative" may only describe it
    return (bool(_DECOR.match(a)) and len(a.split()) <= 8
            and not re.search(r"\b(?:with|of|showing|and its|in|on|from)\b", head))


def parse_reply(txt: str, kind: str | None, truncated: bool = False) -> dict:
    """Turn a model reply into an alt-text entry, or raise BadReply. Never stores raw JSON or fences as alt text."""
    t = _unfence(txt)
    if kind == "equation":
        if truncated:
            raise BadReply("the reply was cut off before the equation was complete")
        js = _json_obj(t)
        if not js.get("speech") or not js.get("latex"):
            raise BadReply("the reply was missing the equation’s spoken form or LaTeX")
        return {"alt": _plain_speech(str(js["speech"]).strip()), "latex": str(js["latex"]).strip(), "decorative": False}
    if t.upper().startswith("DECORATIVE"):
        return {"alt": "", "decorative": True}
    if kind == "icon":
        if truncated or "{" in t or "\n" in t or len(t) > 80:
            raise BadReply("the reply wasn’t a short name for the icon")
        if len(re.sub(r"[\W_]", "", t)) < 2:
            # a lone letter or mark ("A" for a warning triangle) names nothing: a person writes this one
            raise BadReply("the reply was a single letter, not a name for the icon")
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
        if alt.upper().rstrip(".") == "DECORATIVE" or _says_decorative(alt):
            return {"alt": "", "decorative": True}
        out = {"alt": alt, "decorative": False}
        desc = str(js.get("description") or "").strip()
        if desc and desc.upper().rstrip(".") not in ("DECORATIVE", "NONE", "N/A"):
            out["description"] = str(js["description"]).strip()
        return out
    if "```" in t or len(t) > 600:
        raise BadReply("the reply wasn’t in the expected form")
    if _says_decorative(t):
        return {"alt": "", "decorative": True}
    return {"alt": t, "decorative": False}


_ABBREV = re.compile(r"(?:\b(?:vs|Inv|Fig|Figs|No|Nos|Vol|Eq|Eqs|approx|etc|cf|pp|Dr|Mr|Mrs|Ms|St|Co|Inc|Ltd|Dept|e\.g|i\.e)|\b[A-Za-z])$", re.I)


def short_alt(text: str, limit: int = ALT_MAX) -> str:
    """Shorten alt text at a natural boundary (label before ':' / first sentence / last clause that fits)."""
    t = " ".join(text.split())
    if len(t) <= limit:
        return t
    for m in re.finditer(r"[.:;](?=\s|$)", t[:limit]):
        head = t[:m.start()]
        if len(head) < 25:
            continue
        if m.group(0) == "." and _ABBREV.search(head):     # "vs." / "Inv." / "Fig." is not a sentence end
            continue
        return head.strip() + "."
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
An icon that marks certain items (for example a symbol shown next to some assignments) is not decorative: name
what it marks. Only if it adds nothing to the sentence, reply exactly: DECORATIVE"""


PROMPT_EQUATION = """This image is a numbered display equation from a scientific article. Context: "{ctx}"
Reply with JSON only: {{"latex": "<LaTeX for the equation, without the equation number>",
"speech": "<how a screen reader should say it in plain English, e.g. 'a equals 1 over n times n minus 1, ...'>"}}
In the JSON, write each LaTeX backslash twice (\\\\frac). Trust the image over the context's text layer."""


def load_sidecar(path):
    if path and os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def _reuse_key(png: bytes, kind, context: str, model: str) -> str:
    import hashlib
    h = hashlib.sha256(png or b"")
    h.update(json.dumps([kind or "figure", context or "", model or "", PROMPT_VERSION]).encode())
    return h.hexdigest()


def _is_rule(png: bytes) -> bool:
    """A divider: a long, thin line (at least 20 times longer than it is thick, and thin or nearly one colour),
    or a single flat colour bar at least 5 times longer than it is thick. A flat box of another shape (a colour
    key, a placeholder) is left for a description, and so is a long banner with words in it."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(png))
        w, h = im.size
        if min(w, h) == 0:
            return True
        ratio = max(w, h) / min(w, h)
        lo, hi = im.convert("L").getextrema()
        if ratio >= 20 and (min(w, h) <= 16 or hi - lo < 40):
            return True
        return ratio >= 5 and hi - lo < 8
    except Exception:
        return False


def resolve(images: dict, sidecar_path: str | None, contexts: dict | None = None, kinds: dict | None = None,
            provider=None, ai_log: list | None = None, reuse: dict | None = None, icon_text: dict | None = None,
            doc_codes: str = "", pages: dict | None = None):
    """images: key -> png bytes. Returns key -> {"alt", "decorative", "source", "needs_review"}.

    provider: an object from pdfa11y.providers (or None for no AI). Every request sent to it is
    recorded in ai_log (what was sent, never the reply's content), so a reviewer can see exactly what
    left the server for each document.
    reuse: earlier drafts for the same PDF (picture + kind + context + model -> draft). A picture found there
    is not sent again; the log records the reuse. New drafts are added to it.
    icon_text: tiny icons whose printed words were read (key -> words): named by those words, not sent to AI.
    doc_codes: codes printed elsewhere in the document ("US00"); a draft's look-alike reading of one is corrected
    when the picture's own context doesn't settle it. Not sent to the AI.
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
        if kinds.get(key) not in ("equation", "icon") and _is_rule(png):
            # a thin line or bar (a divider, a border strip): page decoration, not sent to the AI
            out[key] = {"alt": "", "decorative": True, "source": "divider", "needs_review": True}
            continue
        from .carried import picture as carried_picture
        own = carried_picture(CARRIED, png) if CARRIED else None
        if own:
            # the same picture in the tool's own copy, uploaded again: its alt text from the first reading (a
            # person's approval carries over with it), not sent to the AI
            out[key] = {"alt": own.get("alt", ""), "decorative": bool(own.get("decorative")), "source": "carried",
                        "needs_review": not own.get("approved")}
            for f in ("description", "latex"):
                if own.get(f):
                    out[key][f] = own[f]
            if own.get("approved"):
                out[key]["approved"] = True
            continue
        hit = remembered.picture(png)
        if hit and (hit.get("alt") or hit.get("decorative")):
            # a reviewer fixed this exact picture before (in any upload): offered as a suggestion, not sent to
            # the AI; a person still approves it
            out[key] = {"alt": hit.get("alt", ""), "decorative": bool(hit.get("decorative")),
                        "source": "remembered", "needs_review": True}
            for f in ("description", "latex"):
                if hit.get(f):
                    out[key][f] = hit[f]
            if ai_log is not None:
                import datetime
                ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                               "provider": "none", "model": "", "image_key": key, "kind": kinds.get(key) or "figure",
                               "reused": True, "image_bytes": 0, "context_sent": "",
                               "note": "Suggested from an earlier review of the same picture; nothing was sent."})
            continue
        if provider is not None and getattr(provider, "name", "none") != "none" and (icon_text or {}).get(key):
            # a small button or label: its own printed words name it ("Post", "Go"); a person checks it
            out[key] = {"alt": icon_text[key], "decorative": False, "source": "icon-text", "needs_review": True}
            continue
        if provider is not None and getattr(provider, "name", "none") != "none":
            kind = kinds.get(key)
            rk = _reuse_key(png, kind, contexts.get(key, "")[:CTX_MAX], getattr(provider, "model", ""))
            if reuse is not None and rk in reuse:
                if ai_log is not None:
                    import datetime
                    ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                                   "provider": provider.name, "model": getattr(provider, "model", ""),
                                   "image_key": key, "kind": kind or "figure", "reused": True,
                                   "image_bytes": 0, "context_sent": "",
                                   "note": "Draft reused from an earlier upload of the same PDF; nothing was sent."})
                out[key] = {**reuse[rk], "source": "ai-draft", "needs_review": True}
                continue
            prompt = (PROMPT_ICON if kind == "icon" else PROMPT_EQUATION if kind == "equation" else PROMPT_FIGURE
                      ).format(ctx=contexts.get(key, "")[:CTX_MAX])
            if ai_log is not None:
                import datetime
                ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                               "provider": provider.name, "model": getattr(provider, "model", ""),
                               "image_key": key, "kind": kind or "figure", "image_bytes": len(png or b""),
                               "context_sent": contexts.get(key, "")[:CTX_MAX]})
            try:
                from .providers import Truncated
                try:
                    reply = ""
                    try:
                        reply = provider.describe(png, prompt, max_tokens=_max_tokens(kind))
                        entry = parse_reply(reply, kind)
                    except Truncated as t:
                        reply = t.text
                        entry = parse_reply(reply, kind, truncated=True)
                except BadReply as e:
                    # a reply that couldn't be read gets one more request (the model words it afresh), so one
                    # odd reply doesn't leave the picture or equation with nothing; logged like every request.
                    # (Not for a small icon: a person names it quickly, and a set of them could double the time.)
                    if kind == "icon":
                        raise
                    if ai_log is not None:
                        ai_log[-1]["error"] = str(e)[:300]
                        ai_log[-1]["reply"] = reply[:2000]       # (what the model wrote, to see why next time)
                        ai_log.append({**ai_log[-1], "time": datetime.datetime.now(datetime.timezone.utc).isoformat(
                            timespec="seconds"), "note": "Asked again: the first reply couldn’t be used."})
                        ai_log[-1].pop("error", None)
                        ai_log[-1].pop("reply", None)
                    try:
                        entry = parse_reply(provider.describe(png, prompt, max_tokens=_max_tokens(kind)), kind)
                    except Truncated as t:
                        entry = parse_reply(t.text, kind, truncated=True)
                note = entry.pop("note", None)
                if note and ai_log is not None:
                    ai_log[-1]["note"] = note
                out[key] = {**entry, "source": "ai-draft", "needs_review": True}
                if kind not in ("equation", "icon") and len(out[key].get("alt") or "") > ALT_MAX:
                    _ask_shorter(out[key], png, provider, ai_log, key)
                if kind not in ("equation", "icon"):
                    # codes spelled as the document spells them, in the alt (after any shortening) and the
                    # long description alike
                    for f in ("alt", "description"):
                        if out[key].get(f):
                            out[key][f] = _context_codes(_context_codes(out[key][f], contexts.get(key, "")), doc_codes)
                _enforce_length(out[key], kind)
                if reuse is not None:
                    reuse[rk] = {k: v for k, v in out[key].items() if k not in ("source", "needs_review")}
                continue
            except Exception as e:  # network/API failure, cut-off or unreadable reply -> placeholder
                if ai_log is not None:
                    ai_log[-1]["error"] = str(e)[:300]
        out[key] = {"alt": "", "decorative": False, "source": "missing", "needs_review": True}
    _same_kind_icons(out, images, kinds, ai_log, pages)
    return out


def _two_tone(png: bytes) -> bool:
    """A picture drawn in one dark ink on a light ground (a black symbol): nearly every pixel is near black or
    near white."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("L")
        im.thumbnail((120, 120))
        px = list(im.getdata())
        dark = sum(v < 60 for v in px)
        return sum(v < 60 or v > 200 for v in px) >= 0.9 * len(px) and 0.03 * len(px) <= dark <= 0.7 * len(px)
    except Exception:
        return False


_ICON_ALT = re.compile(r"(?i)\b(?:icon|symbol|emblem|logo)\b")


def _same_kind_icons(out, images, kinds, ai_log=None, pages=None):
    """A set of the same kind of icon (4 or more black symbols, each drafted by the AI as decorative or as a short
    "Sword and axe icon behind a shield"), such as one symbol beside each class in a game guide, is treated alike: when at least half were
    judged decorative, or when there is one on each of 4 or more pages, all are, so a screen reader doesn't skip some and announce others. A person still checks each."""
    group = [k for k, e in out.items() if e.get("source") == "ai-draft" and kinds.get(k) not in ("icon", "equation")
             and (e.get("decorative") or (_ICON_ALT.search(e.get("alt") or "") and len((e.get("alt") or "").split()) <= 10
                                          and not e.get("description")))
             and _two_tone(images.get(k) or b"")]
    if len(group) < 4:
        return
    pg = [(pages or {}).get(k) for k in group]
    # one such symbol on each of 4 or more pages (a symbol beside each class or chapter): a recurring page
    # ornament, decorative whatever each draft said; otherwise the majority of the drafts decides
    one_per_page = None not in pg and len(set(pg)) == len(pg) >= 4
    if not one_per_page and sum(bool(out[k].get("decorative")) for k in group) * 2 < len(group):
        return
    if one_per_page:
        # the set's other members: a black symbol on a page of the run that has none yet, drafted in a few words
        # without the word "icon" ("Two crossed swords above a paw print")
        lo, hi = min(pg) - 1, max(pg) + 1         # and the page just before or after the run
        for k, e in out.items():
            p_ = (pages or {}).get(k)
            if k not in group and e.get("source") == "ai-draft" and kinds.get(k) not in ("icon", "equation") \
                    and p_ is not None and lo <= p_ <= hi and p_ not in pg and not e.get("description") \
                    and len((e.get("alt") or "").split()) <= 16 and _two_tone(images.get(k) or b""):
                group.append(k)
                pg.append(p_)
    for k in group:
        if not out[k].get("decorative"):
            if ai_log is not None:
                import datetime
                ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                               "image_key": k, "kind": "same-kind icon", "image_bytes": 0, "context_sent": "",
                               "reused": True,         # nothing was sent: counted with the drafts not sent
                               "note": f"Draft \"{out[k].get('alt', '')}\" changed to decorative, like the other "
                                       f"{len(group) - 1} icons of its kind in this document; nothing was sent."})
            out[k] = {"alt": "", "decorative": True, "source": "ai-draft", "needs_review": True}


PROMPT_SHORTER = """This alt text for the image is {n} characters long, but it must be at most 120:
"{alt}"
Rewrite it as one sentence of at most 110 characters that keeps the image's main point. Keep names, numbers and
words exactly as written. Reply with ONLY the new alt text, no quotes."""


_LOOKALIKE = {frozenset(p) for p in ("S5", "O0", "I1", "l1", "B8", "Z2", "G6")}


def _context_codes(alt: str, ctx: str) -> str:
    """A code the model read from small print ("U500") that differs from one in the document's own text
    ("US00") only by look-alike characters (S/5, O/0, I/1) is spelled as the text spells it."""
    words = set(re.findall(r"[A-Za-z0-9]{3,}", ctx or ""))

    def fix(m):
        w = m.group(0)
        if w in words or not re.search(r"\d", w):
            return w
        cands = {c for c in words if len(c) == len(w) and c != w and
                 (re.search(r"[A-Za-z]", w) or c.isdigit()) and     # a plain number never becomes letters
                 all(a == b or frozenset((a.upper(), b.upper())) in _LOOKALIKE or frozenset((a, b)) in _LOOKALIKE
                     for a, b in zip(w, c))}
        if not cands and w.isdigit() and len(w) >= 5:
            # a long number read with a digit too many or too few ("40000000" for "4000000")
            cands = {c for c in words if c.isdigit() and abs(len(c) - len(w)) == 1 and
                     any(a[:k] + a[k + 1:] == b and a[k] == a[k - 1 if k else k + 1]
                         for a, b in ((max(c, w, key=len), min(c, w, key=len)),)
                         for k in range(len(a)))}
        return cands.pop() if len(cands) == 1 else w
    return re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9]{3,}(?![A-Za-z0-9])", fix, alt)


def _ask_shorter(entry, png, provider, ai_log, key):
    """An alt text over the LMS limit gets one request for a shorter wording, so it isn't cut mid-sentence.
    The long wording is kept as the description (unless the model gave one). Logged like every request."""
    alt = entry["alt"]
    if ai_log is not None:
        import datetime
        ai_log.append({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                       "provider": provider.name, "model": getattr(provider, "model", ""),
                       "image_key": key, "kind": "shorten", "image_bytes": len(png or b""),
                       "context_sent": alt[:CTX_MAX]})
    try:
        t = _unfence(provider.describe(png, PROMPT_SHORTER.format(n=len(alt), alt=alt), max_tokens=100))
        t = " ".join(t.strip().strip('"\'').split())
    except Exception as e:
        if ai_log is not None:
            ai_log[-1]["error"] = str(e)[:300]
        return
    if 10 <= len(t) <= ALT_MAX and "{" not in t and not t.upper().startswith("DECORATIVE"):
        _keep_long(entry, alt)
        entry["alt"] = t
    elif ai_log is not None:
        ai_log[-1]["note"] = "the shorter wording was unusable; the alt text was cut instead"


def _keep_long(entry, alt):
    """The full wording of a shortened alt text stays in the description, ahead of any description given."""
    desc = (entry.get("description") or "").strip()
    if not desc.startswith(alt.rstrip(".")):
        entry["description"] = (alt.rstrip() + ("" if alt.rstrip().endswith(".") else ".") + " " + desc).strip()


def _enforce_length(entry, kind):
    """Alt text over the LMS limit keeps its full text as a long description and gets a shortened alt."""
    if kind == "equation" or entry.get("decorative"):
        return
    alt = entry.get("alt") or ""
    if len(alt) > ALT_MAX:
        _keep_long(entry, alt)
        entry["alt"] = short_alt(alt)
        entry["needs_review"] = True
        entry["auto_shortened"] = True
