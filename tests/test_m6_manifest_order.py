"""M6 — manifest order is load-bearing.

The library scan's sort and the sequential station clock are coupled across two
modules that never import each other, which is exactly the kind of dependency a
later session destroys while making the scan faster. A comment at the sort site
would not survive that; this test is the enforcement, and HANDOFF.md §0 M6 is
the explanation of why it exists.

The failure this prevents is quiet: an audiobook or lecture series plays in the
wrong order, which presents as a content problem, so nobody looks at the
indexer.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox.media import AUDIO, DIRECT_PLAY, Manifest, MediaItem  # noqa: E402
from librarybox.media_index import scan_library  # noqa: E402
from librarybox.stations import (  # noqa: E402
    SEQUENTIAL, SHUFFLED, Station, now_playing, station_tracks,
)

# Enough chapters that a completion-order or filesystem-order scan cannot
# coincidentally match sorted order (2 files would match half the time).
CHAPTERS = [f"spoken/book/ch{i:02d}.mp3" for i in range(1, 13)]


def _probe_json(seconds: float = 60.0) -> dict:
    return {
        "format": {"format_name": "mp3", "duration": str(seconds),
                   "tags": {"title": "chapter"}},
        "streams": [{"codec_type": "audio", "codec_name": "mp3"}],
    }


def _library(tmp_path: Path) -> Path:
    """Create the files in REVERSE order, so creation/inode order is not sorted
    order and a scan that leaks either one is caught."""
    root = tmp_path / "media"
    (root / "spoken" / "book").mkdir(parents=True)
    for rel in reversed(CHAPTERS):
        (root / rel).write_bytes(b"\0" * 2048)
    return root


def test_scan_emits_sorted_order_regardless_of_creation_order(tmp_path):
    root = _library(tmp_path)
    manifest = scan_library(root, prober=lambda p: _probe_json(), extract_art=False)
    order = [i.rel_path for i in manifest.items]
    assert order == sorted(order), "M6: the manifest must be sorted by rel_path"
    assert order == CHAPTERS, "M6: sorted order is the chapter order"


def test_sequential_station_play_order_equals_manifest_order(tmp_path):
    """The coupling itself: station order IS manifest order IS sorted order."""
    root = _library(tmp_path)
    manifest = scan_library(root, prober=lambda p: _probe_json(), extract_art=False)
    station = Station(name="stories", folder="spoken/book", mode=SEQUENTIAL)
    played = [t.rel_path for t in station_tracks(station, manifest)]
    manifest_order = [i.rel_path for i in manifest.items]
    assert played == manifest_order == sorted(manifest_order)


def test_sequential_order_holds_across_a_cycle_wrap(tmp_path):
    """Walking the clock past cycle_length must resume at chapter 1, not
    wherever a re-sort happened to land."""
    root = _library(tmp_path)
    manifest = scan_library(root, prober=lambda p: _probe_json(60.0), extract_art=False)
    station = Station(name="stories", folder="spoken/book", mode=SEQUENTIAL,
                      cycle_epoch=0)
    # Sample the middle of each slot over two full cycles.
    heard = [now_playing(station, manifest, now=(i * 60.0) + 30.0)["track"]
             for i in range(len(CHAPTERS) * 2)]
    assert heard == CHAPTERS + CHAPTERS


def test_shuffled_station_is_explicitly_allowed_to_reorder():
    """M6 constrains the SEQUENTIAL path. A shuffled station may reorder — but
    only deterministically, so every listener still agrees."""
    items = [MediaItem(rel_path=p, kind=AUDIO, tier=DIRECT_PLAY, duration_s=60.0)
             for p in CHAPTERS]
    m1 = Manifest(items=list(items))
    m2 = Manifest(items=list(reversed(items)))
    st = Station(name="music", folder="spoken/book", mode=SHUFFLED)
    a = [t.rel_path for t in station_tracks(st, m1)]
    b = [t.rel_path for t in station_tracks(st, m2)]
    assert a == b, "shuffle must not depend on manifest order"
    assert sorted(a) == sorted(CHAPTERS), "same set, whatever the order"


def test_m6_is_written_down_in_handoff_section_zero():
    """The test enforces the coupling; §0 explains it. Losing either one
    leaves the next session guessing."""
    text = (ROOT / "docs" / "design" / "HANDOFF.md").read_text(encoding="utf-8")
    section_zero = text.split("## 1. Resolved decisions")[0]
    assert "**M6 — Manifest order is load-bearing.**" in section_zero
    assert "sequential" in section_zero.lower()
