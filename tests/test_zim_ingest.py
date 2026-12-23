"""Real ZIM ingest: write a tiny ZIM with libzim.writer, read it back through
`iter_zim()` and the `--zim` CLI path. No network, no downloaded corpus.

Skipped entirely on a machine without `libzim` installed (the serving node
never has it — this is a build-machine-only dependency).
"""
from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("libzim") is None,
    reason="libzim is a build-machine-only dependency (see requirements-index.txt)",
)


def _make_zim(path: Path) -> None:
    """Write a small ZIM with 3 real articles, 1 stub (too short to survive
    pruning), and a redirect, so tests exercise the filtering logic."""
    from libzim.writer import Blob, Creator, Hint, Item, StringProvider  # noqa: F401

    class HtmlItem(Item):
        def __init__(self, path: str, title: str, html: str):
            super().__init__()
            self._path = path
            self._title = title
            self._html = html

        def get_path(self) -> str:
            return self._path

        def get_title(self) -> str:
            return self._title

        def get_mimetype(self) -> str:
            return "text/html"

        def get_contentprovider(self):
            return StringProvider(self._html)

        def get_hints(self):
            return {Hint.FRONT_ARTICLE: True}

    creator = Creator(str(path)).config_indexing(False, "eng")
    with creator as c:
        c.add_item(HtmlItem(
            "Solar_panel", "Solar panel",
            "<html><body><h1>Solar panel</h1>"
            "<p>" + ("A solar panel converts sunlight into electricity. " * 8) + "</p>"
            "</body></html>",
        ))
        c.add_item(HtmlItem(
            "Fever_in_a_child", "Fever in a child",
            "<html><body><h1>Fever in a child</h1>"
            "<p>" + ("Give fluids and watch for danger signs in a feverish child. " * 8) + "</p>"
            "</body></html>",
        ))
        c.add_item(HtmlItem(
            "Bacterial_infection", "Bacterial infection",
            "<html><body><h1>Bacterial infection</h1>"
            "<p>" + ("Antibiotics treat bacterial infections, not viral ones. " * 8) + "</p>"
            "</body></html>",
        ))
        # Too short — should survive iter_zim() (it's still a real html entry)
        # but get pruned later by prepare()/build_index(), not by iter_zim().
        c.add_item(HtmlItem("Stub", "Stub", "<html><body><p>too short</p></body></html>"))
        c.add_redirection("Solar_panel_alt", "Solar panel (redirect)", "Solar_panel", {})
        c.set_mainpath("Solar_panel")


@pytest.fixture()
def zim_path(tmp_path) -> Path:
    z = tmp_path / "smoke.zim"
    _make_zim(z)
    return z


def test_iter_zim_returns_expected_articles(zim_path):
    from librarybox.index.sources import iter_zim

    arts = iter_zim(zim_path, "wikimed", "wiki")
    titles = {a.title for a in arts}
    assert titles == {"Solar panel", "Fever in a child", "Bacterial infection", "Stub"}
    for a in arts:
        assert a.domain == "wikimed"
        assert a.source_zim == "smoke.zim"
        assert a.chunking == "wiki"
        assert a.zim_article_url.startswith("/kiwix/wikimed/")
        assert "<html" in a.html


def test_kiwix_url_does_not_double_the_zim_namespace(zim_path):
    """Regression: the namespace lives in the ZIM entry path, so prepending our
    own produced `/kiwix/<d>/A/A/Fever`. A doubled segment 404s on the box,
    which silently breaks the on-box source tap-through (I12b) — the single
    thing these links exist to do."""
    from librarybox.index.sources import iter_zim

    for a in iter_zim(zim_path, "wikimed", "wiki"):
        tail = a.zim_article_url[len("/kiwix/wikimed/"):]
        assert not tail.startswith("A/A/"), a.zim_article_url
        # The URL must reproduce the archive's own path exactly.
        assert "//" not in a.zim_article_url


