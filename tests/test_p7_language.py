"""P7: language persists; non-English retrieval; I10 blocks medical local translation."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import JobState, JobStore  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.i18n import local_translation_allowed  # noqa: E402
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.index.pipeline import build_from_manifest  # noqa: E402
from librarybox.index.store import open_client  # noqa: E402
from librarybox.retrieve import QdrantRetriever  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Intake, Worker  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"
MANIFEST = ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"
POL = Policies.load(str(ROOT / "policies.yaml"))


class RecordingTranslator:
    def __init__(self):
        self.calls = []

    def translate(self, text, target, source="en"):
        self.calls.append((text, target, source))
        return f"[{target}] {text}"


class _Model:
    def generate(self, messages, max_tokens):
        return "A solar panel turns sunlight into electricity."


def test_i10_policy():
    assert local_translation_allowed("general.info") is True
    assert local_translation_allowed("agricultural.general") is True
    assert local_translation_allowed("medical.triage") is False
    assert local_translation_allowed("medical.routine") is False
    assert local_translation_allowed("wash.general") is False
    assert local_translation_allowed("legal.rights") is False
    assert local_translation_allowed("disaster.acute_life_safety") is False


def test_language_persists_on_user(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    store = JobStore(str(tmp_path / "jobs.db"))
    worker = Worker(
        store, POL,
        type("R", (), {"search": staticmethod(lambda q, c, top_k=6: [])})(),
        _Model(),
    )
    with TestClient(create_app(Config.load(), worker=worker, start_loop=False)) as c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        assert c.get("/api/me").json()["language"] == "en"
        langs = c.get("/api/languages").json()["languages"]
        assert any(l["code"] == "es" for l in langs)
        r = c.put("/api/me/language", json={"language": "es"})
        assert r.json()["language"] == "es"
        assert c.get("/api/me").json()["language"] == "es"
        c.post("/api/auth/logout")
        c.post("/api/auth/login", json={"username": "alice", "password": "correct-horse"})
        assert c.get("/api/me").json()["language"] == "es"


def test_spanish_query_retrieves_and_medical_is_not_translated(tmp_path):
    qpath = tmp_path / "qdrant"
    embedder = HashEmbedder()
    build_from_manifest(MANIFEST, qpath, ROOT / "policies.yaml", embedder=embedder)
    client = open_client(path=qpath)
    retriever = QdrantRetriever(client, embedder)
    hits = retriever.search("fiebre niño malaria", corpus=("hesperian", "wikimed"))
    assert hits, "non-English query should retrieve the Spanish hesperian fixture"
    assert "fiebre" in hits[0].text.lower() or "Fiebre" in hits[0].article_title

    xf = RecordingTranslator()
    store = JobStore(":memory:")
    worker = Worker(store, POL, retriever, _Model(), translator=xf)

    med = worker.process(Intake(
        "u1", "medical", "triage",
        {"symptom": "fiebre niño malaria", "age": "4"},
        consent_egress=True, language="es",
    ))
    job = store.get(med)
    assert job.state is not JobState.REFUSED
    assert xf.calls == [], "I10: local translator must not run on medical"
    assert "[es]" not in (job.answer_local or "")

    xf.calls.clear()
    gen = worker.process(Intake(
        "u1", "general", "info",
        {"question": "what is a solar panel"},
        language="es",
    ))
    gj = store.get(gen)
    assert xf.calls, "general answers may be locally translated"
    assert gj.answer_local.startswith("[es]")
    client.close()
