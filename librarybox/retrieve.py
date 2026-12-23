"""Query-time retrieval. Same embedder as the indexer (I5); filter by I1 domain tag."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from librarybox import PINNED_EMBED_MODEL
from librarybox.floors import MEDICAL_TAGS, FloorSet, floors_for_embedder
from librarybox.index.embed import Embedder, HashEmbedder, load_embedder
from librarybox.index.store import (
    COLLECTION,
    open_client,
    read_collection_meta,
    search as qdrant_search,
)
from worker import Chunk

log = logging.getLogger("librarybox.retrieve")

# Legacy single floor, used only when no per-domain FloorSet is provided. Tuned
# on the HASH stand-in; real e5 compresses cosine scores into ~0.7-1.0, where
# 0.20 admits everything. Real-e5 serving therefore requires a FloorSet (see
# `librarybox.calibrate`), and medical corpora refuse without a calibrated one.
DEFAULT_MIN_SCORE = 0.20

ALLOW_PROVISIONAL_ENV = "LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL"


class EmbedderMismatchError(RuntimeError):
    """The collection was built with a different embedder than the retriever (I5)."""


class QdrantRetriever:
    def __init__(
        self,
        client,
        embedder: Embedder,
        collection: str = COLLECTION,
        min_score: float = DEFAULT_MIN_SCORE,
        floors: FloorSet | None = None,
        verify_meta: bool = True,
    ):
        self.client = client
        self.embedder = embedder
        self.collection = collection
        self.min_score = min_score
        self.floors = floors
        self._warned_provisional = False
        if verify_meta:
            self._verify_collection_embedder()

    @classmethod
    def from_config(
        cls,
        *,
        qdrant_path: Path | None = None,
        qdrant_url: str | None = None,
        embedder: Embedder | None = None,
        embedder_kind: str = "hash",
        collection: str = COLLECTION,
        min_score: float = DEFAULT_MIN_SCORE,
        floors: FloorSet | None = None,
        floors_path: Path | None = None,
        embedder_resident: bool = True,
    ) -> "QdrantRetriever":
        client = open_client(path=qdrant_path, url=None if qdrant_path else qdrant_url)
        if embedder is None and not embedder_resident:
            # I14 `tier-4g` posture: construct the embedder per query and drop
            # it, trading latency for footprint. `name`/`dim` are still known
            # without loading, so the I5 collection check below still works.
            from librarybox.index.embed import OnDemandEmbedder

            probe = load_embedder(embedder_kind)
            embedder = OnDemandEmbedder(kind=embedder_kind, name=probe.name,
                                        dim=probe.dim)
            del probe
            log.info("I14   embedder                   = on-demand (released between queries)")
        embedder = embedder or load_embedder(embedder_kind)
        if floors is None:
            floors = floors_for_embedder(embedder.name, path=floors_path)
            if floors is None:
                log.warning(
                    "no score floors found for embedder %r — falling back to the "
                    "legacy single floor %.2f. Run `python -m librarybox.calibrate`.",
                    embedder.name, min_score,
                )
        return cls(
            client,
            embedder,
            collection=collection,
            min_score=min_score,
            floors=floors,
        )

    # --- I5: the collection remembers which embedder built it ---------------
    def _verify_collection_embedder(self) -> None:
        meta = read_collection_meta(self.client, self.collection)
        if meta is None:
            log.warning(
                "collection %r carries no embedder meta (built before I5 "
                "stamping?) — cannot verify it matches %r. Rebuild the index "
                "to stamp it.", self.collection, self.embedder.name,
            )
            return
        built_with = meta.get("embedder")
        if built_with != self.embedder.name:
            raise EmbedderMismatchError(
                f"I5 violation: collection {self.collection!r} was built with "
                f"embedder {built_with!r} but the retriever is configured with "
                f"{self.embedder.name!r}. Serving would return garbage scores. "
                "Re-index, or fix LIBRARYBOX_EMBEDDER."
            )

    # --- I2 floor policy ----------------------------------------------------
    def _serving_real_model(self) -> bool:
        return self.embedder.name == PINNED_EMBED_MODEL

    def _refuse_uncalibrated_medical(self, medical: frozenset[str]) -> bool:
        """Real e5 + medical corpus + no calibrated_real floors => refuse.

        Empty retrieval feeds ground-or-refuse (I2), so the user gets an
        explicit refusal instead of an answer grounded through an untrusted
        floor. Set LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL=1 to bench-test only.
        """
        if not self._serving_real_model():
            return False
        if self.floors is not None and self.floors.calibrated_real:
            return False
        if os.environ.get(ALLOW_PROVISIONAL_ENV) == "1":
            log.warning(
                "%s=1: serving medical corpora %s on %s floors — bench "
                "testing only, NOT for deployment.",
                ALLOW_PROVISIONAL_ENV, sorted(medical),
                self.floors.status if self.floors else "missing",
            )
            return False
        log.error(
            "refusing medical retrieval on %s: floors for %r are %s "
            "(calibrated_real required). Run `python -m librarybox.calibrate` "
            "against the production index.",
            sorted(medical), self.embedder.name,
            self.floors.status if self.floors else "missing",
        )
        return True

    def _floor_for(self, domain: str | None) -> float:
        if self.floors is not None:
            return self.floors.floor_for(domain)
        return self.min_score

    def search(self, query: str, corpus: tuple, top_k: int = 6) -> list[Chunk]:
        if not corpus or not (query or "").strip():
            return []
        medical = frozenset(corpus) & MEDICAL_TAGS
        if medical and self._refuse_uncalibrated_medical(medical):
            return []
        if (
            medical
            and self.floors is not None
            and not self.floors.calibrated_real
            and not self._warned_provisional
        ):
            self._warned_provisional = True
            log.warning(
                "serving medical corpora on %s floors (embedder %r) — "
                "real-corpus calibration is the remaining gate before medical "
                "deployment.", self.floors.status, self.embedder.name,
            )
        vector = self.embedder.embed_queries([query])[0]
        hits = qdrant_search(
            self.client, vector, corpus, top_k=top_k, collection=self.collection,
        )
        out: list[Chunk] = []
        for h in hits:
            if h["score"] < self._floor_for(h.get("domain")):
                continue
            out.append(Chunk(
                text=h["text"] or "",
                source_zim=h["source_zim"] or "",
                article_title=h["article_title"] or "",
                section_path=h["section_path"] or "",
                zim_article_url=h["zim_article_url"] or "",
            ))
        return out


def default_embedder() -> Embedder:
    """Hash stand-in unless the caller asks for e5. Never mix the two on one collection."""
    return HashEmbedder()
