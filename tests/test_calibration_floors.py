"""Score-floor calibration + per-domain floors + I5 collection stamping.

The 0.20 legacy floor was tuned on the hash stand-in; real e5 compresses cosine
scores into ~0.7-1.0 where 0.20 admits everything and I2 never fires. These
tests pin the remediation: floors are per-embedder/per-domain with a status
flag, medical corpora refuse on the real model until floors are
calibrated_real, and a collection remembers which embedder built it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import JobState, JobStore  # noqa: E402
from librarybox import PINNED_EMBED_MODEL  # noqa: E402
from librarybox.calibrate import (  # noqa: E402
    calibrate, derive_floor, load_labeled, to_floor_set,
)
from librarybox.floors import (  # noqa: E402
    MEDICAL_TAGS, STATUS_CALIBRATED, STATUS_PROVISIONAL,
    FloorSet, FloorsError, load_floors, save_floors,
)
from librarybox.index.embed import HashEmbedder  # noqa: E402
from librarybox.index.pipeline import build_from_manifest  # noqa: E402
from librarybox.index.store import open_client, read_collection_meta  # noqa: E402
from librarybox.retrieve import EmbedderMismatchError, QdrantRetriever  # noqa: E402
from policy import Policies  # noqa: E402
from worker import Intake, Worker  # noqa: E402

MANIFEST = ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"
LABELED = ROOT / "librarybox" / "fixtures" / "calibration_queries.yaml"
POLICIES = ROOT / "policies.yaml"


class FakeE5(HashEmbedder):
    """Hash math, but claims to be the pinned real model — exercises the
    serving-real-e5 code paths without downloading sentence-transformers."""

    name = PINNED_EMBED_MODEL


def _index(tmp_path, embedder):
    qpath = tmp_path / "qdrant"
    build_from_manifest(MANIFEST, qpath, POLICIES, embedder=embedder)
    return open_client(path=qpath)


# --- floor derivation ------------------------------------------------------

def test_derive_floor_medical_is_stricter():
    general, ok_g = derive_floor(0.5, 0.1, medical=False)
    medical, ok_m = derive_floor(0.5, 0.1, medical=True)
    assert ok_g and ok_m
    assert 0.1 < general < medical < 0.5


def test_derive_floor_no_separation_fails_toward_refusal():
    floor, ok = derive_floor(0.2, 0.3, medical=True)
    assert not ok
    assert floor > 0.3  # above every known-irrelevant score: junk still refuses


def test_calibrate_fixture_derives_separating_floors(tmp_path):
    embedder = HashEmbedder()
    client = _index(tmp_path, embedder)
    try:
        results = calibrate(client, embedder, load_labeled(LABELED))
    finally:
        client.close()
    by_domain = {c.domain: c for c in results}
    assert set(by_domain) >= MEDICAL_TAGS
    for tag in MEDICAL_TAGS:
        assert by_domain[tag].separation_ok, f"{tag} must separate on the fixture"
        assert by_domain[tag].floor > by_domain[tag].irrelevant_max


def test_floors_file_round_trip_with_status(tmp_path):
    fs = FloorSet(
        embedder="hash-e5-standin", status=STATUS_PROVISIONAL,
        default_floor=0.3, domains={"hesperian": 0.25},
    )
    out = tmp_path / "floors.yaml"
    save_floors(out, fs, calibration_report={"date": "2026-08-14"})
    loaded = load_floors(out)["hash-e5-standin"]
    assert loaded.status == STATUS_PROVISIONAL
    assert not loaded.calibrated_real
    assert loaded.floor_for("hesperian") == pytest.approx(0.25)
    assert loaded.floor_for("unknown-domain") == pytest.approx(0.3)


def test_floors_reject_unknown_status():
    with pytest.raises(FloorsError):
        FloorSet(embedder="x", status="totally_fine_trust_me", default_floor=0.1)


# --- retriever floor application ------------------------------------------

def test_retriever_applies_per_domain_floor(tmp_path):
    embedder = HashEmbedder()
    client = _index(tmp_path, embedder)
    try:
        permissive = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={},
        )
        strict = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={"hesperian": 0.99, "wikimed": 0.99},
        )
        query = "child with high fever malaria danger signs"
        r1 = QdrantRetriever(client, embedder, floors=permissive)
        assert r1.search(query, corpus=("hesperian", "wikimed"))
        r2 = QdrantRetriever(client, embedder, floors=strict)
        assert r2.search(query, corpus=("hesperian", "wikimed")) == []
    finally:
        client.close()


def test_hash_provisional_medical_warns_but_serves(tmp_path, caplog):
    """The stand-in is a dev context: warn, don't refuse (real model refuses)."""
    embedder = HashEmbedder()
    client = _index(tmp_path, embedder)
    try:
        floors = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={},
        )
        r = QdrantRetriever(client, embedder, floors=floors)
        with caplog.at_level("WARNING", logger="librarybox.retrieve"):
            hits = r.search("child with high fever", corpus=("hesperian",))
        assert hits
        assert any("provisional" in m for m in caplog.messages)
    finally:
        client.close()


