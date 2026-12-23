"""P8: operator ops view, medical never shed, disclaimers on medical/legal."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import Egress, Job, JobState, JobStore, Lane  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.forms import MEDICAL_DISCLAIMER, disclaimer_for  # noqa: E402
from librarybox.queue_worker import QueueWorker  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Worker  # noqa: E402

OK = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"
POL = Policies.load(str(ROOT / "policies.yaml"))


class _Hit:
    def search(self, q, c, top_k=6):
        return [Chunk("p", "hesperian.zim", "T", "O", "/k")]


class _M:
    def generate(self, m, t):
        return "ans"


def test_disclaimer_mapping():
    assert disclaimer_for("medical.triage") == MEDICAL_DISCLAIMER
    assert disclaimer_for("legal.rights")
    assert disclaimer_for("general.info") is None


def test_ops_operator_only_and_disclaimer_on_inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK))
    db = str(tmp_path / "jobs.db")
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", db)
    store = JobStore(db)
    w = Worker(store, POL, _Hit(), _M())
    with TestClient(create_app(Config.load(), worker=w, start_loop=False)) as c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        assert c.get("/api/ops").status_code == 200
        assert "medical_queued" in c.get("/api/ops").json()
        c.post("/api/intake", json={
            "domain": "medical", "subintent": "triage",
            "fields": {"age": "4", "symptom": "fever"}, "consent_egress": True,
        })
        job = store.by_state(JobState.QUEUED)[0]
        w.run_job(job)
        item = c.get("/api/inbox").json()["items"][0]
        assert item["disclaimer"] == MEDICAL_DISCLAIMER
        c.post("/api/auth/logout")
        c.post("/api/auth/enroll", json={"username": "bob", "password": "correct-horse"})
        assert c.get("/api/ops").status_code == 403


def test_load_shed_never_drops_medical():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _M())
    for i in range(12):
        store.add(Job(
            id=f"g{i}", user_id="u", state=JobState.QUEUED, lane=Lane.BATCH,
            egress=Egress.OPEN, urgent=False, upgrade_eligible=False,
            domain="general/info", policy_key="general.info", model="x",
            max_tokens=16, messages_json="[]",
            intake_json=json.dumps({"user_id": "u", "domain": "general",
                                    "subintent": "info", "fields": {"question": "q"}}),
        ))
    for i in range(4):
        store.add(Job(
            id=f"m{i}", user_id="u", state=JobState.QUEUED, lane=Lane.SYNC,
            egress=Egress.CONSENTED, urgent=True, upgrade_eligible=True,
            domain="medical/triage", policy_key="medical.triage", model="x",
            max_tokens=None, messages_json="[]",
            intake_json=json.dumps({"user_id": "u", "domain": "medical",
                                    "subintent": "triage",
                                    "fields": {"symptom": "fever", "age": "4"},
                                    "consent_egress": True}),
        ))
    qw = QueueWorker(w, retrieve_workers=4)
    try:
        qw.drain_once(limit=4, shed_non_medical_over=5)
    finally:
        qw.stop()
    left = {j.id for j in store.by_state(JobState.QUEUED)}
    assert not any(i.startswith("m") for i in left), "medical jobs must not be shed"
    assert any(i.startswith("g") for i in left)
    done = store.by_state(JobState.DELIVERED, JobState.ANSWERED_LOCAL, JobState.REFUSED)
    assert {j.id for j in done} >= {"m0", "m1", "m2", "m3"}
