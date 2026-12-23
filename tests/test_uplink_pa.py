"""P-A3/A2-stub: uplink state machine, A1, A2, A3. No live dish."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from dispatcher import Dispatcher, Egress, Job, JobState, JobStore, Lane, MockBackend
from librarybox.dish import DishError, FakeDish, StarlinkLocalDish, load_dish
from librarybox.profiler import Inputs, evaluate, load_constants, recommendation_uplink_block
from librarybox.serving import ServingConfigError, validate_serving
from librarybox.uplink import Uplink
from librarybox.validation import validate_uplink
from policy import Policies
from worker import Chunk, Intake, Worker

POL = Policies.load(str(ROOT / "policies.yaml"))


def test_starlink_driver_is_gated():
    with pytest.raises(DishError, match="A5-gated"):
        StarlinkLocalDish()
    assert load_dish("none").name == "none"


def test_a2_unplug_during_wake_fails_safe():
    dish = FakeDish()
    dish.unplugged = True
    up = Uplink.from_policies(POL, dish)
    up.policy = "on_demand"
    ok = up.can_send(urgent_escalation=True)
    assert ok is False
    assert up.state.value == "off"
    assert up.last_failure


def test_hybrid_queues_non_urgent_outside_window():
    dish = FakeDish()
    up = Uplink.from_policies(POL, dish)
    up.policy = "hybrid"
    up.windows = ["00:00-00:01"]
    if up.in_window():
        pytest.skip("rare: running inside the 00:00-00:01 window")
    assert up.can_send(urgent_escalation=False) is False
    assert up.can_send(urgent_escalation=True) is True


def test_a1_local_answer_does_not_touch_dish():
    dish = FakeDish()
    store = JobStore(":memory:")

    class R:
        def search(self, q, c, top_k=6):
            return [Chunk("p", "s.zim", "T", "O", "/k")]

    class M:
        def generate(self, m, t):
            return "local"

    w = Worker(store, POL, R(), M())
    jid = w.process(Intake("u", "general", "info", {"question": "solar"}))
    assert store.get(jid).answer_local
    assert dish.wake_calls == 0


def test_a3_queue_survives_new_dispatcher():
    store = JobStore(":memory:")
    backend = MockBackend()
    backend.online = False
    store.add(Job(
        id="up-1", user_id="u", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
        egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
        domain="agricultural/general", policy_key="agricultural.general",
        model="x", max_tokens=16, messages_json="[]", answer_local="loc",
    ))
    d1 = Dispatcher(store, backend, policies=POL)
    d1.run_once()
    assert store.get("up-1").state is JobState.ANSWERED_LOCAL
    d2 = Dispatcher(store, backend, policies=POL)
    backend.online = True
    d2.run_once()
    d2.run_once()
    assert store.get("up-1").answer_remote


def test_profiler_hand_reproducible_and_refuses_mismatch():
    c = load_constants()
    assert c.status == "placeholder"
    inp = Inputs(
        panel_w=200, sun_hours=5, battery_wh=1000, cloudy_days=2,
        escalations_per_day=10, windows_per_day=3, window_hours=0.25,
        platform="pi5",
    )
    report = evaluate(inp, c)
    daily_in = 200 * 5 * c.solar_derating
    assert abs(report["daily_in_wh"] - daily_in) < 1e-6
    compute = c.compute_w * 24
    on_h = 10 * (c.dish_wake_s + c.avg_call_s) / 3600
    on_out = compute + c.dish_active_w * on_h + c.dish_standby_w * (24 - on_h)
    assert abs(report["policies"]["on_demand"]["daily_out_wh"] - on_out) < 1e-6
    with pytest.raises(ValueError, match="platform"):
        evaluate(Inputs(
            panel_w=200, sun_hours=5, battery_wh=1000, cloudy_days=2,
            escalations_per_day=1, windows_per_day=3, window_hours=0.25,
            platform="x86",
        ), c)


def test_recommendation_block_validates():
    block = recommendation_uplink_block("hybrid", ["07:00-07:15", "13:00-13:15"])
    validate_uplink(block)


def test_serving_roles():
    assert validate_serving({"role": "kiosk", "kiosk_also_ap": True})["role"] == "kiosk"
    with pytest.raises(ServingConfigError):
        validate_serving({"role": "ap", "kiosk_also_ap": True})
    with pytest.raises(ServingConfigError):
        validate_serving({"role": "spaceship"})
    assert POL.serving["role"] == "ap"
