"""HTML cleaning: drop nav/infobox/references, keep section headings."""
from __future__ import annotations

from selectolax.lexbor import LexborHTMLParser

# Selectors that are chrome, not content. Headings stay.
_STRIP = (
    "nav", "footer", "aside", "script", "style", "noscript",
    ".infobox", "table.infobox", ".navbox", ".vertical-navbox",
    ".mw-references-wrap", "ol.references", ".references",
    "sup.reference", "#toc", ".toc", ".mw-editsection",
    ".hatnote", ".thumb", ".sistersitebox",
)

_HEADING = {"h1", "h2", "h3", "h4", "h5", "h6"}


def clean_html(html: str) -> list[tuple[str, str]]:
    """Return ``[(section_path, text)]`` for the article body.

    ``section_path`` is the leaf heading (or ``Overview`` before the first one).
    """
    tree = LexborHTMLParser(html or "")
    for sel in _STRIP:
        for node in tree.css(sel):
            node.decompose()
    root = tree.body or tree.root
    if root is None:
        return []

    sections: list[tuple[str, str]] = []
    current = "Overview"
    buf: list[str] = []

    def flush() -> None:
        text = "\n\n".join(p for p in buf if p).strip()
        if text:
            sections.append((current, text))
        buf.clear()

    for node in root.traverse():
        tag = (node.tag or "").lower()
        if tag in _HEADING:
            flush()
            current = node.text(separator=" ", strip=True) or current
            continue
        if tag in {"p", "li", "dd", "td", "blockquote", "pre"}:
            t = node.text(separator=" ", strip=True)
            if t:
                buf.append(t)
    flush()
    return sections


def flattened_text(sections: list[tuple[str, str]]) -> str:
    return " ".join(text for _, text in sections)
