"""I11: no computed medical doses — intake markers, structured field, output
guard. Determinism is the safety property: every path here is regex/marker
based, no model decides."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import JobState, JobStore  # noqa: E402
from librarybox.provenance import DOSE_WITHHELD, redact_doses  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

POL = Policies.load(str(ROOT / "policies.yaml"))


class _Hit:
    def __init__(self, text="Fever care guidance from the archive."):
        self.text = text

    def search(self, query, corpus, top_k=6):
        return [Chunk(self.text, "hesperian.zim", "Fever in a child",
                      "Care", "/kiwix/hesperian/A/Fever")]


class RecordingModel:
    def __init__(self, answer="[grounded local answer]"):
        self.answer = answer
        self.calls = []

    def generate(self, messages, max_tokens):
        self.calls.append(messages)
        return self.answer


def _job(store, jid):
    return next(j for j in store.by_state(*list(JobState)) if j.id == jid)


# --- deterministic intake detection ----------------------------------------

def test_match_dosing_markers():
    assert POL.match_dosing("how much paracetamol should I give") is not None
    assert POL.match_dosing("give 500 mg twice a day") is not None
    assert POL.match_dosing("how many tablets for a child") is not None
    assert POL.match_dosing("paracetamol 500 for my son") is not None      # drug+number
    assert POL.match_dosing("500 of amoxicillin") is not None              # number+drug
    # NOT dosing: duration/count questions with no dose shape
    assert POL.match_dosing("how many days has the fever lasted") is None
    assert POL.match_dosing("high fever for three days") is None


def test_intake_marker_routes_medical_to_reference_only():
    store = JobStore(":memory:")
    model = RecordingModel()
    w = Worker(store, POL, _Hit(), model)
    jid = w.process(Intake(
        "u1", "medical", "triage",
        {"age": 4, "symptom": "fever", "dose": "how much paracetamol"},
        consent_egress=True,
    ))
    job = _job(store, jid)
    assert model.calls == [], "I11: dosing path must never call a model"
    assert job.state is JobState.DELIVERED, "dosing is local-final"
    assert not job.upgrade_eligible, "I11: medical dosing is never escalated"
    assert "not calculated" in job.answer_local
    assert "health worker" in job.answer_local
    assert "Sources on this device:" in job.answer_local, "the reference is cited"
    assert json.loads(job.verification_json)["local"]["dosing_path"]


def test_structured_field_routes_deterministically():
    store = JobStore(":memory:")
    model = RecordingModel()
    w = Worker(store, POL, _Hit(), model)
    # 'paracetamol' alone matches no marker; the FIELD routes it.
    jid = w.process(Intake(
        "u1", "medical", "routine",
        {"topic": "child pain relief", "dose_question": "paracetamol"},
        consent_egress=True,
    ))
    job = _job(store, jid)
    assert model.calls == []
    assert job.state is JobState.DELIVERED
    assert not job.upgrade_eligible
    assert "not calculated" in job.answer_local


def test_non_dosing_medical_still_escalates():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), RecordingModel())
    jid = w.process(Intake(
        "u1", "medical", "triage",
        {"age": 4, "symptom": "high fever three days"}, consent_egress=True,
    ))
    job = _job(store, jid)
    assert job.state is JobState.ANSWERED_LOCAL and job.upgrade_eligible


def test_agricultural_dosing_keeps_escalate_to_compute():
    """Engineering/agricultural dosing is H2 reference-only locally but MAY
    escalate for an operator applying judgment — unlike medical (I11)."""
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), RecordingModel())
    jid = w.process(Intake(
        "u1", "agricultural", "dosing", {"chemical": "X", "target": "aphids"},
    ))
    job = _job(store, jid)
    assert job.state is JobState.ANSWERED_LOCAL and job.upgrade_eligible


# --- output guard (independent backstop) -----------------------------------

def test_output_guard_redacts_dose_missed_at_intake():
    store = JobStore(":memory:")
    model = RecordingModel("For that weight give 250 mg every 6 hours. Keep the child cool.")
    w = Worker(store, POL, _Hit(), model)
    jid = w.process(Intake(
        "u1", "medical", "triage",
        {"age": 4, "symptom": "fever and pain"},  # no marker fires
        consent_egress=True,
    ))
    job = _job(store, jid)
    assert len(model.calls) == 1, "intake missed it; the guard is the backstop"
    assert "250 mg" not in job.answer_local
    assert DOSE_WITHHELD in job.answer_local
    assert json.loads(job.verification_json)["local"]["doses_redacted"] == ["250 mg"]


def test_output_guard_keeps_dose_quoted_verbatim_from_archive():
    """I11 forbids computed numbers, not the archive's own dosing reference."""
    store = JobStore(":memory:")
    retr = _Hit("The reference table lists 10 ml of syrup per dose band.")
    model = RecordingModel("The archive table lists 10 ml of syrup [1].")
    w = Worker(store, POL, retr, model)
    jid = w.process(Intake(
        "u1", "medical", "routine", {"topic": "syrup use"}, consent_egress=True,
    ))
    job = _job(store, jid)
    assert "10 ml" in job.answer_local, "verbatim archive dose text is permitted"
    assert DOSE_WITHHELD not in job.answer_local


def test_output_guard_covers_life_safety_short_circuit():
    store = JobStore(":memory:")
    model = RecordingModel("Start CPR now. Then give 300 mg aspirin.")
    w = Worker(store, POL, _Hit("CPR: push hard and fast."), model)
    jid = w.process(Intake(
        "u1", "medical", "routine", {"symptom": "collapsed"},
        free_text="he is not breathing",
    ))
    job = _job(store, jid)
    assert job.policy_key == "disaster.acute_life_safety"
    assert "300 mg" not in job.answer_local and DOSE_WITHHELD in job.answer_local


def test_redact_doses_handles_ranges_and_units():
    text = "Take 250-500 mg or 2 tablets or 1.5 ml/kg daily."
    out, redacted = redact_doses(text, [])
    assert "250-500 mg" not in out and "2 tablets" not in out
    assert len(redacted) == 3
    # non-clinical numbers survive
    out2, red2 = redact_doses("30 compressions then 2 breaths for 3 days", [])
    assert red2 == [] and out2.startswith("30 compressions")
