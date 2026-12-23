"""Render-model contract (Task A) + the portal rules that are checkable from
the source (no green, contradicted wired-but-unlit, offline-only assets).

Rendering only: no verification logic and no thresholds are exercised here
beyond what the existing pipeline already decided.
"""
from __future__ import annotations

import json
import re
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
from librarybox.provenance import (  # noqa: E402
    BASIS_BY_MODE, BASIS_GROUNDED, BASIS_WEAK_SOURCED, BASIS_WEAKEST,
    GROUNDING_MODES, LOCAL_ARCHIVE, LOCAL_GENERAL, REMOTE_GENERAL,
    REMOTE_ON_LOCAL_SOURCES, REMOTE_WEB_SOURCED, SUPPORT_ADVISORY,
    SUPPORT_CONTRADICTED, SUPPORT_OK, AnswerValidator, SupportThreshold,
    build_render_model,
)
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

POL = Policies.load(str(ROOT / "policies.yaml"))
PORTAL = ROOT / "public" / "index.html"

FEVER = Chunk(
    "Give plenty of liquids. Watch for danger signs such as a stiff neck or a "
    "fever lasting more than three days.",
    "hesperian.zim", "Fever in a child", "Care", "/kiwix/hesperian/A/Fever",
)


class _Hit:
    def search(self, query, corpus, top_k=6):
        return [FEVER]


class _Miss:
    def search(self, query, corpus, top_k=6):
        return []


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


def _job(store, jid):
    return next(j for j in store.by_state(*list(JobState)) if j.id == jid)


def _render(store, jid, side="local"):
    return json.loads(_job(store, jid).render_json)[side]


def _prose(model):
    return [s for s in model["segments"] if s["type"] == "prose"]


# --- Task A acceptance ------------------------------------------------------

def test_grounded_medical_flagged_sentence_and_dose_serialize_in_order():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(),
               _Model("Give the child plenty of liquids and watch for danger signs [1]. "
                      "Give 250 mg every six hours [1]. "
                      "Rub the chest with kerosene twice daily [1]."),
               validator=_validator())
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever in a child"}, consent_egress=True))
    m = _render(store, jid)

    assert m["basis"] == BASIS_GROUNDED
    assert m["checked"] is True
    assert m["dose_notice"] == {"ref": 1}

    kinds = [s["type"] for s in m["segments"]]
    assert "dose_removed" in kinds, "the I11 redaction keeps its place in the order"
    dose_at = kinds.index("dose_removed")
    assert kinds[:dose_at].count("prose") >= 2, "prose before the redaction preserved"
    assert kinds[dose_at + 1:].count("prose") >= 1, "prose after it preserved"

    first = _prose(m)[0]
    assert first["support"] == SUPPORT_OK, "supported sentence stays neutral"
    assert first["cites"] == [1]
    assert any(s["support"] == SUPPORT_ADVISORY for s in _prose(m)), \
        "the unsupported sentence is advisory"
    # Segment text is plain text for the portal to escape — never markup.
    assert all("<" not in s["text"] for s in _prose(m))
    # Structural envelope/labels are not duplicated into prose.
    joined = " ".join(s["text"] for s in _prose(m))
    assert "Sources on this device" not in joined
    assert "not verified against the cited source" not in joined

    assert m["sources"] == [{
        "n": 1, "article_title": "Fever in a child", "section_path": "Care",
        "source_zim": "hesperian.zim", "zim_article_url": "/kiwix/hesperian/A/Fever",
    }]


def test_dose_split_fragments_share_one_sentence_index():
    """So the portal marks the sentence once instead of once per fragment."""
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Give 250 mg every six hours [1]."),
               validator=_validator())
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    m = _render(store, jid)
    sents = {s["sent"] for s in m["segments"]}
    assert len(sents) == 1, "one sentence, however many fragments"


