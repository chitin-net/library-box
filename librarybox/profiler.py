"""Deployment power profiler (P-A5). Constants must be marked measured vs placeholder (A6).

Laptop batteries are a UPS, not a bank (B3) — do not pass laptop Wh as autonomy.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from librarybox.config import PACKAGE_DIR
from librarybox.validation import validate_uplink

DEFAULT_CONSTANTS = PACKAGE_DIR / "fixtures" / "power_constants.yaml"


@dataclass(frozen=True)
class Constants:
    status: str  # placeholder | measured
    platform: str
    compute_w: float
    dish_active_w: float
    dish_standby_w: float
    dish_wake_s: float
    avg_call_s: float
    solar_derating: float
    usable_battery_fraction: float
    source: str


def load_constants(path: Path | None = None) -> Constants:
    p = path or DEFAULT_CONSTANTS
    data = yaml.safe_load(Path(p).read_text(encoding="utf-8"))
    return Constants(
        status=data.get("status") or "placeholder",
        platform=data.get("platform") or "unknown",
        compute_w=float(data["compute_w"]),
        dish_active_w=float(data["dish_active_w"]),
        dish_standby_w=float(data["dish_standby_w"]),
        dish_wake_s=float(data["dish_wake_s"]),
        avg_call_s=float(data["avg_call_s"]),
        solar_derating=float(data["solar_derating"]),
        usable_battery_fraction=float(data["usable_battery_fraction"]),
        source=str(p),
    )


@dataclass(frozen=True)
class Inputs:
    panel_w: float
    sun_hours: float
    battery_wh: float
    cloudy_days: float
    escalations_per_day: float
    windows_per_day: int
    window_hours: float
    platform: str = "pi5"


@dataclass(frozen=True)
class PolicyResult:
    policy: str
    daily_out_wh: float
    daily_in_wh: float
    surplus_wh: float
    autonomy_days: float
    sustainable: bool


def _solar_in(inp: Inputs, c: Constants) -> float:
    return inp.panel_w * inp.sun_hours * c.solar_derating


def evaluate(inp: Inputs, c: Constants) -> dict:
    if c.platform != "any" and inp.platform != c.platform:
        raise ValueError(
            f"constants platform {c.platform!r} does not match deployment {inp.platform!r} (B4)"
        )
    daily_in = _solar_in(inp, c)
    compute = c.compute_w * 24

    # on-demand: dish_active * escalations * (wake + call) + standby rest of day
    on_hours = inp.escalations_per_day * (c.dish_wake_s + c.avg_call_s) / 3600.0
    on_hours = min(on_hours, 24.0)
    on_out = compute + c.dish_active_w * on_hours + c.dish_standby_w * (24.0 - on_hours)

    win_hours = inp.windows_per_day * inp.window_hours
    win_hours = min(win_hours, 24.0)
    win_out = compute + c.dish_active_w * win_hours

    def pack(name: str, out: float) -> PolicyResult:
        surplus = daily_in - out
        auton = (inp.battery_wh * c.usable_battery_fraction) / out if out else 999.0
        return PolicyResult(
            policy=name, daily_out_wh=out, daily_in_wh=daily_in,
            surplus_wh=surplus, autonomy_days=auton,
            sustainable=(surplus >= 0 and auton >= inp.cloudy_days),
        )

    on_r = pack("on_demand", on_out)
    win_r = pack("windowed", win_out)
    # hybrid sits between — treat as windowed + a small urgent surcharge (10% of on-demand dish)
    hyb_out = win_out + 0.1 * (on_out - compute)
    hyb_r = pack("hybrid", hyb_out)

    rec = None
    for cand in (hyb_r, win_r, on_r):
        if cand.sustainable:
            rec = cand.policy
            break
    return {
        "constants_status": c.status,
        "constants_platform": c.platform,
        "daily_in_wh": daily_in,
        "policies": {
            "on_demand": on_r.__dict__,
            "windowed": win_r.__dict__,
            "hybrid": hyb_r.__dict__,
        },
        "recommendation": rec,
        "deficit": None if rec else True,
    }


def recommendation_uplink_block(rec: str, windows: list[str], wake_timeout_s: int = 180) -> dict:
    return {
        "policy": rec,
        "dish_backend": "starlink_local",
        "windows": windows,
        "wake_timeout_s": wake_timeout_s,
        "cooldown_s": 120,
        "queue_max_age_h": 24,
        "battery_floor_pct": 20,
    }


def apply_recommendation(policies_path: Path, rec: str, windows: list[str],
                         wake_timeout_s: int = 180) -> None:
    data = yaml.safe_load(Path(policies_path).read_text(encoding="utf-8"))
    block = recommendation_uplink_block(rec, windows, wake_timeout_s)
    validate_uplink(block)
    data["uplink"] = block
    Path(policies_path).write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
