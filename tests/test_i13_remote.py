"""I13: remote answers carry reachable evidence — RAG-over-remote validation,
excerpts into the inbox, grounding modes, medical guards. All against the mock
backend; live web-search behavior is gated and unverified here."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import (  # noqa: E402
    AnthropicBackend, Dispatcher, Egress, Job, JobState, JobStore, Lane,
    MockBackend,
)
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.provenance import (  # noqa: E402
    CROSSCHECK_FLAG, DOSE_WITHHELD, EXCERPTS_HEADER, SOURCES_HEADER,
    UNVERIFIED_REMOTE_LABEL, UNVERIFIED_REMOTE_MEDICAL_LABEL,
    REMOTE_GENERAL, REMOTE_ON_LOCAL_SOURCES, REMOTE_WEB_SOURCED,
    AnswerValidator, SupportThreshold,
)
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

POL = Policies.load(str(ROOT / "policies.yaml"))

FEVER_CHUNK = Chunk(
    "Give plenty of liquids. Watch for danger signs such as a stiff neck or "
    "a fever lasting more than three days.",
    "hesperian.zim", "Fever in a child", "Care", "/kiwix/hesperian/A/Fever",
)


class _Hit:
    def search(self, query, corpus, top_k=6):
        return [FEVER_CHUNK]


class _Model:
    def generate(self, messages, max_tokens):
        return "Fluids and watching for danger signs [1]."


def _delivered(store, jid):
    return next(j for j in store.by_state(*list(JobState)) if j.id == jid)


def _chunkless_job(jid="cl1", policy_key="general.info", lane=Lane.BATCH,
                   egress=Egress.OPEN, urgent=False):
    return Job(
        id=jid, user_id="u", state=JobState.PROMPT_READY, lane=lane,
        egress=egress, urgent=urgent, upgrade_eligible=True,
        domain=policy_key.replace(".", "/"), policy_key=policy_key,
        model="m", max_tokens=1024,
        messages_json=json.dumps([{"role": "user", "content": "q"}]),
        intake_json=json.dumps({"user_id": "u", "fields": {"q": "question"}}),
    )


# --- I13(a): RAG-over-remote ------------------------------------------------

def _run_medical_upgrade(backend, canned=None):
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model())
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "high fever three days"},
                           consent_egress=True))
    if canned:
        backend.canned[jid] = canned
    backend.online = True
    disp = Dispatcher(store, backend, policies=POL)
    disp.run_once(); disp.run_once()
    return store, jid


def test_rag_over_remote_validated_against_onbox_chunks():
    store, jid = _run_medical_upgrade(MockBackend())
    job = _delivered(store, jid)
    assert job.state is JobState.DELIVERED
    assert job.grounding_mode == REMOTE_ON_LOCAL_SOURCES
    assert SOURCES_HEADER in job.answer_remote, "citations resolve on-box"
    assert "/kiwix/hesperian/A/Fever" in job.answer_remote
    # I13(e): the local preliminary stays visible next to the upgrade.
    assert job.answer_local and SOURCES_HEADER in job.answer_local


def test_remote_forged_citation_stripped_locally():
    store, jid = _run_medical_upgrade(
        MockBackend(), canned="Fluids help [1]. Made-up claim [8].",
    )
    job = _delivered(store, jid)
    assert "[8]" not in job.answer_remote and "[1]" in job.answer_remote
    rep = json.loads(job.verification_json)["remote"]
    assert rep["citations"]["invalid_stripped"] == [8]


def test_remote_medical_dose_redacted_even_on_local_sources():
    """I11 holds at every tier: a computed dose from the frontier model is
    withheld unless it quotes the archive verbatim."""
    store, jid = _run_medical_upgrade(
        MockBackend(), canned="Give exactly 250 mg every 6 hours [1].",
    )
    job = _delivered(store, jid)
    assert "250 mg" not in job.answer_remote
    assert DOSE_WITHHELD in job.answer_remote


# --- I13(b): excerpts travel back -------------------------------------------

def test_web_sourced_answer_carries_excerpts_into_inbox():
    store = JobStore(":memory:")
    store.add(_chunkless_job())
    backend = MockBackend()
    backend.online = True
    backend.excerpts_for_chunkless = [
        {"title": "WHO factsheet", "url": "https://who.int/x",
         "text": "Quoted passage the offline user can read."},
    ]
    disp = Dispatcher(store, backend, policies=POL)
    disp.run_once(); disp.run_once()
    job = _delivered(store, "cl1")
    assert job.state is JobState.DELIVERED
    assert job.grounding_mode == REMOTE_WEB_SOURCED
    assert EXCERPTS_HEADER in job.answer_remote
    assert "Quoted passage the offline user can read." in job.answer_remote
    evidence = json.loads(job.evidence_json)
    assert evidence and evidence[0]["title"] == "WHO factsheet"


# --- I13(c)/(d): grounding modes + weakest tier ------------------------------

def test_remote_general_is_labeled_unverified():
    store = JobStore(":memory:")
    store.add(_chunkless_job())
    backend = MockBackend(); backend.online = True
    disp = Dispatcher(store, backend, policies=POL)
    disp.run_once(); disp.run_once()
    job = _delivered(store, "cl1")
    assert job.grounding_mode == REMOTE_GENERAL
    assert job.answer_remote.startswith(UNVERIFIED_REMOTE_LABEL)


def test_remote_general_medical_never_gets_archive_authority():
    store = JobStore(":memory:")
    store.add(_chunkless_job(jid="med-cl", policy_key="medical.triage",
                             lane=Lane.SYNC, egress=Egress.CONSENTED, urgent=True))
    backend = MockBackend(); backend.online = True
    backend.canned["med-cl"] = "Probably viral. Take 500 mg paracetamol."
    disp = Dispatcher(store, backend, policies=POL)
    disp.run_once(); disp.run_once()
    job = _delivered(store, "med-cl")
    assert job.grounding_mode == REMOTE_GENERAL
    assert job.answer_remote.startswith(UNVERIFIED_REMOTE_MEDICAL_LABEL)
    assert "health worker" in job.answer_remote
    assert "500 mg" not in job.answer_remote, "I11 at the remote tier"
    assert DOSE_WITHHELD in job.answer_remote


def test_medical_crosscheck_flags_unmatched_remote_claims():
    store = JobStore(":memory:")
    store.add(_chunkless_job(jid="med-cc", policy_key="medical.triage",
                             lane=Lane.SYNC, egress=Egress.CONSENTED, urgent=True))
    backend = MockBackend(); backend.online = True
    backend.canned["med-cc"] = (
        "Feed the child only rice water and avoid all fluids until the fever breaks."
    )
    validator = AnswerValidator(
        embedder=HashEmbedder(),
        support=SupportThreshold(threshold=0.9, status="provisional_fixture"),
        retriever=_Hit(),
    )
    disp = Dispatcher(store, backend, policies=POL, validator=validator)
    disp.run_once(); disp.run_once()
    job = _delivered(store, "med-cc")
    assert CROSSCHECK_FLAG in job.answer_remote
    cc = json.loads(job.verification_json)["remote"]["crosscheck"]
    assert cc["checked"] and cc["related"] == 1 and cc["flagged"]


# --- gated AnthropicBackend construction (no live calls) --------------------

def test_backend_enables_web_search_only_when_no_onbox_chunks():
    b = AnthropicBackend(api_key="test-key-not-used")
    chunkless = _chunkless_job()
    with_chunks = _chunkless_job(jid="wc")
    with_chunks.chunks_json = json.dumps([{"text": "archive passage"}])
    p1 = b._params_for(chunkless)
    p2 = b._params_for(with_chunks)
    assert p1.get("tools") and p1["tools"][0]["name"] == "web_search"
    assert "tools" not in p2, "RAG-over-remote must not let the model discard sources"


def test_backend_parses_cited_text_into_excerpts():
    b = AnthropicBackend(api_key="test-key-not-used")
    resp = {"content": [
        {"type": "text", "text": "Answer part one. ",
         "citations": [{"type": "web_search_result_location",
                        "title": "Some page", "url": "https://x",
                        "cited_text": "the quoted evidence"}]},
        {"type": "text", "text": "Part two."},
    ]}
    out = b._parse_message(resp)
    assert isinstance(out, dict)
    assert out["text"] == "Answer part one. Part two."
    assert out["excerpts"] == [{"title": "Some page", "url": "https://x",
                                "text": "the quoted evidence"}]
    plain = b._parse_message({"content": [{"type": "text", "text": "hi"}]})
    assert plain == "hi"
