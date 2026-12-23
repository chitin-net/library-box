"""Remediation-pass gap coverage: I9 direct, A3 defer+expiry, A1 import graph,
I1 live-collection validation, shed wiring."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import (  # noqa: E402
    Dispatcher, Egress, Job, JobState, JobStore, Lane, MockBackend,
)
from librarybox.dish import FakeDish  # noqa: E402
from librarybox.index.pipeline import build_from_manifest  # noqa: E402
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.queue_worker import QueueWorker, shed_depth_from_env  # noqa: E402
from librarybox.uplink import Uplink  # noqa: E402
from librarybox.validation import TagContractError, validate_from_paths  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

POLICIES = ROOT / "policies.yaml"
FIXTURE_TAGS = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"
MANIFEST = ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"
POL = Policies.load(str(POLICIES))


class _Hit:
    def search(self, query, corpus, top_k=6):
        return [Chunk("passage", "x.zim", "T", "S", "/kiwix/x/A/T")]


class _M:
    def generate(self, messages, max_tokens):
        return "local answer"


# --- I9: consent fails safe ------------------------------------------------

def test_i9_consented_profile_without_consent_is_local_only():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _M())
    jid = w.process(Intake(
        "u1", "medical", "triage", {"symptom": "fever"}, consent_egress=False,
    ))
    job = next(j for j in store.by_state(JobState.ANSWERED_LOCAL, JobState.DELIVERED)
               if j.id == jid)
    assert job.egress is Egress.LOCAL_ONLY, "absent consent must never egress"


# --- A3: shed defers; a shed job is DELIVERED later ------------------------

def _general_job(i):
    return Job(
        id=f"g{i}", user_id="u", state=JobState.QUEUED, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=False,
        domain="general/info", policy_key="general.info", model="x",
        max_tokens=16, messages_json="[]",
        intake_json=json.dumps({"user_id": "u", "domain": "general",
                                "subintent": "info", "fields": {"question": "q"}}),
    )


def _medical_job(i):
    return Job(
        id=f"m{i}", user_id="u", state=JobState.QUEUED, lane=Lane.SYNC,
        egress=Egress.CONSENTED, urgent=True, upgrade_eligible=True,
        domain="medical/triage", policy_key="medical.triage", model="x",
        max_tokens=None, messages_json="[]",
        intake_json=json.dumps({"user_id": "u", "domain": "medical",
                                "subintent": "triage",
                                "fields": {"symptom": "fever"},
                                "consent_egress": True}),
    )


def test_a3_shed_job_is_delivered_on_a_later_pass():
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _M())
    for i in range(6):
        store.add(_general_job(i))
    for i in range(2):
        store.add(_medical_job(i))
    qw = QueueWorker(w, retrieve_workers=2)
    try:
        qw.drain_once(limit=4, shed_non_medical_over=4)  # depth 8 > 4: medical first
        shed = {j.id for j in store.by_state(JobState.QUEUED)}
        assert shed and all(i.startswith("g") for i in shed), "general deferred, not dropped"
        for _ in range(6):  # load passes; keep draining
            if not store.count(JobState.QUEUED):
                break
            qw.drain_once(limit=4, shed_non_medical_over=4)
    finally:
        qw.stop()
    done = {j.id for j in store.by_state(
        JobState.DELIVERED, JobState.ANSWERED_LOCAL, JobState.REFUSED)}
    assert done >= {f"g{i}" for i in range(6)}, "every shed job must be answerable later"
    assert done >= {"m0", "m1"}


def test_a3_all_general_backlog_above_threshold_still_drains():
    """No medical waiting => shedding must not livelock the queue."""
    store = JobStore(":memory:")
    w = Worker(store, POL, _Hit(), _M())
    for i in range(6):
        store.add(_general_job(i))
    qw = QueueWorker(w, retrieve_workers=2)
    try:
        n = qw.drain_once(limit=4, shed_non_medical_over=2)  # depth 6 > 2, no medical
        assert n > 0, "an all-general queue above the shed threshold must still drain"
    finally:
        qw.stop()


def test_shed_depth_env(monkeypatch):
    monkeypatch.delenv("LIBRARYBOX_SHED_DEPTH", raising=False)
    assert shed_depth_from_env() == 8
    monkeypatch.setenv("LIBRARYBOX_SHED_DEPTH", "12")
    assert shed_depth_from_env() == 12
    monkeypatch.setenv("LIBRARYBOX_SHED_DEPTH", "0")
    assert shed_depth_from_env() is None
    monkeypatch.setenv("LIBRARYBOX_SHED_DEPTH", "")
    assert shed_depth_from_env() is None


# --- A3: stale upgrades expire loudly, never linger silently ---------------

def test_a3_expire_stale_upgrades():
    store = JobStore(":memory:")
    old = time.time() - 3 * 3600
    store.add(Job(
        id="stale1", user_id="u", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="agricultural/dosing", policy_key="agricultural.dosing",
        model="x", max_tokens=None, messages_json="[]",
        answer_local="reference only", created_at=old,
    ))
    store.add(Job(
        id="fresh1", user_id="u", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="agricultural/dosing", policy_key="agricultural.dosing",
        model="x", max_tokens=None, messages_json="[]",
        answer_local="reference only", created_at=time.time(),
    ))
    uplink = Uplink(
        policy="hybrid", windows=["07:00-07:15"], wake_timeout_s=10,
        cooldown_s=1, queue_max_age_h=1, battery_floor_pct=20, dish=FakeDish(),
    )
    disp = Dispatcher(store, MockBackend(), policies=POL, uplink=uplink)
    disp.expire_stale_upgrades()
    states = {j.id: j.state for j in store.by_state(*list(JobState))}
    assert states["stale1"] is JobState.DELIVERED, "expired upgrade becomes local-final"
    assert states["fresh1"] is JobState.ANSWERED_LOCAL, "fresh upgrade untouched"


# --- A1: worker's import graph excludes the dish ---------------------------

def test_a1_worker_module_never_imports_dish_or_uplink():
    import worker as worker_mod

    src = Path(worker_mod.__file__).read_text(encoding="utf-8")
    assert "librarybox.dish" not in src
    assert "librarybox.uplink" not in src


# --- I1: startup validation against the LIVE collection --------------------

def test_i1_live_collection_validates(tmp_path):
    qpath = tmp_path / "qdrant"
    build_from_manifest(MANIFEST, qpath, POLICIES, embedder=HashEmbedder())
    pol = validate_from_paths(POLICIES, FIXTURE_TAGS, qdrant_path=qpath)
    assert pol is not None


def test_i1_drifted_live_collection_fails_startup(tmp_path):
    from librarybox.index.chunk import Chunk as IdxChunk
    from librarybox.index.store import ensure_collection, open_client, upsert_chunks

    qpath = tmp_path / "qdrant"
    client = open_client(path=qpath)
    try:
        ensure_collection(client)
        chunk = IdxChunk(
            text="drifted", domain="hesperian_v2",  # drifted tag
            source_zim="h.zim", article_title="T", section_path="S",
            zim_article_url="/kiwix/h/A/T",
        )
        upsert_chunks(client, [chunk], [[1.0] + [0.0] * 383])
    finally:
        client.close()
    with pytest.raises(TagContractError):
        validate_from_paths(POLICIES, FIXTURE_TAGS, qdrant_path=qpath)


def test_corpus_version_stamped_and_chunk_ids_content_addressed(tmp_path):
    """Shared-corpus hook: rebuilds of identical content share ids + version;
    changed content changes both."""
    from librarybox.index.chunk import Chunk as IdxChunk
    from librarybox.index.store import (
        corpus_version_of, open_client, point_id, read_collection_meta,
    )

    q1, q2 = tmp_path / "q1", tmp_path / "q2"
    build_from_manifest(MANIFEST, q1, POLICIES, embedder=HashEmbedder())
    build_from_manifest(MANIFEST, q2, POLICIES, embedder=HashEmbedder())
    c1, c2 = open_client(path=q1), open_client(path=q2)
    try:
        m1, m2 = read_collection_meta(c1), read_collection_meta(c2)
        assert m1["corpus_version"] and m1["corpus_version"] == m2["corpus_version"]
    finally:
        c1.close(); c2.close()

    a = IdxChunk(text="Chlorinate clear water.", domain="wash",
                 source_zim="w.zim", article_title="T", section_path="S",
                 zim_article_url="/kiwix/w/A/T")
    b = IdxChunk(text="Chlorinate CLEAR   water.", domain="wash",  # same normalized
                 source_zim="w.zim", article_title="T", section_path="S",
                 zim_article_url="/kiwix/w/A/T")
    c = IdxChunk(text="Boil the water instead.", domain="wash",
                 source_zim="w.zim", article_title="T", section_path="S",
                 zim_article_url="/kiwix/w/A/T")
    assert point_id(a, 0) == point_id(b, 0), "id is content-addressed (normalized)"
    assert point_id(a, 0) != point_id(c, 0), "different content, different id"
    assert corpus_version_of([a]) != corpus_version_of([c])


def test_i1_require_live_refuses_fixture_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_REQUIRE_LIVE_TAGS", "1")
    with pytest.raises(TagContractError):
        validate_from_paths(
            POLICIES, FIXTURE_TAGS, qdrant_path=tmp_path / "missing-qdrant",
        )
