"""Drop disambiguation, list, and too-short pages before they hit the index."""
from __future__ import annotations

import re

_DISAMBIG = re.compile(r"disambiguation", re.I)
_LIST = re.compile(r"^lists? of\b", re.I)
MIN_CHARS = 200


def prune_reason(title: str, body: str) -> str | None:
    t = (title or "").strip()
    if _DISAMBIG.search(t) or _DISAMBIG.search(body[:400]):
        return "disambiguation"
    if _LIST.match(t):
        return "list"
    if len((body or "").strip()) < MIN_CHARS:
        return "short"
    return None
