"""Library indexer and compatibility classifier (Task A of the media session).

This module walks a library folder, asks ffprobe what is actually inside each
file, and decides — once, in one place (`classify`) — whether the target
clients (a low-end Android phone, an iPhone on default Safari, over a
captive-portal-adjacent link) can play it. See librarybox/media.py for the
tier/constant definitions this module classifies against; nothing here
redefines them.

Invariants this module respects:
  M1a — media never touches the knowledge/retrieval path.
  M2  — never fetches or downloads anything.
  M3  — never re-encodes. The only permitted ffmpeg use is stream-copy cover
        art extraction (-c copy) and a pure-text .srt -> .vtt conversion.
  M4  — compatibility is decided in exactly one place: `classify()`. A file
        that "usually works" is not widened into direct_play; an unlisted
        file is safer than a silent failure on a user's phone.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from librarybox import media


class ProbeError(Exception):
    """ffprobe could not be run, or its output could not be trusted."""


# --- probing -----------------------------------------------------------------

def probe_file(path) -> dict:
    """Run ffprobe on `path` and return the parsed JSON. Raises ProbeError on
    any non-zero exit, invalid JSON, missing binary, or timeout."""
    path = str(path)
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", path,
            ],
            capture_output=True, text=True, timeout=30,
        )
    except FileNotFoundError as exc:
        raise ProbeError(f"ffprobe binary not found: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"ffprobe timed out probing {path}") from exc
    if proc.returncode != 0:
        raise ProbeError(
            f"ffprobe exited {proc.returncode} for {path}: "
            f"{(proc.stderr or '').strip()[:300]}"
        )
    try:
        return json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ProbeError(f"ffprobe produced invalid JSON for {path}: {exc}") from exc


# --- pure-python MP4 atom scan (faststart detection, no ffprobe) -------------

_MP4_TOP_ATOMS = frozenset({
    b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"uuid",
    b"moof", b"mfra", b"pdin", b"meta", b"styp", b"sidx", b"ssix", b"prft",
})
_MAX_ATOMS = 10_000  # guard against a corrupt file looping forever


def mp4_faststart(path) -> Optional[bool]:
    """True if the top-level `moov` atom appears before `mdat` (fast start /
    web-optimized), False if `mdat` comes first, None if this isn't an
    MP4-family container or the atoms can't be parsed. Pure Python, reads
    only atom headers -- never the full file."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size_total = f.tell()
            f.seek(0)

            pos = 0
            moov_pos: Optional[int] = None
            mdat_pos: Optional[int] = None
            count = 0
            while pos < size_total and count < _MAX_ATOMS:
                f.seek(pos)
                header = f.read(8)
                if len(header) < 8:
                    break
                size, atype = struct.unpack(">I4s", header)
                header_len = 8
                if size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        return None
                    size = struct.unpack(">Q", ext)[0]
                    header_len = 16
                elif size == 0:
                    size = size_total - pos

                if count == 0 and atype not in _MP4_TOP_ATOMS:
                    return None  # not an MP4-family file
                if size < header_len:
                    return None  # absurd/corrupt atom size

                if atype == b"moov" and moov_pos is None:
                    moov_pos = pos
                elif atype == b"mdat" and mdat_pos is None:
                    mdat_pos = pos
                if moov_pos is not None and mdat_pos is not None:
                    break

                pos += size
                count += 1
    except OSError:
        return None

    if moov_pos is not None and mdat_pos is not None:
        return moov_pos < mdat_pos
    if mdat_pos is not None:
        # mdat appeared and we scanned to the end (or broke early) without
        # ever seeing moov ahead of it -> not fast-started.
        return False
    return None  # no moov and no mdat seen: can't determine


# --- classification (M4: the only place compatibility is decided) -----------

def _tag(d: Optional[dict], key: str) -> str:
    if not d:
        return ""
    tags = d.get("tags") or {}
    lower = {str(k).lower(): v for k, v in tags.items()}
    val = lower.get(key.lower())
    return str(val) if val not in (None, "") else ""


