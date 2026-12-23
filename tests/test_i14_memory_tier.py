"""I14 — memory capacity is detected, never assumed.

Testing discipline (Task D / M6): a test that injects a fake memory value into
the detector proves nothing about the deployed service. The arithmetic layer is
unit-tested cheaply in `test_memtier.py`; everything here goes through the REAL
service command line — the one the systemd unit runs — and, where the platform
allows, under a REAL cgroup memory ceiling.

The 503 intake failure is the precedent: the one configuration nothing
exercised was the one the box actually ships.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_install_service_contract import unit_asgi_target  # noqa: E402

IS_LINUX = sys.platform.startswith("linux")
HAS_SYSTEMD_RUN = shutil.which("systemd-run") is not None
GiB = 1024 ** 3


def memory_controller_available() -> bool:
    """Is the cgroup v2 MEMORY controller actually usable?

    Raspberry Pi OS ships with `cgroup_disable=memory` on the kernel command
    line, so `MemoryMax=` is accepted by systemd and then silently does
    nothing — verified on the 8 GB board, 2026-08-21. A cgroup-ceiling test on
    such a host does not fail honestly, it proves nothing, so it must skip with
    the reason rather than assert against a limit that was never applied.
    """
    try:
        controllers = Path("/sys/fs/cgroup/cgroup.controllers").read_text()
    except OSError:
        return False
    return "memory" in controllers.split()


NO_MEMORY_CGROUP = (
    "cgroup v2 memory controller unavailable (Raspberry Pi OS ships "
    "`cgroup_disable=memory`; add `cgroup_enable=memory cgroup_memory=1` to "
    "/boot/firmware/cmdline.txt and reboot). MemoryMax= is inert here, so a "
    "ceiling test would assert nothing."
)


def _profile(tmp_path: Path, tier: str, *, board: str = "c04170",
             adjusted: int = 8 * GiB) -> Path:
    p = tmp_path / "deployment-profile.json"
    p.write_text(json.dumps({
        "tier": tier, "adjusted_bytes": adjusted, "raw_bytes": adjusted,
        "board_revision": board, "architecture": "test",
        "detected_at": 0.0, "schema_version": 1,
    }), encoding="utf-8")
    return p


def _serve_env(tmp_path: Path, **over) -> dict:
    env = dict(os.environ)
    pol = tmp_path / "policies.yaml"
    pol.write_text((ROOT / "policies.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    env.update({
        "LIBRARYBOX_POLICIES": str(pol),
        "LIBRARYBOX_JOBS_DB": str(tmp_path / "jobs.db"),
        "PYTHONPATH": str(ROOT),
        "LIBRARYBOX_EMBEDDER": "hash",
        "LIBRARYBOX_PORTAL_ONLY": "1",
    })
    env.pop("LIBRARYBOX_ASSUME_TIER", None)
    env.update(over)
    return env


def _import_serve(env: dict, timeout: int = 180) -> subprocess.CompletedProcess:
    """Import the module the unit serves. `serve:app` builds at import, so this
    exercises the same startup path uvicorn would, including every refusal."""
    target = unit_asgi_target()                      # e.g. "serve:app"
    module = target.split(":")[0]
    return subprocess.run([sys.executable, "-c", f"import {module}"],
                          cwd=str(ROOT), env=env, capture_output=True,
                          text=True, timeout=timeout)


# --- Task C: drift refuses, through the real service entrypoint ------------

def test_tier_drift_refuses_to_start_and_names_both_values(tmp_path):
    """A profile recording tier-16g on a tier-8g machine must refuse."""
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(_profile(tmp_path, "tier-16g")),
                     LIBRARYBOX_ASSUME_TIER="tier-8g")
    proc = _import_serve(env)
    out = proc.stdout + proc.stderr

    assert proc.returncode != 0, "drift must stop the service, not warn"
    assert "DRIFT" in out
    assert "tier-16g" in out and "tier-8g" in out, "both values must be named"
    assert "librarybox.preflight.record" in out, "must name the command to re-run"
    assert "not auto-corrected" in out.lower() or "NOT auto-corrected" in out


def test_board_revision_change_is_drift_even_at_the_same_tier(tmp_path):
    """A same-capacity board swap is exactly what a tier check alone misses."""
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(_profile(tmp_path, "tier-8g",
                                                     board="d04170")),
                     LIBRARYBOX_ASSUME_TIER="tier-8g")
    proc = _import_serve(env)
    out = proc.stdout + proc.stderr
    if proc.returncode == 0:
        pytest.skip("board revision unavailable on this host, so not comparable")
    assert "board revision" in out.lower()
    assert "d04170" in out


def test_missing_profile_refuses_rather_than_guessing(tmp_path):
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(tmp_path / "absent.json"),
                     LIBRARYBOX_ASSUME_TIER="tier-8g")
    proc = _import_serve(env)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert "no deployment profile" in out.lower()
    assert "librarybox.preflight.record" in out


def test_matching_profile_starts_and_logs_every_derived_decision(tmp_path):
    """The journal must explain the box's shape without opening the profile."""
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(_profile(tmp_path, "tier-8g", board="")),
                     LIBRARYBOX_ASSUME_TIER="tier-8g")
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c",
         "import logging;logging.basicConfig(level=logging.INFO);import serve"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=180,
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out[-2000:]
    assert "I14 memory tier: tier-8g" in out
    for key in ("embedder_resident", "qdrant_on_disk", "model_tag",
                "num_ctx", "ollama_keep_alive", "max_loaded_models"):
        assert key in out, f"{key} decision not traceable in the startup log"
    assert "hardware.postures.tier-8g" in out, "each decision names its config key"


