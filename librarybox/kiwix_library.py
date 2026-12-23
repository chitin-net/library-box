"""One source of truth for the Kiwix book name.

An on-box source link is `/kiwix/<book>/<entry-path>`. Two independent things
have to agree on `<book>`: the link builder (the indexer, writing
`zim_article_url` into every chunk) and kiwix-serve (which names books from
`library.xml`). By default they do NOT agree — kiwix-manage derives the name
from the archive's own metadata, so a link can be perfectly formed and still
404, with everything else in the system looking correct.

So the name is set explicitly, from the I1 domain tag, and both sides call
`book_name_for()`. That turns "check one link by hand on the box" into a
property a test can hold for every archive, now and later.

Stdlib only: this runs on the serving node, where `libzim` is not installed.
"""
from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable, Optional

from librarybox import CANONICAL_CORPUS_TAGS

log = logging.getLogger("librarybox.kiwix")

# Travels with the ZIMs: written next to them at index time, read by the
# installer when it builds library.xml on the box.
BOOKS_SIDECAR = "librarybox-books.json"


class KiwixLibraryError(RuntimeError):
    pass


def book_name_for(domain: str) -> str:
    """The Kiwix book name for an I1 corpus tag.

    Identity today — but it is a function, not a bare interpolation, so the
    link builder and the library builder cannot drift if it ever stops being
    identity.
    """
    d = (domain or "").strip()
    if d not in CANONICAL_CORPUS_TAGS:
        raise KiwixLibraryError(
            f"{d!r} is not a canonical I1 corpus tag; valid tags are "
            f"{sorted(CANONICAL_CORPUS_TAGS)}"
        )
    return d


def article_url(domain: str, entry_path: str) -> str:
    """The on-box tap-through URL for one article (I12b).

    The namespace comes from the archive: older ZIMs carry `A/` in the entry
    path, ZIM 6+ carry none. Adding our own produced a doubled segment.
    """
    return f"/kiwix/{book_name_for(domain)}/{str(entry_path).lstrip('/')}"


# --- sidecar: which archive holds which corpus ------------------------------

def load_sidecar(zim_dir: Path) -> dict:
    """{zim filename: domain tag}. Missing file is not an error."""
    p = Path(zim_dir) / BOOKS_SIDECAR
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise KiwixLibraryError(f"{p} is not valid JSON: {e}") from e
    books = data.get("books") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in (books or {}).items()}


def record_book(zim_path: Path, domain: str) -> Path:
    """Record `archive -> domain` beside the archive, so the mapping survives
    the copy from the build machine to the box."""
    zim_path = Path(zim_path)
    name = book_name_for(domain)
    sidecar = zim_path.parent / BOOKS_SIDECAR
    books = load_sidecar(zim_path.parent)
    books[zim_path.name] = name
    sidecar.write_text(
        json.dumps({"books": dict(sorted(books.items()))}, indent=2) + "\n",
        encoding="utf-8",
    )
    return sidecar


# --- library.xml ------------------------------------------------------------

def _books(root: ET.Element) -> Iterable[ET.Element]:
    return root.iter("book")


def book_names(library_xml: Path) -> dict:
    """{book path (filename): name attribute} from a library.xml."""
    tree = ET.parse(str(library_xml))
    out = {}
    for book in _books(tree.getroot()):
        path = book.get("path") or book.get("zimPathToSave") or ""
        out[Path(path).name] = book.get("name") or ""
    return out


def apply_book_names(library_xml: Path, mapping: dict) -> dict:
    """Rewrite each <book name=…> from `mapping` ({filename: domain}).

    Returns {filename: name} for what was set. Books with no mapping entry are
    left alone and reported by the caller — guessing a name would recreate the
    silent 404 this module exists to remove.
    """
    path = Path(library_xml)
    tree = ET.parse(str(path))
    root = tree.getroot()
    applied, unmapped = {}, []
    for book in _books(root):
        fname = Path(book.get("path") or book.get("zimPathToSave") or "").name
        domain = mapping.get(fname)
        if not domain:
            unmapped.append(fname)
            continue
        name = book_name_for(domain)
        book.set("name", name)
        applied[fname] = name
    tree.write(str(path), encoding="UTF-8", xml_declaration=True)
    if unmapped:
        log.warning(
            "library.xml: no corpus tag for %s — their names are whatever the "
            "archive metadata said, so source links to them may 404. Index "
            "them with `--zim PATH --domain TAG` to record the mapping.",
            ", ".join(sorted(unmapped)),
        )
    return applied


def main(argv: Optional[list] = None) -> int:
    """`python -m librarybox.kiwix_library <library.xml> <zim_dir>` — used by
    the installer after kiwix-manage has built the file."""
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description="Set Kiwix book names from I1 corpus tags")
    ap.add_argument("library_xml", type=Path)
    ap.add_argument("zim_dir", type=Path)
    args = ap.parse_args(argv)

    mapping = load_sidecar(args.zim_dir)
    if not mapping:
        log.warning(
            "no %s in %s — book names left as the archives declared them. "
            "Source links (I12b) will only resolve if those names happen to "
            "equal the corpus tags.", BOOKS_SIDECAR, args.zim_dir,
        )
        return 0
    applied = apply_book_names(args.library_xml, mapping)
    for fname, name in sorted(applied.items()):
        log.info("library.xml: %s -> name=%s", fname, name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
