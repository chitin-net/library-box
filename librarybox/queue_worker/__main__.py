"""python -m librarybox.queue_worker  — standalone drain process (I6 = this process)."""
from __future__ import annotations

import logging

from dispatcher import JobStore
from librarybox.config import Config
from librarybox.queue_worker import QueueWorker, shed_depth_from_env
from librarybox.runtime import build_worker
from librarybox.validation import validate_from_paths


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cfg = Config.load()
    policies = validate_from_paths(
        cfg.policies_path, cfg.tag_fixture_path,
        qdrant_path=cfg.qdrant_path, qdrant_url=cfg.qdrant_url,
        collection=cfg.qdrant_collection,
    )
    # I14: a drain process running a posture chosen for different hardware is
    # the same defect as a web process doing it.
    from librarybox.preflight.profile import gate_for_service

    profile, posture = gate_for_service(policies)
    store = JobStore(str(cfg.jobs_db_path))
    worker = build_worker(cfg, policies, store, posture=posture, tier=profile.tier)
    log = logging.getLogger("librarybox.queue")
    shed_depth = shed_depth_from_env()
    log.info("queue worker starting  db=%s  tier=%s  shed_depth=%s",
             cfg.jobs_db_path, profile.tier, shed_depth)
    qw = QueueWorker(worker)
    try:
        qw.run_forever(shed_non_medical_over=shed_depth)
    except KeyboardInterrupt:
        qw.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
