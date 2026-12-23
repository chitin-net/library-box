"""Wire the real Anthropic backend + spend ledger from config.

The API key is read from the environment (or a proxy's env), never from
policies.yaml and never logged. A zero spend cap means no remote calls.
"""
from __future__ import annotations

import logging
from typing import Optional

from dispatcher import AnthropicBackend, Backend, Dispatcher, JobStore
from librarybox.config import Config
from librarybox.spend import SpendLedger
from policy import Policies

log = logging.getLogger("librarybox.cloud")


def build_backend(cfg: Config) -> Optional[AnthropicBackend]:
    if not cfg.anthropic_api_key:
        log.info("no ANTHROPIC_API_KEY; dispatcher will stay local")
        return None
    return AnthropicBackend(api_key=cfg.anthropic_api_key)


def build_spend(store: JobStore, cfg: Config) -> SpendLedger:
    return SpendLedger(store.db, store._lock, cfg.spend_cap_usd)


def build_dispatcher(store: JobStore, policies: Policies, cfg: Config,
                     backend: Optional[Backend] = None,
                     validator=None) -> Optional[Dispatcher]:
    backend = backend if backend is not None else build_backend(cfg)
    if backend is None:
        return None
    if validator is None:
        # I13: remote answers get the same local provenance pipeline. Build a
        # validator off the configured retriever when possible; a failure here
        # degrades to structural-only checks, never blocks dispatch.
        try:
            from librarybox.retrieve import QdrantRetriever
            from librarybox.runtime import build_validator
            validator = build_validator(QdrantRetriever.from_config(
                qdrant_path=cfg.qdrant_path,
                qdrant_url=cfg.qdrant_url,
                embedder_kind=cfg.embedder_kind,
                collection=cfg.qdrant_collection,
                min_score=cfg.retrieve_min_score,
            ))
        except Exception as e:  # noqa: BLE001
            log.warning("dispatcher validator unavailable (%s); "
                        "remote answers get structural checks only", e)
            validator = None
    return Dispatcher(
        store, backend, policies=policies,
        spend=build_spend(store, cfg),
        validator=validator,
    )
