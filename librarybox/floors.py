"""Per-domain retrieval score floors (I2 support).

The ground-or-refuse guarantee only works if "no match" actually scores below
the floor. Floor values depend entirely on the embedder: the hash stand-in
spreads unrelated pairs near 0 while real multilingual-e5-small compresses all
cosine scores into roughly 0.7-1.0, so a single hash-tuned constant (0.20)
silently disables I2 under the real model. Floors are therefore stored
per-embedder and per-domain, with a status flag mirroring the A6 placeholder
pattern: `provisional_fixture` floors were derived on fixture corpora and are
NOT sufficient for medical deployment; only `calibrated_real` floors, derived
on the production index, clear that gate.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

import yaml

STATUS_PROVISIONAL = "provisional_fixture"
STATUS_CALIBRATED = "calibrated_real"
VALID_STATUSES = frozenset({STATUS_PROVISIONAL, STATUS_CALIBRATED})

# Domains whose answers are health-critical: floors are derived stricter and
# serving them on provisional floors with the real model refuses (fails safe).
MEDICAL_TAGS = frozenset({"hesperian", "wikimed", "first_aid", "wash"})

DEFAULT_FLOORS_FILENAME = "retrieval_floors.yaml"


class FloorsError(RuntimeError):
    pass


def default_floors_path() -> Path:
    env = os.environ.get("LIBRARYBOX_FLOORS")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / DEFAULT_FLOORS_FILENAME


@dataclass(frozen=True)
class FloorSet:
    """Floors for one embedder. `domains` maps I1 domain tag -> min score."""

    embedder: str
    status: str
    default_floor: float
    domains: Mapping[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if self.status not in VALID_STATUSES:
            raise FloorsError(
                f"floor status {self.status!r} must be one of {sorted(VALID_STATUSES)}"
            )
        object.__setattr__(self, "domains", MappingProxyType(dict(self.domains)))

    def floor_for(self, domain: str | None) -> float:
        if domain and domain in self.domains:
            return float(self.domains[domain])
        return float(self.default_floor)

    @property
    def calibrated_real(self) -> bool:
        return self.status == STATUS_CALIBRATED


def load_floors(path: Path | None = None) -> dict[str, FloorSet]:
    """Load {embedder_name: FloorSet} from the floors YAML. Missing file -> {}."""
    p = Path(path) if path else default_floors_path()
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    out: dict[str, FloorSet] = {}
    for name, block in (data.get("embedders") or {}).items():
        if not isinstance(block, dict):
            raise FloorsError(f"floors entry for {name!r} must be a mapping")
        try:
            out[str(name)] = FloorSet(
                embedder=str(name),
                status=str(block["status"]),
                default_floor=float(block["default_floor"]),
                domains={
                    str(d): float(v) for d, v in (block.get("domains") or {}).items()
                },
            )
        except KeyError as e:
            raise FloorsError(f"floors entry for {name!r} missing key {e}") from e
    return out


def floors_for_embedder(
    embedder_name: str, path: Path | None = None
) -> FloorSet | None:
    return load_floors(path).get(embedder_name)


def support_threshold_for_embedder(embedder_name: str, path: Path | None = None):
    """I12(d): sentence-support threshold for this embedder, or None.

    Stored in the same YAML as the retrieval floors, same status flag pattern
    (provisional_fixture until derived against a real corpus).
    """
    from librarybox.provenance import SupportThreshold

    p = Path(path) if path else default_floors_path()
    if not p.exists():
        return None
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    block = ((data.get("embedders") or {}).get(embedder_name) or {}).get("support")
    if not block:
        return None
    status = str(block["status"])
    if status not in VALID_STATUSES:
        raise FloorsError(f"support status {status!r} must be one of {sorted(VALID_STATUSES)}")
    return SupportThreshold(threshold=float(block["threshold"]), status=status)


def save_support_threshold(
    path: Path,
    embedder_name: str,
    threshold: float,
    status: str,
    *,
    calibration_report: dict | None = None,
) -> None:
    """Write/update one embedder's support block, preserving everything else."""
    if status not in VALID_STATUSES:
        raise FloorsError(f"support status {status!r} must be one of {sorted(VALID_STATUSES)}")
    p = Path(path)
    data: dict = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    data.setdefault("version", 1)
    entry = data.setdefault("embedders", {}).setdefault(embedder_name, {})
    entry["support"] = {
        "status": status,
        "threshold": round(float(threshold), 4),
    }
    if calibration_report is not None:
        entry["support"]["calibration"] = calibration_report
    _write_floors_yaml(p, data)


_FLOORS_HEADER = (
    "# Per-embedder retrieval score floors (I2) and sentence-support\n"
    "# thresholds (I12d). Generated by `python -m librarybox.calibrate`.\n"
    "# status=provisional_fixture means the values were derived on FIXTURE\n"
    "# corpora and are not valid for medical deployment; re-run calibration on\n"
    "# the production index for status=calibrated_real before serving medical\n"
    "# queries on real e5.\n"
)


def _write_floors_yaml(p: Path, data: dict) -> None:
    p.write_text(_FLOORS_HEADER + yaml.safe_dump(data, sort_keys=False,
                                                 allow_unicode=True),
                 encoding="utf-8")


def save_floors(
    path: Path,
    floor_set: FloorSet,
    *,
    calibration_report: dict | None = None,
) -> None:
    """Write/update one embedder's section, preserving other embedders' floors."""
    p = Path(path)
    data: dict = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    data.setdefault("version", 1)
    embedders = data.setdefault("embedders", {})
    # Merge into any existing entry so a floors write never drops the
    # embedder's support-threshold block (and vice versa).
    entry = embedders.setdefault(floor_set.embedder, {})
    entry["status"] = floor_set.status
    entry["default_floor"] = round(float(floor_set.default_floor), 4)
    entry["domains"] = {
        d: round(float(v), 4) for d, v in sorted(floor_set.domains.items())
    }
    if calibration_report is not None:
        entry["calibration"] = calibration_report
    _write_floors_yaml(p, data)
