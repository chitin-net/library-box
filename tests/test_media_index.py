"""Task A: library indexer and compatibility classifier (M3, M4)."""
from __future__ import annotations

import shutil
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from librarybox import media  # noqa: E402
from librarybox.media_index import (  # noqa: E402
    ProbeError, classify, extract_thumb, mp4_faststart, probe_file, rescan,
    scan_library, srt_to_vtt,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


# --- canned ffprobe-shaped JSON fixtures -------------------------------------

def _disp(**over):
    d = {
        "default": 0, "dub": 0, "original": 0, "comment": 0, "lyrics": 0,
        "karaoke": 0, "forced": 0, "hearing_impaired": 0, "visual_impaired": 0,
        "clean_effects": 0, "attached_pic": 0, "timed_thumbnails": 0,
    }
    d.update(over)
    return d


def _video_stream(codec="h264", profile="Main", level=30, **over):
    d = {
        "codec_type": "video", "codec_name": codec, "profile": profile,
        "level": level, "disposition": _disp(),
    }
    d.update(over)
    return d


def _audio_stream(codec="aac", **over):
    d = {"codec_type": "audio", "codec_name": codec, "disposition": _disp()}
    d.update(over)
    return d


def _probe(format_name, duration="10.0", streams=(), tags=None):
    return {
        "format": {"format_name": format_name, "duration": duration, "tags": tags or {}},
        "streams": list(streams),
    }


CLEAN_MP4 = _probe(
    "mov,mp4,m4a,3gp,3g2,mj2", "12.5",
    [_video_stream("h264", "Main", 30), _audio_stream("aac")],
    tags={"title": "Clean Video"},
)

MKV_FILE = _probe(
    "matroska,webm", "12.5",
    [_video_stream("h264", "Main", 30), _audio_stream("aac")],
)

NONFASTSTART_MP4 = CLEAN_MP4  # faststart controlled separately via kwarg

OPUS_FILE = _probe("ogg", "5.0", [_audio_stream("opus")])

MP3_FILE = _probe("mp3", "5.0", [_audio_stream("mp3")], tags={"artist": "Someone"})

HEVC_MP4 = _probe("mov,mp4,m4a,3gp,3g2,mj2", "9.0",
                   [_video_stream("hevc", "Main", 30), _audio_stream("aac")])

AV1_MP4 = _probe("mov,mp4,m4a,3gp,3g2,mj2", "9.0",
                  [_video_stream("av1", "Main", 30), _audio_stream("aac")])

VP9_WEBM = _probe("matroska,webm", "9.0",
                   [_video_stream("vp9", "Main", 30), _audio_stream("opus")])

HIGH_PROFILE_MP4 = _probe(
    "mov,mp4,m4a,3gp,3g2,mj2", "9.0",
    [_video_stream("h264", "High", 30), _audio_stream("aac")],
)

LEVEL42_MP4 = _probe(
    "mov,mp4,m4a,3gp,3g2,mj2", "9.0",
    [_video_stream("h264", "Main", 42), _audio_stream("aac")],
)

MP3_WITH_ART = _probe(
    "mp3", "180.0",
    [
        _audio_stream("mp3"),
        _video_stream("mjpeg", "", 0, disposition=_disp(attached_pic=1)),
    ],
    tags={"title": "Song With Art"},
)


# --- classify() unit tests ----------------------------------------------------

def test_mkv_rejected_regardless_of_codec():
    tier, kind, reasons, fields = classify(MKV_FILE, rel_path="a.mkv", faststart=None)
    assert tier == media.REJECTED
    assert any("container" in r for r in reasons)


def test_nonfaststart_mp4_is_caveats():
    tier, kind, reasons, fields = classify(NONFASTSTART_MP4, rel_path="a.mp4", faststart=False)
    assert tier == media.CAVEATS
    assert any("faststart" in r for r in reasons)


def test_opus_is_caveats():
    tier, kind, reasons, fields = classify(OPUS_FILE, rel_path="a.opus", faststart=None)
    assert tier == media.CAVEATS
    assert kind == media.AUDIO


def test_clean_h264_main_aac_faststart_mp4_is_direct_play():
    tier, kind, reasons, fields = classify(CLEAN_MP4, rel_path="a.mp4", faststart=True)
    assert tier == media.DIRECT_PLAY
    assert kind == media.VIDEO
    assert reasons == []
    assert fields["title"] == "Clean Video"


def test_mp3_is_direct_play():
    tier, kind, reasons, fields = classify(MP3_FILE, rel_path="song.mp3", faststart=None)
    assert tier == media.DIRECT_PLAY
    assert kind == media.AUDIO
    assert fields["artist"] == "Someone"


def test_hevc_rejected():
    tier, kind, reasons, fields = classify(HEVC_MP4, rel_path="a.mp4", faststart=True)
    assert tier == media.REJECTED


def test_av1_rejected():
    tier, kind, reasons, fields = classify(AV1_MP4, rel_path="a.mp4", faststart=True)
    assert tier == media.REJECTED


def test_vp9_rejected():
    tier, kind, reasons, fields = classify(VP9_WEBM, rel_path="a.webm", faststart=None)
    assert tier == media.REJECTED


def test_h264_high_profile_is_caveats():
    tier, kind, reasons, fields = classify(HIGH_PROFILE_MP4, rel_path="a.mp4", faststart=True)
    assert tier == media.CAVEATS
    assert any("high profile" in r.lower() for r in reasons)


def test_level_42_is_caveats():
    tier, kind, reasons, fields = classify(LEVEL42_MP4, rel_path="a.mp4", faststart=True)
    assert tier == media.CAVEATS
    assert any("4.2" in r and "4.0" in r for r in reasons)


def test_mp3_with_attached_pic_is_audio_not_video():
    tier, kind, reasons, fields = classify(MP3_WITH_ART, rel_path="song.mp3", faststart=None)
    assert kind == media.AUDIO
    assert tier == media.DIRECT_PLAY


def test_probe_none_is_rejected_without_crashing():
    tier, kind, reasons, fields = classify(None, rel_path="broken.mp4", faststart=None)
    assert tier == media.REJECTED


# --- remediation coverage -----------------------------------------------------

ALL_FIXTURES = [MKV_FILE, OPUS_FILE, HEVC_MP4, AV1_MP4, VP9_WEBM,
                HIGH_PROFILE_MP4, LEVEL42_MP4]


def test_every_non_direct_play_item_has_remediation():
    library = {
        "mkv.mkv": (MKV_FILE, None), "opus.opus": (OPUS_FILE, None),
        "hevc.mp4": (HEVC_MP4, True), "high.mp4": (HIGH_PROFILE_MP4, True),
        "lvl42.mp4": (LEVEL42_MP4, True), "nofast.mp4": (CLEAN_MP4, False),
    }
    for rel_path, (probe_json, faststart) in library.items():
        tier, kind, reasons, fields = classify(probe_json, rel_path=rel_path, faststart=faststart)
        remediation = media.remediation_for(rel_path, kind)
        assert tier != media.DIRECT_PLAY
        assert "ffmpeg -i" in remediation


# --- scan_library / rescan idempotence and determinism -----------------------

class FakeProber:
    def __init__(self, mapping):
        self.mapping = mapping
        self.calls = []

    def __call__(self, path):
        name = Path(path).name
        self.calls.append(name)
        if name not in self.mapping:
            raise ProbeError(f"no fixture for {name}")
        return self.mapping[name]


def _write(p: Path, data: bytes = b"x" * 100):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def test_scan_library_classifies_and_remediation(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / "clean.mp4")
    _write(lib / "bad.mkv")
    _write(lib / "song.mp3")

    prober = FakeProber({
        "clean.mp4": CLEAN_MP4, "bad.mkv": MKV_FILE, "song.mp3": MP3_FILE,
    })
    manifest = scan_library(lib, prober=prober, extract_art=False)

    by_path = {i.rel_path: i for i in manifest.items}
    assert by_path["bad.mkv"].tier == media.REJECTED
    assert by_path["bad.mkv"].remediation and "ffmpeg -i" in by_path["bad.mkv"].remediation
    assert by_path["song.mp3"].tier == media.DIRECT_PLAY
    assert by_path["song.mp3"].remediation == ""
    # clean.mp4 faststart is real (pure-python atom scan) since we wrote junk
    # bytes, not a real mp4, so faststart is None -> caveats.
    assert by_path["clean.mp4"].tier in (media.DIRECT_PLAY, media.CAVEATS)


def test_zero_byte_file_rejected_without_crashing(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / "empty.mp3", b"")
    prober = FakeProber({})
    manifest = scan_library(lib, prober=prober, extract_art=False)
    assert manifest.items[0].tier == media.REJECTED
    assert prober.calls == []  # never probed a zero-byte file


def test_probe_error_rejected_without_crashing(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / "corrupt.mp4")
    prober = FakeProber({})  # raises ProbeError for unknown files
    manifest = scan_library(lib, prober=prober, extract_art=False)
    assert manifest.items[0].tier == media.REJECTED
    assert manifest.items[0].remediation


def test_idempotence_reuses_unchanged_items(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / "a.mp3")
    _write(lib / "b.mp3")
    prober = FakeProber({"a.mp3": MP3_FILE, "b.mp3": MP3_FILE})

    first = scan_library(lib, prober=prober, extract_art=False)
    assert sorted(prober.calls) == ["a.mp3", "b.mp3"]

    prober.calls.clear()
    second = scan_library(lib, prober=prober, previous=first, extract_art=False)
    assert prober.calls == []  # nothing re-probed, everything unchanged

    # touch exactly one file
    import os
    import time as _time
    p = lib / "a.mp3"
    p.write_bytes(b"y" * 250)
    os.utime(p, (_time.time() + 5, _time.time() + 5))

    prober.calls.clear()
    third = scan_library(lib, prober=prober, previous=second, extract_art=False)
    assert prober.calls == ["a.mp3"]


def test_manifest_order_is_deterministic(tmp_path):
    lib = tmp_path / "lib"
    for name in ["zeta.mp3", "alpha.mp3", "mid.mp3"]:
        _write(lib / name)
    prober = FakeProber({n: MP3_FILE for n in ["zeta.mp3", "alpha.mp3", "mid.mp3"]})

    m1 = scan_library(lib, prober=prober, extract_art=False)
    m2 = scan_library(lib, prober=prober, extract_art=False)
    order1 = [i.rel_path for i in m1.items]
    order2 = [i.rel_path for i in m2.items]
    assert order1 == order2 == sorted(order1)


def test_scan_skips_hidden_files_and_cache_dir(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / ".hidden.mp3")
    _write(lib / ".hiddendir" / "song.mp3")
    _write(lib / "visible.mp3")
    prober = FakeProber({"visible.mp3": MP3_FILE})
    manifest = scan_library(lib, prober=prober, extract_art=False)
    assert [i.rel_path for i in manifest.items] == ["visible.mp3"]


def test_rescan_writes_manifest_file(tmp_path):
    lib = tmp_path / "lib"
    _write(lib / "song.mp3")
    prober = FakeProber({"song.mp3": MP3_FILE})
    manifest = rescan(lib, prober=prober, extract_art=False)
    manifest_path = lib / ".librarybox-cache" / media.MANIFEST_FILENAME
    assert manifest_path.exists()
    loaded = media.Manifest.load(manifest_path)
    assert loaded.items[0].rel_path == "song.mp3"


# --- mp4_faststart unit tests -------------------------------------------------

def _atom(atype: bytes, payload: bytes = b"") -> bytes:
    size = 8 + len(payload)
    return struct.pack(">I4s", size, atype) + payload


def test_mp4_faststart_true_when_moov_first(tmp_path):
    data = _atom(b"ftyp", b"isom0000") + _atom(b"moov", b"x" * 16) + _atom(b"mdat", b"y" * 16)
    p = tmp_path / "moov_first.mp4"
    p.write_bytes(data)
    assert mp4_faststart(p) is True


def test_mp4_faststart_false_when_mdat_first(tmp_path):
    data = _atom(b"ftyp", b"isom0000") + _atom(b"mdat", b"y" * 16) + _atom(b"moov", b"x" * 16)
    p = tmp_path / "mdat_first.mp4"
    p.write_bytes(data)
    assert mp4_faststart(p) is False


def test_mp4_faststart_none_for_non_mp4_blob(tmp_path):
    p = tmp_path / "notmp4.bin"
    p.write_bytes(b"this is definitely not an mp4 container at all!!")
    assert mp4_faststart(p) is None


def test_mp4_faststart_guards_against_absurd_size(tmp_path):
    # a first atom claiming a size smaller than its own header is corrupt
    p = tmp_path / "corrupt.mp4"
    p.write_bytes(struct.pack(">I4s", 2, b"ftyp") + b"\x00" * 20)
    assert mp4_faststart(p) is None


# --- srt_to_vtt ----------------------------------------------------------

def test_srt_to_vtt_basic_conversion():
    srt = (
        "1\n"
        "00:00:01,000 --> 00:00:02,500\n"
        "Hello there.\n"
        "\n"
        "2\n"
        "00:00:03,000 --> 00:00:04,000\n"
        "Second line.\n"
    )
    vtt = srt_to_vtt(srt)
    assert vtt.startswith("WEBVTT\n\n")
    assert "00:00:01.000 --> 00:00:02.500" in vtt
    assert "00:00:03.000 --> 00:00:04.000" in vtt
    assert "Hello there." in vtt
    # numeric cue-index lines are dropped
    lines = [l.strip() for l in vtt.splitlines() if l.strip()]
    assert "1" not in lines
    assert "2" not in lines


# --- extract_thumb: missing ffmpeg / no attached pic must never crash --------

def test_extract_thumb_missing_ffmpeg_returns_empty(tmp_path):
    src = tmp_path / "song.mp3"
    src.write_bytes(b"not really audio")
    dest = tmp_path / "thumbs" / "song.jpg"
    result = extract_thumb(src, dest, ffmpeg="definitely-not-a-real-binary-xyz")
    assert result == ""


# --- probe_file ------------------------------------------------------------

def test_probe_file_raises_on_missing_binary(tmp_path, monkeypatch):
    src = tmp_path / "x.mp3"
    src.write_bytes(b"data")
    monkeypatch.setenv("PATH", str(tmp_path))  # no ffprobe on this PATH
    with pytest.raises(ProbeError):
        probe_file(src)


# --- real ffmpeg/ffprobe integration test ------------------------------------

@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not available")
def test_real_ffmpeg_classification(tmp_path):
    import subprocess as sp

    mp3 = tmp_path / "tone.mp3"
    sp.run(
        ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi", "-i", "sine=d=1",
         "-c:a", "libmp3lame", str(mp3)],
        check=True,
    )
    fast_mp4 = tmp_path / "fast.mp4"
    sp.run(
        ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
         "-c:v", "libx264", "-profile:v", "main", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(fast_mp4)],
        check=True,
    )
    slow_mp4 = tmp_path / "slow.mp4"
    sp.run(
        ["ffmpeg", "-v", "quiet", "-y", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=1",
         "-c:v", "libx264", "-profile:v", "main", "-pix_fmt", "yuv420p",
         str(slow_mp4)],
        check=True,
    )

    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(mp3, lib / "tone.mp3")
    shutil.copy(fast_mp4, lib / "fast.mp4")
    shutil.copy(slow_mp4, lib / "slow.mp4")

    manifest = scan_library(lib, extract_art=False)
    by_path = {i.rel_path: i for i in manifest.items}

    assert by_path["tone.mp3"].tier == media.DIRECT_PLAY
    assert by_path["fast.mp4"].faststart is True
    assert mp4_faststart(lib / "slow.mp4") is False
