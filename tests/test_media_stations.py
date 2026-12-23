"""Task C: the station clock — a derived, passive-listening "radio" over
static files. Pure function of (now, station, manifest); no I/O, no
encoder, no background thread, no per-listener server state."""
from __future__ import annotations

import builtins
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from librarybox.media import AUDIO, CAVEATS, DIRECT_PLAY, REJECTED, VIDEO, Manifest, MediaItem  # noqa: E402
from librarybox.stations import (  # noqa: E402
    SEQUENTIAL, SHUFFLED, Station, StationError, cycle_length, load_stations,
    now_playing, station_summary, station_tracks,
)


def _item(rel_path, duration_s=60.0, kind=AUDIO, tier=DIRECT_PLAY):
    return MediaItem(rel_path=rel_path, kind=kind, tier=tier, duration_s=duration_s)


def _manifest(items):
    return Manifest(items=list(items))


def _seq_tracks(n=5, folder="radio", duration=60.0):
    return [_item(f"{folder}/t{i:02d}.mp3", duration_s=duration) for i in range(n)]


# --- eligibility / filtering -------------------------------------------------

def test_station_tracks_excludes_rejected_video_and_zero_duration():
    items = [
        _item("radio/a.mp3", duration_s=30.0, tier=DIRECT_PLAY),
        _item("radio/b.mp3", duration_s=30.0, tier=CAVEATS),
        _item("radio/c.mp3", duration_s=30.0, tier=REJECTED),
        _item("radio/d.mp4", duration_s=30.0, kind=VIDEO, tier=DIRECT_PLAY),
        _item("radio/e.mp3", duration_s=0.0, tier=DIRECT_PLAY),
        _item("other/f.mp3", duration_s=30.0, tier=DIRECT_PLAY),
    ]
    manifest = _manifest(items)
    station = Station(name="Eligibility", folder="radio", mode=SEQUENTIAL)
    tracks = station_tracks(station, manifest)
    paths = {t.rel_path for t in tracks}
    assert paths == {"radio/a.mp3", "radio/b.mp3"}


def test_empty_station_raises_and_summary_does_not():
    manifest = _manifest([_item("other/f.mp3")])
    station = Station(name="Empty", folder="radio", mode=SEQUENTIAL)
    with pytest.raises(StationError):
        now_playing(station, manifest, now=0.0)
    summary = station_summary(station, manifest)
    assert summary == {
        "name": "Empty", "folder": "radio", "mode": SEQUENTIAL,
        "track_count": 0, "cycle_length_s": 0.0,
    }


# --- the clock itself ---------------------------------------------------------

def test_two_listeners_seconds_apart_land_in_same_track_close_offsets():
    tracks = _seq_tracks(n=5, duration=60.0)
    manifest = _manifest(tracks)
    station = Station(name="Sync", folder="radio", mode=SEQUENTIAL, cycle_epoch=1000)

    t = 1000 + 125.0  # 2 full tracks (120s) + 5s into track 2
    p1 = now_playing(station, manifest, now=t)
    p2 = now_playing(station, manifest, now=t + 0.9)

    assert p1["track"] == p2["track"] == "radio/t02.mp3"
    assert p2["offset_s"] - p1["offset_s"] == pytest.approx(0.9, abs=0.05)


def test_pause_and_resync_lands_at_correct_live_position():
    tracks = _seq_tracks(n=5, duration=60.0)
    manifest = _manifest(tracks)
    station = Station(name="Resync", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)

    t0 = 50.0
    t1 = t0 + 600.0  # ten minutes later

    length = cycle_length(tracks)
    expected_position = (t1 - station.cycle_epoch) % length
    elapsed = 0.0
    expected_track = tracks[0]
    expected_offset = 0.0
    for tr in tracks:
        if expected_position < elapsed + tr.duration_s:
            expected_track = tr
            expected_offset = expected_position - elapsed
            break
        elapsed += tr.duration_s

    payload_before = now_playing(station, manifest, now=t0)
    payload_after = now_playing(station, manifest, now=t1)

    assert payload_before["track"] == "radio/t00.mp3"
    assert payload_after["track"] == expected_track.rel_path
    assert payload_after["offset_s"] == pytest.approx(expected_offset, abs=0.1)


def test_cycle_wraps_at_boundary():
    tracks = _seq_tracks(n=3, duration=100.0)
    manifest = _manifest(tracks)
    station = Station(name="Wrap", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)
    length = cycle_length(tracks)

    at_boundary = now_playing(station, manifest, now=length)
    assert at_boundary["track"] == "radio/t00.mp3"
    assert at_boundary["offset_s"] == 0.0

    just_before = now_playing(station, manifest, now=length - 0.5)
    assert just_before["track"] == "radio/t02.mp3"
    assert just_before["offset_s"] < tracks[2].duration_s
    assert just_before["offset_s"] > tracks[2].duration_s - 1.0