def test_basis_maps_every_grounding_mode():
    assert set(BASIS_BY_MODE) == set(GROUNDING_MODES), "no mode may be unmapped"
    assert BASIS_BY_MODE[LOCAL_ARCHIVE] == BASIS_GROUNDED
    assert BASIS_BY_MODE[REMOTE_ON_LOCAL_SOURCES] == BASIS_GROUNDED
    assert BASIS_BY_MODE[REMOTE_WEB_SOURCED] == BASIS_WEAK_SOURCED
    assert BASIS_BY_MODE[REMOTE_GENERAL] == BASIS_WEAKEST
    assert BASIS_BY_MODE[LOCAL_GENERAL] == BASIS_WEAKEST


def test_unknown_mode_falls_back_to_weakest():
    m = build_render_model("Some text.", chunks=[], grounding_mode="who-knows")
    assert m["basis"] == BASIS_WEAKEST, "never claim grounding that was not recorded"
    m2 = build_render_model("Some text.", chunks=[], grounding_mode=None)
    assert m2["basis"] == BASIS_WEAKEST


def test_checked_false_when_support_expected_but_unwired():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids help [1]."))  # no validator
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    assert _render(store, jid)["checked"] is False, "never a silent pass"


def test_checked_none_when_profile_does_not_ask():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Miss(), _Model("A solar panel converts sunlight."))
    jid = w.process(Intake("u1", "general", "info", {"question": "solar panel"}))
    m = _render(store, jid)
    assert m["checked"] is None
    assert m["basis"] == BASIS_WEAKEST
    assert m["sources"] == []


def test_parametric_label_is_not_duplicated_into_prose():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Miss(), _Model("A solar panel converts sunlight."))
    jid = w.process(Intake("u1", "general", "info", {"question": "solar panel"}))
    joined = " ".join(s["text"] for s in _prose(_render(store, jid)))
    assert "Not from a source on this device" not in joined
    assert "solar panel converts sunlight" in joined


def test_dosing_reference_path_gets_a_dose_notice():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("never called"))
    jid = w.process(Intake("u1", "medical", "routine",
                           {"topic": "pain relief", "dose_question": "paracetamol"},
                           consent_egress=True))
    m = _render(store, jid)
    assert m["dose_notice"] == {"ref": 1}, "points at the archive's own table"


def test_contradicted_is_wired_but_never_emitted_today():
    """Cosine cannot tell 'unsupported' from 'contradicted'; claiming it could
    would be a safety lie. The state exists so the portal needs no change when
    the entailment verifier lands."""
    assert SUPPORT_CONTRADICTED == "contradicted"
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(),
               _Model("Rub the chest with kerosene twice daily [1]."),
               validator=_validator())
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "fever"}, consent_egress=True))
    states = {s["support"] for s in _prose(_render(store, jid))}
    assert SUPPORT_CONTRADICTED not in states
    assert states <= {SUPPORT_OK, SUPPORT_ADVISORY}


def test_remote_render_model_keeps_its_own_basis(monkeypatch):
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _Model("Fluids and danger signs [1]."))
    jid = w.process(Intake("u1", "medical", "triage",
                           {"symptom": "high fever three days"}, consent_egress=True))
    backend = MockBackend(); backend.online = True
    Dispatcher(store, backend, policies=POL).run_once()
    Dispatcher(store, backend, policies=POL).run_once()
    renders = json.loads(_job(store, jid).render_json)
    assert renders["local"]["basis"] == BASIS_GROUNDED
    assert renders["local"]["grounding_mode"] == LOCAL_ARCHIVE, \
        "the upgrade must not restate the local answer's basis"
    assert renders["remote"]["grounding_mode"] == REMOTE_ON_LOCAL_SOURCES
    assert renders["remote"]["sources"], "remote citations resolve to on-box sources"


