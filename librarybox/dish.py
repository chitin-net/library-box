"""Pluggable dish control. Live Starlink/relay/GPIO is A5-gated.

The state machine (uplink.py) talks only to this module. Default is NullDish
(no hardware). StarlinkLocalDish refuses to run unless LIBRARYBOX_DISH_CONFIRMED=1.
"""
from __future__ import annotations

import os
from typing import Protocol


class DishError(RuntimeError):
    pass


class Dish(Protocol):
    name: str
    supports_standby: bool

    def off(self) -> None: ...
    def standby(self) -> None: ...
    def wake(self) -> None: ...
    def is_usable(self) -> bool: ...


class NullDish:
    """No dish / always-on WAN. Power policy is a no-op; probe decides reachability."""

    name = "none"
    supports_standby = False

    def off(self) -> None:
        return None

    def standby(self) -> None:
        return None

    def wake(self) -> None:
        return None

    def is_usable(self) -> bool:
        return True


class FakeDish:
    """In-process dish for tests. Can be unplugged to exercise A2."""

    name = "fake"
    supports_standby = True

    def __init__(self):
        self.powered = False
        self.mode = "off"
        self.usable = False
        self.unplugged = False
        self.wake_calls = 0

    def off(self) -> None:
        self.powered = False
        self.mode = "off"
        self.usable = False

    def standby(self) -> None:
        if self.unplugged:
            raise DishError("dish unplugged")
        self.powered = True
        self.mode = "standby"
        self.usable = False

    def wake(self) -> None:
        self.wake_calls += 1
        if self.unplugged:
            raise DishError("dish unplugged")
        self.powered = True
        self.mode = "active"
        self.usable = True

    def is_usable(self) -> bool:
        return (not self.unplugged) and self.usable


class StarlinkLocalDish:
    """Stub. Do not instantiate against a real Mini without A5 confirmation."""

    name = "starlink_local"
    supports_standby = True

    def __init__(self):
        if os.environ.get("LIBRARYBOX_DISH_CONFIRMED") != "1":
            raise DishError(
                "Starlink control is A5-gated. Set LIBRARYBOX_DISH_CONFIRMED=1 "
                "only after the human confirms the Mini control path."
            )

    def off(self) -> None:
        raise DishError("starlink driver not verified on this device")

    def standby(self) -> None:
        raise DishError("starlink driver not verified on this device")

    def wake(self) -> None:
        raise DishError("starlink driver not verified on this device")

    def is_usable(self) -> bool:
        return False


def load_dish(backend: str) -> Dish:
    if backend in (None, "", "none"):
        return NullDish()
    if backend == "fake":
        return FakeDish()
    if backend == "starlink_local":
        return StarlinkLocalDish()
    if backend in ("network_relay", "gpio_relay"):
        # Same A5 gate: no live relay without confirmation.
        if os.environ.get("LIBRARYBOX_DISH_CONFIRMED") != "1":
            raise DishError(f"{backend} is A5-gated (LIBRARYBOX_DISH_CONFIRMED)")
        return NullDish()
    raise DishError(f"unknown dish_backend {backend!r}")