def test_iter_zim_skips_redirects_and_non_article_entries(zim_path):
    from librarybox.index.sources import iter_zim

    arts = iter_zim(zim_path, "wikimed", "wiki")
    # The redirect alias and libzim's own bookkeeping entries (Counter,
    # listing/*, title/xapian, the mainPage redirect) must not appear.
    paths = {a.zim_article_url for a in arts}
    assert not any("Solar_panel_alt" in p for p in paths)
    assert not any("Counter" in p or "listing" in p or "xapian" in p or "mainPage" in p for p in paths)
    assert len(arts) == 4


def test_iter_zim_limit_caps_article_count(zim_path):
    from librarybox.index.sources import iter_zim

    arts = iter_zim(zim_path, "wikimed", "wiki", limit=2)
    assert len(arts) == 2


def test_cli_zim_end_to_end(zim_path, tmp_path):
    from librarybox.index.__main__ import main
    from librarybox.index.store import open_client

    qpath = tmp_path / "qdrant"
    rc = main([
        "--zim", str(zim_path),
        "--domain", "wikimed",
        "--qdrant-path", str(qpath),
        "--embedder", "hash",
        "--no-tag-contract",
    ])
    assert rc == 0

    client = open_client(path=qpath)
    points, _ = client.scroll(collection_name="librarybox", limit=100, with_payload=True)
    domains = {p.payload.get("domain") for p in points if p.payload.get("domain")}
    assert domains == {"wikimed"}
    client.close()


def test_cli_zim_caps_with_limit(zim_path, tmp_path):
    from librarybox.index.__main__ import main

    qpath = tmp_path / "qdrant"
    rc = main([
        "--zim", str(zim_path),
        "--domain", "wikimed",
        "--limit", "1",
        "--qdrant-path", str(qpath),
        "--embedder", "hash",
        "--no-tag-contract",
    ])
    assert rc == 0


def test_cli_zim_rejects_invalid_domain(zim_path, tmp_path):
    from librarybox.index.__main__ import main

    with pytest.raises(SystemExit) as exc:
        main([
            "--zim", str(zim_path),
            "--domain", "notatag",
            "--qdrant-path", str(tmp_path / "qdrant"),
            "--embedder", "hash",
            "--no-tag-contract",
        ])
    msg = str(exc.value)
    assert "notatag" in msg
    assert "wikimed" in msg  # one of the valid tags is named


def test_cli_rejects_manifest_and_zim_together(zim_path, tmp_path):
    from librarybox.index.__main__ import main

    with pytest.raises(SystemExit) as exc:
        main([
            "--manifest", str(ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"),
            "--zim", str(zim_path),
            "--domain", "wikimed",
            "--qdrant-path", str(tmp_path / "qdrant"),
            "--embedder", "hash",
        ])
    assert "mutually exclusive" in str(exc.value)


def test_cli_zim_without_tag_contract_warns_loudly(zim_path, tmp_path, caplog):
    from librarybox.index.__main__ import main

    with caplog.at_level(logging.WARNING, logger="librarybox.index"):
        rc = main([
            "--zim", str(zim_path),
            "--domain", "wikimed",
            "--qdrant-path", str(tmp_path / "qdrant"),
            "--embedder", "hash",
            "--no-tag-contract",
        ])
    assert rc == 0
    warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("no-tag-contract" in w and "NOT" in w for w in warnings)


def test_cli_zim_without_no_tag_contract_flag_fails_tag_contract(zim_path, tmp_path):
    """A single-domain ZIM cannot satisfy the ten-tag I1 contract by default."""
    from librarybox.index.__main__ import main
    from librarybox.validation import TagContractError

    with pytest.raises(TagContractError):
        main([
            "--zim", str(zim_path),
            "--domain", "wikimed",
            "--qdrant-path", str(tmp_path / "qdrant"),
            "--embedder", "hash",
        ])
