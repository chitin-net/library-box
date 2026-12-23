"""Uplink power state machine (Addendum A1). Owned by the dispatcher.

A1: the worker never imports this for local answering.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from librarybox.dish import Dish, DishError, NullDish
from librarybox.validation import parse_window

log = logging.getLogger("librarybox.uplink")


class UplinkState(str, Enum):
    OFF = "off"
    STANDBY = "standby"
    WAKING = "waking"
    ACTIVE = "active"
    COOLDOWN = "cooldown"


@dataclass
class Transition:
    ts: float
    frm: str
    to: str
    cause: str
    battery_pct: Optional[float] = None


@dataclass
class Uplink:
    policy: str
    windows: list[str]
    wake_timeout_s: int
    cooldown_s: int
    queue_max_age_h: float
    battery_floor_pct: float
    dish: Dish
    clock: Callable[[], float] = time.time
    battery_pct: Optional[float] = None
    state: UplinkState = UplinkState.OFF
    last_remote_ts: float = 0.0
    wake_started_ts: float = 0.0
    log_lines: list[Transition] = field(default_factory=list)
    last_failure: Optional[str] = None

    @classmethod
    def from_policies(cls, policies, dish: Dish | None = None) -> "Uplink":
        u = policies.uplink or {}
        return cls(
            policy=u.get("policy") or "hybrid",
            windows=list(u.get("windows") or []),
            wake_timeout_s=int(u.get("wake_timeout_s") or 180),
            cooldown_s=int(u.get("cooldown_s") or 120),
            queue_max_age_h=float(u.get("queue_max_age_h") or 24),
            battery_floor_pct=float(u.get("battery_floor_pct") or 20),
            dish=dish or NullDish(),
        )

    def _trans(self, to: UplinkState, cause: str) -> None:
        rec = Transition(self.clock(), self.state.value, to.value, cause, self.battery_pct)
        self.log_lines.append(rec)
        log.info("uplink %s -> %s (%s)", self.state.value, to.value, cause)
        self.state = to

    def in_window(self, now: Optional[float] = None) -> bool:
        now = self.clock() if now is None else now
        lt = time.localtime(now)
        mins = lt.tm_hour * 60 + lt.tm_min
        for spec in self.windows:
            start, end = parse_window(spec)
            if start <= mins < end:
                return True
        return False

    def next_window_label(self, now: Optional[float] = None) -> Optional[str]:
        if not self.windows:
            return None
        now = self.clock() if now is None else now
        lt = time.localtime(now)
        mins = lt.tm_hour * 60 + lt.tm_min
        upcoming = []
        for spec in self.windows:
            start, _ = parse_window(spec)
            upcoming.append((start if start >= mins else start + 24 * 60, spec))
        upcoming.sort()
        return upcoming[0][1] if upcoming else self.windows[0]

    def battery_blocks(self) -> bool:
        return self.battery_pct is not None and self.battery_pct < self.battery_floor_pct

    def _safe_off(self, cause: str) -> None:
        try:
            self.dish.off()
        except DishError as e:
            log.info("dish off failed (%s): %s", cause, e)
        self.last_failure = cause
        if self.state is not UplinkState.OFF:
            self._trans(UplinkState.OFF, cause)

    def request_wake(self, cause: str) -> bool:
        """Start a wake. Returns False on A2 failure (dish commanded off, local mode)."""
        if isinstance(self.dish, NullDish):
            self._trans(UplinkState.ACTIVE, "no-dish; wan assumed")
            return True
        if self.battery_blocks():
            self._safe_off("battery_floor")
            return False
        try:
            self.dish.wake()
        except DishError as e:
            self._safe_off(f"wake_failed:{e}")
            return False
        self.wake_started_ts = self.clock()
        self._trans(UplinkState.WAKING, cause)
        if self.dish.is_usable():
            self._trans(UplinkState.ACTIVE, "usable")
            return True
        return True

    def tick(self) -> None:
        now = self.clock()
        if self.state is UplinkState.WAKING:
            if self.dish.is_usable():
                self._trans(UplinkState.ACTIVE, "wake_complete")
            elif now - self.wake_started_ts > self.wake_timeout_s:
                self._safe_off("wake_timeout")
        if self.state is UplinkState.ACTIVE and self.last_remote_ts:
            if now - self.last_remote_ts >= self.cooldown_s:
                rest = UplinkState.STANDBY if (
                    self.policy == "on_demand" and self.dish.supports_standby
                ) else UplinkState.OFF
                try:
                    if rest is UplinkState.STANDBY:
                        self.dish.standby()
                    else:
                        self.dish.off()
                    self._trans(rest, "cooldown_elapsed")
                except DishError as e:
                    self._safe_off(f"rest_failed:{e}")
        if self.policy in ("windowed", "hybrid") and self.state is UplinkState.ACTIVE:
            if not self.in_window() and not (
                self.policy == "hybrid"  # urgent wake may still be cooling
            ):
                pass

    def note_remote(self) -> None:
        self.last_remote_ts = self.clock()
        log.info("uplink remote call at %s", self.last_remote_ts)

    def can_send(self, *, urgent_escalation: bool) -> bool:
        """Whether a remote call is permitted *now* (does not block local RAG)."""
        if self.battery_blocks():
            return False
        if isinstance(self.dish, NullDish):
            return True
        if self.policy == "on_demand":
            if self.state is UplinkState.ACTIVE and self.dish.is_usable():
                return True
            return self.request_wake("on_demand")
        if self.policy == "windowed":
            if not self.in_window():
                return False
            if self.state is UplinkState.ACTIVE and self.dish.is_usable():
                return True
            return self.request_wake("window")
        # hybrid
        if self.in_window():
            if self.state is UplinkState.ACTIVE and self.dish.is_usable():
                return True
            return self.request_wake("window")
        if urgent_escalation:
            if self.state is UplinkState.ACTIVE and self.dish.is_usable():
                return True
            return self.request_wake("urgent_escalation")
        return False


def indicator_for(job, *, queued_window: Optional[str] = None,
                  uplink_unavailable: bool = False) -> dict:
    """User-facing answer indicator (A1)."""
    from dispatcher import JobState
    if job.answer_remote:
        return {"code": "answered_remote", "label": "Reviewed against an online model"}
    if job.state is JobState.ANSWERED_LOCAL and job.upgrade_eligible:
        if uplink_unavailable:
            return {"code": "answered_locally_uplink_unavailable",
                    "label": "Answered locally (uplink unavailable)"}
        if queued_window:
            return {"code": "queued_for_window",
                    "label": f"Queued for next uplink window ({queued_window})"}
        return {"code": "queued_for_window",
                "label": "Queued for the next uplink window"}
    return {"code": "answered_locally_design",
            "label": "Answered locally"}
