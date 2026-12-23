"""P4: self-enroll, I8 inbox isolation, recovery, TTL."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import Egress, Job, JobState, JobStore, Lane  # noqa: E402
from librarybox.config import Config  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Worker  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"


class _HitRetriever:
    def search(self, query, corpus, top_k=6):
        from worker import Chunk
        return [Chunk("solar panels turn light into electricity",
                      "simple_wikipedia.zim", "Solar panel", "Overview",
                      "/kiwix/simple_wikipedia/A/Solar_panel")]


class _Model:
    def generate(self, messages, max_tokens):
        return "a solar panel converts sunlight."


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    db = str(tmp_path / "jobs.db")
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", db)
    monkeypatch.setenv("LIBRARYBOX_TTL_DAYS", "30")
    monkeypatch.setenv("LIBRARYBOX_TTL_PROTECTION_DAYS", "7")
    store = JobStore(db)
    worker = Worker(store, Policies.load(str(ROOT / "policies.yaml")),
                    _HitRetriever(), _Model())
    return TestClient(create_app(Config.load(), worker=worker, start_loop=False))


def test_user_b_cannot_read_user_a_inbox(tmp_path, monkeypatch):
    with _app(tmp_path, monkeypatch) as c:
        a = c.post("/api/auth/enroll",
                   json={"username": "alice", "password": "correct-horse"}).json()
        assert a["is_operator"] is True
        r = c.post("/api/intake", json={
            "domain": "general", "subintent": "info",
            "fields": {"question": "what is a solar panel"},
        })
        assert r.status_code == 202
        jid = r.json()["job_id"]
        c.post("/api/auth/logout")
        c.post("/api/auth/enroll",
               json={"username": "bob", "password": "correct-horse"})
        assert c.get("/api/inbox").json()["items"] == []
        assert c.get(f"/api/inbox/{jid}").status_code == 404
        assert c.get(f"/api/jobs/{jid}").status_code == 404
        assert c.get("/api/inbox/does-not-exist").status_code == 404


def test_offline_recovery_resets_password(tmp_path, monkeypatch):
    with _app(tmp_path, monkeypatch) as c:
        enrolled = c.post("/api/auth/enroll",
                          json={"username": "alice", "password": "correct-horse"}).json()
        code = enrolled["recovery_code"]
        assert "-" in code
        c.post("/api/auth/logout")
        bad = c.post("/api/auth/login",
                     json={"username": "alice", "password": "wrong-password"})
        assert bad.status_code == 401
        rec = c.post("/api/auth/recover", json={
            "username": "alice",
            "recovery_code": code,
            "new_password": "new-password-ok",
        })
        assert rec.status_code == 200
        # old password dead; recovery consumed sessions
        c.post("/api/auth/logout")
        assert c.post("/api/auth/login",
                      json={"username": "alice", "password": "correct-horse"}).status_code == 401
        assert c.post("/api/auth/login",
                      json={"username": "alice", "password": "new-password-ok"}).status_code == 200


def test_operator_reset(tmp_path, monkeypatch):
    with _app(tmp_path, monkeypatch) as c:
        c.post("/api/auth/enroll",
               json={"username": "alice", "password": "correct-horse"})
        c.post("/api/auth/logout")
        c.post("/api/auth/enroll",
               json={"username": "bob", "password": "correct-horse"})
        # bob is not operator
        denied = c.post("/api/auth/operator-reset",
                        json={"username": "alice", "new_password": "reset-by-op1"})
        assert denied.status_code == 403
        c.post("/api/auth/logout")
        c.post("/api/auth/login",
               json={"username": "alice", "password": "correct-horse"})
        ok = c.post("/api/auth/operator-reset",
                    json={"username": "bob", "new_password": "reset-by-op1"})
        assert ok.status_code == 200
        c.post("/api/auth/logout")
        assert c.post("/api/auth/login",
                      json={"username": "bob", "password": "reset-by-op1"}).status_code == 200


def test_ttl_expires_answers_protection_shorter(tmp_path, monkeypatch):
    with _app(tmp_path, monkeypatch) as c:
        c.post("/api/auth/enroll",
               json={"username": "alice", "password": "correct-horse"})
        me = c.get("/api/me").json()
        store = c.app.state.store
        old = time.time() - 40 * 86400
        store.add(Job(
            id="old-gen", user_id=me["user_id"], state=JobState.DELIVERED,
            lane=Lane.BATCH, egress=Egress.OPEN, urgent=False,
            upgrade_eligible=False, domain="general/info",
            policy_key="general.info", model="local", max_tokens=1024,
            messages_json="[]", answer_local="stale general answer",
            created_at=old,
        ))
        mid = time.time() - 10 * 86400
        store.add(Job(
            id="old-prot", user_id=me["user_id"], state=JobState.DELIVERED,
            lane=Lane.BATCH, egress=Egress.LOCAL_ONLY, urgent=True,
            upgrade_eligible=False, domain="disaster/protection",
            policy_key="disaster.protection", model="local", max_tokens=None,
            messages_json="[]", answer_local="stale protection answer",
            created_at=mid,
        ))
        store.add(Job(
            id="fresh", user_id=me["user_id"], state=JobState.DELIVERED,
            lane=Lane.BATCH, egress=Egress.OPEN, urgent=False,
            upgrade_eligible=False, domain="general/info",
            policy_key="general.info", model="local", max_tokens=1024,
            messages_json="[]", answer_local="fresh answer",
            created_at=time.time(),
        ))
        items = {i["job_id"]: i for i in c.get("/api/inbox").json()["items"]}
        assert items["old-gen"]["answer_local"] is None
        assert items["old-prot"]["answer_local"] is None
        assert items["fresh"]["answer_local"] == "fresh answer"


def test_delete_my_inbox(tmp_path, monkeypatch):
    with _app(tmp_path, monkeypatch) as c:
        c.post("/api/auth/enroll",
               json={"username": "alice", "password": "correct-horse"})
        c.post("/api/intake", json={
            "domain": "general", "subintent": "info",
            "fields": {"question": "solar"},
        })
        assert c.get("/api/inbox").json()["items"]
        gone = c.delete("/api/inbox")
        assert gone.status_code == 200
        assert gone.json()["deleted"] >= 1
        assert c.get("/api/inbox").json()["items"] == []


def test_model_selection_is_per_tier_not_per_ram_number():
    """I14 replaced `recommend_local_model(ram_gb)` — picking a model by
    reading a RAM number is the assumption the invariant removes. The tag now
    comes from the tier's posture, and unmeasured tiers are null on purpose so
    nobody inherits another tier's figure."""
    import librarybox.models as models
    from policy import Policies

    assert not hasattr(models, "recommend_local_model"), \
        "selection by RAM number must not come back"

    postures = Policies.load(str(ROOT / "policies.yaml")).hardware["postures"]
    assert postures["tier-8g"]["model_tag"] == "gemma4:e2b"
    assert postures["tier-4g"]["model_tag"] is None
    assert postures["tier-16g"]["model_tag"] is None
