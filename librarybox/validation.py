"""I1 corpus-tag contract. A mismatch is a startup failure, not a warning.

The indexer writes a `domain` payload tag on every chunk. Those tags MUST
exactly equal the `corpus` values in policies.yaml. If a tag drifts, the
domain-filtered search returns empty, and because medical is ground-or-refuse
it will silently refuse every medical query.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Iterable

import re

from librarybox import CANONICAL_CORPUS_TAGS
from librarybox.media_config import load_media_config
from librarybox.serving import validate_serving
from policy import Policies

_WINDOW_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")
_UPLINK_POLICIES = frozenset({"on_demand", "windowed", "hybrid"})
_DISH_BACKENDS = frozenset({"starlink_local", "network_relay", "gpio_relay", "none"})


class TagContractError(RuntimeError):
    """Raised when policy tags, the frozen I1 list, or observed index tags diverge."""


class UplinkConfigError(RuntimeError):
    """Raised when the deployment uplink block is invalid."""


def policy_corpus_tags(policies: Policies) -> frozenset[str]:
    tags: set[str] = set()
    for subintents in policies._domains.values():
        for overrides in subintents.values():
            merged = {**policies._defaults, **(overrides or {})}
            tags.update(merged.get("corpus") or ())
    return frozenset(tags)


def load_observed_tags(path: Path) -> frozenset[str]:
    """Load tags from a fixture JSON file: ``{"tags": ["hesperian", ...]}``."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        raw = data.get("tags", [])
    elif isinstance(data, list):
        raw = data
    else:
        raise TagContractError(f"tag fixture {path} must be a list or {{tags: [...]}}")
    return frozenset(str(t) for t in raw)


def _fmt(tags: Iterable[str]) -> str:
    return ", ".join(sorted(tags)) if tags else "(none)"


def validate_tag_contract(
    policies: Policies,
    observed_tags: Iterable[str],
) -> None:
    """Fail loudly unless policy tags == I1 canonical == observed index tags."""
    policy_tags = policy_corpus_tags(policies)
    observed = frozenset(observed_tags)
    errors: list[str] = []

    if policy_tags != CANONICAL_CORPUS_TAGS:
        errors.append(
            "policies.yaml corpus values do not match the frozen I1 list. "
            f"only-in-policies=[{_fmt(policy_tags - CANONICAL_CORPUS_TAGS)}] "
            f"only-in-I1=[{_fmt(CANONICAL_CORPUS_TAGS - policy_tags)}]"
        )
    if observed != CANONICAL_CORPUS_TAGS:
        errors.append(
            "observed index/fixture domain tags do not match the frozen I1 list. "
            f"only-in-index=[{_fmt(observed - CANONICAL_CORPUS_TAGS)}] "
            f"only-in-I1=[{_fmt(CANONICAL_CORPUS_TAGS - observed)}]. "
            "A drift here makes ground-or-refuse domains silently refuse every query."
        )
    if errors:
        raise TagContractError(
            "I1 corpus-tag contract failed — refusing to start.\n  " + "\n  ".join(errors)
        )


def _hhmm_to_minutes(hh: int, mm: int) -> int:
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise UplinkConfigError(f"invalid time {hh:02d}:{mm:02d}")
    return hh * 60 + mm


def parse_window(spec: str) -> tuple[int, int]:
    m = _WINDOW_RE.match((spec or "").strip())
    if not m:
        raise UplinkConfigError(
            f"window {spec!r} must look like 'HH:MM-HH:MM' in 24h local time"
        )
    start = _hhmm_to_minutes(int(m.group(1)), int(m.group(2)))
    end = _hhmm_to_minutes(int(m.group(3)), int(m.group(4)))
    if end <= start:
        raise UplinkConfigError(f"window {spec!r} must end after it starts (same day)")
    return start, end


def validate_uplink(uplink: dict | None) -> None:
    """Reject overlapping or too-short windows; require a known policy/backend."""
    if not uplink:
        raise UplinkConfigError("policies.yaml is missing the required uplink block")
    policy = uplink.get("policy")
    if policy not in _UPLINK_POLICIES:
        raise UplinkConfigError(
            f"uplink.policy must be one of {sorted(_UPLINK_POLICIES)}, got {policy!r}"
        )
    backend = uplink.get("dish_backend", "none")
    if backend not in _DISH_BACKENDS:
        raise UplinkConfigError(
            f"uplink.dish_backend must be one of {sorted(_DISH_BACKENDS)}, got {backend!r}. "
            "gpio_relay is Pi-only; laptops should use starlink_local or network_relay."
        )
    try:
        wake = int(uplink.get("wake_timeout_s", 0))
    except (TypeError, ValueError) as e:
        raise UplinkConfigError("uplink.wake_timeout_s must be an integer") from e
    windows = list(uplink.get("windows") or [])
    if policy in ("windowed", "hybrid") and not windows:
        raise UplinkConfigError(f"uplink.policy={policy} requires at least one window")
    parsed: list[tuple[int, int, str]] = []
    min_minutes = (wake + 120 + 59) // 60  # wake + 2 minutes, rounded up
    for spec in windows:
        start, end = parse_window(spec)
        if (end - start) < min_minutes:
            raise UplinkConfigError(
                f"window {spec!r} is shorter than wake_timeout_s + 2 minutes "
                f"({wake}s + 120s)"
            )
        parsed.append((start, end, spec))
    parsed.sort()
    for i in range(1, len(parsed)):
        prev_end, this_start = parsed[i - 1][1], parsed[i][0]
        if this_start < prev_end:
            raise UplinkConfigError(
                f"overlapping windows {parsed[i - 1][2]!r} and {parsed[i][2]!r}"
            )


