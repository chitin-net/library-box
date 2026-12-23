"""P-A1: uplink block validation. Hybrid is the v1 default."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox.validation import UplinkConfigError, validate_uplink  # noqa: E402
from policy import Policies  # noqa: E402


def _uplink(**overrides):
    data = yaml.safe_load((ROOT / "policies.yaml").read_text(encoding="utf-8"))
    block = copy.deepcopy(data["uplink"])
    block.update(overrides)
    return block


def test_shipped_policies_are_hybrid_and_valid():
    p = Policies.load(str(ROOT / "policies.yaml"))
    assert p.uplink["policy"] == "hybrid"
    assert p.uplink["dish_backend"] == "starlink_local"
    validate_uplink(p.uplink)
    assert p.resolve("medical", "triage").urgent_escalation is True
    assert p.resolve("disaster", "acute_life_safety").urgent_escalation is True
    assert p.resolve("general", "info").urgent_escalation is False


def test_overlapping_windows_rejected():
    with pytest.raises(UplinkConfigError, match="overlapping"):
        validate_uplink(_uplink(windows=["07:00-07:20", "07:15-07:30"]))


def test_window_shorter_than_wake_plus_two_minutes_rejected():
    # wake 180s + 120s = 5 minutes; 07:00-07:04 is too short
    with pytest.raises(UplinkConfigError, match="shorter than wake"):
        validate_uplink(_uplink(wake_timeout_s=180, windows=["07:00-07:04"]))


def test_unknown_dish_backend_rejected():
    with pytest.raises(UplinkConfigError, match="dish_backend"):
        validate_uplink(_uplink(dish_backend="pi_gpio_only"))


def test_missing_uplink_block_rejected():
    with pytest.raises(UplinkConfigError, match="missing"):
        validate_uplink(None)
