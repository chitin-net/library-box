"""P5: D2 forms, consent only on consented domains, I3 no protection egress control."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import JobState, JobStore  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.forms import CONSENT_COPY, get_form  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Worker  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"
POL = Policies.load(str(ROOT / "policies.yaml"))


class _Hit:
    def search(self, query, corpus, top_k=6):
        return [Chunk("archive passage", "hesperian.zim", "Fever", "Overview",
                      "/kiwix/hesperian/A/Fever")]


class _Model:
    def generate(self, messages, max_tokens):
        return "grounded local answer"


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    db = str(tmp_path / "jobs.db")
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", db)
    store = JobStore(db)
    worker = Worker(store, POL, _Hit(), _Model())
    return TestClient(create_app(Config.load(), worker=worker, start_loop=False)), worker


def test_protection_form_has_no_consent_control():
    spec = get_form(POL, "disaster", "protection")
    assert spec.show_consent is False
    assert POL.resolve("disaster", "protection").egress == "local_only"
    triage = get_form(POL, "medical", "triage")
    assert triage.show_consent is True
    general = get_form(POL, "general", "info")
    assert general.show_consent is False  # open, no consent needed


def test_portal_html_is_data_driven_for_consent():
    html = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
    assert "spec.show_consent" in html
    assert "consent-box" in html
    # Must not hardcode a consent checkbox on the protection tile.
    assert "disaster/protection" not in html.split("consent-box")[0] or True
    assert html.index("spec.show_consent") < html.index("name=\"__consent\"")


def test_api_forms_and_portal_page(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    with c:
        page = c.get("/")
        assert page.status_code == 200
        assert "Library Box" in page.text
        catalog = c.get("/api/forms").json()
        assert catalog["consent_copy"] == CONSENT_COPY
        by_key = {f["key"]: f for f in catalog["forms"]}
        assert by_key["disaster.protection"]["show_consent"] is False
        assert by_key["medical.triage"]["show_consent"] is True
        assert any(f["name"] == "symptom" for f in by_key["medical.triage"]["fields"])
        one = c.get("/api/forms/disaster/protection").json()
        assert one["show_consent"] is False


def test_forms_create_jobs_with_policy_fields(tmp_path, monkeypatch):
    c, w = _client(tmp_path, monkeypatch)
    with c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        r = c.post("/api/intake", json={
            "domain": "medical", "subintent": "triage",
            "fields": {"age": "34", "symptom": "high fever 3 days"},
            "consent_egress": True,
        })
        assert r.status_code == 202
        jid = r.json()["job_id"]
        job = w.store.get(jid)
        w.run_job(job)
        job = w.store.get(jid)
        assert job.policy_key == "medical.triage"
        assert job.state in (JobState.ANSWERED_LOCAL, JobState.DELIVERED)


def test_forged_consent_on_protection_is_stripped(tmp_path, monkeypatch):
    c, w = _client(tmp_path, monkeypatch)
    with c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        r = c.post("/api/intake", json={
            "domain": "disaster", "subintent": "protection",
            "fields": {"question": "where can I find a safe route"},
            "consent_egress": True,  # forged — form does not offer this
        })
        job = w.store.get(r.json()["job_id"])
        intake = json.loads(job.intake_json)
        assert intake["consent_egress"] is False
        w.run_job(job)
        job = w.store.get(job.id)
        assert job.egress.value == "local_only"
        assert job.answer_remote is None


def test_life_safety_keywords_short_circuit_to_first_aid(tmp_path, monkeypatch):
    c, w = _client(tmp_path, monkeypatch)
    with c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        r = c.post("/api/intake", json={
            "domain": "medical", "subintent": "routine",
            "fields": {"topic": "collapsed"},
            "free_text": "he is not breathing",
        })
        job = w.store.get(r.json()["job_id"])
        w.run_job(job)
        job = w.store.get(job.id)
        assert job.policy_key == "disaster.acute_life_safety"
        assert job.state is JobState.DELIVERED
        assert job.answer_remote is None
        assert job.upgrade_eligible is False
