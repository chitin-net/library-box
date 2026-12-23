"""I14 — memory capacity is DETECTED, never assumed.

Tests the cheap arithmetic/parsing layer of librarybox.preflight.memtier:
kB->bytes parsing, the adjusted-bytes rule (raw - CMA - GPU, clamped and then
capped by a cgroup v2 limit including the systemd-delegated parent-cgroup
case), tier/posture resolution against the REAL policies.yaml boundaries, and
config-shape validation errors. Live systemd/cgroup regressions on real
hardware are a separate, non-fixture layer owned elsewhere.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox.preflight import memtier  # noqa: E402

POL_HARDWARE = yaml.safe_load((ROOT / "policies.yaml").read_text(encoding="utf-8"))["hardware"]
TIERS = POL_HARDWARE["memory_tiers"]

GIB = 1024 * 1024 * 1024  # test-file constant only; memtier.py itself may carry none


def _write_meminfo(tmp_path: Path, total_kib: int, cma_kib: int = None) -> Path:
    lines = [f"MemTotal:       {total_kib} kB"]
    if cma_kib is not None:
        lines.append(f"CmaTotal:       {cma_kib} kB")
    p = tmp_path / "meminfo"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# --- read_meminfo ------------------------------------------------------------

def test_read_meminfo_converts_kb_fields_to_bytes(tmp_path):
    p = tmp_path / "meminfo"
    p.write_text(
        "MemTotal:        8058000 kB\n"
        "MemFree:          123456 kB\n"
        "HugePages_Total:       0\n",
        encoding="utf-8",
    )
    info = memtier.read_meminfo(p)
    assert info["MemTotal"] == 8058000 * 1024
    assert info["MemFree"] == 123456 * 1024
    assert info["HugePages_Total"] == 0  # unitless count, not multiplied


def test_read_meminfo_cma_total_absent_is_simply_missing(tmp_path):
    p = tmp_path / "meminfo"
    p.write_text("MemTotal:        4000000 kB\n", encoding="utf-8")
    info = memtier.read_meminfo(p)
    assert "CmaTotal" not in info


# --- adjusted-bytes arithmetic (via detect()) --------------------------------

def test_adjusted_bytes_raw_only(tmp_path, monkeypatch):
    monkeypatch.setattr(memtier.shutil, "which", lambda name: None)
    meminfo = _write_meminfo(tmp_path, 8_000_000)
    facts = memtier.detect(
        meminfo_path=meminfo,
        cgroup_root=tmp_path / "no-cgroup",
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert facts.cma_bytes == 0
    assert facts.gpu_split_bytes == 0
    assert facts.cgroup_limit_bytes is None
    assert facts.adjusted_bytes == facts.raw_bytes == 8_000_000 * 1024


def test_adjusted_bytes_subtracts_cma(tmp_path, monkeypatch):
    monkeypatch.setattr(memtier.shutil, "which", lambda name: None)
    meminfo = _write_meminfo(tmp_path, 8_000_000, cma_kib=76_000)
    facts = memtier.detect(
        meminfo_path=meminfo,
        cgroup_root=tmp_path / "no-cgroup",
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert facts.cma_bytes == 76_000 * 1024
    assert facts.adjusted_bytes == facts.raw_bytes - facts.cma_bytes


def test_adjusted_bytes_subtracts_cma_and_gpu(tmp_path, monkeypatch):
    monkeypatch.setattr(memtier, "read_gpu_split", lambda meminfo, **kw: 64 * 1024 * 1024)
    meminfo = _write_meminfo(tmp_path, 8_000_000, cma_kib=76_000)
    facts = memtier.detect(
        meminfo_path=meminfo,
        cgroup_root=tmp_path / "no-cgroup",
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert facts.gpu_split_bytes == 64 * 1024 * 1024
    assert facts.adjusted_bytes == facts.raw_bytes - facts.cma_bytes - facts.gpu_split_bytes


def test_adjusted_bytes_clamped_at_zero_when_subtractions_exceed_raw(tmp_path, monkeypatch):
    monkeypatch.setattr(memtier, "read_gpu_split", lambda meminfo, **kw: 100_000_000_000)
    meminfo = _write_meminfo(tmp_path, 8_000_000, cma_kib=76_000)
    facts = memtier.detect(
        meminfo_path=meminfo,
        cgroup_root=tmp_path / "no-cgroup",
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert facts.adjusted_bytes == 0


# --- cgroup v2 limit ----------------------------------------------------------

def test_cgroup_numeric_limit_lowers_the_tier(tmp_path, monkeypatch):
    """Host reports 8 GiB but a 3 GiB cgroup cap applies -> tier-4g, not
    tier-8g. This is the honesty check the whole cgroup term exists for."""
    monkeypatch.setattr(memtier.shutil, "which", lambda name: None)
    meminfo = _write_meminfo(tmp_path, 8 * 1024 * 1024)  # 8 GiB, in kB
    root = tmp_path / "cgroup"
    root.mkdir()
    (root / "memory.max").write_text(str(3 * GIB), encoding="utf-8")
    facts = memtier.detect(
        meminfo_path=meminfo,
        cgroup_root=root,
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert facts.cgroup_limit_bytes == 3 * GIB
    assert facts.adjusted_bytes == 3 * GIB
    assert memtier.tier_for(facts.adjusted_bytes, TIERS) == "tier-4g"


def test_cgroup_max_means_unlimited(tmp_path):
    root = tmp_path / "cgroup"
    root.mkdir()
    (root / "memory.max").write_text("max\n", encoding="utf-8")
    assert memtier.read_cgroup_limit(root, tmp_path / "no-self-cgroup") is None


def test_missing_cgroup_tree_is_ignored_cleanly(tmp_path):
    """macOS dev machines and non-cgroup-v2 hosts have no /sys/fs/cgroup."""
    assert memtier.read_cgroup_limit(tmp_path / "does-not-exist",
                                      tmp_path / "no-self-cgroup") is None


def test_delegated_parent_cgroup_limit_is_found(tmp_path):
    """The systemd case: /proc/self/cgroup names a nested unit whose own
    memory.max is absent, but its PARENT (the .service directory) carries
    the real limit."""
    root = tmp_path / "cgroup"
    nested = root / "system.slice" / "foo.service" / "nested"
    nested.mkdir(parents=True)
    (root / "system.slice" / "foo.service" / "memory.max").write_text(
        str(3 * GIB), encoding="utf-8"
    )
    self_cgroup = tmp_path / "proc-self-cgroup"
    self_cgroup.write_text("0::/system.slice/foo.service/nested\n", encoding="utf-8")

    limit = memtier.read_cgroup_limit(root, self_cgroup)
    assert limit == 3 * GIB


def test_delegated_cgroup_takes_the_minimum_across_ancestors(tmp_path):
    root = tmp_path / "cgroup"
    service_dir = root / "system.slice" / "foo.service"
    nested = service_dir / "nested"
    nested.mkdir(parents=True)
    (root / "system.slice" / "memory.max").write_text(str(8 * GIB), encoding="utf-8")
    (service_dir / "memory.max").write_text(str(3 * GIB), encoding="utf-8")
    self_cgroup = tmp_path / "proc-self-cgroup"
    self_cgroup.write_text("0::/system.slice/foo.service/nested\n", encoding="utf-8")

    limit = memtier.read_cgroup_limit(root, self_cgroup)
    assert limit == 3 * GIB, "the tighter ancestor limit must win"


# --- read_board_revision ------------------------------------------------------

def test_read_board_revision(tmp_path):
    p = tmp_path / "cpuinfo"
    p.write_text("Hardware\t: BCM2835\nRevision\t: a02082\n", encoding="utf-8")
    assert memtier.read_board_revision(p) == "a02082"


def test_read_board_revision_absent_file_returns_empty_string(tmp_path):
    assert memtier.read_board_revision(tmp_path / "does-not-exist") == ""


# --- tier_for: exact boundaries from the REAL policies.yaml ------------------

def test_tier_for_boundaries_use_real_policies_yaml():
    t4_max = TIERS["tier-4g"]["max_bytes"]
    t8_min = TIERS["tier-8g"]["min_bytes"]
    t8_max = TIERS["tier-8g"]["max_bytes"]
    t16_min = TIERS["tier-16g"]["min_bytes"]
    assert t4_max == t8_min, "the repo's tiers must be contiguous for this test to mean anything"
    assert t8_max == t16_min

    assert memtier.tier_for(t4_max - 1, TIERS) == "tier-4g"     # just below
    assert memtier.tier_for(t4_max, TIERS) == "tier-8g"          # exactly at -> next tier (max exclusive)
    assert memtier.tier_for(t8_min, TIERS) == "tier-8g"          # min inclusive
    assert memtier.tier_for(t8_max - 1, TIERS) == "tier-8g"      # just below
    assert memtier.tier_for(t8_max, TIERS) == "tier-16g"         # exactly at -> next tier
    assert memtier.tier_for(t16_min, TIERS) == "tier-16g"        # min inclusive
    assert memtier.tier_for(t16_min + 10 * GIB, TIERS) == "tier-16g"  # unbounded top


# --- tier_for: malformed hardware.memory_tiers -------------------------------

def test_missing_memory_tiers_block_raises():
    with pytest.raises(memtier.MemoryTierError) as e:
        memtier.tier_for(1024, {})
    assert "hardware.memory_tiers" in str(e.value)


def test_tier_missing_min_bytes_raises():
    bad = {"a": {"max_bytes": 100}}
    with pytest.raises(memtier.MemoryTierError) as e:
        memtier.tier_for(10, bad)
    assert "hardware.memory_tiers" in str(e.value)


def test_overlapping_tiers_raise():
    bad = {
        "a": {"min_bytes": 0, "max_bytes": 100},
        "b": {"min_bytes": 50, "max_bytes": None},
    }
    with pytest.raises(memtier.MemoryTierError) as e:
        memtier.tier_for(10, bad)
    assert "hardware.memory_tiers" in str(e.value)


def test_gapped_tiers_raise_for_bytes_in_the_gap():
    bad = {
        "a": {"min_bytes": 0, "max_bytes": 100},
        "b": {"min_bytes": 200, "max_bytes": None},
    }
    with pytest.raises(memtier.MemoryTierError) as e:
        memtier.tier_for(150, bad)
    assert "hardware.memory_tiers" in str(e.value)


# --- posture_for --------------------------------------------------------------

def test_posture_for_returns_the_real_tier_8g_posture():
    posture = memtier.posture_for("tier-8g", POL_HARDWARE)
    assert posture["model_tag"] == "gemma4:e2b"
    assert posture["local_inference_supported"] is True
    assert posture["embedder_resident"] is True


def test_posture_for_unknown_tier_raises():
    with pytest.raises(memtier.MemoryTierError) as e:
        memtier.posture_for("tier-999g", POL_HARDWARE)
    assert "hardware.postures" in str(e.value)


# --- MemoryFacts round-trip ----------------------------------------------------

def test_memory_facts_round_trips_through_dict():
    facts = memtier.MemoryFacts(
        raw_bytes=1, cma_bytes=2, gpu_split_bytes=3, cgroup_limit_bytes=4,
        adjusted_bytes=5, board_revision="a02082", architecture="aarch64",
        detected_at=12345.0,
    )
    assert memtier.MemoryFacts.from_dict(facts.to_dict()) == facts


def test_memory_facts_round_trips_with_no_cgroup_limit():
    facts = memtier.MemoryFacts(
        raw_bytes=1, cma_bytes=0, gpu_split_bytes=0, cgroup_limit_bytes=None,
        adjusted_bytes=1, board_revision="", architecture="x86_64", detected_at=1.0,
    )
    assert memtier.MemoryFacts.from_dict(facts.to_dict()) == facts


# --- detect_tier convenience wrapper -------------------------------------------

def test_detect_tier_wraps_detect_and_tier_for(tmp_path, monkeypatch):
    monkeypatch.setattr(memtier.shutil, "which", lambda name: None)
    meminfo = _write_meminfo(tmp_path, 8 * 1024 * 1024)  # 8 GiB
    tier, facts = memtier.detect_tier(
        POL_HARDWARE,
        meminfo_path=meminfo,
        cgroup_root=tmp_path / "no-cgroup",
        cpuinfo_path=tmp_path / "no-cpuinfo",
        self_cgroup_path=tmp_path / "no-self-cgroup",
    )
    assert tier == "tier-8g"
    assert facts.raw_bytes == 8 * GIB


# --- CLI ------------------------------------------------------------------------

def test_cli_fails_cleanly_not_with_a_traceback_on_bad_policies_path(tmp_path, capsys):
    rc = memtier.main(["--policies", str(tmp_path / "does-not-exist.yaml")])
    assert rc == 1
    captured = capsys.readouterr()
    assert "memtier:" in captured.err


# --- I14: no numeric RAM literal lives in the detector -------------------------

def test_memtier_source_has_no_bare_ram_capacity_literal():
    """Tier boundaries live ONLY in policies.yaml. This scans the module
    source for a bare integer literal six digits or longer — long enough to
    catch any hardcoded byte count (KiB/MiB/GiB figures all run well past
    six digits, e.g. 6442450944) while explicitly allowing small constants
    that are unit conversions, not capacities: `1024` (kB->bytes, and twice
    for MB->bytes in the vcgencmd parser) and sub-second timeouts."""
    src = (ROOT / "librarybox" / "preflight" / "memtier.py").read_text(encoding="utf-8")
    long_literals = re.findall(r"(?<![\w.])\d{6,}(?![\w.])", src)
    assert long_literals == [], (
        f"memtier.py has a hardcoded numeric literal that looks like a RAM "
        f"figure: {long_literals} — tier boundaries must come from "
        "policies.yaml, not code"
    )
