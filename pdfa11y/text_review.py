"""What the text comparison (verify.content_check) couldn't settle, made ready for a person: first the tool puts back
what it can from the original, word for word; each difference that is left becomes one item of the text review, with a
picture of the original spot and the copy's text there, already mended where the original shows how.

A person's answers ({item id: {"text", "was", "approved"}}) are applied to the finished page on the next build, so
the web page and the PDF carry the same text. Nothing here guesses: a suggestion holds only the original's own words."""
from __future__ import annotations

import hashlib
import html as _h
import re

from .verify import _words_text, tokens

_BLOCK = {"p", "div", "li", "td", "th", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "caption", "figcaption", "dt", "dd",
          "br", "section", "article", "nav", "table", "thead", "tbody", "ul", "ol", "dl", "figure", "details",
          "summary", "aside", "header", "footer", "main", "blockquote", "pre", "body"}
_VOID = {"br", "img", "input", "hr", "meta", "link", "col", "wbr"}
_PART = re.compile(r"(<!--.*?-->|<[^>]*>)", re.S)
_MATH = re.compile(r"[=∫∑∏√∂±×÷≤≥≈∈∞^_|+−˙¯˜\u0370-\u03ff\U0001d400-\U0001d7ff⎡-⎭]")
_LIMIT = 260                    # characters of a passage shown for editing


def _tag(part: str) -> tuple:
    m = re.match(r"<(/?)([a-zA-Z][\w-]*)", part)
    return (m.group(2).lower(), bool(m.group(1))) if m else ("", False)


class Page:
    """An HTML page as its parts (tags and text), so that a change touches one piece of text and nothing else.
    runs: the stretches of text a reader meets as one (a paragraph, a table cell, a list item), in order."""

    def __init__(self, html_str: str):
        self.parts = _PART.split(html_str)
        self.runs = []
        run, skip, math = [], [], 0             # skip: open tags inside which nothing is the document's own text
        inside = False
        for i, part in enumerate(self.parts):
            if i % 2 == 0:
                if inside and not skip and part:
                    run.append(i)
                continue
            name, closing = _tag(part)
            if name in ("main", "body"):
                inside = not closing
            if skip:
                if name == skip[0]:
                    skip.append(name) if not closing and not part.endswith("/>") else skip.pop()
                continue
            if name in _BLOCK:
                self._close(run, math, i)
                run, math = [], 0
            if not closing and name not in _VOID and not part.endswith("/>"):
                if name in ("script", "style", "textarea", "select") or 'data-a11y="added"' in part:
                    skip = [name]
                elif name == "math" or "data-a11y-original" in part:
                    math += 1
        self._close(run, math, len(self.parts))

    def _close(self, run, math, end):
        text = "".join(_h.unescape(self.parts[i]) for i in run)
        if text.strip():
            self.runs.append({"parts": run, "text": text, "math": bool(math), "end": end, "tokens": tokens(text)})

    def html(self) -> str:
        return "".join(self.parts)

    def splice(self, run: dict, a: int, b: int, new: str) -> bool:
        """Change the characters a..b of a run's text as shown."""
        return self.replace(run, _shown(run["text"])[a:b], new, a)

    def replace(self, run: dict, old: str, new: str, at_shown: int | None = None) -> bool:
        """Change one passage of a run, keeping the markup around the words that stay. old and new are compared
        with their spacing evened out, as they were shown to the person."""
        chars = [(i, k, c) for i in run["parts"] for k, c in enumerate(_h.unescape(self.parts[i]))]
        shown, at = "", []
        for n, (_, _, c) in enumerate(chars):
            if c.isspace():
                if not shown or shown[-1] == " ":
                    continue
                c = " "
            shown += c
            at.append(n)
        s = shown.find(old) if at_shown is None else at_shown
        if s < 0 or not old:
            return False
        from difflib import SequenceMatcher
        texts = {i: list(_h.unescape(self.parts[i])) for i in run["parts"]}
        end_at = [run["parts"][-1], len(texts[run["parts"][-1]])]
        for op, a, b, c, d in reversed(SequenceMatcher(None, old, new, autojunk=False).get_opcodes()):
            if op == "equal":
                continue
            spot = [chars[at[s + x]] for x in range(a, b)]
            if spot:
                i, k = spot[0][:2]
            elif s + a > 0:                              # added words go on from the character before them
                i, k = chars[at[s + a - 1]][:2]
                k += 1
            else:
                i, k = chars[at[s]][:2] if s < len(at) else end_at
            for j, m, _ in reversed(spot):
                texts[j][m] = ""                         # (emptied, so that the places of the others stay)
            texts[i].insert(k, new[c:d]) if not spot else texts[i].__setitem__(k, new[c:d])
        for i, t in texts.items():
            self.parts[i] = _h.escape("".join(t), quote=False)
        return True

    def add_before(self, run: dict, text: str) -> None:
        """A paragraph just before a run's own element."""
        i = run["parts"][0] - 1
        while i > 1 and _tag(self.parts[i])[0] not in _BLOCK:
            i -= 2
        self.parts[i - 1] += f"<p>{_h.escape(text, quote=False)}</p>\n"

    def add_after(self, run: dict | None, text: str) -> None:
        """A paragraph after a run: after its whole table or list when it is inside one."""
        i = run["end"] if run else len(self.parts) - 1
        depth, last = 0, i
        for k in range(1, len(self.parts), 2):           # the open tables and lists at that place
            name, closing = _tag(self.parts[k])
            if name in ("table", "ul", "ol", "dl", "figure", "div", "section", "aside", "blockquote"):
                depth += -1 if closing else 1
                if k >= i and depth == 0:
                    last = k
                    break
            elif k >= i and depth == 0:
                last = k
                break
        self.parts[last] += f"\n<p>{_h.escape(text, quote=False)}</p>"