def classify(
    probe_json: Optional[dict], *, rel_path: str, faststart: Optional[bool],
) -> Tuple[str, str, List[str], Dict]:
    fields: Dict = {
        "container": "", "video_codec": "", "audio_codec": "", "profile": "",
        "level": None, "duration_s": 0.0, "title": "", "artist": "", "album": "",
    }
    reasons: List[str] = []

    if not probe_json:
        reasons.append("ffprobe could not read this file (corrupt or unsupported)")
        fields["title"] = Path(rel_path).stem
        return media.REJECTED, media.AUDIO, reasons, fields

    fmt = probe_json.get("format") or {}
    streams = probe_json.get("streams") or []
    format_name = str(fmt.get("format_name") or "")
    fields["container"] = format_name
    container_lower = format_name.lower()

    video_streams = [
        s for s in streams
        if s.get("codec_type") == "video"
        and not (s.get("disposition") or {}).get("attached_pic")
    ]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    kind = media.VIDEO if video_streams else media.AUDIO

    duration = fmt.get("duration")
    if duration in (None, ""):
        for s in streams:
            if s.get("duration"):
                duration = s["duration"]
                break
    try:
        duration_s = float(duration) if duration not in (None, "") else 0.0
    except (TypeError, ValueError):
        duration_s = 0.0
    fields["duration_s"] = duration_s

    def pick_tag(name: str) -> str:
        val = _tag(fmt, name)
        if val:
            return val
        for s in streams:
            val = _tag(s, name)
            if val:
                return val
        return ""

    fields["title"] = pick_tag("title") or Path(rel_path).stem
    fields["artist"] = pick_tag("artist")
    fields["album"] = pick_tag("album")

    video_codec = ""
    profile = ""
    level: Optional[int] = None
    if video_streams:
        vs = video_streams[0]
        video_codec = str(vs.get("codec_name") or "").lower()
        profile = str(vs.get("profile") or "")
        lvl = vs.get("level")
        try:
            level = int(lvl) if lvl not in (None, "") else None
        except (TypeError, ValueError):
            level = None
    fields["video_codec"] = video_codec
    fields["profile"] = profile
    fields["level"] = level

    audio_codec = ""
    if audio_streams:
        audio_codec = str(audio_streams[0].get("codec_name") or "").lower()
    fields["audio_codec"] = audio_codec

    if not video_streams and not audio_streams:
        reasons.append("no playable audio or video stream found")
        return media.REJECTED, kind, reasons, fields

    container_parts = {p.strip() for p in container_lower.split(",")}
    if container_parts & media.REJECTED_CONTAINERS:
        reasons.append(
            f"{format_name or 'unknown'} container: Safari will not play it "
            "regardless of codec"
        )
        return media.REJECTED, kind, reasons, fields

    if video_codec and video_codec in media.REJECTED_VIDEO_CODECS:
        reasons.append(
            f"{video_codec} video codec is not supported by the target clients"
        )
        return media.REJECTED, kind, reasons, fields

    if duration_s <= 0:
        reasons.append("duration missing or zero: file may be corrupt or unreadable")
        return media.REJECTED, kind, reasons, fields

    if kind == media.VIDEO:
        if video_codec != "h264":
            reasons.append(
                f"{video_codec or 'unknown'} video codec is not verified "
                "compatible with target clients"
            )
            return media.REJECTED, kind, reasons, fields

        is_mp4_family = any(
            tag in container_lower for tag in ("mp4", "mov", "m4a", "3gp")
        )
        profile_lower = profile.lower()
        caveats: List[str] = []
        if profile_lower not in media.DIRECT_VIDEO_PROFILES:
            caveats.append(f"H.264 {profile_lower or 'unknown'} profile")
        if level is None:
            caveats.append("H.264 level unknown")
        elif level > media.DIRECT_VIDEO_MAX_LEVEL:
            caveats.append(
                f"level {level / 10:.1f} exceeds "
                f"{media.DIRECT_VIDEO_MAX_LEVEL / 10:.1f}"
            )
        if faststart is False:
            caveats.append(
                "MP4 moov atom is at the end (no faststart): seeking will "
                "stall on a slow link"
            )
        elif faststart is None:
            caveats.append("faststart could not be determined")
        if not is_mp4_family:
            caveats.append(f"{format_name or 'unknown'} container is not MP4-family")
        if not audio_streams:
            caveats.append("no audio track")
        elif audio_codec not in media.DIRECT_AUDIO_CODECS:
            caveats.append(
                f"{audio_codec or 'unknown'} audio codec paired with video "
                "(not verified)"
            )

        if not caveats:
            return media.DIRECT_PLAY, kind, [], fields
        return media.CAVEATS, kind, caveats, fields

    # kind == AUDIO
    if audio_codec in media.DIRECT_AUDIO_CODECS:
        return media.DIRECT_PLAY, kind, [], fields
    if audio_codec in media.CAVEAT_AUDIO_CODECS:
        reasons.append(f"{audio_codec} audio: plays widely but not universally")
        return media.CAVEATS, kind, reasons, fields
    if "wav" in container_lower:
        reasons.append("WAV file: large but will play")
        return media.CAVEATS, kind, reasons, fields
    reasons.append(
        f"{audio_codec or 'unknown'} audio codec is not verified compatible "
        "with target clients"
    )
    return media.REJECTED, kind, reasons, fields


