#!/usr/bin/env python3
"""Production entrypoint: the FastAPI app WITH a worker wired.

    uvicorn serve:app --host 127.0.0.1 --port 8000

Why this file exists. `app:app` in app.py is `create_app()` with no arguments,
which leaves `application.state.worker is None`. That is the right default for
tests (and for a portal-only node), but it means `POST /api/intake` answers
`503 worker not configured` — the box serves the portal, lets people sign up,
and refuses every question. `LIBRARYBOX_WORKER=1` does not fix it: that flag
only decides whether the drain loop starts *if* a worker already exists.

So the serving node runs THIS module. It:
  1. loads config and runs the same startup validation the app does, so an I1
     tag drift or a bad media block still fails loudly and early;
  2. builds the retriever + local model via librarybox.runtime.build_worker,
     which is where the embedder-vs-collection check (I5) fires — a mismatch
     stops the service at boot instead of failing every query later;
  3. hands that worker to create_app so intake can enqueue, and starts the
     single-consumer drain loop (I6) in-process unless told not to.

Set LIBRARYBOX_WORKER=0 to build the worker but leave draining to a separate
`python -m librarybox.queue_worker` process pointed at the SAME
LIBRARYBOX_JOBS_DB. Either arrangement answers; running neither does not.
"""
from __future__ import annotations

import logging
import os

from app import create_app
from dispatcher import JobStore
from librarybox.config import Config
from librarybox.runtime import build_worker
from librarybox.validation import validate_from_paths

log = logging.getLogger("librarybox.serve")


STANDIN_EMBEDDER_REFUSAL = (
    "Refusing to start: LIBRARYBOX_EMBEDDER={kind!r} is a stand-in embedder, "
    "but this node is not marked portal-only.\n"
    "  Rebuilding the index with `hash` is NOT a way around a missing e5 "
    "install: the retrieval score floors (I2) were calibrated in the e5 "
    "embedding space, so on a hash collection they stop meaning anything and "
    "ground-or-refuse silently degrades — medical answers would be grounded on "
    "whatever came back.\n"
    "  Pick one:\n"
    "    - install sentence-transformers and serve the e5 index "
    "(LIBRARYBOX_EMBEDDER=e5), or\n"
    "    - set LIBRARYBOX_PORTAL_ONLY=1 to run an explicitly degraded node that "
    "browses archives and media but refuses ground-or-refuse domains."
)


def _check_embedder_posture(cfg) -> None:
    """Close the tempting workaround loudly (see the message above)."""
    from librarybox import PINNED_EMBED_MODEL

    real = cfg.embedder_kind in ("e5", PINNED_EMBED_MODEL, "multilingual-e5-small")
    if real or cfg.portal_only:
        return
    raise SystemExit(STANDIN_EMBEDDER_REFUSAL.format(kind=cfg.embedder_kind))


def _memory_tier(cfg, policies):
    """I14: detect, compare against what was recorded, refuse on drift.

    Runs BEFORE the app binds and before anything heavy loads, so a box on the
    wrong posture never reaches the point of serving. The logic is shared with
    the standalone drain process — see librarybox.preflight.profile.
    """
    from librarybox.preflight.profile import gate_for_service

    return gate_for_service(policies, logger=log)


def build() -> "object":
    cfg = Config.load()
    _check_embedder_posture(cfg)
    if cfg.portal_only:
        log.warning(
            "PORTAL-ONLY node: archives and media are served, but "
            "ground-or-refuse domains (medical, WASH, dosing, safety-critical) "
            "are refused. This is a deliberate degraded mode, not a fault."
        )
    policies = validate_from_paths(
        cfg.policies_path, cfg.tag_fixture_path,
        qdrant_path=cfg.qdrant_path, qdrant_url=cfg.qdrant_url,
        collection=cfg.qdrant_collection,
    )
    profile, posture = _memory_tier(cfg, policies)
    store = JobStore(str(cfg.jobs_db_path))
    worker = build_worker(cfg, policies, store, posture=posture)
    # Default ON here (the opposite of app.py's default): a serving node that
    # enqueues but never drains looks identical to a hung box from the outside.
    drain = os.environ.get("LIBRARYBOX_WORKER", "1") == "1"
    if not drain:
        log.warning(
            "LIBRARYBOX_WORKER=0: this process will enqueue but NOT answer. "
            "Run `python -m librarybox.queue_worker` against the same "
            "LIBRARYBOX_JOBS_DB (%s) or nothing will ever be answered.",
            cfg.jobs_db_path,
        )
    return create_app(cfg, worker=worker, start_loop=drain)


app = build()