def test_web_sourced_render_model_carries_excerpts_flagged_offline():
    store = JobStore(":memory:")
    store.add(Job(
        id="cl1", user_id="u", state=JobState.PROMPT_READY, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="general/info", policy_key="general.info", model="m",
        max_tokens=1024, messages_json=json.dumps([{"role": "user", "content": "q"}]),
        intake_json=json.dumps({"user_id": "u", "fields": {"q": "x"}}),
    ))
    backend = MockBackend(); backend.online = True
    backend.excerpts_for_chunkless = [
        {"title": "Ref", "url": "https://example.org/x", "text": "quoted evidence"},
    ]
    Dispatcher(store, backend, policies=POL).run_once()
    Dispatcher(store, backend, policies=POL).run_once()
    m = json.loads(_job(store, "cl1").render_json)["remote"]
    assert m["basis"] == BASIS_WEAK_SOURCED
    assert m["excerpts"] == [{
        "title": "Ref", "url": "https://example.org/x", "text": "quoted evidence",
        "offline_unreachable": True,
    }]


def test_render_model_reaches_the_inbox_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import create_app
    from librarybox.config import Config

    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    store = JobStore(str(tmp_path / "jobs.db"))
    w = Worker(store, POL, _Hit(), _Model("Fluids help [1]."))
    with TestClient(create_app(Config.load(), worker=w, start_loop=False)) as c:
        c.post("/api/auth/enroll", json={"username": "alice", "password": "correct-horse"})
        w.process(Intake(_me(c), "medical", "triage",
                         {"symptom": "fever"}, consent_egress=True))
        items = c.get("/api/inbox").json()["items"]
        assert items and "render" in items[0]
        assert items[0]["render"]["local"]["basis"] == BASIS_GROUNDED


def _me(client) -> str:
    return client.get("/api/me").json()["user_id"]


# --- portal rules checkable from source ------------------------------------

_HEXES = re.compile(r"#([0-9a-fA-F]{6})\b")


def _is_greenish(hexstr: str) -> bool:
    r, g, b = (int(hexstr[i:i + 2], 16) for i in (0, 2, 4))
    return g > r + 18 and g > b + 18


def _strip_comments(src: str) -> str:
    """Comments explain WHY there is no green; only shipped values are checked."""
    src = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    src = re.sub(r"<!--.*?-->", " ", src, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", " ", src)


def test_portal_has_no_green_anywhere():
    """A green answer reads as 'certified correct' — a claim this system can
    never honestly make."""
    src = _strip_comments(PORTAL.read_text(encoding="utf-8"))
    greens = sorted({h for h in _HEXES.findall(src) if _is_greenish(h)})
    assert not greens, f"green tokens found in the portal: {greens}"
    assert not re.search(r"\b(green|lime|forestgreen|seagreen)\b", src, re.I)


def test_portal_never_claims_verified_or_correct():
    src = PORTAL.read_text(encoding="utf-8")
    # Allowed: the honest negative ("were not checked", "could not be matched").
    for bad in ("Verified ✓", "verified against sources", "confirmed correct",
                "Accuracy:", "trusted answer"):
        assert bad.lower() not in src.lower(), bad


def test_portal_declares_contradicted_state_unlit():
    src = PORTAL.read_text(encoding="utf-8")
    assert "contradicted:" in src, "the state must be wired before the verifier lands"
    assert "flag-contra" in src and ".chip.contra" in src


def test_portal_is_offline_only_no_external_assets():
    src = PORTAL.read_text(encoding="utf-8")
    assert "http://" not in src and "https://" not in src, "no external assets"
    for tag in ("@import", "<link", "cdn.", "fonts.googleapis"):
        assert tag not in src, tag


def test_portal_tap_target_and_focus_rules_present():
    src = PORTAL.read_text(encoding="utf-8")
    assert "min-height:32px" in src.replace(" ", "")
    assert "focus-visible" in src


# --- node DOM suite ---------------------------------------------------------

@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("suite", ["portal_dom_test.mjs", "portal_media_dom_test.mjs"])
def test_portal_dom_suite(suite):
    proc = subprocess.run(
        ["node", str(ROOT / "tests" / suite)],
        capture_output=True, text=True, cwd=str(ROOT), timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
