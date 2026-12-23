"""I14 — memory capacity is DETECTED, never assumed.

This module is the only place in the project allowed to read raw memory
figures off the machine. Every capacity-dependent decision elsewhere (model
choice, qdrant on-disk vs mmapped, embedder residency, ollama keep-alive,
...) reads a TIER NAME resolved here against `policies.yaml`'s `hardware:`
block — never a byte count, and never a number written into code.

Adjusted-bytes rule (this is the arithmetic the rest of the module exists to
get right):

    host_usable    = raw_bytes - cma_bytes - gpu_split_bytes   (never < 0)
    adjusted_bytes = min(host_usable, cgroup_limit_bytes)      if a cgroup
                                                                limit applies
                   = host_usable                               otherwise

`/proc/meminfo` reports host totals even inside a memory-constrained cgroup
(e.g. a systemd `MemoryMax=` or a container's `--memory`); a detector that
ignores the cgroup term reports the host's tier inside a constrained
service, which is exactly the honesty gap I14 exists to close.
"""
from __future__ import annotations

import argparse
import json
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

DEFAULT_MEMINFO_PATH = Path("/proc/meminfo")
DEFAULT_CGROUP_ROOT = Path("/sys/fs/cgroup")
DEFAULT_CPUINFO_PATH = Path("/proc/cpuinfo")
DEFAULT_SELF_CGROUP_PATH = Path("/proc/self/cgroup")
DEFAULT_POLICIES_PATH = "policies.yaml"


class MemoryTierError(RuntimeError):
    """Raised when `hardware.memory_tiers` / `hardware.postures` in
    policies.yaml cannot be resolved: missing, overlapping, gapped, or
    missing a posture for a tier that exists. Names the exact key to edit,
    like the errors in media_config.py — the operator is reading this on a
    small screen, not in this file."""


