"""The Kiwix book name is one source of truth, not a coincidence to check.

A source link is `/kiwix/<book>/<entry-path>`. The indexer writes the `<book>`
half into every chunk; kiwix-serve reads it from library.xml. Left alone those
are two independent decisions, and when they disagree the link 404s while the
answer, the archive and the index all look correct — the worst shape of bug.

These tests hold the property for every archive: every name in the generated
library.xml is a corpus tag the link builder actually emits.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox import CANONICAL_CORPUS_TAGS  # noqa: E402
from librarybox.kiwix_library import (  # noqa: E402
    BOOKS_SIDECAR, KiwixLibraryError, apply_book_names, article_url,
    book_name_for, book_names, load_sidecar, main, record_book,
)

HAS_LIBZIM = importlib.util.find_spec("libzim") is not None


def test_book_name_is_the_corpus_tag_and_rejects_anything_else():
    for tag in CANONICAL_CORPUS_TAGS:
        assert book_name_for(tag) == tag
    with pytest.raises(KiwixLibraryError) as e:
        book_name_for("wikimed_en")           # an archive filename, not a tag
    assert "canonical I1 corpus tag" in str(e.value)


def test_article_url_uses_the_book_name_and_the_archive_namespace():
    assert article_url("hesperian", "A/Fever") == "/kiwix/hesperian/A/Fever"
    assert article_url("hesperian", "Fever") == "/kiwix/hesperian/Fever"
    assert article_url("hesperian", "/A/Fever") == "/kiwix/hesperian/A/Fever"


def _library_xml(tmp_path: Path, books: list) -> Path:
    """A library.xml shaped like kiwix-manage's output, with the names it would
    have produced: derived from archive metadata, NOT from our corpus tags."""
    root = ET.Element("library", {"version": "20110515"})
    for i, (fname, metadata_name) in enumerate(books):
        ET.SubElement(root, "book", {
            "id": f"0000000{i}-0000-0000-0000-00000000000{i}",
            "path": f"/library/zims/{fname}",
            "title": metadata_name.replace("_", " ").title(),
            "name": metadata_name,
            "articleCount": "100",
        })
    p = tmp_path / "library.xml"
    ET.ElementTree(root).write(str(p), encoding="UTF-8", xml_declaration=True)
    return p


def test_generated_library_names_all_match_tags_the_link_builder_emits(tmp_path):
    """The property, stated directly."""
    books = [("wikimed_en_all.zim", "wikipedia_en_medicine"),
             ("hesperian_en.zim", "hesperian_health_guides"),
             ("wikipedia_simple.zim", "wikipedia_en_simple_all")]
    lib = _library_xml(tmp_path, books)
    mapping = {"wikimed_en_all.zim": "wikimed",
               "hesperian_en.zim": "hesperian",
               "wikipedia_simple.zim": "simple_wikipedia"}

    # Before: the archives' own names, which no link would ever point at.
    assert set(book_names(lib).values()) & CANONICAL_CORPUS_TAGS == set()

    apply_book_names(lib, mapping)

    names = book_names(lib)
    assert set(names.values()) == {"wikimed", "hesperian", "simple_wikipedia"}
    for fname, name in names.items():
        assert name in CANONICAL_CORPUS_TAGS, f"{fname} named {name!r}"
        # …and it is exactly the book segment the link builder emits.
        emitted = article_url(mapping[fname], "A/Anything").split("/")[2]
        assert name == emitted


def test_unmapped_books_are_left_alone_and_reported(tmp_path, caplog):
    """Guessing a name would recreate the silent 404 this module removes."""
    lib = _library_xml(tmp_path, [("mystery.zim", "some_other_book")])
    with caplog.at_level("WARNING", logger="librarybox.kiwix"):
        applied = apply_book_names(lib, {})
    assert applied == {}
    assert book_names(lib) == {"mystery.zim": "some_other_book"}
    assert any("mystery.zim" in m for m in caplog.messages)
    assert any("404" in m for m in caplog.messages), "say what breaks"


def test_sidecar_round_trip_and_cli(tmp_path):
    zims = tmp_path / "zims"
    zims.mkdir()
    (zims / "wikimed_en_all.zim").write_bytes(b"not a real zim")
    record_book(zims / "wikimed_en_all.zim", "wikimed")
    assert load_sidecar(zims) == {"wikimed_en_all.zim": "wikimed"}
    assert (zims / BOOKS_SIDECAR).exists()

    # Recording a second archive must not clobber the first.
    (zims / "hesperian_en.zim").write_bytes(b"nor this")
    record_book(zims / "hesperian_en.zim", "hesperian")
    assert load_sidecar(zims) == {"wikimed_en_all.zim": "wikimed",
                                  "hesperian_en.zim": "hesperian"}

    lib = _library_xml(tmp_path, [("wikimed_en_all.zim", "wikipedia_en_medicine"),
                                  ("hesperian_en.zim", "hesperian_health_guides")])
    assert main([str(lib), str(zims)]) == 0
    assert set(book_names(lib).values()) == {"wikimed", "hesperian"}


def test_record_book_refuses_a_non_tag(tmp_path):
    (tmp_path / "x.zim").write_bytes(b"x")
    with pytest.raises(KiwixLibraryError):
        record_book(tmp_path / "x.zim", "not_a_corpus")


def test_cli_without_a_sidecar_warns_rather_than_guessing(tmp_path, caplog):
    lib = _library_xml(tmp_path, [("a.zim", "archive_name")])
    zims = tmp_path / "zims"
    zims.mkdir()
    with caplog.at_level("WARNING", logger="librarybox.kiwix"):
        assert main([str(lib), str(zims)]) == 0
    assert book_names(lib) == {"a.zim": "archive_name"}, "unchanged"
    assert any(BOOKS_SIDECAR in m for m in caplog.messages)


def test_installer_sets_book_names_from_the_tags():
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "librarybox.kiwix_library" in src
    start = src.index("build_kiwix_library() {")
    body = src[start:src.index("\n}", start)]
    assert "-m librarybox.kiwix_library" in body, \
        "the name fix must run where the library is built"
    assert "404" in body, "the failure warning must say what breaks"


@pytest.mark.skipif(not HAS_LIBZIM, reason="libzim not installed")
def test_end_to_end_indexed_links_match_the_served_book_names(tmp_path):
    """Real archives, real indexing, real library.xml: the book segment of
    every emitted link must be a name present in the library."""
    from libzim.writer import Creator, Hint, Item, StringProvider

    from librarybox.index.__main__ import main as index_main
    from librarybox.index.store import open_client
    from librarybox.index.sources import iter_zim

    class _A(Item):
        def __init__(self, path, title, html):
            super().__init__()
            self.p, self.t, self.h = path, title, html

        def get_path(self): return self.p
        def get_title(self): return self.t
        def get_mimetype(self): return "text/html"
        def get_contentprovider(self): return StringProvider(self.h)
        def get_hints(self): return {Hint.FRONT_ARTICLE: True}

    zims = tmp_path / "zims"
    zims.mkdir()
    specs = [("wikimed_en.zim", "wikimed", "A/Bacterial_infection", "Bacterial infection"),
             ("hesperian_en.zim", "hesperian", "A/Fever", "Fever in a child")]
    for fname, _tag, path, title in specs:
        with Creator(str(zims / fname)).config_indexing(True, "eng") as c:
            c.set_mainpath(path)
            c.add_item(_A(path, title,
                          "<html><body><p>" + (f"Guidance about {title}. " * 25)
                          + "</p></body></html>"))

    # Index them the way the manual says to, which also records the sidecar.
    rc = index_main([
        "--zim", f"{zims / 'wikimed_en.zim'}:wikimed",
        "--zim", f"{zims / 'hesperian_en.zim'}:hesperian",
        "--qdrant-path", str(tmp_path / "qd"), "--embedder", "hash",
        "--no-tag-contract",
    ])
    assert rc == 0
    assert load_sidecar(zims) == {"wikimed_en.zim": "wikimed",
                                  "hesperian_en.zim": "hesperian"}

    # The library kiwix-manage would produce, then our naming pass.
    lib = _library_xml(tmp_path, [("wikimed_en.zim", "wikipedia_en_medicine"),
                                  ("hesperian_en.zim", "hesperian_health_guides")])
    assert main([str(lib), str(zims)]) == 0
    served = set(book_names(lib).values())

    # Every link the indexer emitted must name a book the library serves.
    client = open_client(path=tmp_path / "qd")
    try:
        records, _ = client.scroll(collection_name="librarybox", limit=256,
                                   with_payload=["zim_article_url", "domain"],
                                   with_vectors=False)
    finally:
        client.close()
    urls = [r.payload["zim_article_url"] for r in records
            if (r.payload or {}).get("zim_article_url")]
    assert urls, "nothing indexed"
    for url in urls:
        book = url.split("/")[2]
        assert book in served, f"{url} points at a book the library does not serve"
        assert book in CANONICAL_CORPUS_TAGS
        assert "/A/A/" not in url, "namespace doubled"

    # And the same holds reading the archives directly.
    for fname, tag, _p, _t in specs:
        for art in iter_zim(zims / fname, tag, "wiki"):
            assert art.zim_article_url.split("/")[2] in served
