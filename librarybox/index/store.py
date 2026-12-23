"""Qdrant writer/reader. Payload `domain` is the I1 tag."""
from __future__ import annotations

import uuid
from pathlib import Path

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm

from librarybox.index.chunk import Chunk
from librarybox.index.embed import E5_DIM


COLLECTION = "librarybox"

# Reserved meta point recording which embedder built the collection (I5).
# It carries no `domain` key, so the domain-filtered search and the I1 tag scan
# never see it; only read_collection_meta retrieves it by id.
META_POINT_ID = str(uuid.uuid5(uuid.NAMESPACE_URL, "librarybox|collection-meta"))


def open_client(path: str | Path | None = None, url: str | None = None) -> QdrantClient:
    """Local on-disk store (portable payload) or a running server.

    The collection is just files — build on a Mac/laptop, copy to a Pi unchanged.
    """
    if path:
        return QdrantClient(path=str(path))
    return QdrantClient(url=url or "http://127.0.0.1:6333")


def ensure_collection(client: QdrantClient, name: str = COLLECTION, dim: int = E5_DIM,
                     *, on_disk: bool = False, quantization: str = "int8") -> None:
    """Create the collection with the TARGET box's memory posture (I14).

    `on_disk` keeps vectors off the heap — the difference between serving and
    OOMing on a constrained tier — and INT8 scalar quantization shrinks the
    resident footprint on every tier. Both are baked in at build time because
    the collection is built on a capable machine and copied to the box, so the
    build has to be told which tier it is building FOR.
    """
    existing = {c.name for c in client.get_collections().collections}
    if name in existing:
        return
    quant = None
    if quantization == "int8":
        quant = qm.ScalarQuantization(
            scalar=qm.ScalarQuantizationConfig(
                type=qm.ScalarType.INT8,
                # Keep the quantized vectors resident even when the raw ones
                # are on disk: that is what makes the on-disk posture usable.
                always_ram=True,
            )
        )
    elif quantization not in (None, "", "none"):
        raise ValueError(
            f"unknown qdrant_quantization {quantization!r}; policies.yaml "
            "hardware.postures.<tier>.qdrant_quantization accepts int8 or none"
        )
    client.create_collection(
        collection_name=name,
        vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE,
                                       on_disk=on_disk),
        quantization_config=quant,
    )
    # No-op on embedded/local Qdrant; required once this payload sits behind a server.
    client.create_payload_index(
        collection_name=name,
        field_name="domain",
        field_schema=qm.PayloadSchemaType.KEYWORD,
    )


def recreate_collection(client: QdrantClient, name: str = COLLECTION, dim: int = E5_DIM,
                        *, on_disk: bool = False, quantization: str = "int8") -> None:
    existing = {c.name for c in client.get_collections().collections}
    if name in existing:
        client.delete_collection(name)
    ensure_collection(client, name, dim, on_disk=on_disk, quantization=quantization)


def point_id(chunk: Chunk, ordinal: int) -> str:
    """Stable, CONTENT-ADDRESSED chunk id: hash of normalized text + provenance.

    Forward-compatibility hook (shared-corpus escalation): a participating
    provider hosting the same corpus can be sent chunk *ids* instead of chunk
    *text*, so ids must be reproducible from content — the same text at the
    same provenance yields the same id across rebuilds and machines.
    """
    import hashlib
    norm = " ".join((chunk.text or "").split()).lower()
    content = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    raw = (f"{content}|{chunk.domain}|{chunk.source_zim}|"
           f"{chunk.article_title}|{chunk.section_path}|{ordinal}")
    return str(uuid.uuid5(uuid.NAMESPACE_URL, raw))


def upsert_chunks(
    client: QdrantClient,
    chunks: list[Chunk],
    vectors: list[list[float]],
    collection: str = COLLECTION,
) -> int:
    if len(chunks) != len(vectors):
        raise ValueError("chunks/vectors length mismatch")
    points = []
    for i, (ch, vec) in enumerate(zip(chunks, vectors)):
        pid = point_id(ch, i)
        points.append(qm.PointStruct(
            id=pid,
            vector=vec,
            payload={
                "domain": ch.domain,
                "source_zim": ch.source_zim,
                "article_title": ch.article_title,
                "section_path": ch.section_path,
                "zim_article_url": ch.zim_article_url,
                "text": ch.text,
                "chunk_id": pid,  # content-addressed; travels with the chunk
            },
        ))
    if points:
        client.upsert(collection_name=collection, points=points)
    return len(points)


def write_collection_meta(
    client: QdrantClient,
    embedder_name: str,
    dim: int,
    collection: str = COLLECTION,
    corpus_version: str | None = None,
) -> None:
    vec = [0.0] * dim
    vec[0] = 1.0  # cosine distance rejects the zero vector
    payload = {"librarybox_meta": True, "embedder": embedder_name, "dim": dim}
    if corpus_version:
        # Shared-corpus hook: providers holding the same corpus_version can be
        # sent chunk ids instead of chunk text (future workstream, not built).
        payload["corpus_version"] = corpus_version
    client.upsert(
        collection_name=collection,
        points=[qm.PointStruct(id=META_POINT_ID, vector=vec, payload=payload)],
    )


def corpus_version_of(chunks: list[Chunk]) -> str:
    """Deterministic, order-independent version of a chunk set."""
    import hashlib
    ids = sorted(point_id(ch, i) for i, ch in enumerate(chunks))
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:16]


def read_collection_meta(client: QdrantClient, collection: str = COLLECTION) -> dict | None:
    try:
        recs = client.retrieve(
            collection_name=collection, ids=[META_POINT_ID], with_payload=True,
        )
    except Exception:  # collection missing / server error: caller decides
        return None
    for rec in recs:
        payload = rec.payload or {}
        if payload.get("librarybox_meta"):
            return payload
    return None


def observed_domain_tags(client: QdrantClient, collection: str = COLLECTION) -> frozenset[str]:
    tags: set[str] = set()
    offset = None
    while True:
        records, offset = client.scroll(
            collection_name=collection,
            limit=256,
            offset=offset,
            with_payload=["domain"],
            with_vectors=False,
        )
        for rec in records:
            payload = rec.payload or {}
            if "domain" in payload:
                tags.add(str(payload["domain"]))
        if offset is None:
            break
    return frozenset(tags)


def search(
    client: QdrantClient,
    query_vector: list[float],
    corpus: tuple[str, ...] | list[str],
    top_k: int = 6,
    collection: str = COLLECTION,
) -> list[dict]:
    filt = qm.Filter(
        must=[
            qm.FieldCondition(
                key="domain",
                match=qm.MatchAny(any=list(corpus)),
            )
        ]
    )
    resp = client.query_points(
        collection_name=collection,
        query=query_vector,
        query_filter=filt,
        limit=top_k,
        with_payload=True,
    )
    out = []
    for h in resp.points:
        p = h.payload or {}
        out.append({
            "score": float(h.score or 0.0),
            "text": p.get("text", ""),
            "domain": p.get("domain"),
            "source_zim": p.get("source_zim"),
            "article_title": p.get("article_title"),
            "section_path": p.get("section_path"),
            "zim_article_url": p.get("zim_article_url"),
        })
    return out