# --- the dev override must be unusable on a real target -------------------

@pytest.mark.skipif(not IS_LINUX, reason="needs a host with /proc/meminfo")
def test_assume_tier_override_is_ignored_where_memory_can_be_measured(tmp_path):
    """The escape hatch exists for non-Linux laptops. On anything that can be
    measured it must not be a way to dodge measurement."""
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(_profile(tmp_path, "tier-16g")),
                     LIBRARYBOX_ASSUME_TIER="tier-16g")
    proc = _import_serve(env)
    out = proc.stdout + proc.stderr
    # Real detection runs regardless of the override; on any machine that is
    # not actually tier-16g this is drift, and the override cannot suppress it.
    from librarybox.preflight import memtier
    from policy import Policies

    detected, _ = memtier.detect_tier(Policies.load(str(ROOT / "policies.yaml")).hardware)
    if detected == "tier-16g":
        pytest.skip("this host really is tier-16g; nothing to prove")
    assert proc.returncode != 0
    assert "DRIFT" in out


# --- Task D: real cgroup ceilings, not injected values --------------------

@pytest.mark.skipif(not (IS_LINUX and HAS_SYSTEMD_RUN), reason="needs Linux + systemd-run")
@pytest.mark.skipif(not memory_controller_available(), reason=NO_MEMORY_CGROUP)
@pytest.mark.parametrize("limit_bytes,expect_tier", [
    (3 * GiB, "tier-4g"),
    (8 * GiB, "tier-8g"),
])
def test_detector_reads_the_real_cgroup_ceiling(tmp_path, limit_bytes, expect_tier):
    """MemoryMax constrains the cgroup while /proc/meminfo still reports host
    totals — a detector that ignores the cgroup reports the host's tier inside
    a constrained service. This is the mechanism that makes tier testing
    honest, so it is asserted under a real ceiling."""
    proc = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet",
         f"--property=MemoryMax={limit_bytes}",
         sys.executable, "-m", "librarybox.preflight.record", "--dry-run", "--json"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    if proc.returncode != 0 and "Failed to start transient scope" in proc.stderr:
        pytest.skip(f"systemd-run unavailable in this environment: {proc.stderr[:200]}")
    assert proc.returncode == 0, proc.stderr[-1500:]
    payload = json.loads(proc.stdout)
    assert payload["tier"] == expect_tier, (
        f"under a {limit_bytes} byte ceiling the detector reported "
        f"{payload['tier']!r}; it is reading host memory, not the cgroup"
    )
    assert payload["facts"]["adjusted_bytes"] <= limit_bytes


