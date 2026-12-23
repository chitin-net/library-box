"""P0 acceptance: app boots; I1 mismatch fails loud; jobs DB uses WAL."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import JobStore  # noqa: E402
from librarybox import CANONICAL_CORPUS_TAGS, PINNED_EMBED_MODEL  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.validation import (  # noqa: E402
    TagContractError,
    load_observed_tags,
    policy_corpus_tags,
    validate_from_paths,
    validate_tag_contract,
)
from policy import Policies  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"
BAD_FIXTURE = Path(__file__).parent / "fixtures" / "qdrant_tags_mismatch.json"


def test_policies_corpus_matches_frozen_i1_list():
    tags = policy_corpus_tags(Policies.load(str(ROOT / "policies.yaml")))
    assert tags == CANONICAL_CORPUS_TAGS


def test_ok_fixture_passes_tag_contract():
    policies = validate_from_paths(ROOT / "policies.yaml", OK_FIXTURE)
    assert "hesperian" in policy_corpus_tags(policies)


def test_mismatch_fixture_fails_startup_validation():
    policies = Policies.load(str(ROOT / "policies.yaml"))
    observed = load_observed_tags(BAD_FIXTURE)
    with pytest.raises(TagContractError, match="silently refuse"):
        validate_tag_contract(policies, observed)
    assert "hesperian_guides" in observed
    assert "hesperian" not in observed


def test_jobstore_enables_wal(tmp_path):
    store = JobStore(str(tmp_path / "jobs.db"))
    mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"
    store.db.close()
    # WAL sidecar exists after a write; journal_mode is the contract.
    assert sqlite3.connect(str(tmp_path / "jobs.db")).execute(
        "PRAGMA journal_mode"
    ).fetchone()[0].lower() == "wal"


def test_app_boots_against_ok_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    from app import create_app

    with TestClient(create_app(Config.load())) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        # I14: the model tag is resolved from the deployment tier at runtime,
        # so a worker-less app reports None rather than a compiled-in default.
        # Reporting a tag here would be reporting a guess.
        assert body["model"] is None
        assert body["embed_model"] == PINNED_EMBED_MODEL


def test_app_refuses_to_start_on_tag_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(BAD_FIXTURE))
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    from app import create_app

    with pytest.raises(TagContractError):
        with TestClient(create_app(Config.load())):
            pass