# --- real-model medical gate (I2) -----------------------------------------

def test_real_e5_medical_refuses_on_provisional_floors(tmp_path, monkeypatch):
    monkeypatch.delenv("LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL", raising=False)
    embedder = FakeE5()
    client = _index(tmp_path, embedder)
    try:
        floors = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={},
        )
        r = QdrantRetriever(client, embedder, floors=floors)
        # Medical corpus: refuse outright (feeds ground-or-refuse upstream).
        assert r.search("child with high fever", corpus=("hesperian", "wikimed")) == []
        # Non-medical corpus still serves on provisional floors.
        assert r.search("maize leaf spots fungus", corpus=("agriculture",))
    finally:
        client.close()


def test_real_e5_medical_serves_on_calibrated_floors(tmp_path, monkeypatch):
    monkeypatch.delenv("LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL", raising=False)
    embedder = FakeE5()
    client = _index(tmp_path, embedder)
    try:
        floors = FloorSet(
            embedder=embedder.name, status=STATUS_CALIBRATED,
            default_floor=0.05, domains={},
        )
        r = QdrantRetriever(client, embedder, floors=floors)
        assert r.search("child with high fever", corpus=("hesperian", "wikimed"))
    finally:
        client.close()


def test_real_e5_missing_floors_refuses_medical(tmp_path, monkeypatch):
    monkeypatch.delenv("LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL", raising=False)
    embedder = FakeE5()
    client = _index(tmp_path, embedder)
    try:
        r = QdrantRetriever(client, embedder, floors=None)
        assert r.search("child with high fever", corpus=("hesperian",)) == []
    finally:
        client.close()


def test_allow_provisional_env_is_a_bench_escape_hatch(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL", "1")
    embedder = FakeE5()
    client = _index(tmp_path, embedder)
    try:
        floors = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={},
        )
        r = QdrantRetriever(client, embedder, floors=floors)
        assert r.search("child with high fever", corpus=("hesperian",))
    finally:
        client.close()


def test_i2_worker_refuses_medical_on_uncalibrated_real_model(tmp_path, monkeypatch):
    """End to end: provisional floors + real model => REFUSED, model never called."""
    monkeypatch.delenv("LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL", raising=False)

    class RecordingModel:
        def __init__(self):
            self.calls = []

        def generate(self, messages, max_tokens):
            self.calls.append(messages)
            return "answer"

    embedder = FakeE5()
    client = _index(tmp_path, embedder)
    try:
        floors = FloorSet(
            embedder=embedder.name, status=STATUS_PROVISIONAL,
            default_floor=0.05, domains={},
        )
        retriever = QdrantRetriever(client, embedder, floors=floors)
        model = RecordingModel()
        store = JobStore(":memory:")
        w = Worker(store, Policies.load(str(POLICIES)), retriever, model)
        jid = w.process(Intake(
            "u1", "medical", "triage",
            {"symptom": "child with high fever malaria", "age": 4},
            consent_egress=True,
        ))
        job = next(j for j in store.by_state(JobState.REFUSED) if j.id == jid)
        assert "No relevant information" in (job.answer_local or "")
        assert model.calls == []
    finally:
        client.close()


# --- I5 collection stamping ------------------------------------------------

def test_index_stamps_collection_with_embedder(tmp_path):
    client = _index(tmp_path, HashEmbedder())
    try:
        meta = read_collection_meta(client)
        assert meta is not None
        assert meta["embedder"] == HashEmbedder.name
        assert meta["dim"] == 384
    finally:
        client.close()


def test_retriever_refuses_embedder_mismatch(tmp_path):
    client = _index(tmp_path, HashEmbedder())  # collection built with hash
    try:
        with pytest.raises(EmbedderMismatchError):
            QdrantRetriever(client, FakeE5())   # served with "real e5"
    finally:
        client.close()


def test_meta_point_invisible_to_search_and_tags(tmp_path):
    from librarybox.index.store import observed_domain_tags
    from librarybox import CANONICAL_CORPUS_TAGS

    embedder = HashEmbedder()
    client = _index(tmp_path, embedder)
    try:
        assert observed_domain_tags(client) == CANONICAL_CORPUS_TAGS
        r = QdrantRetriever(client, embedder, min_score=-1.0)
        for hit in r.search("anything at all", corpus=tuple(CANONICAL_CORPUS_TAGS), top_k=50):
            assert hit.text  # meta point carries no text/domain and must not surface
    finally:
        client.close()
