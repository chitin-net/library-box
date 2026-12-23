"""Shared media types, tiers, and the manifest schema (M1–M5).

This module is deliberately dependency-free and knows nothing about the
knowledge path: media never enters the generation queue and never touches
Qdrant (M1a). Nothing here fetches, downloads, or bundles content (M2), and
nothing here re-encodes (M3) — the indexer diagnoses, it does not convert.

Target client class for every compatibility decision: a low-end Android phone
and an iPhone on default Safari, over a captive-portal-adjacent link. Tiers are
not widened because a codec "usually works" — a silent failure on a user's
phone is worse than an unlisted file (M4).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

MANIFEST_VERSION = 1
MANIFEST_FILENAME = "media-manifest.json"
THUMBS_DIRNAME = "thumbs"

# --- compatibility tiers (M4) ----------------------------------------------
DIRECT_PLAY = "direct_play"   # offered normally
CAVEATS = "caveats"           # offered, flagged in the UI
REJECTED = "rejected"         # never offered for playback
TIERS = (DIRECT_PLAY, CAVEATS, REJECTED)

AUDIO = "audio"
VIDEO = "video"

# Verbatim remediation command. Only the filenames are substituted — do not
# paraphrase it or synthesize per-codec variants (M4).
REMEDIATION_TEMPLATE = (
    'ffmpeg -i "{input}" -c:v libx264 -profile:v main -crf 23 \\\n'
    '       -c:a aac -b:a 128k -movflags +faststart "{output}"'
)
# Audio-only sources have no video stream to convert; -vn keeps ffmpeg from
# inventing one and keeps the command honest about what it does.
REMEDIATION_TEMPLATE_AUDIO = (
    'ffmpeg -i "{input}" -vn -c:a aac -b:a 128k -movflags +faststart "{output}"'
)

REMEDIATION_NOTE = (
    "Run this on your own computer, not on the box — the box never converts "
    "media (M3). Copy the converted file back into the library folder and "
    "rescan."
)

# Containers/codecs the target clients handle, by tier.
DIRECT_VIDEO_CODECS = frozenset({"h264"})
DIRECT_VIDEO_PROFILES = frozenset({"baseline", "constrained baseline", "main"})
DIRECT_VIDEO_MAX_LEVEL = 40           # ffprobe reports level*10 (4.0 -> 40)
DIRECT_AUDIO_CODECS = frozenset({"aac", "mp3"})
CAVEAT_AUDIO_CODECS = frozenset({"opus", "flac", "vorbis"})
# Safari refuses MKV regardless of what is inside it.
REJECTED_CONTAINERS = frozenset({"matroska", "matroska,webm", "webm", "asf"})
REJECTED_VIDEO_CODECS = frozenset({"av1", "hevc", "h265", "vp9", "vp8", "wmv3", "vc1"})

AUDIO_EXTS = frozenset({".mp3", ".m4a", ".aac", ".opus", ".ogg", ".oga", ".flac", ".wav", ".wma"})
VIDEO_EXTS = frozenset({".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv"})
MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS


def video_ext_pattern() -> str:
    """nginx alternation for the video extensions, e.g. `avi|m4v|mkv|...`.

    The installer templates its video `location` from THIS function so the
    concurrency cap and the indexer's tier table cannot drift apart. The split
    is by extension rather than by folder on purpose: folder discipline is the
    operator's, and a video dropped into an audio folder would serve uncapped —
    failing open on exactly the radio contention M1/M5 exist to prevent.
    Extension matching fails closed instead: an audio-only .mkv gets capped,
    which is rare and mild.
    """
    return "|".join(sorted(e.lstrip(".") for e in VIDEO_EXTS))


@dataclass
class MediaItem:
    """One file in the library. `rel_path` is relative to library_path and is
    the only identifier the portal ever sends back."""

    rel_path: str
    kind: str                      # audio | video
    tier: str                      # direct_play | caveats | rejected
    duration_s: float = 0.0
    title: str = ""
    artist: str = ""
    album: str = ""
    container: str = ""
    video_codec: str = ""
    audio_codec: str = ""
    profile: str = ""
    level: Optional[int] = None
    faststart: Optional[bool] = None
    size_bytes: int = 0
    mtime: float = 0.0
    thumb: str = ""                # rel path under the thumbs cache, if any
    reasons: list = field(default_factory=list)   # why it is not direct_play
    remediation: str = ""          # ready-to-paste ffmpeg command
    subtitles: list = field(default_factory=list)  # rel paths to .vtt

    @property
    def playable(self) -> bool:
        return self.tier in (DIRECT_PLAY, CAVEATS)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MediaItem":
        known = {f for f in cls.__dataclass_fields__}          # noqa: SLF001
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Manifest:
    version: int = MANIFEST_VERSION
    library_path: str = ""
    generated_at: float = 0.0
    items: list = field(default_factory=list)          # list[MediaItem]
    errors: list = field(default_factory=list)         # scan-level problems

    # --- lookups the serve path uses (no I/O) ------------------------------
    def playable(self) -> list:
        return [i for i in self.items if i.playable]

    def rejected(self) -> list:
        return [i for i in self.items if i.tier == REJECTED]

    def caveated(self) -> list:
        return [i for i in self.items if i.tier == CAVEATS]

    def by_folder(self, folder: str) -> list:
        """Items directly under `folder` (recursive), manifest order preserved."""
        prefix = folder.strip("/")
        prefix = (prefix + "/") if prefix else ""
        return [i for i in self.items if i.rel_path.startswith(prefix)]

    def get(self, rel_path: str) -> Optional[MediaItem]:
        for i in self.items:
            if i.rel_path == rel_path:
                return i
        return None

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "library_path": self.library_path,
            "generated_at": self.generated_at,
            "items": [i.to_dict() for i in self.items],
            "errors": list(self.errors),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Manifest":
        return cls(
            version=int(d.get("version") or MANIFEST_VERSION),
            library_path=str(d.get("library_path") or ""),
            generated_at=float(d.get("generated_at") or 0.0),
            items=[MediaItem.from_dict(x) for x in (d.get("items") or [])],
            errors=list(d.get("errors") or []),
        )

    def save(self, path: Path) -> None:
        Path(path).write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=False), encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path) -> "Manifest":
        p = Path(path)
        if not p.exists():
            return cls()
        return cls.from_dict(json.loads(p.read_text(encoding="utf-8")))


def remediation_for(rel_path: str, kind: str) -> str:
    src = Path(rel_path).name
    out = Path(rel_path).with_suffix(".mp4").name
    if out == src:
        out = Path(rel_path).stem + ".fixed.mp4"
    if kind == AUDIO:
        out = Path(rel_path).with_suffix(".m4a").name
        if out == src:
            out = Path(rel_path).stem + ".fixed.m4a"
        return REMEDIATION_TEMPLATE_AUDIO.format(input=src, output=out)
    return REMEDIATION_TEMPLATE.format(input=src, output=out)
