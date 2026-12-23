"""Media serving support: video concurrency slots and byte-range reads.

Production byte path is nginx `sendfile` with range support — no application
code touches the bytes (see the media locations in librarybox-install.sh). The
range reader here is the DEV/bench path for a box running uvicorn without
nginx in front, and it is what the test suite exercises for range correctness.

The concurrency cap lives here rather than only in nginx because the point of
the cap is a HUMAN answer: "too many people are watching right now — try again
in a few minutes, or download it to your device" beats a raw 503 that a phone
renders as a broken page. nginx `limit_conn` remains as defense in depth.

M1: nothing in this module enters the generation queue or touches Qdrant, and
nothing here can block the knowledge path — slots are media-only.
"""
from __future__ import annotations

import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional

# A phone that walks out of range never sends a release. Slots therefore expire
# unless the player heartbeats; otherwise one lost client would hold a slot
# until reboot.
SLOT_TTL_S = 90.0
HEARTBEAT_HINT_S = 30

BUSY_MESSAGE = (
    "Too many people are watching video right now. Try again in a few minutes — "
    "or download it to your device and watch it offline, which also frees the "
    "network for everyone else."
)


class MediaPathError(ValueError):
    """Requested path escaped the library root or does not exist."""


@dataclass
class Slot:
    token: str
    rel_path: str
    acquired_at: float
    renewed_at: float


class MediaSlots:
    """Bounded set of concurrent video viewers. Thread-safe, in-process.

    Audio is deliberately NOT capped: ~28 MB/hour at 64 kbps Opus and ~55 MB/hour
    at 128 kbps MP3 is cheap enough that a cap annoys more than it protects.
    """

    def __init__(self, capacity: int = 4, ttl_s: float = SLOT_TTL_S):
        self.capacity = max(1, int(capacity))
        self.ttl_s = float(ttl_s)
        self._slots: dict[str, Slot] = {}
        self._lock = threading.Lock()

    def _reap(self, now: float) -> None:
        dead = [t for t, s in self._slots.items() if now - s.renewed_at > self.ttl_s]
        for t in dead:
            self._slots.pop(t, None)

    def active(self, now: Optional[float] = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            self._reap(now)
            return len(self._slots)

    def acquire(self, rel_path: str, now: Optional[float] = None) -> Optional[str]:
        """Returns a token, or None when the box is at capacity."""
        now = time.time() if now is None else now
        with self._lock:
            self._reap(now)
            if len(self._slots) >= self.capacity:
                return None
            token = secrets.token_urlsafe(12)
            self._slots[token] = Slot(token, rel_path, now, now)
            return token

    def renew(self, token: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            self._reap(now)
            slot = self._slots.get(token)
            if slot is None:
                return False
            slot.renewed_at = now
            return True

    def release(self, token: str) -> bool:
        with self._lock:
            return self._slots.pop(token, None) is not None

    def snapshot(self, now: Optional[float] = None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            self._reap(now)
            return {
                "capacity": self.capacity,
                "in_use": len(self._slots),
                "free": max(0, self.capacity - len(self._slots)),
                "ttl_s": self.ttl_s,
                "heartbeat_hint_s": HEARTBEAT_HINT_S,
            }


# --- path safety ------------------------------------------------------------

def resolve_media_path(library_path: str | Path, rel_path: str) -> Path:
    """Resolve a client-supplied relative path inside the library root.

    The portal only ever sends manifest `rel_path` values, but this is the
    boundary where a crafted `../../etc/shadow` gets stopped.
    """
    root = Path(library_path).resolve()
    candidate = (root / str(rel_path or "").lstrip("/")).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as e:
        raise MediaPathError(f"path escapes the media library: {rel_path!r}") from e
    if not candidate.is_file():
        raise MediaPathError(f"no such media file: {rel_path!r}")
    return candidate


# --- byte range (dev/bench path; nginx owns this in production) -------------

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: Optional[str], size: int) -> Optional[tuple[int, int]]:
    """RFC 7233 single range -> (start, end) inclusive. None = whole file.

    Seeking into a 40-minute audiobook chapter is a hard requirement, so this
    has to be right: a suffix range (`bytes=-500`) and an open-ended range
    (`bytes=500-`) both occur in the wild.
    """
    if not header:
        return None
    m = _RANGE_RE.match(header.strip())
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:                       # suffix: last N bytes
        n = int(end_s)
        if n <= 0:
            return None
        start = max(0, size - n)
        return start, size - 1
    start = int(start_s)
    if start >= size:
        return None                       # caller returns 416
    end = int(end_s) if end_s else size - 1
    end = min(end, size - 1)
    if end < start:
        return None
    return start, end


def iter_file(path: Path, start: int, end: int, chunk: int = 64 * 1024) -> Iterator[bytes]:
    remaining = end - start + 1
    with open(path, "rb") as fh:
        fh.seek(start)
        while remaining > 0:
            data = fh.read(min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


CONTENT_TYPES = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".opus": "audio/ogg", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".flac": "audio/flac", ".wav": "audio/wav",
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska",
    ".vtt": "text/vtt", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png",
}


def content_type_for(path: Path) -> str:
    return CONTENT_TYPES.get(path.suffix.lower(), "application/octet-stream")


def free_space(library_path: str | Path) -> dict:
    """Surfaced in the admin view. Storage is dominated by video long before
    ZIMs; we report it and do NOT enforce quotas or auto-evict."""
    try:
        st = os.statvfs(str(library_path))
    except OSError:
        return {"available_bytes": None, "total_bytes": None}
    return {
        "available_bytes": st.f_bavail * st.f_frsize,
        "total_bytes": st.f_blocks * st.f_frsize,
    }