log = logging.getLogger("librarybox.validation")

REQUIRE_LIVE_TAGS_ENV = "LIBRARYBOX_REQUIRE_LIVE_TAGS"


def observed_tags_live(
    qdrant_path: Path | None = None,
    qdrant_url: str | None = None,
    collection: str = "librarybox",
) -> frozenset[str]:
    """Scan the actual Qdrant collection for its domain tags (I1)."""
    from librarybox.index.store import observed_domain_tags, open_client

    client = open_client(path=qdrant_path, url=None if qdrant_path else qdrant_url)
    try:
        names = {c.name for c in client.get_collections().collections}
        if collection not in names:
            raise TagContractError(
                f"I1: collection {collection!r} not found at "
                f"{qdrant_path or qdrant_url} — cannot validate the tag "
                "contract against a missing index; refusing to start."
            )
        return observed_domain_tags(client, collection)
    finally:
        client.close()


def validate_hardware(hardware: dict | None) -> None:
    """I14: the tier table must be well formed before anything reads it.

    Checked at startup rather than at first use, so a malformed table is an
    install-time error instead of a surprise the first time a box of an
    unusual size boots.
    """
    from librarybox.preflight.memtier import (
        MemoryTierError, _validated_tiers, posture_for,
    )

    block = hardware or {}
    tiers = block.get("memory_tiers") or {}
    if not tiers:
        raise TagContractError(
            "policies.yaml: hardware.memory_tiers is missing. I14 requires the "
            "tier boundaries to live in config — they are deliberately not "
            "compiled into the code."
        )
    try:
        parsed = _validated_tiers(tiers)
        for _min, _max, name in parsed:
            posture_for(name, block)
    except MemoryTierError as e:
        raise TagContractError(f"I14 hardware config invalid: {e}") from e


def validate_from_paths(
    policies_path: Path,
    fixture_path: Path,
    *,
    qdrant_path: Path | None = None,
    qdrant_url: str | None = None,
    collection: str = "librarybox",
) -> Policies:
    """Validate config + the I1 tag contract, preferring the LIVE collection.

    A local qdrant_path that exists is always scanned. A qdrant_url is scanned
    only when LIBRARYBOX_REQUIRE_LIVE_TAGS=1 (deployments set this; dev boxes
    without a running server keep booting against the fixture). Fixture-only
    validation is logged loudly — it proves policies.yaml agrees with itself,
    not that the index on disk does.
    """
    policies = Policies.load(str(policies_path))
    validate_uplink(policies.uplink)
    validate_serving(getattr(policies, "serving", None))
    # M5: an invalid media block fails startup like any other config error.
    # Library/station content checks happen in the media admin path, not here —
    # a missing media folder must never stop the box from ANSWERING (M1c).
    load_media_config(getattr(policies, "media", None))
    # I14: a malformed tier table must fail the box, not the first odd-sized host.
    validate_hardware(getattr(policies, "hardware", None))

    require_live = os.environ.get(REQUIRE_LIVE_TAGS_ENV) == "1"
    if qdrant_path is not None and Path(qdrant_path).exists():
        observed = observed_tags_live(qdrant_path=qdrant_path, collection=collection)
        log.info("I1 validated against live collection at %s", qdrant_path)
    elif require_live:
        if qdrant_path is not None:
            raise TagContractError(
                f"{REQUIRE_LIVE_TAGS_ENV}=1 but qdrant path {qdrant_path} does "
                "not exist — refusing to fall back to fixture tags."
            )
        observed = observed_tags_live(qdrant_url=qdrant_url, collection=collection)
        log.info("I1 validated against live collection at %s", qdrant_url)
    else:
        observed = load_observed_tags(fixture_path)
        log.warning(
            "I1 validated against FIXTURE tags (%s), not a live collection. "
            "Set LIBRARYBOX_QDRANT_PATH (or %s=1 for a server) so a drifted "
            "index cannot boot cleanly and silently refuse medical queries.",
            fixture_path, REQUIRE_LIVE_TAGS_ENV,
        )
    validate_tag_contract(policies, observed)
    return policies