# --- optional stream-copy cover art / subtitle conversion (M3 exceptions) ---

def extract_thumb(path, dest, *, ffmpeg: str = "ffmpeg") -> str:
    """Extract embedded cover art via stream copy. Returns the dest path on
    success, "" on any failure -- a missing thumbnail must never fail a scan."""
    if shutil.which(ffmpeg) is None:
        return ""
    dest = Path(dest)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                ffmpeg, "-v", "quiet", "-y", "-i", str(path),
                "-an", "-c:v", "copy", "-frames:v", "1", str(dest),
            ],
            capture_output=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        return ""
    return str(dest)


def srt_to_vtt(srt_text: str) -> str:
    """Pure-text .srt -> .vtt conversion (permitted M3 exception)."""
    lines = srt_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = ["WEBVTT", ""]
    for line in lines:
        stripped = line.strip()
        if stripped.isdigit() and "-->" not in stripped:
            continue  # drop numeric cue-index lines
        if "-->" in line:
            line = line.replace(",", ".")
        out.append(line)
    text = "\n".join(out)
    return text.rstrip("\n") + "\n"


# --- scanning ------------------------------------------------------------

_FASTSTART_EXTS = frozenset({".mp4", ".m4v", ".mov", ".m4a", ".3gp"})


def _default_kind_for_ext(rel_path: str) -> str:
    ext = Path(rel_path).suffix.lower()
    return media.VIDEO if ext in media.VIDEO_EXTS else media.AUDIO


def _safe_name(rel_path: str) -> str:
    stem = Path(rel_path).stem
    safe_stem = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in stem)
    digest = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:10]
    return f"{safe_stem}-{digest}"


def _rejected_item(rel_path: str, size_bytes: int, mtime: float, reason: str,
                    kind: Optional[str] = None) -> "media.MediaItem":
    kind = kind or _default_kind_for_ext(rel_path)
    return media.MediaItem(
        rel_path=rel_path,
        kind=kind,
        tier=media.REJECTED,
        title=Path(rel_path).stem,
        size_bytes=size_bytes,
        mtime=mtime,
        reasons=[reason],
        remediation=media.remediation_for(rel_path, kind),
    )


def _build_item(
    path: Path, rel_path: str, size_bytes: int, mtime: float,
    prober: Callable, cache_dir: Path, extract_art: bool, ffmpeg: str,
) -> "media.MediaItem":
    if size_bytes == 0:
        return _rejected_item(rel_path, size_bytes, mtime, "file is zero bytes")

    try:
        probe_json = prober(str(path))
    except ProbeError as exc:
        return _rejected_item(
            rel_path, size_bytes, mtime,
            str(exc) or "ffprobe could not read this file (corrupt or unsupported)",
        )

    faststart: Optional[bool] = None
    if path.suffix.lower() in _FASTSTART_EXTS:
        try:
            faststart = mp4_faststart(path)
        except Exception:
            faststart = None

    tier, kind, reasons, fields = classify(probe_json, rel_path=rel_path, faststart=faststart)

    item = media.MediaItem(
        rel_path=rel_path,
        kind=kind,
        tier=tier,
        duration_s=fields.get("duration_s") or 0.0,
        title=fields.get("title") or "",
        artist=fields.get("artist") or "",
        album=fields.get("album") or "",
        container=fields.get("container") or "",
        video_codec=fields.get("video_codec") or "",
        audio_codec=fields.get("audio_codec") or "",
        profile=fields.get("profile") or "",
        level=fields.get("level"),
        faststart=faststart,
        size_bytes=size_bytes,
        mtime=mtime,
        reasons=reasons,
    )
    if tier != media.DIRECT_PLAY:
        item.remediation = media.remediation_for(rel_path, kind)

    if extract_art:
        streams = (probe_json or {}).get("streams") or []
        has_art = any(
            s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic")
            for s in streams
        )
        if has_art:
            thumbs_dir = cache_dir / media.THUMBS_DIRNAME
            dest = thumbs_dir / f"{_safe_name(rel_path)}.jpg"
            saved = extract_thumb(path, dest, ffmpeg=ffmpeg)
            if saved:
                item.thumb = str(Path(media.THUMBS_DIRNAME) / dest.name)

    if kind == media.VIDEO:
        srt_path = path.with_suffix(".srt")
        if srt_path.exists():
            try:
                srt_text = srt_path.read_text(encoding="utf-8", errors="replace")
                vtt_text = srt_to_vtt(srt_text)
                sub_dir = cache_dir / "subtitles"
                sub_dir.mkdir(parents=True, exist_ok=True)
                vtt_path = sub_dir / f"{_safe_name(rel_path)}.vtt"
                vtt_path.write_text(vtt_text, encoding="utf-8")
                item.subtitles = [str(Path("subtitles") / vtt_path.name)]
            except OSError:
                pass

    return item


