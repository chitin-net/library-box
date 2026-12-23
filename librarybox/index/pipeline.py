"""Build a Qdrant collection from articles. Payload `domain` is the I1 tag."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from librarybox.index.chunk import Chunk, chunk_article
from librarybox.index.embed import Embedder, HashEmbedder
from librarybox.index.sources import Article, load_manifest, prepare
from librarybox.index.store import (
    COLLECTION,
    observed_domain_tags,
    open_client,
    recreate_collection,
    upsert_chunks,
    write_collection_meta,
)
from librarybox.validation import validate_tag_contract
from policy import Policies

log = logging.getLogger("librarybox.index")


@dataclass
class IndexResult:
    indexed_chunks: int = 0
    indexed_articles: int = 0
    pruned: int = 0
    tags: frozenset[str] = field(default_factory=frozenset)


def articles_to_chunks(articles: list[Article]) -> tuple[list[Chunk], int]:
    chunks: list[Chunk] = []
    pruned = 0
    for art in articles:
        prepared = prepare(art)
        if prepared is None:
            pruned += 1
            log.info("pruned %s (%s)", art.title, art.domain)
            continue
        art, sections = prepared
        chunks.extend(chunk_article(
            art.chunking,
            title=art.title,
            sections=sections,
            source_zim=art.source_zim,
            zim_article_url=art.zim_article_url,
            domain=art.domain,
        ))
    return chunks, pruned


def build_index(
    articles: list[Article],
    *,
    qdrant_path: Path,
    policies: Policies,
    embedder: Embedder | None = None,
    collection: str = COLLECTION,
    enforce_tag_contract: bool = True,
    on_disk: bool = False,
    quantization: str = "int8",
) -> IndexResult:
    embedder = embedder or HashEmbedder()
    chunks, pruned = articles_to_chunks(articles)
    client = open_client(path=qdrant_path)
    try:
        # I14: the collection is built for a TARGET tier's posture, because it
        # is built here and copied to the box.
        recreate_collection(client, collection, dim=embedder.dim,
                            on_disk=on_disk, quantization=quantization)
        vectors = embedder.embed_passages([c.text for c in chunks]) if chunks else []
        upsert_chunks(client, chunks, vectors, collection=collection)
        # Stamp the collection with its embedder (I5) and a content-addressed
        # corpus version (shared-corpus escalation hook).
        from librarybox.index.store import corpus_version_of
        write_collection_meta(client, embedder.name, embedder.dim, collection,
                              corpus_version=corpus_version_of(chunks))
        tags = observed_domain_tags(client, collection)
    finally:
        client.close()
    if enforce_tag_contract:
        validate_tag_contract(policies, tags)
    result = IndexResult(
        indexed_chunks=len(chunks),
        indexed_articles=len({(c.domain, c.article_title) for c in chunks}),
        pruned=pruned,
        tags=tags,
    )
    log.info(
        "indexed %d chunks from %d articles (pruned %d); tags=%s",
        result.indexed_chunks, result.indexed_articles, result.pruned,
        ",".join(sorted(result.tags)),
    )
    return result


def build_from_manifest(
    manifest: Path,
    qdrant_path: Path,
    policies_path: Path,
    embedder: Embedder | None = None,
    collection: str = COLLECTION,
) -> IndexResult:
    return build_index(
        load_manifest(manifest),
        qdrant_path=qdrant_path,
        policies=Policies.load(str(policies_path)),
        embedder=embedder,
        collection=collection,
    )