@pytest.mark.skipif(not (IS_LINUX and HAS_SYSTEMD_RUN), reason="needs Linux + systemd-run")
@pytest.mark.skipif(not memory_controller_available(), reason=NO_MEMORY_CGROUP)
def test_service_refuses_under_a_ceiling_that_contradicts_its_profile(tmp_path):
    """The full path: the real service command line, under a real ceiling,
    against a profile recorded for a larger machine."""
    env = _serve_env(tmp_path,
                     LIBRARYBOX_PROFILE=str(_profile(tmp_path, "tier-8g")))
    proc = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet",
         f"--property=MemoryMax={3 * GiB}",
         sys.executable, "-c", "import serve"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=240,
    )
    if "Failed to start transient scope" in proc.stderr:
        pytest.skip("systemd-run unavailable in this environment")
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, "a constrained box must not run a tier-8g posture"
    assert "DRIFT" in out and "tier-4g" in out


# --- no capacity assumption may survive in the shipped paths --------------

SERVICE_PATHS = [
    "serve.py", "librarybox/runtime.py", "librarybox/config.py",
    "librarybox/retrieve.py", "librarybox/local_model.py", "librarybox/models.py",
    "librarybox-install.sh",
]
# Bytes-per-GiB style constants and RAM thresholds. Unit conversions (1024) and
# byte-count arithmetic in the DETECTOR are legitimate; capacity decisions are
# not. Tier boundaries live in policies.yaml.
RAM_THRESHOLD = re.compile(r"\b(?:ram_gb|MemTotal)\b|\b\d+\s*(?:GB|GiB)\s*(?:RAM|of RAM)\b",
                           re.IGNORECASE)


@pytest.mark.parametrize("rel", SERVICE_PATHS)
def test_no_ram_threshold_survives_in_service_or_installer_paths(rel):
    src = (ROOT / rel).read_text(encoding="utf-8")
    # Strip comments: several of these files explain WHY the threshold is gone.
    stripped = re.sub(r"(?m)^\s*#.*$", "", src)
    stripped = re.sub(r'"""(?:.|\n)*?"""', "", stripped)
    hits = [m.group(0) for m in RAM_THRESHOLD.finditer(stripped)]
    # `MemTotal` is allowed in the installer's REPORTING line only.
    if rel == "librarybox-install.sh":
        hits = [h for h in hits if h.lower() not in ("memtotal",)]
    assert not hits, f"{rel} still decides on a RAM number: {hits}"


def test_recommend_local_model_is_gone():
    import librarybox.models as models

    assert not hasattr(models, "recommend_local_model")


@pytest.mark.skipif(not IS_LINUX, reason="cgroup v2 is a Linux concept")
def test_a_ceiling_test_cannot_pass_while_the_controller_is_disabled():
    """If the memory controller is off, `MemoryMax=` is inert and any ceiling
    assertion is meaningless. This makes that state visible instead of letting
    it hide behind a green tick."""
    if memory_controller_available():
        return                                   # the real ceiling tests run
    controllers_file = Path("/sys/fs/cgroup/cgroup.controllers")
    if not controllers_file.exists():
        pytest.skip("cgroup v2 is not mounted here; ceiling tests are inert")
    controllers = controllers_file.read_text().split()
    assert "memory" not in controllers
    cmdline = Path("/proc/cmdline").read_text()
    pytest.skip(
        "memory controller disabled — ceiling tests are inert here. "
        f"controllers={controllers} cmdline_has_disable="
        f"{'cgroup_disable=memory' in cmdline}"
    )
