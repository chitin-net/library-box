"""P2: real retriever + local-model client. I2 = empty medical retrieval refuses."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import JobState, JobStore  # noqa: E402
from librarybox import PINNED_LOCAL_MODEL  # noqa: E402
from librarybox.index.embed import HashEmbedder, QUERY_PREFIX, PASSAGE_PREFIX  # noqa: E402
from librarybox.index.pipeline import build_from_manifest  # noqa: E402
from librarybox.index.store import open_client  # noqa: E402
from librarybox.local_model import LocalModelError, OllamaLocalModel  # noqa: E402
from librarybox.retrieve import QdrantRetriever  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Intake, Worker  # noqa: E402

MANIFEST = ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"


class RecordingModel:
    def __init__(self):
        self.calls: list[tuple[list, int | None]] = []

    def generate(self, messages: list, max_tokens):
        self.calls.append((messages, max_tokens))
        return "[local model answer grounded in retrieved passages]"


@pytest.fixture
def indexed(tmp_path):
    qpath = tmp_path / "qdrant"
    embedder = HashEmbedder()
    build_from_manifest(MANIFEST, qpath, ROOT / "policies.yaml", embedder=embedder)
    client = open_client(path=qpath)
    retriever = QdrantRetriever(client, embedder)
    yield retriever, embedder
    client.close()


def test_i5_same_embedder_prefixes_index_and_query():
    """I5: query and passage paths share one model; only the e5 prefix differs."""
    e = HashEmbedder()
    assert e.name == HashEmbedder().name
    q = e.embed_queries(["fever"])[0]
    p = e.embed_passages(["fever"])[0]
    assert q != p
    assert len(q) == len(p) == 384
    # Prefix constants are what a later E5Embedder will apply too.
    assert QUERY_PREFIX.startswith("query:")
    assert PASSAGE_PREFIX.startswith("passage:")


def test_retriever_returns_medical_hit_with_provenance(indexed):
    retriever, _ = indexed
    hits = retriever.search(
        "child with high fever malaria danger signs",
        corpus=("hesperian", "wikimed"),
    )
    assert hits, "expected a grounded medical hit from the fixture corpus"
    h = hits[0]
    assert h.source_zim.endswith(".zim")
    assert h.article_title
    assert h.section_path
    assert h.zim_article_url.startswith("/kiwix/")


def test_i2_unmatched_medical_query_refuses_and_never_calls_model(indexed):
    retriever, _ = indexed
    model = RecordingModel()
    store = JobStore(":memory:")
    worker = Worker(store, Policies.load(str(ROOT / "policies.yaml")), retriever, model)
    jid = worker.process(Intake(
        "u-miss", "medical", "triage",
        {"symptom": "qelthar vortannis zyzzyva syndrome xyzzy"},
        consent_egress=True,
    ))
    job = next(j for j in store.by_state(JobState.REFUSED) if j.id == jid)
    assert "No relevant information" in (job.answer_local or "")
    assert model.calls == [], "I2: ground-or-refuse must not call the local model"


def test_matched_medical_query_calls_model_and_does_not_refuse(indexed):
    retriever, _ = indexed
    model = RecordingModel()
    store = JobStore(":memory:")
    worker = Worker(store, Policies.load(str(ROOT / "policies.yaml")), retriever, model)
    jid = worker.process(Intake(
        "u-hit", "medical", "triage",
        {"symptom": "child with high fever malaria", "age": 4},
        consent_egress=True,
    ))
    refused = [j for j in store.by_state(JobState.REFUSED) if j.id == jid]
    assert not refused
    assert len(model.calls) == 1
    _messages, max_tokens = model.calls[0]
    assert max_tokens is None, "medical truncate:false must leave max_tokens unset"
    job = next(j for j in store.by_state(JobState.ANSWERED_LOCAL) if j.id == jid)
    assert job.policy_key == "medical.triage"
    assert "Fever" in job.messages_json or "fever" in job.messages_json.lower()


def test_ollama_omits_max_tokens_when_unset_and_parses_content():
    captured = {}

    class _Resp:
        def read(self):
            return json.dumps({
                "choices": [{"message": {"content": "grounded answer [1]"}}]
            }).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=0):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        return _Resp()

    model = OllamaLocalModel(endpoint="http://lan-box:11434/v1", model=PINNED_LOCAL_MODEL)
    with patch("librarybox.local_model.urllib.request.urlopen", fake_urlopen):
        text = model.generate(
            [{"role": "user", "content": "hello"}], max_tokens=None,
        )
    assert text == "grounded answer [1]"
    assert captured["url"].endswith("/v1/chat/completions")
    assert captured["body"]["model"] == PINNED_LOCAL_MODEL
    assert captured["body"]["temperature"] == 0
    assert captured["body"]["stream"] is False
    assert "max_tokens" not in captured["body"]


def test_ollama_sends_max_tokens_when_profile_allows_truncate():
    captured = {}

    class _Resp:
        def read(self):
            return json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=0):
        captured["body"] = json.loads(req.data.decode())
        return _Resp()

    model = OllamaLocalModel()
    with patch("librarybox.local_model.urllib.request.urlopen", fake_urlopen):
        model.generate([{"role": "user", "content": "q"}], max_tokens=1024)
    assert captured["body"]["max_tokens"] == 1024


def test_ollama_down_is_an_error_not_a_parametric_answer():
    model = OllamaLocalModel(endpoint="http://127.0.0.1:1", timeout=0.2)
    with pytest.raises(LocalModelError):
        model.generate([{"role": "user", "content": "q"}], max_tokens=16)
    assert model.ready() is False
