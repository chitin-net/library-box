"""Durable queue loop. Retrieval may overlap; generation is single-consumer (I6)."""
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from dispatcher import Job, JobState
from librarybox.local_model import SerializedLocalModel
from worker import Worker

log = logging.getLogger("librarybox.queue")

# Queue depth above which non-medical jobs are DEFERRED (never dropped, A3) so
# medical/life-safety drain first. 0 or empty disables shedding.
DEFAULT_SHED_DEPTH = 8


def shed_depth_from_env() -> int | None:
    raw = os.environ.get("LIBRARYBOX_SHED_DEPTH", str(DEFAULT_SHED_DEPTH)).strip()
    if not raw:
        return None
    depth = int(raw)
    return depth if depth > 0 else None


class QueueWorker:
    def __init__(self, worker: Worker, retrieve_workers: int = 4):
        self.worker = worker
        if not isinstance(worker.local, SerializedLocalModel):
            worker.local = SerializedLocalModel(worker.local)
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, retrieve_workers),
            thread_name_prefix="lb-retrieve",
        )
        self._stop = threading.Event()

    @property
    def generation_in_flight(self) -> int:
        local = self.worker.local
        return getattr(local, "in_flight", 0)

    def drain_once(self, limit: int = 4, shed_non_medical_over: int | None = None) -> int:
        depth = self.worker.store.count(JobState.QUEUED)
        # Shed = DEFER non-medical while medical work is waiting (A3: shed jobs
        # stay QUEUED and are claimed on a later pass). Without the
        # medical-backlog condition an all-general queue above the threshold
        # would starve forever — depth never drops because nothing is claimed.
        medical_only = (
            shed_non_medical_over is not None
            and depth > shed_non_medical_over
            and self.worker.store.count_medical_queued() > 0
        )
        jobs = self.worker.store.claim_queued(limit, medical_only=medical_only)
        if not jobs:
            return 0
        futs = [self._pool.submit(self._safe_run, j) for j in jobs]
        for fut in as_completed(futs):
            fut.result()
        return len(jobs)

    def _safe_run(self, job: Job) -> None:
        try:
            self.worker.run_job(job)
        except Exception:  # noqa: BLE001
            log.exception("job %s failed during retrieve/generate; re-queueing", job.id)
            try:
                self.worker.store.set_state(job.id, JobState.QUEUED)
            except Exception:  # noqa: BLE001
                log.exception("job %s could not be re-queued", job.id)

    def run_forever(
        self,
        interval: float = 0.25,
        shed_non_medical_over: int | None = None,
    ) -> None:
        while not self._stop.is_set():
            n = self.drain_once(shed_non_medical_over=shed_non_medical_over)
            if n == 0:
                self._stop.wait(interval)

    def stop(self) -> None:
        self._stop.set()
        self._pool.shutdown(wait=False)
