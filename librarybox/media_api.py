"""FastAPI wiring for the media library (Tasks B + D).

Everything here is subordinate to the knowledge path (M1). Concretely:
  * no endpoint enqueues a job, calls the worker, or touches the retriever;
  * every media failure degrades media only — `init_media` cannot raise;
  * the byte path is nginx in production (this module's range reader is the
    dev/bench fallback and what the suite tests for range correctness).

The manifest is loaded once and held in memory; scanning is an operator action
(admin rescan), never something a listener's request can trigger.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from librarybox.media import CAVEATS, DIRECT_PLAY, MANIFEST_FILENAME, REJECTED, Manifest
from librarybox.media_config import MediaConfigError, load_media_config
from librarybox.media_serve import (
    BUSY_MESSAGE, MediaPathError, MediaSlots, content_type_for, free_space,
    iter_file, parse_range, resolve_media_path,
)
from librarybox.stations import Station, StationError, now_playing, station_summary

log = logging.getLogger("librarybox.media")

CACHE_DIRNAME = ".librarybox-cache"


def manifest_path_for(library_path: str | Path) -> Path:
    return Path(library_path) / CACHE_DIRNAME / MANIFEST_FILENAME


def init_media(application, cfg, policies) -> None:
    """Attach media state to app.state. Never raises (M1c)."""
    application.state.media_cfg = None
    application.state.media_manifest = Manifest()
    application.state.media_slots = MediaSlots(capacity=4)
    application.state.media_error = None
    try:
        mcfg = load_media_config(getattr(policies, "media", None))
        application.state.media_cfg = mcfg
        application.state.media_slots = MediaSlots(capacity=mcfg.max_concurrent_video)
        if mcfg.enabled:
            application.state.media_manifest = Manifest.load(
                manifest_path_for(mcfg.library_path)
            )
            log.info(
                "media: enabled profile=%s audio=%s video=%s cap=%d items=%d",
                mcfg.profile, mcfg.audio_enabled, mcfg.video_enabled,
                mcfg.max_concurrent_video, len(application.state.media_manifest.items),
            )
        else:
            log.info("media: disabled (M5 — opt-in)")
    except (MediaConfigError, OSError, ValueError) as e:   # noqa: BLE001
        application.state.media_error = str(e)
        log.warning("media disabled: %s — answering is unaffected (M1c)", e)


def _cfg(request: Request):
    mcfg = getattr(request.app.state, "media_cfg", None)
    if mcfg is None or not mcfg.enabled:
        raise HTTPException(status_code=404, detail="media serving is not enabled")
    return mcfg


def _manifest(request: Request) -> Manifest:
    return getattr(request.app.state, "media_manifest", None) or Manifest()


def _item_payload(item, *, allow_download: bool) -> dict:
    """Rejected items are never rendered as playable (M4) — callers filter them
    out entirely; this shape is for playable/caveated items only."""
    return {
        "rel_path": item.rel_path,
        "kind": item.kind,
        "tier": item.tier,
        "title": item.title or Path(item.rel_path).stem,
        "artist": item.artist,
        "album": item.album,
        "duration_s": item.duration_s,
        "size_bytes": item.size_bytes,
        "thumb": item.thumb,
        "caveats": list(item.reasons) if item.tier == CAVEATS else [],
        "subtitles": list(item.subtitles),
        "download": allow_download,
        "src": f"/media/{item.rel_path}",
    }


def register(application, *, require_user) -> None:
    """Attach the media routes. `require_user` is app.py's session gate."""

    # --- config + browse ---------------------------------------------------
    @application.get("/api/media/config")
    def media_config(request: Request):
        mcfg = getattr(request.app.state, "media_cfg", None)
        if mcfg is None:
            return {"enabled": False, "error": getattr(request.app.state, "media_error", None)}
        manifest = _manifest(request)
        stations = []
        for st in mcfg.stations:
            try:
                stations.append(station_summary(
                    Station(name=st.name, folder=st.folder, mode=st.mode,
                            cycle_epoch=st.cycle_epoch),
                    manifest,
                ))
            except Exception as e:      # noqa: BLE001 — a bad station never breaks the page
                log.warning("station %s unavailable: %s", st.name, e)
        return {
            "enabled": mcfg.enabled,
            "audio_enabled": mcfg.audio_enabled,
            "video_enabled": mcfg.video_enabled,
            "allow_download": mcfg.allow_download,
            "max_concurrent_video": mcfg.max_concurrent_video,
            "profile": mcfg.profile,
            "defaults_status": mcfg.defaults_status,
            "stations": stations,
            "item_count": len(manifest.playable()),
        }

    @application.get("/api/media/library")
    def media_library(request: Request, folder: str = ""):
        user = require_user(request)                       # portal is authenticated
        mcfg = _cfg(request)
        manifest = _manifest(request)
        items, folders = [], set()
        prefix = folder.strip("/")
        for item in manifest.items:
            if item.tier == REJECTED:
                continue                                   # M4: never offered
            if item.kind == "audio" and not mcfg.audio_enabled:
                continue
            if item.kind == "video" and not mcfg.video_enabled:
                continue
            rel = item.rel_path
            if prefix and not rel.startswith(prefix + "/"):
                continue
            rest = rel[len(prefix) + 1:] if prefix else rel
            if "/" in rest:
                folders.add(rest.split("/", 1)[0])
                continue
            items.append(_item_payload(item, allow_download=mcfg.allow_download))
        del user
        return {"folder": prefix, "folders": sorted(folders), "items": items}

    # --- stations ----------------------------------------------------------
    @application.get("/api/media/stations/{name}/now")
    def media_station_now(name: str, request: Request):
        require_user(request)
        mcfg = _cfg(request)
        if not mcfg.audio_enabled:
            raise HTTPException(status_code=404, detail="audio is not enabled")
        st = next((s for s in mcfg.stations if s.name == name), None)
        if st is None:
            raise HTTPException(status_code=404, detail=f"no station {name!r}")
        try:
            payload = now_playing(
                Station(name=st.name, folder=st.folder, mode=st.mode,
                        cycle_epoch=st.cycle_epoch),
                _manifest(request),
            )
        except StationError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        payload["src"] = f"/media/{payload['track']}"
        payload["next_src"] = f"/media/{payload['next']}" if payload.get("next") else None
        return payload

    # --- video concurrency slots (Task B2) ---------------------------------
    @application.post("/api/media/video/slot")
    def media_slot_acquire(request: Request, rel_path: str = ""):
        require_user(request)
        mcfg = _cfg(request)
        if not mcfg.video_enabled:
            raise HTTPException(status_code=404, detail="video is not enabled")
        slots: MediaSlots = request.app.state.media_slots
        token = slots.acquire(rel_path)
        if token is None:
            # A human sentence, not a raw 503 that a phone renders as broken.
            return JSONResponse(
                {"ok": False, "message": BUSY_MESSAGE,
                 "download_hint": bool(mcfg.allow_download),
                 **slots.snapshot()},
                status_code=503,
            )
        return {"ok": True, "token": token, **slots.snapshot()}

    @application.post("/api/media/video/slot/{token}/heartbeat")
    def media_slot_heartbeat(token: str, request: Request):
        require_user(request)
        _cfg(request)
        ok = request.app.state.media_slots.renew(token)
        if not ok:
            raise HTTPException(status_code=409, detail="slot expired; re-acquire")
        return {"ok": True}

    @application.delete("/api/media/video/slot/{token}")
    def media_slot_release(token: str, request: Request):
        require_user(request)
        _cfg(request)
        request.app.state.media_slots.release(token)
        return {"ok": True}

    # --- byte path (DEV/bench; nginx sendfile owns this in production) -----
    @application.get("/media/{rel_path:path}")
    def media_bytes(rel_path: str, request: Request):
        mcfg = _cfg(request)
        manifest = _manifest(request)
        item = manifest.get(rel_path)
        if item is not None and item.tier == REJECTED:
            raise HTTPException(status_code=404, detail="file is not offered for playback")
        try:
            path = resolve_media_path(mcfg.library_path, rel_path)
        except MediaPathError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e

        size = path.stat().st_size
        ctype = content_type_for(path)
        rng = parse_range(request.headers.get("range"), size)
        common = {
            "accept-ranges": "bytes",
            "cache-control": "public, max-age=3600",
        }
        if rng is None:
            if request.headers.get("range"):
                return JSONResponse(
                    {"detail": "range not satisfiable"}, status_code=416,
                    headers={"content-range": f"bytes */{size}"},
                )
            return StreamingResponse(
                iter_file(path, 0, size - 1), media_type=ctype,
                headers={**common, "content-length": str(size)},
            )
        start, end = rng
        return StreamingResponse(
            iter_file(path, start, end), status_code=206, media_type=ctype,
            headers={**common,
                     "content-range": f"bytes {start}-{end}/{size}",
                     "content-length": str(end - start + 1)},
        )

    @application.get("/api/media/thumb/{rel_path:path}")
    def media_thumb(rel_path: str, request: Request):
        """Cover art extracted at index time (stream copy — M3 permits it).

        Thumbs live under <library>/.librarybox-cache/, and `item.thumb` is
        relative to that cache dir.
        """
        mcfg = _cfg(request)
        cache = Path(mcfg.library_path) / CACHE_DIRNAME
        try:
            path = resolve_media_path(cache, rel_path)
        except MediaPathError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        data = path.read_bytes()
        return StreamingResponse(
            iter([data]), media_type=content_type_for(path),
            headers={"cache-control": "public, max-age=86400"},
        )

    # --- admin (operator only) ---------------------------------------------
    @application.get("/api/media/admin")
    def media_admin(request: Request):
        user = require_user(request)
        if not user.is_operator:
            raise HTTPException(status_code=403, detail="operator only")
        mcfg = getattr(request.app.state, "media_cfg", None)
        manifest = _manifest(request)
        slots = getattr(request.app.state, "media_slots", None)
        problems = [{
            "rel_path": i.rel_path,
            "tier": i.tier,
            "reasons": list(i.reasons),
            "remediation": i.remediation,
        } for i in manifest.items if i.tier in (REJECTED, CAVEATS)]
        return {
            "enabled": bool(mcfg and mcfg.enabled),
            "audio_enabled": bool(mcfg and mcfg.audio_enabled),
            "video_enabled": bool(mcfg and mcfg.video_enabled),
            "profile": getattr(mcfg, "profile", None),
            "defaults_status": getattr(mcfg, "defaults_status", None),
            "library_path": getattr(mcfg, "library_path", None),
            "error": getattr(request.app.state, "media_error", None),
            "generated_at": manifest.generated_at,
            "counts": {
                "direct_play": sum(1 for i in manifest.items if i.tier == DIRECT_PLAY),
                "caveats": sum(1 for i in manifest.items if i.tier == CAVEATS),
                "rejected": sum(1 for i in manifest.items if i.tier == REJECTED),
            },
            "problems": problems,
            "scan_errors": list(manifest.errors),
            "slots": slots.snapshot() if slots else None,
            "storage": free_space(getattr(mcfg, "library_path", ".")),
        }

    @application.post("/api/media/admin/rescan")
    def media_rescan(request: Request):
        user = require_user(request)
        if not user.is_operator:
            raise HTTPException(status_code=403, detail="operator only")
        mcfg = _cfg(request)
        started = time.time()
        try:
            from librarybox.media_index import rescan
            manifest = rescan(
                mcfg.library_path,
                manifest_path=manifest_path_for(mcfg.library_path),
            )
        except Exception as e:      # noqa: BLE001 — a failed scan must not 500 the box
            log.exception("media rescan failed")
            raise HTTPException(status_code=500, detail=f"rescan failed: {e}") from e
        request.app.state.media_manifest = manifest
        return {
            "ok": True,
            "elapsed_s": round(time.time() - started, 2),
            "counts": {
                "direct_play": sum(1 for i in manifest.items if i.tier == DIRECT_PLAY),
                "caveats": sum(1 for i in manifest.items if i.tier == CAVEATS),
                "rejected": sum(1 for i in manifest.items if i.tier == REJECTED),
            },
        }
