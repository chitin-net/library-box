"""`python -m librarybox.preflight.record` — measure this box, write the profile.

This is the install-time half of I14. It detects usable memory, resolves the
tier against `hardware.memory_tiers` in policies.yaml, writes the deployment
profile, and can emit the resulting posture as shell assignments so the
installer configures the box from the same source the service will read.

    python -m librarybox.preflight.record                # detect + record
    python -m librarybox.preflight.record --dry-run      # detect, write nothing
    python -m librarybox.preflight.record --shell        # eval-able assignments
    python -m librarybox.preflight.record --json

Exit codes: 0 ok, 2 detection/config error, 3 the tier has no pinned model and
one was requested (`--require-model`).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from librarybox.preflight import memtier, profile as prof

log = logging.getLogger("librarybox.preflight")


def _shell_quote(value) -> str:
    s = "" if value is None else str(value)
    return "'" + s.replace("'", "'\\''") + "'"


def _emit_shell(tier: str, facts, posture: dict, profile_path: Path) -> str:
    """Assignments the installer evals. Keys are prefixed so they cannot
    collide with the script's own variables."""
    tag = posture.get("model_tag")
    pairs = {
        "MEM_TIER": tier,
        "MEM_ADJUSTED_BYTES": facts.adjusted_bytes,
        "MEM_RAW_BYTES": facts.raw_bytes,
        "MEM_BOARD_REVISION": facts.board_revision,
        "MEM_PROFILE_PATH": str(profile_path),
        "MEM_MODEL_TAG": "" if not tag else tag,
        "MEM_NUM_CTX": posture.get("num_ctx", ""),
        "MEM_KEEP_ALIVE": posture.get("ollama_keep_alive", ""),
        "MEM_MAX_LOADED_MODELS": posture.get("max_loaded_models", ""),
        "MEM_EMBEDDER_RESIDENT": "1" if posture.get("embedder_resident") else "0",
        "MEM_QDRANT_ON_DISK": "1" if posture.get("qdrant_on_disk") else "0",
        "MEM_QDRANT_QUANTIZATION": posture.get("qdrant_quantization", ""),
        "MEM_LOCAL_INFERENCE": "1" if posture.get("local_inference_supported") else "0",
    }
    return "\n".join(f"{k}={_shell_quote(v)}" for k, v in pairs.items())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--policies", type=Path, default=None)
    ap.add_argument("--profile", type=Path, default=None,
                    help="where to write the deployment profile")
    ap.add_argument("--dry-run", action="store_true", help="detect but do not write")
    ap.add_argument("--shell", action="store_true", help="emit shell assignments")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--require-model", action="store_true",
                    help="exit 3 if this tier has no pinned model_tag")
    args = ap.parse_args(argv)

    if not (args.shell or args.json):
        logging.basicConfig(level=logging.INFO, format="%(message)s")

    from librarybox.config import DEFAULT_POLICIES
    from policy import Policies

    policies_path = args.policies or DEFAULT_POLICIES
    try:
        policies = Policies.load(str(policies_path))
        hardware = getattr(policies, "hardware", None) or {}
        tier, facts = memtier.detect_tier(hardware)
        posture = memtier.posture_for(tier, hardware)
    except (memtier.MemoryTierError, OSError, KeyError) as e:
        print(f"I14 preflight failed: {e}", file=sys.stderr)
        return 2

    profile_path = args.profile or prof.default_profile_path()
    if args.dry_run:
        recorded = prof.DeploymentProfile(
            tier=tier, adjusted_bytes=facts.adjusted_bytes,
            raw_bytes=facts.raw_bytes, board_revision=facts.board_revision,
            architecture=facts.architecture, detected_at=facts.detected_at,
        )
    else:
        recorded = prof.record(tier, facts, profile_path)

    if args.require_model and not posture.get("model_tag"):
        print(
            f"I14: hardware.postures.{tier}.model_tag is null in "
            f"{policies_path}. This tier has no measured local model. Choose "
            "one deliberately and measure it on this hardware, or point "
            "INFERENCE_ENDPOINT off-box.", file=sys.stderr,
        )
        return 3

    if args.shell:
        print(_emit_shell(tier, facts, posture, profile_path))
        return 0
    if args.json:
        print(json.dumps({
            "tier": tier,
            "facts": facts.to_dict(),
            "posture": posture,
            "profile_path": str(profile_path),
            "recorded": not args.dry_run,
        }, indent=2, sort_keys=True))
        return 0

    prof.log_decisions(tier, posture, recorded)
    if args.dry_run:
        log.info("I14 dry run — profile NOT written (%s)", profile_path)
    else:
        log.info("I14 profile written: %s", profile_path)
        if profile_path != prof.SYSTEM_PROFILE_PATH:
            log.warning(
                "I14: that is NOT the system location (%s). The service unit "
                "sets LIBRARYBOX_PROFILE to the system path, so it will not "
                "find this one. Re-run as root on a real deployment.",
                prof.SYSTEM_PROFILE_PATH,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
