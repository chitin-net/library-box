"""The station clock: passive-listening "radio" derived from static files.

There is no encoder, no Icecast/Liquidsoap, no background thread, and no
per-listener server state. A station is just an ordered track list with a
fixed epoch; "now playing" is a pure function of (now, station, manifest).
Every listener computes the same position independently by evaluating
`(now - cycle_epoch) % cycle_length_s` and walking the duration table — that
is the entire mechanism. A client fetches this once on tune-in, seeks with a
byte-range request into the underlying file, and self-advances on `ended`
using the `next` field; re-fetching is only ever a resync, never required.

Nothing here does I/O: it only reads the already-loaded Manifest object.
"""
from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass
from typing import Optional

from librarybox.media import AUDIO, CAVEATS, DIRECT_PLAY, Manifest, MediaItem

SHUFFLED = "shuffled"
SEQUENTIAL = "sequential"
MODES = frozenset({SHUFFLED, SEQUENTIAL})

_ELIGIBLE_TIERS = (DIRECT_PLAY, CAVEATS)


class StationError(Exception):
    """Raised for an unusable station definition or an empty station."""


@dataclass(frozen=True)
class Station:
    name: str
    folder: str
    mode: str = SHUFFLED
    cycle_epoch: int = 0


def _seed_for(name: str) -> int:
    """A stable, process-independent seed derived only from the station
    name. Must not depend on hash randomization, wall clock, or manifest
    order, so that every listener (and every process) computes the exact
    same shuffle order."""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()
    return int(digest, 16)


def station_tracks(station: Station, manifest: Manifest) -> list:
    """Ordered list of eligible MediaItems for `station`.

    Eligible = audio, tier in {direct_play, caveats} (never rejected — M4),
    and duration_s > 0 (a zero-duration track would make the clock divide
    by zero / stall).
    """
    items = [
        i for i in manifest.by_folder(station.folder)
        if i.kind == AUDIO and i.tier in _ELIGIBLE_TIERS and i.duration_s > 0
    ]

    if station.mode == SEQUENTIAL:
        return items

    if station.mode == SHUFFLED:
        # Sort by rel_path first so the input to the shuffle is itself
        # independent of manifest/scan order, then shuffle deterministically
        # off a per-station-name seed.
        ordered = sorted(items, key=lambda i: i.rel_path)
        rng = random.Random(_seed_for(station.name))
        rng.shuffle(ordered)
        return ordered

    raise StationError(f"station {station.name!r}: unknown mode {station.mode!r}")


def cycle_length(tracks: list) -> float:
    return float(sum(t.duration_s for t in tracks))


def now_playing(station: Station, manifest: Manifest, *, now: Optional[float] = None) -> dict:
    """The tune-in payload for `station`. Pure function of (now, station,
    manifest) — no filesystem or network access."""
    if now is None:
        now = time.time()

    tracks = station_tracks(station, manifest)
    if not tracks:
        raise StationError(f"station {station.name!r} has no eligible tracks")

    length = cycle_length(tracks)
    if length <= 0:
        raise StationError(f"station {station.name!r} has zero cycle length")

    position = (now - station.cycle_epoch) % length

    elapsed = 0.0
    current_idx = len(tracks) - 1
    offset = 0.0
    for idx, track in enumerate(tracks):
        if position < elapsed + track.duration_s:
            current_idx = idx
            offset = position - elapsed
            break
        elapsed += track.duration_s
    else:
        # Floating point can land position exactly at (or fractionally
        # past) the end of the last track; treat that as the very start of
        # the last track's tail rather than overflowing the index.
        current_idx = len(tracks) - 1
        offset = max(0.0, position - elapsed)

    current = tracks[current_idx]
    next_track = tracks[(current_idx + 1) % len(tracks)]

    offset = round(offset, 1)
    if offset < 0.0:
        offset = 0.0
    if offset >= current.duration_s:
        offset = max(0.0, round(current.duration_s - 0.1, 1))

    return {
        "station": station.name,
        "track": current.rel_path,
        "offset_s": offset,
        "next": next_track.rel_path,
        "cycle_epoch": station.cycle_epoch,
        "cycle_length_s": length,
    }


def load_stations(config_block) -> list:
    """Build Station objects from the `media.stations` config list. Each
    entry is a dict with `name`, `folder`, optional `mode` (default
    "shuffled"), and optional `cycle_epoch` (default 0 — a FIXED epoch is
    what makes every listener agree; it must never default to "now")."""
    if not config_block:
        return []

    stations = []
    for entry in config_block:
        name = (entry or {}).get("name")
        folder = (entry or {}).get("folder")
        if not name:
            raise StationError("station config entry missing 'name'")
        if not folder:
            raise StationError(f"station {name!r} missing 'folder'")
        mode = entry.get("mode", SHUFFLED)
        if mode not in MODES:
            raise StationError(f"station {name!r}: unknown mode {mode!r}")
        cycle_epoch = int(entry.get("cycle_epoch", 0) or 0)
        stations.append(Station(name=name, folder=folder, mode=mode, cycle_epoch=cycle_epoch))
    return stations


def station_summary(station: Station, manifest: Manifest) -> dict:
    """Admin/UI listing payload. Must not raise on an empty station."""
    tracks = station_tracks(station, manifest)
    return {
        "name": station.name,
        "folder": station.folder,
        "mode": station.mode,
        "track_count": len(tracks),
        "cycle_length_s": cycle_length(tracks),
    }
