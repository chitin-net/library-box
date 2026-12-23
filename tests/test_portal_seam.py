"""End-to-end seam: REAL pipeline render models rendered through the SHIPPED
portal code, reproducing the three states in portal-confidence-mockup.html.

This is what catches drift between the Python render-model contract and the
front end — the DOM unit tests use fixtures, this one uses pipeline output.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import (  # noqa: E402
    Dispatcher, Egress, Job, JobState, JobStore, Lane, MockBackend,
)
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.provenance import AnswerValidator, SupportThreshold  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

POL = Policies.load(str(ROOT / "policies.yaml"))

FEVER = Chunk(
    "Give plenty of liquids. Watch for danger signs such as a stiff neck or a "
    "fever lasting more than three days.",
    "hesperian.zim", "Where There Is No Doctor", "Fever › Children",
    "/kiwix/hesperian/A/Fever",
)


class _Hit:
    def search(self, query, corpus, top_k=6):
        return [FEVER]


class _Model:
    def __init__(self, answer):
        self.answer = answer

    def generate(self, messages, max_tokens):
        return self.answer


def _validator():
    return AnswerValidator(
        embedder=HashEmbedder(),
        support=SupportThreshold(threshold=0.35, status="provisional_fixture"),
    )


def _payload(job) -> dict:
    """Same shape app.py's inbox endpoint returns."""
    from librarybox.provenance import sources_list

    return {
        "job_id": job.id, "state": job.state.value, "policy_key": job.policy_key,
        "answer_local": job.answer_local, "answer_remote": job.answer_remote,
        "grounding_mode": job.grounding_mode, "sources": sources_list(job.chunks),
        "evidence": json.loads(job.evidence_json or "[]"),
        "verification": json.loads(job.verification_json or "{}"),
        "render": json.loads(job.render_json or "{}"),
        "disclaimer": None, "indicator": None, "created_at": job.created_at,
    }


def _get(store, jid):
    return next(j for j in store.by_state(*list(JobState)) if j.id == jid)


def _example_a():
    """Mockup A — grounded medical answer, one flagged line, a removed dose."""
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(),
               _Model("Keep the child cool and offer small drinks often to prevent "
                      "dehydration [1]. Give 250 mg every six hours [1]. "
                      "Rub the chest with kerosene twice daily [1]."),
               validator=_validator())
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever 2 days, hot and tired", "age": 3},
                           consent_egress=True))
    return _payload(_get(store, jid))


def _example_b():
    """Mockup B — no on-box source, answered by the online model."""
    store = JobStore(":memory:")
    store.add(Job(
        id="b1", user_id="u", state=JobState.PROMPT_READY, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="general/info", policy_key="general.info", model="m",
        max_tokens=1024, messages_json=json.dumps([{"role": "user", "content": "q"}]),
        intake_json=json.dumps({"user_id": "u", "fields": {"q": "interactions"}}),
    ))
    backend = MockBackend(); backend.online = True
    backend.canned["b1"] = "In general this combination is considered low-risk for most adults."
    backend.excerpts_for_chunkless = [{
        "title": "Reference page", "url": "https://example.org/reference/interactions",
        "text": "caution is advised when combining these; interactions have been reported",
    }]
    d = Dispatcher(store, backend, policies=POL)
    d.run_once(); d.run_once()
    return _payload(_get(store, "b1"))


def _example_c():
    """Mockup C — answer now, fuller answer when online. Both kept."""
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(),
               _Model("Clean the wound with boiled, cooled water and cover it [1]."))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "cut on the hand"}, consent_egress=True))
    backend = MockBackend(); backend.online = True
    backend.canned[jid] = ("Rinse the wound under clean running water for several "
                           "minutes before covering it [1].")
    d = Dispatcher(store, backend, policies=POL)
    d.run_once(); d.run_once()
    return _payload(_get(store, jid))


@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    jobs = [
        {"name": "A_grounded_medical", "job": _example_a()},
        {"name": "B_no_device_source", "job": _example_b()},
        {"name": "C_answer_and_upgrade", "job": _example_c()},
    ]
    path = tmp_path_factory.mktemp("seam") / "jobs.json"
    path.write_text(json.dumps(jobs), encoding="utf-8")
    proc = subprocess.run(
        ["node", str(ROOT / "tests" / "portal_render_dump.mjs"), str(path)],
        capture_output=True, text=True, cwd=str(ROOT), timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return {r["name"]: r for r in json.loads(proc.stdout)}


def test_example_a_grounded_medical(rendered):
    a = rendered["A_grounded_medical"]
    assert [b["tier"] for b in a["badges"]] == ["grounded"]
    assert "Grounded in sources on this device" in a["badges"][0]["label"]
    # asymmetric: only the unsupported lines are marked
    assert a["chips"], "the unsupported line is flagged"
    assert all(c["kind"] == "advisory" for c in a["chips"])
    assert all("check source" in c["label"] for c in a["chips"])
    # I11: the dose is visibly withheld inline AND explained in its own notice
    assert a["dose_inline"] == 1
    assert len(a["dose_notice"]) == 1
    assert "removed for safety" in a["dose_notice"][0]
    assert "[1]" in a["dose_notice"][0]
    # tap-through to the on-box original
    assert a["open_links"] == ["/kiwix/hesperian/A/Fever"]
    assert "Where There Is No Doctor" in a["text"]
    # no injected elements from model text
    assert "SCRIPT" not in a["element_tags"]


def test_example_b_no_device_source(rendered):
    b = rendered["B_no_device_source"]
    assert [x["tier"] for x in b["badges"]] == ["weak"]
    assert "Not from a source on this device" in b["badges"][0]["label"]
    assert b["excerpt_quotes"], "returned evidence shown as quoted text"
    assert "interactions have been reported" in b["excerpt_quotes"][0]
    assert b["excerpt_urls"] and "can’t open offline" in b["excerpt_urls"][0]
    assert b["open_links"] == [], "a web URL is never a tappable link on the box"
    assert any("not from the archives on this device" in n.lower() for n in b["notes"])


def test_example_c_answer_and_upgrade_keeps_both(rendered):
    c = rendered["C_answer_and_upgrade"]
    assert c["answer_sections"] == 2
    assert len(c["badges"]) == 2, "each answer carries its own basis badge"
    assert [x["tier"] for x in c["badges"]] == ["grounded", "grounded"]
    assert "Grounded in sources" in c["badges"][0]["label"]
    assert "Reviewed against sources" in c["badges"][1]["label"]
    assert "First answer" in c["tags"][0] and "Updated answer" in c["tags"][1]
    # I13(e): the local preliminary survives the upgrade, visibly
    assert "Clean the wound with boiled" in c["text"]
    assert "Rinse the wound under clean running water" in c["text"]
    assert "kept so you can compare" in c["text"]


def test_no_example_claims_verified_or_correct(rendered):
    for name, r in rendered.items():
        blob = r["text"].lower()
        for word in ("verified", "correct", "accurate", "proven"):
            assert word not in blob, f"{name} implies correctness: {word}"
