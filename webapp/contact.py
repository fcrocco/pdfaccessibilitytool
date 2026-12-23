"""Who people write to about the tool: an address an administrator sets on the Admin Settings page, saved in DATA_DIR/contact.json.
Pages show it only inside a link, to people who are signed in; with no address set they say to tell the administrator,
in words. The message opens in the person's own mail program. It never holds a document's title or file name."""
from __future__ import annotations

import json
import os
from urllib.parse import quote

from .config import settings


def _path():
    return os.path.join(settings.data_dir, "contact.json")


def address() -> str:
    try:
        with open(_path()) as f:
            return str(json.load(f).get("email") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def save(email: str) -> None:
    os.makedirs(settings.data_dir, exist_ok=True)
    tmp = _path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"email": email}, f)
    os.replace(tmp, _path())


def link(subject: str = "", body: str = "") -> str:
    """A mailto: address with the message filled in; "" when no address is set."""
    to = address()
    if not to:
        return ""
    return f"mailto:{quote(to, safe='@')}?subject={quote(subject or 'Question about the ' + settings.site_name)}" \
        + (f"&body={quote(body)}" if body else "")