@dataclass(frozen=True)
class MemoryFacts:
    raw_bytes: int              # MemTotal
    cma_bytes: int               # CmaTotal (0 if absent)
    gpu_split_bytes: int         # Pi GPU split (0 if absent/unknown)
    cgroup_limit_bytes: Optional[int]   # cgroup v2 memory.max; None if absent/"max"
    adjusted_bytes: int          # see module docstring
    board_revision: str          # /proc/cpuinfo "Revision"; "" if absent
    architecture: str            # platform.machine()
    detected_at: float           # time.time()

    def to_dict(self) -> dict:
        return {
            "raw_bytes": self.raw_bytes,
            "cma_bytes": self.cma_bytes,
            "gpu_split_bytes": self.gpu_split_bytes,
            "cgroup_limit_bytes": self.cgroup_limit_bytes,
            "adjusted_bytes": self.adjusted_bytes,
            "board_revision": self.board_revision,
            "architecture": self.architecture,
            "detected_at": self.detected_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MemoryFacts":
        cgroup_limit = d.get("cgroup_limit_bytes")
        return cls(
            raw_bytes=int(d["raw_bytes"]),
            cma_bytes=int(d["cma_bytes"]),
            gpu_split_bytes=int(d["gpu_split_bytes"]),
            cgroup_limit_bytes=(None if cgroup_limit is None else int(cgroup_limit)),
            adjusted_bytes=int(d["adjusted_bytes"]),
            board_revision=str(d.get("board_revision") or ""),
            architecture=str(d.get("architecture") or ""),
            detected_at=float(d["detected_at"]),
        )


# --- raw readers -------------------------------------------------------------

def read_meminfo(path: Path = DEFAULT_MEMINFO_PATH) -> dict:
    """Parse /proc/meminfo into KEY -> BYTES. Fields carrying a "kB" unit
    (which is every field that matters here: MemTotal, CmaTotal, ...) are
    converted; unitless fields (rare — e.g. some HugePages counters) are
    passed through unconverted since they are counts, not sizes."""
    text = path.read_text(encoding="utf-8")
    out: dict = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, rest = line.split(":", 1)
        parts = rest.strip().split()
        if not parts:
            continue
        try:
            value = int(parts[0])
        except ValueError:
            continue
        unit = parts[1].lower() if len(parts) > 1 else ""
        out[key.strip()] = value * 1024 if unit == "kb" else value
    return out


def _read_memory_max(path: Path) -> Optional[int]:
    """Read one cgroup v2 memory.max file. `max` (unlimited) and a missing
    file both mean "no limit here" -> None."""
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").strip()
    if not text or text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def read_cgroup_limit(
    root: Path = DEFAULT_CGROUP_ROOT,
    self_cgroup_path: Path = DEFAULT_SELF_CGROUP_PATH,
) -> Optional[int]:
    """Effective cgroup v2 memory limit, or None if unconstrained/absent.

    Under systemd the limiting `memory.max` is usually on the SERVICE's own
    cgroup, not on `<root>/memory.max` — `/proc/self/cgroup` names the
    delegated path (v2: a single line `0::/system.slice/foo.service`), and
    the limit can sit on any ancestor of it. We walk every directory from
    that path up to the root and take the MINIMUM numeric limit found,
    because any ancestor's cap constrains the process regardless of what a
    more permissive descendant claims."""
    if not root.exists():
        return None

    limits = []

    direct = _read_memory_max(root / "memory.max")
    if direct is not None:
        limits.append(direct)

    if self_cgroup_path.exists():
        try:
            line = self_cgroup_path.read_text(encoding="utf-8").strip().splitlines()[0]
        except (OSError, IndexError):
            line = ""
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0":
            rel = fields[2].strip("/")
            if rel:
                segments = [s for s in rel.split("/") if s]
                # From the deepest (most specific) directory up to root,
                # inclusive of root itself — checked again here in case it
                # was skipped above, which costs nothing.
                for depth in range(len(segments), -1, -1):
                    candidate = root.joinpath(*segments[:depth])
                    limit = _read_memory_max(candidate / "memory.max")
                    if limit is not None:
                        limits.append(limit)

    return min(limits) if limits else None


def read_board_revision(path: Path = DEFAULT_CPUINFO_PATH) -> str:
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lower().startswith("revision"):
            return line.split(":", 1)[1].strip()
    return ""


def read_gpu_split(
    meminfo: dict,
    *,
    vcgencmd_bin: str = "vcgencmd",
    timeout_s: float = 0.5,
) -> int:
    """Pi GPU memory split, in bytes. 0 means "not determinable, assumed
    none" — NOT "definitely no split is configured".

    /proc/meminfo carries no standard field for the GPU split on Raspberry
    Pi OS, so there is nothing to prefer-parse there today; the only source
    is `vcgencmd get_mem gpu`. It is never invoked unless the binary is on
    PATH (`shutil.which`), is bounded by a short timeout, and any failure
    (missing binary, non-zero exit, unexpected output, timeout) is treated
    as 0 rather than raised — this is a best-effort refinement, not a
    required signal."""
    del meminfo  # no known meminfo field to prefer; kept for the API and future use
    binpath = shutil.which(vcgencmd_bin)
    if not binpath:
        return 0
    try:
        proc = subprocess.run(
            [binpath, "get_mem", "gpu"],
            capture_output=True, text=True, timeout=timeout_s, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    if proc.returncode != 0:
        return 0
    out = proc.stdout.strip()
    # Expected form: "gpu=76M"
    if "=" not in out:
        return 0
    _, _, value = out.partition("=")
    value = value.strip()
    unit = value[-1:].upper()
    digits = value[:-1] if unit in ("M", "K") else value
    try:
        amount = int(digits)
    except ValueError:
        return 0
    if unit == "M":
        return amount * 1024 * 1024
    if unit == "K":
        return amount * 1024
    return amount


# --- detection ---------------------------------------------------------------

def detect(
    *,
    meminfo_path: Path = DEFAULT_MEMINFO_PATH,
    cgroup_root: Path = DEFAULT_CGROUP_ROOT,
    cpuinfo_path: Path = DEFAULT_CPUINFO_PATH,
    self_cgroup_path: Path = DEFAULT_SELF_CGROUP_PATH,
) -> MemoryFacts:
    meminfo = read_meminfo(meminfo_path)
    raw_bytes = meminfo.get("MemTotal", 0)
    cma_bytes = meminfo.get("CmaTotal", 0)
    gpu_split_bytes = read_gpu_split(meminfo)
    cgroup_limit_bytes = read_cgroup_limit(cgroup_root, self_cgroup_path)

    host_usable = raw_bytes - cma_bytes - gpu_split_bytes
    if host_usable < 0:
        host_usable = 0
    adjusted_bytes = (
        host_usable if cgroup_limit_bytes is None else min(host_usable, cgroup_limit_bytes)
    )

    return MemoryFacts(
        raw_bytes=raw_bytes,
        cma_bytes=cma_bytes,
        gpu_split_bytes=gpu_split_bytes,
        cgroup_limit_bytes=cgroup_limit_bytes,
        adjusted_bytes=adjusted_bytes,
        board_revision=read_board_revision(cpuinfo_path),
        architecture=platform.machine(),
        detected_at=time.time(),
    )


# --- tier / posture resolution (boundaries come ONLY from policies.yaml) -----

def _validated_tiers(memory_tiers: dict) -> list:
    """Parse + validate `hardware.memory_tiers`, returning
    [(min_bytes, max_bytes_or_None, name), ...] sorted by min_bytes.
    Raises MemoryTierError for every way this block can be wrong."""
    if not memory_tiers:
        raise MemoryTierError(
            "policies.yaml: hardware.memory_tiers is missing or empty — add at "
            "least one tier with a min_bytes"
        )
    parsed = []
    for name, spec in memory_tiers.items():
        if not isinstance(spec, dict) or spec.get("min_bytes") is None:
            raise MemoryTierError(
                f"policies.yaml: hardware.memory_tiers.{name}.min_bytes is missing"
            )
        parsed.append((int(spec["min_bytes"]), spec.get("max_bytes"), name))
    parsed.sort(key=lambda t: t[0])

    for i in range(len(parsed) - 1):
        cur_min, cur_max, cur_name = parsed[i]
        nxt_min, _nxt_max, nxt_name = parsed[i + 1]
        if cur_max is None:
            raise MemoryTierError(
                f"policies.yaml: hardware.memory_tiers.{cur_name} has no "
                f"max_bytes but is not the top tier (hardware.memory_tiers."
                f"{nxt_name} starts above it) — only the highest tier may be "
                "unbounded"
            )
        if cur_max > nxt_min:
            raise MemoryTierError(
                f"policies.yaml: hardware.memory_tiers.{cur_name} (max_bytes="
                f"{cur_max}) overlaps hardware.memory_tiers.{nxt_name} "
                f"(min_bytes={nxt_min})"
            )
        if cur_max < nxt_min:
            raise MemoryTierError(
                f"policies.yaml: hardware.memory_tiers has a gap between "
                f".{cur_name} (max_bytes={cur_max}) and .{nxt_name} "
                f"(min_bytes={nxt_min}) — bytes in between are unclassifiable"
            )
    return parsed


def tier_for(adjusted_bytes: int, memory_tiers: dict) -> str:
    """Resolve `adjusted_bytes` to a tier name using ONLY the boundaries in
    `hardware.memory_tiers` — min inclusive, max exclusive, max_bytes: null
    = unbounded. No boundary is ever a constant in this module."""
    parsed = _validated_tiers(memory_tiers)
    for min_bytes, max_bytes, name in parsed:
        if adjusted_bytes >= min_bytes and (max_bytes is None or adjusted_bytes < max_bytes):
            return name
    raise MemoryTierError(
        f"policies.yaml: hardware.memory_tiers has no tier covering "
        f"{adjusted_bytes} adjusted bytes"
    )


def posture_for(tier: str, hardware_block: dict) -> dict:
    postures = (hardware_block or {}).get("postures") or {}
    if tier not in postures:
        raise MemoryTierError(
            f"policies.yaml: hardware.postures.{tier} is missing a posture entry"
        )
    return dict(postures[tier])


def detect_tier(policies_hardware: dict, **kw):
    """Convenience: detect() + tier_for() against a loaded
    policies.yaml `hardware:` block. Returns (tier_name, MemoryFacts)."""
    facts = detect(**kw)
    memory_tiers = (policies_hardware or {}).get("memory_tiers") or {}
    tier = tier_for(facts.adjusted_bytes, memory_tiers)
    return tier, facts


# --- CLI ----------------------------------------------------------------------

def _load_hardware_block(policies_path: Path) -> dict:
    with policies_path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("hardware") or {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m librarybox.preflight.memtier",
        description="I14: detect the measured memory tier for this box.",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--policies", default=DEFAULT_POLICIES_PATH,
                         help="path to policies.yaml (default: %(default)s)")
    args = parser.parse_args(argv)

    try:
        hardware = _load_hardware_block(Path(args.policies))
        tier, facts = detect_tier(hardware)
        posture = posture_for(tier, hardware)
    except (MemoryTierError, OSError, yaml.YAMLError) as e:
        print(f"memtier: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"tier": tier, "facts": facts.to_dict(), "posture": posture}, indent=2))
        return 0

    print(f"detected memory tier: {tier}")
    print("facts:")
    for k, v in facts.to_dict().items():
        print(f"  {k}: {v}")
    print("posture:")
    for k, v in posture.items():
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
