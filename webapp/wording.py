"""House style for the app's wording (see CLAUDE.md): headings and page titles use title case."""
import re

# Short articles, conjunctions, and prepositions stay lowercase unless they start the heading or follow a colon.
SMALL = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "per", "the", "to", "vs.", "via"}


def title_case(text: str) -> str:
    """'What the tool found and fixed' -> 'What the Tool Found and Fixed'. Words that already hold a capital
    letter (PDF, OCR, iPhone) are left as they are."""
    if not text:
        return text
    out, start = [], True
    for tok in re.split(r"(\s+)", text):
        if not tok or tok.isspace():
            out.append(tok)
            continue
        m = re.match(r"^([(“\"']*)(.*?)([)”\"'.,:;?!]*)$", tok)
        pre, word, post = m.groups()
        if word and (start or word not in SMALL):
            word = "-".join(p if any(c.isupper() for c in p) else p[:1].upper() + p[1:] for p in word.split("-"))
        out.append(pre + word + post)
        start = post.endswith(":") or post.endswith("?")
    return "".join(out)
