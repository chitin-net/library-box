"""P3: intake enqueues without blocking; generation is single-consumer (I6)."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import JobState, JobStore  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.local_model import SerializedLocalModel  # noqa: E402
from librarybox.queue_worker import QueueWorker  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"


class TrackingRetriever:
    def __init__(self, delay: float = 0.12):
        self.delay = delay
        self._lock = threading.Lock()
        self.current = 0
        self.max_current = 0

    def search(self, query: str, corpus: tuple, top_k: int = 6) -> list[Chunk]:
        with self._lock:
            self.current += 1
            self.max_current = max(self.max_current, self.current)
        time.sleep(self.delay)
        with self._lock:
            self.current -= 1
        if "obscure" in query.lower():
            return []
        return [Chunk(
            text="passage about fever and fluids",
            source_zim="hesperian.zim", article_title="Fever in a child",
            section_path="What to do", zim_article_url="/kiwix/hesperian/A/Fever",
        )]


class SlowModel:
    def __init__(self, delay: float = 0.08):
        self.delay = delay
        self.calls = 0

    def generate(self, messages: list, max_tokens):
        self.calls += 1
        time.sleep(self.delay)
        return "[slow local answer]"


def _worker(tmp_path) -> Worker:
    store = JobStore(str(tmp_path / "jobs.db"))
    return Worker(
        store,
        Policies.load(str(ROOT / "policies.yaml")),
        TrackingRetriever(),
        SlowModel(),
    )


def _client(tmp_path, worker: Worker) -> TestClient:
    return TestClient(create_app(
        Config.load(),
        worker=worker,
        start_loop=False,
    ))


def _enroll(client: TestClient, username: str = "alice", password: str = "correct-horse") -> dict:
    r = client.post("/api/auth/enroll", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    w = _worker(tmp_path)
    # share the same store the app will open... create_app opens its own JobStore
    # from config path. Point worker at that same path.
    w.store = JobStore(str(tmp_path / "jobs.db"))
    return w


def test_intake_returns_immediately_as_queued(env, tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    w = env
    with _client(tmp_path, w) as client:
        _enroll(client, "alice")
        # Time intake only: app startup and argon2 enrollment are slow on old
        # machines and say nothing about whether HTTP waits on generation.
        t0 = time.monotonic()
        r = client.post("/api/intake", json={
            "domain": "medical", "subintent": "triage",
            "fields": {"symptom": "high fever"}, "consent_egress": True,
        })
        elapsed = time.monotonic() - t0
        assert r.status_code == 202
        assert r.json()["state"] == "queued"
        assert elapsed < 0.2, "HTTP must not wait on retrieve/generate"
        job = w.store.get(r.json()["job_id"])
        assert job is not None and job.state is JobState.QUEUED


def test_concurrent_submits_stay_queued_until_drain(env, tmp_path):
    w = env
    with _client(tmp_path, w) as client:
        _enroll(client, "alice")
        ids = []
        for i in range(4):
            r = client.post("/api/intake", json={
                "domain": "general", "subintent": "info",
                "fields": {"question": f"what is a solar panel {i}"},
            })
            assert r.status_code == 202
            ids.append(r.json()["job_id"])
        assert w.store.count(JobState.QUEUED) == 4
        qw = QueueWorker(w, retrieve_workers=4)
        try:
            n = qw.drain_once(limit=4)
            assert n == 4
        finally:
            qw.stop()
        assert w.store.count(JobState.QUEUED) == 0
        done = w.store.by_state(JobState.DELIVERED, JobState.ANSWERED_LOCAL)
        assert {j.id for j in done} == set(ids)


def test_i6_only_one_generation_in_flight_retrieval_overlaps(env, tmp_path):
    w = env
    retr = w.retriever
    assert isinstance(retr, TrackingRetriever)
    for i in range(3):
        w.enqueue(Intake(f"u{i}", "general", "info", {"question": f"solar {i}"}))
    qw = QueueWorker(w, retrieve_workers=3)
    try:
        t0 = time.monotonic()
        qw.drain_once(limit=3)
        elapsed = time.monotonic() - t0
    finally:
        qw.stop()
    serial = isinstance(w.local, SerializedLocalModel)
    assert serial
    assert w.local.max_in_flight == 1
    assert retr.max_current >= 2, "retrieval should overlap across jobs"
    # 3 serial generates of 0.08s plus parallel retrieve ~0.12s; not 3*(0.12+0.08)
    assert elapsed < 0.55
    assert elapsed >= 0.20


def test_cross_user_job_status_hidden(env, tmp_path):
    w = env
    with _client(tmp_path, w) as client:
        _enroll(client, "alice")
        r = client.post("/api/intake", json={
            "domain": "general", "subintent": "info",
            "fields": {"question": "solar"},
        })
        jid = r.json()["job_id"]
        client.post("/api/auth/logout")
        _enroll(client, "bob")
        denied = client.get(f"/api/jobs/{jid}")
        assert denied.status_code == 404
        client.post("/api/auth/logout")
        client.post("/api/auth/login", json={"username": "alice", "password": "correct-horse"})
        own = client.get(f"/api/jobs/{jid}")
        assert own.status_code == 200
        assert own.json()["state"] == "queued"
        assert "answer_local" in own.json()
