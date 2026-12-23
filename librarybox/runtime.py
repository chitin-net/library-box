"""Assemble a Worker from config + the deployment's memory tier (I14).

Serving-only hosts still build a retriever; the LocalModel just points at
whatever INFERENCE_ENDPOINT is. What differs per tier is *residency*: whether
the embedder stays in memory, how long Ollama keeps a model loaded, and how
many models may be resident at once. None of those are decided here — they are
read from `hardware.postures.<tier>` in policies.yaml, via the recorded
deployment profile.
"""
from __future__ import annotations

import logging
from typing import Optional

from dispatcher import JobStore
from librarybox.config import Config
from librarybox.floors import support_threshold_for_embedder
from librarybox.local_model import OllamaLocalModel
from librarybox.provenance import AnswerValidator
from librarybox.retrieve import QdrantRetriever
from policy import Policies
from worker import Worker

log = logging.getLogger("librarybox.runtime")


def build_validator(retriever: QdrantRetriever) -> AnswerValidator:
    """I12(d)/I13: sentence-support + cross-check share the retriever's
    embedder, so the support scores live on the same scale the threshold was
    calibrated on."""
    support = support_threshold_for_embedder(retriever.embedder.name)
    if support is None:
        log.warning(
            "no sentence-support threshold for embedder %r — I12(d) will run "
            "structural checks only. Run `python -m librarybox.calibrate "
            "--support-only`.", retriever.embedder.name,
        )
        return AnswerValidator(retriever=retriever)
    return AnswerValidator(
        embedder=retriever.embedder, support=support, retriever=retriever,
    )


def resolve_model_tag(cfg: Config, posture: Optional[dict], tier: str = "?") -> str:
    """Explicit env wins; otherwise the tier's pinned tag.

    A tier whose `model_tag` is null raises rather than inheriting another
    tier's tag — that inheritance is how a 4 GB board ended up nominally
    pinned to a model larger than its entire RAM.
    """
    if cfg.ollama_model:
        log.info("I14   model_tag                  = %s (OLLAMA_MODEL override)",
                 cfg.ollama_model)
        return cfg.ollama_model
    if posture is None:
        from librarybox import PINNED_LOCAL_MODEL

        log.warning(
            "no memory tier available and OLLAMA_MODEL unset — falling back to "
            "the library default %r. A serving node must go through serve.py, "
            "which resolves the tag from the recorded tier (I14).",
            PINNED_LOCAL_MODEL,
        )
        return PINNED_LOCAL_MODEL
    from librarybox.preflight.profile import model_tag_for

    return model_tag_for(posture, tier)


def build_worker(cfg: Config, policies: Policies, store: JobStore,
                 posture: Optional[dict] = None, tier: str = "?") -> Worker:
    posture = posture or {}
    retriever = QdrantRetriever.from_config(
        qdrant_path=cfg.qdrant_path,
        qdrant_url=cfg.qdrant_url,
        embedder_kind=cfg.embedder_kind,
        collection=cfg.qdrant_collection,
        min_score=cfg.retrieve_min_score,
        # I14: constrained tiers load the embedder per query and release it.
        embedder_resident=posture.get("embedder_resident", True),
    )
    model = OllamaLocalModel(
        endpoint=cfg.inference_endpoint,
        model=resolve_model_tag(cfg, posture or None, tier),
        num_ctx=int(posture.get("num_ctx") or cfg.num_ctx),
        keep_alive=posture.get("ollama_keep_alive"),
    )
    from librarybox import PINNED_EMBED_MODEL
    from librarybox.local_model import SerializedLocalModel

    # A portal-only box refuses the unsafe domains, but the ones it still
    # answers are searched with a stand-in embedder — so every answer it does
    # produce has to say so, or a degraded box is indistinguishable from a
    # healthy one to the person reading it.
    degraded = cfg.portal_only or retriever.embedder.name != PINNED_EMBED_MODEL
    if degraded:
        log.warning(
            "degraded retrieval: embedder=%r portal_only=%s — every answer "
            "will carry the limited-search label.",
            retriever.embedder.name, cfg.portal_only,
        )
    return Worker(store, policies, retriever, SerializedLocalModel(model),
                  validator=build_validator(retriever),
                  degraded_retrieval=degraded)
