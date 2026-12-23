"""I12: every answer declares its evidentiary basis — envelope, citation
validation, sentence support, no-source labeling."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import JobState, JobStore  # noqa: E402
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.provenance import (  # noqa: E402
    LOCAL_ARCHIVE, LOCAL_GENERAL, NOT_FROM_DEVICE_LABEL, SOURCES_HEADER,
    UNSUPPORTED_FLAG, AnswerValidator, SupportThreshold, split_sentences,
    support_check, validate_citations,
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


class _Miss:
    def search(self, query, corpus, top_k=6):
        return []


class _Model:
    def __init__(self, answer):
        self.answer = answer

    def generate(self, messages, max_tokens):
        return self.answer


def _job(store, jid):
    return next(j for j in store.by_state(*list(JobState)) if j.id == jid)


# --- policy derivation ------------------------------------------------------

def test_citation_policy_derives_from_grounding():
    assert POL.resolve_key("medical.triage").citation == "required"
    assert POL.resolve_key("wash.general").citation == "required"
    assert POL.resolve_key("general.info").citation == "labeled"
    assert POL.resolve_key("agricultural.general").citation == "labeled"
    for key in ("medical.triage", "medical.routine", "wash.general",
                "disaster.acute_life_safety", "disaster.protection"):
        assert POL.resolve_key(key).verify_support, key
    assert not POL.resolve_key("general.info").verify_support


# --- unit: citation validation ---------------------------------------------

def test_validate_citations_strips_hallucinated_markers():
    text, report = validate_citations("True claim [1]. Fake claim [7]. Also [2].", 2)
    assert "[1]" in text and "[2]" in text and "[7]" not in text
    assert report["invalid_stripped"] == [7]
    assert report["valid"] == [1, 2]


# --- unit: sentence support -------------------------------------------------

def test_support_check_flags_unsupported_sentence():
    emb = HashEmbedder()
    text = ("Give plenty of liquids and watch for danger signs [1]. "
            "Also rub the chest with kerosene twice daily [1].")
    checked, report = support_check(
        text, [FEVER_CHUNK], emb, SupportThreshold(threshold=0.35, status="provisional_fixture"),
    )
    flagged = [f["sentence"] for f in report["flagged"]]
    assert any("kerosene" in s for s in flagged), "the invented claim is flagged"
    assert not any("liquids" in s for s in flagged), "the supported claim is not"
    assert UNSUPPORTED_FLAG in checked


def test_split_sentences_skips_labels_and_envelope():
    text = (NOT_FROM_DEVICE_LABEL + "\nA real sentence about fever care here.\n"
            + SOURCES_HEADER + "\n[1] Fever in a child — /kiwix/x")
    sents = split_sentences(text)
    assert sents == ["A real sentence about fever care here."]


# --- worker integration -----------------------------------------------------

def test_every_grounded_answer_ships_source_envelope():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids and watching for danger signs [1]."))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    job = _job(store, jid)
    assert SOURCES_HEADER in job.answer_local
    assert "/kiwix/hesperian/A/Fever" in job.answer_local
    assert job.grounding_mode == LOCAL_ARCHIVE
    chunks = json.loads(job.chunks_json)
    assert chunks and chunks[0]["zim_article_url"] == "/kiwix/hesperian/A/Fever"


def test_forged_citation_is_stripped_in_delivery():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids help [1]. Trust me [9]."))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    job = _job(store, jid)
    assert "[9]" not in job.answer_local and "[1]" in job.answer_local
    assert json.loads(job.verification_json)["local"]["citations"]["invalid_stripped"] == [9]


def test_unsupported_medical_sentence_flagged_end_to_end():
    store = JobStore(":memory:")
    validator = AnswerValidator(
        embedder=HashEmbedder(),
        support=SupportThreshold(threshold=0.35, status="provisional_fixture"),
    )
    w = Worker(store, POL, _Hit(),
               _Model("Give plenty of liquids and watch danger signs [1]. "
                      "Rub the chest with kerosene twice daily [1]."),
               validator=validator)
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    job = _job(store, jid)
    assert UNSUPPORTED_FLAG in job.answer_local
    sup = json.loads(job.verification_json)["local"]["support"]
    assert sup["checked"] and sup["flagged"]


def test_parametric_answer_is_labeled_not_sourced():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Miss(), _Model("A solar panel converts sunlight."))
    jid = w.process(Intake("u1", "general", "info",
                           {"question": "what is a solar panel"}))
    job = _job(store, jid)
    assert job.answer_local.startswith(NOT_FROM_DEVICE_LABEL)
    assert SOURCES_HEADER not in job.answer_local
    assert job.grounding_mode == LOCAL_GENERAL


def test_ground_or_refuse_still_refuses_uncited():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Miss(), _Model("should never be called"))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "anything"}, consent_egress=True))
    job = _job(store, jid)
    assert job.state is JobState.REFUSED
    assert NOT_FROM_DEVICE_LABEL not in (job.answer_local or "")


def test_dev_build_without_checker_reports_unchecked_not_silent():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids help [1]."))  # default validator
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    sup = json.loads(_job(store, jid).verification_json)["local"]["support"]
    assert sup["checked"] is False and "wired" in sup["reason"]


# --- portal-only: every answer carries the retrieval caveat ----------------

def test_degraded_box_labels_every_answer_it_produces():
    """A portal-only box refuses the unsafe domains, but the ones it still
    answers are searched with a stand-in embedder. Without this label a
    degraded box is indistinguishable from a healthy one to the reader."""
    from librarybox.provenance import STANDIN_RETRIEVAL_LABEL

    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids and danger signs [1]."),
               degraded_retrieval=True)
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    job = _job(store, jid)
    assert job.answer_local.startswith(STANDIN_RETRIEVAL_LABEL), \
        "the caveat leads, because it qualifies everything under it"
    assert json.loads(job.render_json)["local"]["retrieval_quality"] == "standin"
    # It qualifies coverage, not the quotes — the sources are still real.
    assert SOURCES_HEADER in job.answer_local


def test_degraded_box_labels_parametric_answers_and_refusals_too():
    from librarybox.provenance import STANDIN_RETRIEVAL_LABEL

    store = JobStore(":memory:")
    w = Worker(store, POL, _Miss(), _Model("A solar panel converts sunlight."),
               degraded_retrieval=True)
    jid = w.process(Intake("u1", "general", "info", {"question": "solar panel"}))
    assert _job(store, jid).answer_local.startswith(STANDIN_RETRIEVAL_LABEL)

    # A refusal is an answer the user reads, and "nothing found" is exactly the
    # claim a stand-in embedder is least entitled to make confidently.
    jid2 = w.process(Intake("u2", "medical", "triage",
                            {"symptom": "anything"}, consent_egress=True))
    job2 = _job(store, jid2)
    assert job2.state is JobState.REFUSED
    assert job2.answer_local.startswith(STANDIN_RETRIEVAL_LABEL)


def test_healthy_box_carries_no_such_label():
    """Asymmetric, like every other signal here: the default says nothing."""
    from librarybox.provenance import STANDIN_RETRIEVAL_LABEL

    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids help [1]."))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    job = _job(store, jid)
    assert STANDIN_RETRIEVAL_LABEL not in job.answer_local
    assert json.loads(job.render_json)["local"]["retrieval_quality"] == "full"


def test_runtime_marks_a_portal_only_or_standin_box_as_degraded(monkeypatch, tmp_path):
    """The flag must come from the deployment, not from a caller remembering."""
    from librarybox.config import Config
    from librarybox.runtime import build_worker

    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("LIBRARYBOX_EMBEDDER", "hash")
    monkeypatch.setenv("LIBRARYBOX_PORTAL_ONLY", "1")
    store = JobStore(str(tmp_path / "jobs.db"))
    w = build_worker(Config.load(), POL, store)
    assert w.degraded_retrieval is True

    # A stand-in embedder alone is enough, portal-only or not.
    monkeypatch.delenv("LIBRARYBOX_PORTAL_ONLY")
    w2 = build_worker(Config.load(), POL, store)
    assert w2.degraded_retrieval is True
