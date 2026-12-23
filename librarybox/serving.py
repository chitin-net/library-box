"""Serving-role validation (Addendum B1)."""
from __future__ import annotations

ROLES = frozenset({"ap", "wired-ap", "kiosk"})


class ServingConfigError(RuntimeError):
    pass


def validate_serving(block: dict | None) -> dict:
    data = dict(block or {})
    role = data.get("role") or "ap"
    if role not in ROLES:
        raise ServingConfigError(
            f"serving.role must be one of {sorted(ROLES)}, got {role!r}"
        )
    also = bool(data.get("kiosk_also_ap", False))
    if also and role != "kiosk":
        raise ServingConfigError("kiosk_also_ap is only valid when serving.role is kiosk")
    return {"role": role, "kiosk_also_ap": also}
