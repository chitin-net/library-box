"""Tasks 4+6: operator provisioning mode + physical-console recovery of last resort."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import JobStore  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.identity import AuthError, IdentityStore, main  # noqa: E402

OK_FIXTURE = ROOT / "librarybox" / "fixtures" / "qdrant_tags.json"


# --- IdentityStore.enroll() operator_mode behavior --------------------------

def test_first_user_mode_default_unchanged(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"))
    assert store.operator_mode == "first_user"
    alice, _ = store.enroll("alice", "correct-horse")
    bob, _ = store.enroll("bob", "correct-horse")
    assert alice.is_operator is True
    assert bob.is_operator is False


def test_provisioned_mode_first_enrollee_not_operator(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"), operator_mode="provisioned")
    alice, _ = store.enroll("alice", "correct-horse")
    bob, _ = store.enroll("bob", "correct-horse")
    assert alice.is_operator is False
    assert bob.is_operator is False


def test_provisioned_operator_created_before_enrollment_can_login(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"), operator_mode="provisioned")
    op, recovery = store.provision_operator("clinicadmin", "clinic-pass-1")
    assert op.is_operator is True
    assert "-" in recovery
    alice, _ = store.enroll("alice", "correct-horse")
    assert alice.is_operator is False
    logged_in = store.login("clinicadmin", "clinic-pass-1")
    assert logged_in.is_operator is True


def test_invalid_operator_mode_rejected(tmp_path):
    with pytest.raises(ValueError):
        IdentityStore(str(tmp_path / "id.db"), operator_mode="bogus")


# --- provision_operator() ----------------------------------------------------

def test_provision_operator_duplicate_username_raises(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"))
    store.provision_operator("admin", "clinic-pass-1")
    with pytest.raises(AuthError):
        store.provision_operator("admin", "another-pass-1")


def test_provision_operator_short_password_raises(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"))
    with pytest.raises(AuthError):
        store.provision_operator("admin", "short")


# --- reissue_operator_recovery() ---------------------------------------------

def test_reissue_operator_recovery_on_non_operator_raises(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"), operator_mode="provisioned")
    store.enroll("alice", "correct-horse")
    with pytest.raises(AuthError):
        store.reissue_operator_recovery("alice")


def test_reissue_operator_recovery_missing_user_raises(tmp_path):
    store = IdentityStore(str(tmp_path / "id.db"))
    with pytest.raises(AuthError):
        store.reissue_operator_recovery("nobody")


# --- CLI main() --------------------------------------------------------------

def test_cli_provision_operator(tmp_path, capsys):
    db = str(tmp_path / "id.db")
    rc = main(["provision-operator", "--db", db, "--username", "clinicadmin",
               "--password", "clinic-pass-1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "clinicadmin" in out
    assert "recovery_code" in out

    store = IdentityStore(db)
    user = store.login("clinicadmin", "clinic-pass-1")
    assert user.is_operator is True


def test_cli_provision_operator_gen_password(tmp_path, capsys):
    db = str(tmp_path / "id.db")
    rc = main(["provision-operator", "--db", db, "--username", "clinicadmin",
               "--gen-password"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "password (generated):" in out


def test_cli_reset_operator_resets_password_sessions_and_recovery(tmp_path, capsys):
    db = str(tmp_path / "id.db")
    store = IdentityStore(db)
    op, _old_recovery = store.provision_operator("clinicadmin", "clinic-pass-1")
    token = store.create_session(op)
    assert store.user_from_session(token) is not None

    rc = main(["reset-operator", "--db", db, "--username", "clinicadmin",
               "--new-password", "brand-new-pass-1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "recovery_code" in out
    new_recovery = [
        line.split(":", 1)[1].strip()
        for line in out.splitlines()
        if line.startswith("recovery_code")
    ][0]

    # sessions invalidated
    assert store.user_from_session(token) is None
    # old password dead
    with pytest.raises(AuthError):
        store.login("clinicadmin", "clinic-pass-1")
    # new password works
    logged_in = store.login("clinicadmin", "brand-new-pass-1")
    assert logged_in.is_operator is True
    # new recovery code works
    recovered = store.recover("clinicadmin", new_recovery, "yet-another-pass-1")
    assert recovered.username == "clinicadmin"


def test_cli_reset_operator_refuses_non_operator(tmp_path, capsys):
    db = str(tmp_path / "id.db")
    store = IdentityStore(db, operator_mode="provisioned")
    store.enroll("alice", "correct-horse")

    rc = main(["reset-operator", "--db", db, "--username", "alice",
               "--new-password", "brand-new-pass-1"])
    assert rc != 0
    err = capsys.readouterr().err
    assert "error" in err.lower()


def test_cli_reset_operator_gen_password(tmp_path, capsys):
    db = str(tmp_path / "id.db")
    store = IdentityStore(db)
    store.provision_operator("clinicadmin", "clinic-pass-1")

    rc = main(["reset-operator", "--db", db, "--username", "clinicadmin",
               "--gen-password"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "password (generated):" in out


# --- app-level: provisioned mode wired through Config/create_app ------------

def _provisioned_app(tmp_path, monkeypatch):
    from policy import Policies
    from worker import Chunk, Worker

    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(ROOT / "policies.yaml"))
    monkeypatch.setenv("LIBRARYBOX_TAG_FIXTURE", str(OK_FIXTURE))
    db = str(tmp_path / "jobs.db")
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", db)
    monkeypatch.setenv("LIBRARYBOX_OPERATOR_MODE", "provisioned")
    store = JobStore(db)

    class _HitRetriever:
        def search(self, query, corpus, top_k=6):
            return [Chunk("solar panels turn light into electricity",
                          "simple_wikipedia.zim", "Solar panel", "Overview",
                          "/kiwix/simple_wikipedia/A/Solar_panel")]

    class _Model:
        def generate(self, messages, max_tokens):
            return "a solar panel converts sunlight."

    worker = Worker(store, Policies.load(str(ROOT / "policies.yaml")),
                    _HitRetriever(), _Model())
    return TestClient(create_app(Config.load(), worker=worker, start_loop=False))


def test_config_operator_mode_wired_into_app(tmp_path, monkeypatch):
    cfg = None
    monkeypatch.setenv("LIBRARYBOX_OPERATOR_MODE", "provisioned")
    cfg = Config.load()
    assert cfg.operator_mode == "provisioned"


def test_app_provisioned_mode_first_enroll_not_operator(tmp_path, monkeypatch):
    with _provisioned_app(tmp_path, monkeypatch) as c:
        resp = c.post("/api/auth/enroll",
                      json={"username": "alice", "password": "correct-horse"})
        assert resp.status_code == 200
        assert resp.json()["is_operator"] is False