def test_single_track_station_wraps_within_itself():
    tracks = [_item("radio/solo.mp3", duration_s=45.0)]
    manifest = _manifest(tracks)
    station = Station(name="Solo", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)

    early = now_playing(station, manifest, now=10.0)
    wrapped = now_playing(station, manifest, now=45.0 + 10.0)
    assert early["track"] == wrapped["track"] == "radio/solo.mp3"
    assert early["offset_s"] == pytest.approx(wrapped["offset_s"], abs=1e-6)
    assert early["next"] == "radio/solo.mp3"


def test_next_field_present_and_wraps_to_first():
    tracks = _seq_tracks(n=3, duration=60.0)
    manifest = _manifest(tracks)
    station = Station(name="NextField", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)

    last_track_time = 120.0 + 10.0  # inside t02
    payload = now_playing(station, manifest, now=last_track_time)
    assert payload["track"] == "radio/t02.mp3"
    assert payload["next"] == "radio/t00.mp3"


def test_now_playing_payload_shape():
    tracks = _seq_tracks(n=2, duration=30.0)
    manifest = _manifest(tracks)
    station = Station(name="Shape", folder="radio", mode=SEQUENTIAL, cycle_epoch=5)
    payload = now_playing(station, manifest, now=10.0)
    assert set(payload.keys()) == {
        "station", "track", "offset_s", "next", "cycle_epoch", "cycle_length_s",
    }
    assert payload["station"] == "Shape"
    assert payload["cycle_epoch"] == 5
    assert payload["cycle_length_s"] == 60.0
    assert payload["offset_s"] >= 0.0


# --- ordering modes -----------------------------------------------------------

def test_sequential_preserves_manifest_order_across_a_wrap():
    tracks = _seq_tracks(n=4, duration=50.0)
    manifest = _manifest(tracks)
    station = Station(name="SeqOrder", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)
    length = cycle_length(tracks)
    expected_order = [t.rel_path for t in tracks]

    seen = []
    for cycle in range(2):
        for idx in range(len(tracks)):
            t = cycle * length + idx * 50.0 + 1.0
            payload = now_playing(station, manifest, now=t)
            seen.append(payload["track"])

    assert seen == expected_order * 2


def test_shuffled_is_deterministic_and_differs_by_station_name():
    tracks = _seq_tracks(n=12, duration=60.0, folder="radio")
    manifest = _manifest(tracks)

    station_a1 = Station(name="Overnight", folder="radio", mode=SHUFFLED)
    station_a2 = Station(name="Overnight", folder="radio", mode=SHUFFLED)
    order_a1 = [t.rel_path for t in station_tracks(station_a1, manifest)]
    order_a2 = [t.rel_path for t in station_tracks(station_a2, manifest)]
    assert order_a1 == order_a2  # same name => identical order, independently constructed

    station_b = Station(name="Daytime", folder="radio", mode=SHUFFLED)
    order_b = [t.rel_path for t in station_tracks(station_b, manifest)]
    assert set(order_b) == set(order_a1)
    assert order_b != order_a1  # different name => (almost certainly) different order


def test_shuffled_order_independent_of_manifest_order():
    forward = _seq_tracks(n=12, duration=60.0, folder="radio")
    backward = list(reversed(forward))

    manifest_forward = _manifest(forward)
    manifest_backward = _manifest(backward)

    station = Station(name="StableShuffle", folder="radio", mode=SHUFFLED)
    order_forward = [t.rel_path for t in station_tracks(station, manifest_forward)]
    order_backward = [t.rel_path for t in station_tracks(station, manifest_backward)]

    assert order_forward == order_backward


# --- no I/O guarantee ----------------------------------------------------------

def test_now_playing_does_no_filesystem_io(monkeypatch):
    tracks = _seq_tracks(n=3, duration=60.0)
    manifest = _manifest(tracks)
    station = Station(name="NoIO", folder="radio", mode=SEQUENTIAL, cycle_epoch=0)

    def _boom(*args, **kwargs):
        raise AssertionError("now_playing must not touch the filesystem")

    monkeypatch.setattr(builtins, "open", _boom)
    payload = now_playing(station, manifest, now=10.0)
    assert payload["track"] == "radio/t00.mp3"

    summary = station_summary(station, manifest)
    assert summary["track_count"] == 3


# --- load_stations validation ---------------------------------------------------

def test_load_stations_builds_from_config():
    config = [
        {"name": "Overnight", "folder": "radio/overnight", "mode": "shuffled", "cycle_epoch": 1700000000},
        {"name": "Lectures", "folder": "radio/lectures", "mode": "sequential"},
    ]
    stations = load_stations(config)
    assert len(stations) == 2
    assert stations[0] == Station(name="Overnight", folder="radio/overnight", mode="shuffled", cycle_epoch=1700000000)
    assert stations[1] == Station(name="Lectures", folder="radio/lectures", mode="sequential", cycle_epoch=0)


def test_load_stations_empty_block_returns_empty_list():
    assert load_stations([]) == []
    assert load_stations(None) == []


def test_load_stations_unknown_mode_raises():
    with pytest.raises(StationError):
        load_stations([{"name": "Bad", "folder": "radio", "mode": "random"}])


def test_load_stations_missing_name_or_folder_raises():
    with pytest.raises(StationError):
        load_stations([{"folder": "radio"}])
    with pytest.raises(StationError):
        load_stations([{"name": "NoFolder"}])
