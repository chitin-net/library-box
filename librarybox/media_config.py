"""Media config block, deployment-profile defaults, and validation (M5).

Media ships OFF. Video is gated separately from audio because it is a
different resource class, and the concurrency cap comes from the deployment
profile rather than one conservative number that is wrong for most sites.

PROVISIONAL: the per-profile numbers below are the values proposed in the
build brief and are marked for human confirmation, not assumed to be final.
Change them here, not at the call sites.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from librarybox.media import AUDIO, DIRECT_PLAY

SHUFFLED = "shuffled"
SEQUENTIAL = "sequential"
STATION_MODES = frozenset({SHUFFLED, SEQUENTIAL})

DEFAULT_LIBRARY_PATH = "/srv/media"

# Deployment profiles (M5). status: provisional_unconfirmed until the human
# signs off — the profiler/A6 pattern, applied to a non-safety knob.
PROFILE_DEFAULTS = {
    "household": {"video_enabled": True, "max_concurrent_video": 4,
                  "note": "few devices, mostly-idle box; video is genuinely fine here"},
    "school": {"video_enabled": True, "max_concurrent_video": 3,
               "note": "push downloads hard; a second AP beats throttling"},
    "clinic": {"video_enabled": False, "max_concurrent_video": 2,
               "note": "audio stations on; video opt-in per site"},
    "village": {"video_enabled": False, "max_concurrent_video": 2,
                "note": "audio stations on; video opt-in per site"},
}
DEFAULT_PROFILE = "household"
PROFILE_DEFAULTS_STATUS = "provisional_unconfirmed"


class MediaConfigError(RuntimeError):
    """Raised for an invalid media block. Fails startup loudly, like I1."""


@dataclass(frozen=True)
class StationConfig:
    name: str
    folder: str
    mode: str = SHUFFLED
    cycle_epoch: int = 0

    def to_dict(self) -> dict:
        return {"name": self.name, "folder": self.folder, "mode": self.mode,
                "cycle_epoch": self.cycle_epoch}


@dataclass(frozen=True)
class MediaConfig:
    enabled: bool = False
    audio_enabled: bool = True
    video_enabled: bool = False
    max_concurrent_video: int = 4
    allow_download: bool = True
    library_path: str = DEFAULT_LIBRARY_PATH
    profile: str = DEFAULT_PROFILE
    stations: tuple = field(default_factory=tuple)
    defaults_status: str = PROFILE_DEFAULTS_STATUS

    @property
    def video_serving(self) -> bool:
        return self.enabled and self.video_enabled

    @property
    def audio_serving(self) -> bool:
        return self.enabled and self.audio_enabled

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled, "audio_enabled": self.audio_enabled,
            "video_enabled": self.video_enabled,
            "max_concurrent_video": self.max_concurrent_video,
            "allow_download": self.allow_download,
            "library_path": self.library_path, "profile": self.profile,
            "stations": [s.to_dict() for s in self.stations],
            "defaults_status": self.defaults_status,
        }


def profile_defaults(profile: Optional[str]) -> dict:
    name = (profile or DEFAULT_PROFILE).strip().lower()
    if name not in PROFILE_DEFAULTS:
        raise MediaConfigError(
            f"media.profile must be one of {sorted(PROFILE_DEFAULTS)}, got {profile!r}"
        )
    return dict(PROFILE_DEFAULTS[name])


def load_media_config(block: Optional[dict]) -> MediaConfig:
    """Parse + validate the media block. A missing block means media off with
    documented defaults, never a crash (M5)."""
    data = dict(block or {})
    profile = str(data.get("profile") or DEFAULT_PROFILE).strip().lower()
    defaults = profile_defaults(profile)

    enabled = bool(data.get("enabled", False))
    audio_enabled = bool(data.get("audio_enabled", True))
    # A profile's video default only applies once media is on. Inheriting
    # `video_enabled: true` into a disabled block would make the shipped
    # config contradict itself (M5: media ships off), so the inherited value
    # is gated on `enabled` while an EXPLICIT true stays an operator error.
    video_explicit = "video_enabled" in data
    video_enabled = (bool(data.get("video_enabled")) if video_explicit
                     else (defaults["video_enabled"] and enabled))
    allow_download = bool(data.get("allow_download", True))
    library_path = str(data.get("library_path") or DEFAULT_LIBRARY_PATH)

    raw_cap = data.get("max_concurrent_video", defaults["max_concurrent_video"])
    try:
        cap = int(raw_cap)
    except (TypeError, ValueError) as e:
        raise MediaConfigError(
            f"media.max_concurrent_video must be an integer, got {raw_cap!r}"
        ) from e
    if cap < 1:
        raise MediaConfigError(
            f"media.max_concurrent_video must be >= 1 (got {cap}). To turn video "
            "off, set media.video_enabled: false — a zero cap would advertise "
            "video and then refuse every request."
        )

    if video_explicit and video_enabled and not enabled:
        # Names both colliding keys and both resolutions: this is read on a
        # phone-tethered SSH session, and "invalid config" would send the
        # operator hunting through the whole block.
        raise MediaConfigError(
            "policies.yaml: media.video_enabled: true conflicts with "
            "media.enabled: false. Set media.enabled: true to serve video, or "
            "media.video_enabled: false to leave media off. Refusing to pick "
            "one for you — either could be what you meant."
        )

    stations: list[StationConfig] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("stations") or []):
        if not isinstance(raw, dict):
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}] must be a mapping with "
                "name/folder/mode keys"
            )
        name = str(raw.get("name") or "").strip()
        folder = str(raw.get("folder") or "").strip()
        mode = str(raw.get("mode") or SHUFFLED).strip().lower()
        # Every station error names the exact YAML path to edit — the operator
        # is looking at policies.yaml on a small screen, not at this file.
        if not name:
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}].name is missing"
            )
        if not folder:
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}].folder is missing "
                f"(station {name!r})"
            )
        if mode not in STATION_MODES:
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}].mode must be one of "
                f"{sorted(STATION_MODES)}, got {mode!r} (station {name!r}). "
                "Use sequential for spoken word — shuffling chapters is wrong."
            )
        if name in seen:
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}].name {name!r} is a duplicate; "
                "station names must be unique"
            )
        seen.add(name)
        try:
            epoch = int(raw.get("cycle_epoch") or 0)
        except (TypeError, ValueError) as e:
            raise MediaConfigError(
                f"policies.yaml: media.stations[{i}].cycle_epoch must be an "
                f"integer (station {name!r})"
            ) from e
        stations.append(StationConfig(name=name, folder=folder, mode=mode,
                                      cycle_epoch=epoch))

    return MediaConfig(
        enabled=enabled, audio_enabled=audio_enabled, video_enabled=video_enabled,
        max_concurrent_video=cap, allow_download=allow_download,
        library_path=library_path, profile=profile, stations=tuple(stations),
        defaults_status=PROFILE_DEFAULTS_STATUS,
    )


def validate_media_library(cfg: MediaConfig, manifest=None) -> None:
    """Content-dependent checks, run when media is enabled.

    A station pointing at a folder that does not exist, or that holds nothing
    playable, is an operator error that would otherwise surface as an empty
    "station" the user tunes into and hears silence from.
    """
    if not cfg.enabled:
        return
    root = Path(cfg.library_path)
    if not root.exists():
        raise MediaConfigError(
            f"media.library_path {cfg.library_path} does not exist. The installer "
            "creates audio/, video/ and stations/ under it; media ships with empty "
            "folders and no content (M2)."
        )
    for st in cfg.stations:
        folder = root / st.folder
        if not folder.exists():
            raise MediaConfigError(
                f"media station {st.name!r} points at {st.folder} which does not "
                f"exist under {cfg.library_path}"
            )
        if manifest is None:
            continue
        playable = [
            i for i in manifest.by_folder(st.folder)
            if i.kind == AUDIO and i.tier == DIRECT_PLAY
        ]
        if not playable:
            raise MediaConfigError(
                f"media station {st.name!r} ({st.folder}) contains no direct_play "
                "audio files. Check the admin view for rejected files and the "
                "ffmpeg command to convert them on your own machine (M3/M4)."
            )