def scan_library(
    library_path, *, cache_dir=None, prober: Callable = probe_file,
    previous: Optional["media.Manifest"] = None, extract_art: bool = True,
    ffmpeg: str = "ffmpeg",
) -> "media.Manifest":
    library_path = Path(library_path)
    cache_dir = Path(cache_dir) if cache_dir else library_path / ".librarybox-cache"
    try:
        cache_dir_resolved = cache_dir.resolve()
    except OSError:
        cache_dir_resolved = cache_dir

    prev_by_path = {}
    if previous is not None:
        for it in previous.items:
            prev_by_path[it.rel_path] = it

    rel_paths: List[str] = []
    if library_path.exists():
        for p in library_path.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in media.MEDIA_EXTS:
                continue
            try:
                rel = p.relative_to(library_path)
            except ValueError:
                continue
            if any(part.startswith(".") for part in rel.parts):
                continue
            try:
                p.resolve().relative_to(cache_dir_resolved)
                continue  # inside the cache dir
            except (ValueError, OSError):
                pass
            rel_paths.append(rel.as_posix())

    items = []
    errors: List[str] = []
    for rel_path in sorted(rel_paths):
        p = library_path / rel_path
        try:
            st = p.stat()
        except OSError as exc:
            errors.append(f"{rel_path}: could not stat file ({exc})")
            continue
        size_bytes = st.st_size
        mtime = st.st_mtime

        prev_item = prev_by_path.get(rel_path)
        if (
            prev_item is not None
            and prev_item.size_bytes == size_bytes
            and prev_item.mtime == mtime
        ):
            items.append(prev_item)
            continue

        item = _build_item(p, rel_path, size_bytes, mtime, prober, cache_dir, extract_art, ffmpeg)
        items.append(item)

    return media.Manifest(
        library_path=str(library_path), generated_at=time.time(), items=items, errors=errors,
    )


def rescan(library_path, *, manifest_path=None, cache_dir=None, **kw) -> "media.Manifest":
    library_path = Path(library_path)
    cache_dir = Path(cache_dir) if cache_dir else library_path / ".librarybox-cache"
    manifest_path = Path(manifest_path) if manifest_path else cache_dir / media.MANIFEST_FILENAME

    previous = None
    if manifest_path.exists():
        try:
            previous = media.Manifest.load(manifest_path)
        except (OSError, ValueError, KeyError):
            previous = None

    manifest = scan_library(library_path, cache_dir=cache_dir, previous=previous, **kw)
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest.save(manifest_path)
    return manifest


# --- CLI ----------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m librarybox.media_index",
        description="Scan a media library and classify playback compatibility.",
    )
    parser.add_argument("--library", required=True, help="path to the library root")
    parser.add_argument(
        "--rescan", action="store_true",
        help="reuse the previous manifest for unchanged files (idempotent)",
    )
    parser.add_argument("--json", action="store_true", help="print the full manifest as JSON")
    args = parser.parse_args(argv)

    manifest = rescan(args.library) if args.rescan else scan_library(args.library)

    counts = {t: 0 for t in media.TIERS}
    for item in manifest.items:
        counts[item.tier] = counts.get(item.tier, 0) + 1

    print(f"Scanned {len(manifest.items)} media file(s) in {args.library}")
    for t in media.TIERS:
        print(f"  {t}: {counts[t]}")
    if manifest.errors:
        print(f"  errors: {len(manifest.errors)}")

    if args.json:
        print(json.dumps(manifest.to_dict(), indent=2))

    return 0


if __name__ == "__main__":
    sys.exit(main())
