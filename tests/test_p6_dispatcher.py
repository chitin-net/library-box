"""P6: I7 kill-mid-submit list-and-match; spend cap; tier remap."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dispatcher import (  # noqa: E402
    Dispatcher, Egress, Job, JobState, JobStore, Lane, MockBackend,
)
from librarybox.spend import SpendLedger, estimate_usd  # noqa: E402
from policy import Policies  # noqa: E402

POL = Policies.load(str(ROOT / "policies.yaml"))
MSGS = json.dumps([{"role": "user", "content": "upgrade this"}])


def _job(jid, **kw):
    base = dict(
        user_id="u1", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="agricultural/general", policy_key="agricultural.general",
        model="claude-sonnet-5", max_tokens=1024, messages_json=MSGS,
        answer_local="[local]",
    )
    base.update(kw)
    return Job(id=jid, **base)


def test_kill_mid_submit_reconciles_without_duplicate_or_loss():
    store = JobStore(":memory:")
    backend = MockBackend()
    backend.online = True
    backend.crash_after_accept = True
    store.add(_job("ag-1"))
    store.add(_job("ag-2"))
    disp = Dispatcher(store, backend, policies=POL)
    disp.run_once()
    assert backend.submit_calls == 1
    stuck = store.by_state(JobState.SUBMITTING)
    assert {j.id for j in stuck} == {"ag-1", "ag-2"}
    assert backend.list_assignments()["ag-1"].startswith("batch_")

    # "restart": new dispatcher, same store+backend (provider still has the batch)
    backend.crash_after_accept = False
    disp2 = Dispatcher(store, backend, policies=POL)
    disp2.run_once()  # list-and-match, then poll
    assert backend.submit_calls == 1, "must not double-send after kill-mid-submit"
    delivered = {j.id: j for j in store.by_state(JobState.DELIVERED)}
    assert "ag-1" in delivered and "ag-2" in delivered
    assert "BATCH" in (delivered["ag-1"].answer_remote or "")
    assert "BATCH" in (delivered["ag-2"].answer_remote or "")


def test_spend_cap_blocks_further_remote_and_keeps_local():
    store = JobStore(":memory:")
    backend = MockBackend()
    backend.online = True
    spend = SpendLedger(store.db, store._lock, cap_usd=0.05)  # one sonnet-ish call
    store.add(_job("one"))
    store.add(_job("two"))
    disp = Dispatcher(store, backend, policies=POL, spend=spend)
    disp.run_once()
    disp.run_once()
    sent = [j for j in store.by_state(JobState.DELIVERED) if j.answer_remote]
    held = [j for j in store.by_state(JobState.ANSWERED_LOCAL)]
    assert len(sent) == 1
    assert len(held) == 1
    assert held[0].answer_local == "[local]"
    assert spend.spent() <= 0.05 + 1e-9
    assert backend.submit_calls == 1


def test_zero_cap_sends_nothing():
    store = JobStore(":memory:")
    backend = MockBackend()
    backend.online = True
    spend = SpendLedger(store.db, store._lock, cap_usd=0)
    store.add(_job("nope"))
    Dispatcher(store, backend, policies=POL, spend=spend).run_once()
    assert backend.submit_calls == 0
    assert store.by_state(JobState.ANSWERED_LOCAL)


def test_tier_remap_and_suggest():
    assert POL.suggest_tier(5) == "budget"
    assert POL.suggest_tier(40) == "standard"
    assert POL.suggest_tier(100) == "frontier"
    assert POL.active_tier() == "standard"
    # standard keeps the profile's own remote_model
    assert POL.remote_for("general.info") == "claude-haiku-4-5-20251001"
    assert POL.remote_for("medical.triage") == "claude-opus-4-8"
    POL.tiers["active"] = "budget"
    try:
        assert POL.remote_for("general.info") == "claude-haiku-4-5-20251001"
        assert POL.remote_for("medical.triage") == "claude-sonnet-5"
        POL.tiers["active"] = "frontier"
        assert POL.remote_for("general.info") == "claude-opus-4-8"
        assert POL.remote_for("medical.triage") == "claude-opus-4-8"
    finally:
        POL.tiers["active"] = "standard"


def test_estimate_rates_are_positive():
    assert estimate_usd("claude-opus-4-8") > estimate_usd("claude-haiku-4-5-20251001")
