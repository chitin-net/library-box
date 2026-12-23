"""P1: clean, prune, chunk, index; I1 against a real collection; provenance."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox import CANONICAL_CORPUS_TAGS  # noqa: E402
from librarybox.index.chunk import chunk_article, chunk_wiki, token_count  # noqa: E402
from librarybox.index.clean import clean_html, flattened_text  # noqa: E402
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.index.pipeline import build_from_manifest  # noqa: E402
from librarybox.index.prune import prune_reason  # noqa: E402
from librarybox.index.store import search  # noqa: E402
from librarybox.index.store import open_client  # noqa: E402
from librarybox.validation import validate_tag_contract  # noqa: E402
from policy import Policies  # noqa: E402

MANIFEST = ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"


def test_clean_strips_nav_infobox_references_keeps_heading():
    html = (ROOT / "librarybox/fixtures/corpus/simple_wikipedia.html").read_text()
    sections = clean_html(html)
    blob = flattened_text(sections)
    assert "chrome" not in blob.lower()
    assert "infobox" not in blob.lower()
    assert "should be stripped" not in blob.lower()
    assert any(name == "How they work" for name, _ in sections)
    assert "photovoltaic" in blob.lower()


def test_prune_disambiguation_list_short():
    assert prune_reason("Mercury (disambiguation)", "Mercury may refer to.") == "disambiguation"
    assert prune_reason("List of rivers", "A long enough body " * 20) == "list"
    assert prune_reason("Tiny", "too short") == "short"
    assert prune_reason("Fever in a child", "x" * 200) is None


def test_wiki_chunk_prefix_and_size():
    paras = ["word " * 80 for _ in range(8)]  # 8 * 80 = 640 tokens if one section
    sections = [("How they work", "\n\n".join(p.strip() for p in paras))]
    chunks = chunk_wiki(
        title="Solar panel", sections=sections,
        source_zim="simple_wikipedia.zim",
        zim_article_url="/kiwix/simple_wikipedia/A/Solar_panel",
        domain="simple_wikipedia",
    )
    assert len(chunks) >= 2
    assert all(c.text.startswith("Solar panel › How they work") for c in chunks)
    assert all(token_count(c.text) <= 420 for c in chunks)


def test_procedure_stays_whole():
    steps = " ".join(f"{i}. Do the next first-aid action carefully." for i in range(1, 40))
    chunks = chunk_article(
        "procedure",
        title="CPR for adults",
        sections=[("Chest compressions", steps)],
        source_zim="first_aid.zim",
        zim_article_url="/kiwix/first_aid/A/CPR",
        domain="first_aid",
    )
    assert len(chunks) == 1
    assert "1." in chunks[0].text and "39." in chunks[0].text
    assert chunks[0].text.startswith("CPR for adults › Chest compressions")


def test_index_fixture_passes_i1_and_sample_query_has_provenance(tmp_path):
    qpath = tmp_path / "qdrant"
    result = build_from_manifest(
        MANIFEST, qpath, ROOT / "policies.yaml", embedder=HashEmbedder(),
    )
    assert result.indexed_chunks >= 10
    assert result.tags == CANONICAL_CORPUS_TAGS
    policies = Policies.load(str(ROOT / "policies.yaml"))
    validate_tag_contract(policies, result.tags)

    client = open_client(path=qpath)
    qvec = HashEmbedder().embed_queries(["child with high fever malaria danger signs"])[0]
    hits = search(client, qvec, corpus=("hesperian", "wikimed"), top_k=3)
    assert hits, "expected at least one medical hit"
    top = hits[0]
    for key in ("source_zim", "article_title", "section_path", "zim_article_url", "domain"):
        assert top.get(key), f"missing provenance {key}"
    assert top["domain"] in {"hesperian", "wikimed"}
    assert top["source_zim"].endswith(".zim")
    assert top["zim_article_url"].startswith("/kiwix/")
