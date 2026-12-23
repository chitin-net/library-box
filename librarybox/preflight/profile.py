"""Deployment profile: what preflight measured about THIS machine (I14).

The profile is the recorded answer to "what is this box?" — written once at
install, read by every capacity-dependent decision, and re-verified at service
start. It exists because hardware changes underneath deployments: this project
has already had a board swapped mid-life, and a profile that silently outlives
its board is the failure I14(b) is written against.

Deliberately NOT auto-corrected on drift. A board swap can invalidate other
recorded facts this module has no view into — MAC address, boot order, whether
an NVMe path exists at all — so the operator re-runs preflight and looks at
those too.

Stdlib only; this is read on the serving node before anything heavy loads.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

log = logging.getLogger("librarybox.preflight")

SCHEMA_VERSION = 1
PROFILE_ENV = "LIBRARYBOX_PROFILE"
SYSTEM_PROFILE_PATH = Path("/var/lib/librarybox/deployment-profile.json")


class ProfileError(RuntimeError):
    """Raised when the profile is missing, unreadable, or inconsistent."""


def default_profile_path() -> Path:
    """Env override, else the system path, else a repo-local dev file.

    Running as root means this is an install, so the system location is
    correct and gets created — the dev fallback must NOT win just because
    /var/lib/librarybox does not exist yet. That happened on the first real
    8 GB board: the profile went to the repo directory while the service unit
    (which sets LIBRARYBOX_PROFILE explicitly) looked in /var/lib and found
    nothing, which reads as "no profile recorded" after a successful record.
    """
    env = os.environ.get(PROFILE_ENV)
    if env:
        return Path(env)
    if SYSTEM_PROFILE_PATH.parent.is_dir():
        return SYSTEM_PROFILE_PATH
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return SYSTEM_PROFILE_PATH          # save_profile mkdir -p's the parent
    from librarybox.config import REPO_ROOT

    return REPO_ROOT / "deployment-profile.json"


@dataclass(frozen=True)
class DeploymentProfile:
    tier: str
    adjusted_bytes: int
    raw_bytes: int
    board_revision: str
    architecture: str
    detected_at: float
    schema_version: int = SCHEMA_VERSION
    # Free-form, for facts a later preflight learns to record. Kept so an old
    # profile never fails to load just because a newer field appeared.
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DeploymentProfile":
        known = set(cls.__dataclass_fields__)                    # noqa: SLF001
        missing = {"tier", "adjusted_bytes", "raw_bytes"} - set(d)
        if missing:
            raise ProfileError(
                f"deployment profile is missing {sorted(missing)}; re-run "
                "`python -m librarybox.preflight.record`"
            )
        extra = {k: v for k, v in d.items() if k not in known}
        base = {k: v for k, v in d.items() if k in known and k != "extra"}
        base.setdefault("board_revision", "")
        base.setdefault("architecture", "")
        base.setdefault("detected_at", 0.0)
        return cls(**base, extra={**(d.get("extra") or {}), **extra})

    def human(self) -> str:
        gib = self.adjusted_bytes / (1024 ** 3)
        return (f"{self.tier} ({gib:.2f} GiB usable, board {self.board_revision or '?'}, "
                f"{self.architecture or '?'})")


def save_profile(profile: DeploymentProfile, path: Optional[Path] = None) -> Path:
    p = Path(path) if path else default_profile_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(profile.to_dict(), indent=2, sort_keys=True) + "\n",
                 encoding="utf-8")
    return p


def load_profile(path: Optional[Path] = None) -> Optional[DeploymentProfile]:
    """None when no profile has been recorded yet — callers decide whether that
    is fatal. Malformed content IS fatal: silently treating a corrupt profile as
    'absent' would let a box fall back to a default posture, which is the
    assumption I14 forbids."""
    p = Path(path) if path else default_profile_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ProfileError(f"{p} is not valid JSON: {e}") from e
    return DeploymentProfile.from_dict(data)


def record(tier: str, facts, path: Optional[Path] = None) -> DeploymentProfile:
    """Build and persist a profile from a memtier.MemoryFacts."""
    profile = DeploymentProfile(
        tier=tier,
        adjusted_bytes=int(facts.adjusted_bytes),
        raw_bytes=int(facts.raw_bytes),
        board_revision=str(getattr(facts, "board_revision", "") or ""),
        architecture=str(getattr(facts, "architecture", "") or ""),
        detected_at=float(getattr(facts, "detected_at", 0.0) or time.time()),
    )
    save_profile(profile, path)
    return profile


# --- drift (I14b) -----------------------------------------------------------

@dataclass(frozen=True)
class DriftReport:
    ok: bool
    recorded_tier: str
    detected_tier: str
    recorded_revision: str
    detected_revision: str
    message: str

    def __bool__(self) -> bool:
        return self.ok


PREFLIGHT_CMD = "sudo python -m librarybox.preflight.record"


def check_drift(recorded: DeploymentProfile, detected_tier: str,
                detected_revision: str = "") -> DriftReport:
    """Compare what was recorded against what this machine is NOW.

    Board revision is compared as a secondary signal and reported even when the
    tier still matches — it is the cheapest evidence that the physical machine
    changed, and a same-tier swap is exactly the case a tier check alone misses.
    """
    tier_ok = recorded.tier == detected_tier
    rev_known = bool(recorded.board_revision and detected_revision)
    rev_ok = (not rev_known) or recorded.board_revision == detected_revision

    if tier_ok and rev_ok:
        return DriftReport(True, recorded.tier, detected_tier,
                           recorded.board_revision, detected_revision,
                           f"profile matches this machine ({recorded.tier})")

    lines = ["I14(b) DRIFT: the recorded deployment profile does not match this machine."]
    if not tier_ok:
        lines.append(f"  memory tier:     recorded {recorded.tier!r}, detected {detected_tier!r}")
    if not rev_ok:
        lines.append(f"  board revision:  recorded {recorded.board_revision!r}, "
                     f"detected {detected_revision!r}")
    lines += [
        "  Refusing to start rather than run a posture chosen for different hardware.",
        "  The profile is NOT auto-corrected: a board swap can also invalidate the",
        "  MAC, the boot order, and whether an NVMe path exists at all. Re-run:",
        f"    {PREFLIGHT_CMD}",
        "  then review the rest of the deployment before starting the service.",
    ]
    return DriftReport(False, recorded.tier, detected_tier,
                       recorded.board_revision, detected_revision, "\n".join(lines))


# --- posture lookup (the only way capacity reaches a decision) --------------

def resolve_posture(hardware_block: dict, tier: str) -> dict:
    from librarybox.preflight.memtier import posture_for

    return posture_for(tier, hardware_block or {})


def model_tag_for(posture: dict, tier: str) -> str:
    """The pinned tag for this tier, or a refusal.

    `null` in policies.yaml is deliberate for tiers nobody has measured: it
    forces the operator to choose and measure rather than inherit another
    tier's number, which is how the 4 GB board ended up nominally pinned to a
    model 1.6x larger than its entire RAM.
    """
    tag = (posture or {}).get("model_tag")
    if tag:
        return str(tag)
    raise ProfileError(
        f"hardware.postures.{tier}.model_tag is null in policies.yaml, so no "
        "local model is pinned for this tier. Choose one deliberately and "
        "measure it on this hardware — do not copy another tier's tag. If this "
        "box should not run local inference, point INFERENCE_ENDPOINT off-box "
        "or run it portal-only."
    )


DECISION_KEYS = (
    "embedder_resident", "qdrant_on_disk", "qdrant_quantization",
    "model_tag", "num_ctx", "ollama_keep_alive", "max_loaded_models",
    "local_inference_supported",
)


def log_decisions(tier: str, posture: dict, profile: Optional[DeploymentProfile] = None,
                  logger: Optional[logging.Logger] = None) -> None:
    """One INFO block at startup, so the journal explains the box's shape.

    An operator reading `journalctl -u librarybox-app` should be able to say
    why the box is configured the way it is without opening the profile.
    """
    lg = logger or log
    if profile is not None:
        lg.info("I14 memory tier: %s", profile.human())
    else:
        lg.info("I14 memory tier: %s", tier)
    for key in DECISION_KEYS:
        if key in (posture or {}):
            lg.info("I14   %-26s = %-12s (hardware.postures.%s.%s)",
                    key, str(posture[key]), tier, key)


# --- the gate every worker-building entrypoint runs -------------------------

NO_PROFILE_REFUSAL = (
    "Refusing to start: no deployment profile recorded (I14).\n"
    "  This box's usable memory has never been measured, so every "
    "capacity-dependent decision — embedder residency, Qdrant posture, model "
    "tag, num_ctx, keep_alive, resident model count — would fall back to a "
    "guess. That is the failure I14 exists to prevent.\n"
    "  Run preflight, then start the service:\n"
    "    {cmd}\n"
    "  Looked for the profile at: {path}"
)

UNMEASURABLE_REFUSAL = (
    "Refusing to start: no /proc/meminfo, so memory cannot be measured on this "
    "host (I14).\n"
    "  This is expected on a non-Linux development machine. Set "
    "LIBRARYBOX_ASSUME_TIER=<tier> to run anyway — it is ignored on any host "
    "that has /proc/meminfo, so it cannot mask a real deployment."
)


def gate_for_service(policies, logger: Optional[logging.Logger] = None):
    """Detect, compare with the recorded profile, refuse on drift, log the
    decisions. Raises SystemExit on any refusal.

    Shared by every entrypoint that builds a worker — `serve.py` and the
    standalone `librarybox.queue_worker`. A drain process running a posture
    chosen for different hardware is the same defect as a web process doing it.
    """
    import os
    from pathlib import Path as _Path

    from librarybox.preflight import memtier

    lg = logger or log
    hardware = getattr(policies, "hardware", None) or {}
    try:
        detected_tier, facts = memtier.detect_tier(hardware)
        detected_revision = facts.board_revision
    except (OSError, memtier.MemoryTierError) as e:
        if _Path("/proc/meminfo").exists():
            raise SystemExit(
                f"Refusing to start: could not measure memory on this host ({e}).\n"
                "  /proc/meminfo exists, so this is a real target and detection "
                "should work. Fix the cause rather than bypassing it."
            ) from e
        override = os.environ.get("LIBRARYBOX_ASSUME_TIER")
        if not override:
            raise SystemExit(UNMEASURABLE_REFUSAL) from e
        lg.error(
            "LIBRARYBOX_ASSUME_TIER=%s — memory was NOT measured on this host. "
            "Development only; this override is ignored on a real target.",
            override,
        )
        detected_tier, detected_revision = override, ""

    recorded = load_profile()
    if recorded is None:
        raise SystemExit(NO_PROFILE_REFUSAL.format(
            cmd=PREFLIGHT_CMD, path=default_profile_path()))

    report = check_drift(recorded, detected_tier, detected_revision)
    if not report:
        raise SystemExit(report.message)

    posture = resolve_posture(hardware, recorded.tier)
    log_decisions(recorded.tier, posture, recorded, logger=lg)
    return recorded, posture