def _shown(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip()


def put_back(html_str: str, content: dict) -> tuple:
    """What the tool can put right by itself: a form box whose printed words the page lost gets them back, above the
    box, exactly as printed (they were only the box's spoken name). Returns (html, words put back)."""
    done = []
    lost = [l[4].strip() for d in content.get("differences") or [] if d["original"] and d.get("spot")
            for l in d["spot"]["lines"]]
    plain = lambda t: re.sub(r"[\s_.:]+$", "", _shown(t)).lower()
    for m in reversed(list(re.finditer(r'<div class="form-field">(<(?:input|textarea|select)\b[^>]*aria-label="([^"]*)")', html_str))):
        label = plain(_h.unescape(m.group(2)))
        words = next((t for t in lost if t and plain(t) == label), None)
        if words:
            lost.remove(words)
            html_str = (html_str[:m.start()] + f'<div class="form-field"><span class="field-label">'
                        f'{_h.escape(words, quote=False)}</span> ' + html_str[m.start(1):])
            done.append(words)
    # a word cut at a line's end whose halves the copy holds apart, with other text between them ("far-" ... "ther"):
    # the whole word goes back where its first half is
    rows = [d for d in content.get("differences") or [] if d.get("spot")]
    halves = [d["spot"] for d in rows if len(d["spot"]["copy"]) == 1 or d["spot"]["copy"][1:] == ["-"]]
    for word in [w for d in rows if d["original"] for w in tokens(d["original"][1]) if len(w) >= 5]:
        pair = [(a, b) for a in halves for b in halves if a is not b and a["copy"][0] + b["copy"][0] == word]
        if len(pair) != 1:
            continue
        page, spots = Page(html_str), []
        for sp, pat in zip(pair[0], (r"{}\s?-(?=\s|$)", r"(?<![\w-]){}(?!\w)\s?")):
            hit = next((h for n in (6, 3, 0) for h in [_find(page, [sp["copy_before"][-n:] + sp["copy"][:1] if n else sp["copy"][:1],
                                                                   sp["copy"][:1] + sp["copy_after"][:n]])] if h), None)
            m = [m for m in re.finditer(pat.format(re.escape(sp["copy"][0])), _shown(hit[0]["text"]))] if hit else []
            if len(m) == 1 and not hit[0]["math"]:
                spots.append((hit[0], m[0]))
        if len(spots) == 2 and spots[0][0] is not spots[1][0]:          # (only when both halves are beyond doubt)
            (ra, ma), (rb, mb) = spots
            page.splice(rb, mb.start(), mb.end(), "")
            page.splice(ra, ma.start(), ma.end(), word)
            html_str = page.html()
            done.append(word)
    return html_str, done


def _find(page: Page, seqs: list, near: int = 0):
    """The run that holds the longest of the word sequences, each tried as given: (run, index of its first word)."""
    for seq in seqs:
        if not seq:
            continue
        hits = [(r, k) for r in page.runs for k in range(len(r["tokens"]) - len(seq) + 1)
                if r["tokens"][k] == seq[0] and r["tokens"][k:k + len(seq)] == seq]
        if hits:
            return hits[0]
    return None


def _cut(run: dict, k: int, n: int) -> tuple:
    """(passage, where the words k..k+n start and end in it): a run's text around some of its words."""
    text = _shown(run["text"])
    pos, spans = 0, []
    for w in run["tokens"]:
        s = text.find(w, pos)
        s = pos if s < 0 else s
        spans.append((s, s + len(w)))
        pos = s + len(w)
    a = spans[k][0] if k < len(spans) else len(text)
    b = spans[k + n - 1][1] if n and k + n - 1 < len(spans) else a
    if len(text) <= _LIMIT:
        return text, a, b
    lo, hi = max(0, a - _LIMIT // 2), min(len(text), b + _LIMIT // 2)
    lo = 0 if lo == 0 else text.find(" ", lo) + 1
    hi = len(text) if hi == len(text) else max(b, text.rfind(" ", 0, hi))
    return text[lo:hi], a - lo, b - lo


def items(html_str: str, content: dict) -> list:
    """One item for each place in the copy where text differs: [{"id", "page", "lines", "original", "passage", "text",
    "how", "formula"}]. passage: the copy's text there; text: the same with the original's missing words put in, where
    their place is known. how: "edit" (the passage), "add" (a paragraph the copy doesn't have), or "look" (a page's
    formulas, or a lone number or letter: only compared)."""
    page = Page(html_str)
    out, by_place = [], {}
    for d in content.get("differences") or []:
        sp = d.get("spot")
        if not sp:
            continue
        missing = d["original"][1] if d["original"] else ""
        before, after = sp["before"], sp["after"]
        hit = run = None
        # a letter, a number, or a formula's piece is never offered as a paragraph of its own
        small = not re.search(r"[^\W\d_]{4,}", missing)
        whole = sp["whole"] and not sp["copy"] and not small
        known = first = False                              # known: the missing words' own place in the copy
        if sp["copy"]:
            c, b, a = sp["copy"], sp["copy_before"], sp["copy_after"]
            for n in (6, 4, 2, 1, 0):
                for x, y in ((b[-n:] if n else [], a[:n]), (b[-n:] if n else [], []), ([], a[:n])):
                    hit = _find(page, [x + c + y])
                    if hit:
                        run, k, known = hit[0], hit[1] + len(x), True
                        break
                if hit:
                    break
        elif not whole:
            for n in (8, 5, 3):
                hit = _find(page, [before[-n:] + after[:n]] + ([] if small else [before[-n:]])) if len(before) >= n else None
                if hit:
                    run, k, known = hit[0], hit[1] + n, True
                    break
                hit = _find(page, [after[:n]]) if len(after) >= n and not small else None
                if hit:
                    run, k, known = hit[0], hit[1], True
                    break
            whole = run is None and not small              # its place in a sentence isn't known: offered on its own
        if run is None and whole:                          # right after a short paragraph or a heading
            ends = [r for r in page.runs if before[-len(r["tokens"]):] == r["tokens"]]
            if len(ends) == 1:
                run, k = ends[0], len(ends[0]["tokens"])
        if run is None:                                    # the nearest words before it that the copy has
            for e in range(len(before), 3, -1):
                hit = _find(page, [before[e - 4:e]])
                if hit:
                    run, k = hit[0], hit[1] + 4
                    break
            else:
                hit = next((h for n in (4, 2, 1) for h in [_find(page, [after[:n]])] if h), None)
                if hit:
                    run, k, first = hit[0], hit[1], True
        around = before[-5:] + after[:5] + sp["copy_before"][-3:] + sp["copy_after"][:3]
        if run is not None and run["math"] or small and not re.search(r"[A-Za-zÀ-ɏ]{4,}", " ".join(sp["copy"])) and (
                any(_MATH.search(w) for w in around) or sum(len(w) == 1 and w.isalnum() for w in around) > len(around) * 0.6):
            # pieces of a formula: the page's formulas are looked at together, never retyped piece by piece
            it = by_place.get(("formula", d["page"]))
            if it:
                it["lines"] += [l for l in sp["lines"] if l not in it["lines"] and l[0] == d["page"]]
                it["count"] += 1
                it["key"] += missing + "/" + " ".join(sp["copy"]) + "|"
                continue
            it = {"how": "look", "passage": "", "text": "", "place": "", "formula": True, "page": d["page"], "count": 1,
                  "lines": [l for l in sp["lines"] if l[0] == d["page"]], "original": ["", "", ""],
                  "key": missing + "/" + " ".join(sp["copy"]) + "|"}
            by_place[("formula", d["page"])] = it
            out.append(it)
            continue
        words = " ".join(l[4].strip() for l in sp["lines"]) if whole and sp["whole"] else missing
        if whole:
            it = {"how": "add", "passage": "", "text": _shown(words),
                  "place": _shown(run["text"])[-_LIMIT:] if run else "", "first": first, "formula": False}
        else:
            if run is None:
                continue
            passage, a, b = _cut(run, k, len(sp["copy"]))
            text = passage
            if missing and not known and small:            # a list's number, a letter: where it goes isn't known
                out.append({"how": "look", "passage": "", "text": "", "place": "", "formula": False, "page": d["page"],
                            "lines": sp["lines"], "original": [_words_text(before[-5:]), missing, _words_text(after[:5])], "count": 1})
                continue
            if missing and known:
                # the original's words in the place of the copy's (or between the words around them)
                text = _shown(passage[:a] + " " + missing + " " + passage[b:]) if not sp["copy"] else passage[:a] + missing + passage[b:]
                text = re.sub(r" (?=[.,;:!?)\]”’])", "", text) if not sp["copy"] else text
            it = {"how": "edit", "passage": passage, "text": text, "place": "", "formula": False}
        lines = [l for l in sp["lines"]]
        o = _words_text(sp["before"][-5:]) , missing, _words_text(sp["after"][:5])
        key = (id(run), it["how"], it["passage"]) if it["how"] == "edit" else None
        if key in by_place and key:                        # more than one difference in the same passage
            prev = by_place[key]
            prev["lines"] += [l for l in lines if l not in prev["lines"] and l[0] == prev["page"]]
            if it["text"] != it["passage"] and prev["text"] == prev["passage"]:
                prev["text"] = it["text"]
            prev["count"] += 1
            continue
        it.update(page=d["page"], lines=lines, original=list(o), count=1)
        out.append(it)
        if key:
            by_place[key] = it
    for it in out:
        it["id"] = "t" + hashlib.sha1("|".join([str(it["page"]), it["how"], it["passage"], it.pop("key", ""), *it["original"]]).encode()).hexdigest()[:12]
    return list({it["id"]: it for it in out}.values())


def apply(html_str: str, found: list, answers: dict) -> tuple:
    """The page with the approved text in place: (html, [{"id", "before", "after"}] for the change log)."""
    todo = [it for it in found if (answers.get(it["id"]) or {}).get("approved")]
    if not todo:
        return html_str, []
    page, log = Page(html_str), []
    for it in todo:
        new = _shown((answers[it["id"]].get("text") if answers[it["id"]].get("text") is not None else it["text"]) or "")
        if it["how"] == "add":
            if new:
                place = next((r for r in page.runs if it["place"] and _shown(r["text"]).endswith(it["place"])), None)
                page.add_before(place, new) if it.get("first") and place else page.add_after(place, new)
                log.append({"id": it["id"], "before": "", "after": new})
        elif new and new != it["passage"] and it["how"] == "edit":
            run = next((r for r in page.runs if it["passage"] in _shown(r["text"])), None)
            if run and page.replace(run, it["passage"], new):
                log.append({"id": it["id"], "before": it["passage"], "after": new})
    return page.html(), log


def pictures(src: str, found: list) -> dict:
    """{"text:<id>": PNG}: the original's lines around each item, cut from its page."""
    import pymupdf
    out = {}
    with pymupdf.open(src) as pdf:
        for it in found:
            n = (it["page"] or 0) - 1
            if not 0 <= n < len(pdf) or not it["lines"]:
                continue
            page = pdf[n]
            y0, y1 = min(l[1] for l in it["lines"]), max(l[2] for l in it["lines"])
            scale = page.rect.height / it["lines"][0][3] if it["lines"][0][3] else 1
            y0, y1 = y0 * scale, y1 * scale
            texts = [l[4].strip()[:30] for l in it["lines"]]
            same = [pymupdf.Rect(l["bbox"]) for b in page.get_text("dict")["blocks"] for l in b.get("lines", [])
                    if l["bbox"][1] < y1 + 1 and l["bbox"][3] > y0 - 1
                    and any(t and t in "".join(s["text"] for s in l["spans"]) for t in texts)]
            x0 = min((r.x0 for r in same), default=page.rect.x0) - 60
            x1 = max((r.x1 for r in same), default=page.rect.x1) + 60
            if it["how"] == "look":
                x0, x1 = page.rect.x0, page.rect.x1
            if x1 - x0 < 260:
                x0, x1 = (x0 + x1) / 2 - 130, (x0 + x1) / 2 + 130
            clip = pymupdf.Rect(x0, y0 - 22, x1, y1 + 22) & page.rect
            if not clip.is_empty:
                out["text:" + it["id"]] = page.get_pixmap(clip=clip, dpi=130).tobytes("png")
    return out
