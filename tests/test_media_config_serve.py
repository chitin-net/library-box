"""Media config/profiles (Task E) and the serving path (Task B).

M1 is the invariant under test throughout: media is subordinate to answering,
and nothing here may reach the generation queue or Qdrant.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from dispatcher import JobStore  # noqa: E402
from librarybox.config import Config  # noqa: E402
from librarybox.media import (  # noqa: E402
    AUDIO, CAVEATS, DIRECT_PLAY, REJECTED, VIDEO, Manifest, MediaItem,
)
from librarybox.media_api import manifest_path_for  # noqa: E402
from librarybox.media_config import (  # noqa: E402
    PROFILE_DEFAULTS, MediaConfig, MediaConfigError, load_media_config,
    profile_defaults, validate_media_library,
)
from librarybox.media_serve import (  # noqa: E402
    BUSY_MESSAGE, MediaPathError, MediaSlots, parse_range, resolve_media_path,
)
from policy import Policies  # noqa: E402
from worker import Chunk, Intake, Worker  # noqa: E402

POL = Policies.load(str(ROOT / "policies.yaml"))


# --- Task E: config schema + profile defaults ------------------------------

def test_media_ships_off_and_missing_block_is_documented_defaults():
    cfg = load_media_config(None)
    assert cfg.enabled is False and cfg.video_enabled is False
    assert cfg.audio_enabled is True and cfg.allow_download is True
    assert cfg.max_concurrent_video >= 1
    assert cfg.stations == ()


def test_repo_policies_ship_media_disabled():
    """M2: the appliance ships with media off and empty folders."""
    cfg = load_media_config(POL.media)
    assert cfg.enabled is False


@pytest.mark.parametrize("profile", sorted(PROFILE_DEFAULTS))
def test_every_profile_round_trips(profile):
    d = profile_defaults(profile)
    cfg = load_media_config({"enabled": True, "profile": profile,
                             "video_enabled": d["video_enabled"]})
    assert cfg.profile == profile
    assert cfg.max_concurrent_video == d["max_concurrent_video"]
    assert cfg.video_enabled == d["video_enabled"]
    assert cfg.to_dict()["profile"] == profile


def test_profile_supplies_video_and_cap_defaults():
    household = load_media_config({"enabled": True, "profile": "household"})
    clinic = load_media_config({"enabled": True, "profile": "clinic"})
    assert household.video_enabled is True and household.max_concurrent_video == 4
    assert clinic.video_enabled is False and clinic.max_concurrent_video == 2


def test_profile_defaults_are_marked_unconfirmed():
    """These numbers came from the brief and await human confirmation."""
    assert load_media_config({}).defaults_status == "provisional_unconfirmed"


def test_video_without_media_enabled_is_rejected():
    with pytest.raises(MediaConfigError) as e:
        load_media_config({"enabled": False, "video_enabled": True})
    msg = str(e.value)
    # The operator reading this is on a phone-tethered SSH session: the error
    # must name BOTH colliding keys and both ways out, not just "invalid".
    assert "media.video_enabled" in msg and "media.enabled" in msg
    assert "policies.yaml" in msg, "say which file"
    assert msg.count("Set ") or "set " in msg, "say what to do about it"


def test_every_media_config_error_names_a_media_key():
    """A field-editable config needs errors that point at a line, not at a
    concept. Every rejection path must name the `media.` key it tripped on."""
    bad_blocks = [
        {"profile": "spaceship"},
        {"enabled": True, "max_concurrent_video": 0},
        {"enabled": True, "max_concurrent_video": "lots"},
        {"enabled": False, "video_enabled": True},
        {"enabled": True, "stations": [{"folder": "audio/x"}]},
        {"enabled": True, "stations": [{"name": "x"}]},
        {"enabled": True, "stations": [{"name": "x", "folder": "a", "mode": "random"}]},
        {"enabled": True, "stations": [{"name": "d", "folder": "a"},
                                       {"name": "d", "folder": "b"}]},
        {"enabled": True, "stations": ["not-a-mapping"]},
        {"enabled": True, "stations": [{"name": "x", "folder": "a",
                                        "cycle_epoch": "yesterday"}]},
    ]
    for block in bad_blocks:
        with pytest.raises(MediaConfigError) as e:
            load_media_config(block)
        assert "media." in str(e.value), f"unhelpful error for {block}: {e.value}"


def test_zero_or_negative_video_cap_rejected():
    with pytest.raises(MediaConfigError) as e:
        load_media_config({"enabled": True, "max_concurrent_video": 0})
    assert "video_enabled: false" in str(e.value), "the error names the right knob"
    with pytest.raises(MediaConfigError):
        load_media_config({"enabled": True, "max_concurrent_video": -3})


def test_unknown_profile_and_station_mode_rejected():
    with pytest.raises(MediaConfigError):
        load_media_config({"profile": "spaceship"})
    with pytest.raises(MediaConfigError) as e:
        load_media_config({"enabled": True, "stations": [
            {"name": "x", "folder": "audio/x", "mode": "random"}]})
    assert "mode must be one of" in str(e.value)


def test_station_missing_name_or_folder_rejected():
    with pytest.raises(MediaConfigError):
        load_media_config({"enabled": True, "stations": [{"folder": "audio/x"}]})
    with pytest.raises(MediaConfigError):
        load_media_config({"enabled": True, "stations": [{"name": "x"}]})


def test_duplicate_station_names_rejected():
    with pytest.raises(MediaConfigError):
        load_media_config({"enabled": True, "stations": [
            {"name": "music", "folder": "a"}, {"name": "music", "folder": "b"}]})


def test_station_folder_must_exist_and_hold_direct_play_audio(tmp_path):
    (tmp_path / "audio" / "music").mkdir(parents=True)
    cfg = load_media_config({
        "enabled": True, "library_path": str(tmp_path),
        "stations": [{"name": "music", "folder": "audio/music"}],
    })
    empty = Manifest(items=[])
    with pytest.raises(MediaConfigError) as e:
        validate_media_library(cfg, empty)
    assert "no direct_play audio" in str(e.value)

    stocked = Manifest(items=[MediaItem(
        rel_path="audio/music/a.mp3", kind=AUDIO, tier=DIRECT_PLAY, duration_s=1.0)])
    validate_media_library(cfg, stocked)          # no raise

    missing = load_media_config({
        "enabled": True, "library_path": str(tmp_path),
        "stations": [{"name": "gone", "folder": "audio/nope"}],
    })
    with pytest.raises(MediaConfigError) as e2:
        validate_media_library(missing, stocked)
    assert "does not exist" in str(e2.value)


def test_disabled_media_never_validates_library(tmp_path):
    """M1(c): a broken media library cannot stop the box from answering."""
    cfg = load_media_config({"enabled": False, "library_path": "/nonexistent"})
    validate_media_library(cfg, None)             # must not raise


# --- Task B: range reads ---------------------------------------------------

@pytest.mark.parametrize("header,size,expect", [
    ("bytes=0-99", 1000, (0, 99)),
    ("bytes=500-", 1000, (500, 999)),
    ("bytes=-100", 1000, (900, 999)),
    ("bytes=0-99999", 1000, (0, 999)),
    ("bytes=1000-", 1000, None),                  # past EOF -> 416
    ("bytes=abc", 1000, None),
    (None, 1000, None),
])
def test_parse_range(header, size, expect):
    assert parse_range(header, size) == expect


def test_media_path_cannot_escape_the_library(tmp_path):
    (tmp_path / "audio").mkdir()
    (tmp_path / "audio" / "a.mp3").write_bytes(b"x" * 10)
    (tmp_path.parent / "secret.txt").write_text("no")
    assert resolve_media_path(tmp_path, "audio/a.mp3").name == "a.mp3"
    for bad in ("../secret.txt", "/etc/hosts", "audio/../../secret.txt"):
        with pytest.raises(MediaPathError):
            resolve_media_path(tmp_path, bad)


# --- Task B: video concurrency slots ---------------------------------------

def test_slots_cap_and_release():
    slots = MediaSlots(capacity=2)
    a = slots.acquire("v1.mp4")
    b = slots.acquire("v2.mp4")
    assert a and b
    assert slots.acquire("v3.mp4") is None, "third viewer is refused"
    assert slots.snapshot()["in_use"] == 2
    slots.release(a)
    assert slots.acquire("v3.mp4") is not None


def test_slots_expire_so_a_lost_client_cannot_hold_one_forever():
    slots = MediaSlots(capacity=1, ttl_s=10)
    t0 = 1000.0
    tok = slots.acquire("v.mp4", now=t0)
    assert slots.acquire("v2.mp4", now=t0 + 5) is None
    assert slots.acquire("v2.mp4", now=t0 + 11) is not None, "stale slot reaped"
    assert slots.renew(tok, now=t0 + 12) is False


def test_slot_heartbeat_keeps_it_alive():
    slots = MediaSlots(capacity=1, ttl_s=10)
    t0 = 1000.0
    tok = slots.acquire("v.mp4", now=t0)
    assert slots.renew(tok, now=t0 + 8) is True
    assert slots.acquire("other.mp4", now=t0 + 15) is None, "renewed slot still held"


# --- app integration -------------------------------------------------------

def _media_app(tmp_path, monkeypatch, *, enabled=True, video=True, cap=2,
               items=None, stations=None):
    lib = tmp_path / "media"
    (lib / "audio" / "music").mkdir(parents=True)
    (lib / "video").mkdir(parents=True)
    data = b"0123456789" * 500                    # 5000 bytes
    (lib / "audio" / "music" / "a.mp3").write_bytes(data)
    (lib / "video" / "v.mp4").write_bytes(data)

    items = items if items is not None else [
        MediaItem(rel_path="audio/music/a.mp3", kind=AUDIO, tier=DIRECT_PLAY,
                  duration_s=12.0, title="A song", size_bytes=len(data)),
        MediaItem(rel_path="video/v.mp4", kind=VIDEO, tier=DIRECT_PLAY,
                  duration_s=30.0, title="A video", size_bytes=len(data)),
        MediaItem(rel_path="video/bad.mkv", kind=VIDEO, tier=REJECTED,
                  duration_s=30.0, title="Rejected",
                  reasons=["MKV container: Safari will not play it"],
                  remediation='ffmpeg -i "bad.mkv" -c:v libx264 ...'),
        MediaItem(rel_path="audio/music/odd.opus", kind=AUDIO, tier=CAVEATS,
                  duration_s=9.0, title="Odd", reasons=["Opus"],
                  remediation='ffmpeg -i "odd.opus" -vn -c:a aac ...'),
    ]
    manifest = Manifest(library_path=str(lib), generated_at=time.time(), items=items)
    mp = manifest_path_for(lib)
    mp.parent.mkdir(parents=True, exist_ok=True)
    manifest.save(mp)

    import re as _re

    def _set(text: str, key: str, value: str) -> str:
        """Replace a whole media-block line — a partial replace would leave the
        trailing comment glued to the value and YAML would read it as a string."""
        new, n = _re.subn(rf"(?m)^(  {key}:).*$", rf"\1 {value}", text, count=1)
        assert n == 1, f"policies.yaml has no media key {key!r}"
        return new

    src = (ROOT / "policies.yaml").read_text(encoding="utf-8")
    src = _set(src, "enabled", "true" if enabled else "false")
    src = _set(src, "video_enabled", "true" if video else "false")
    src = _set(src, "max_concurrent_video", str(cap))
    src = _set(src, "library_path", str(lib))
    pol = tmp_path / "policies.yaml"
    pol.write_text(src, encoding="utf-8")

    monkeypatch.setenv("LIBRARYBOX_POLICIES", str(pol))
    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    cfg = Config.load()

    class _R:
        def search(self, q, corpus, top_k=6):
            return [Chunk("passage", "h.zim", "T", "S", "/kiwix/h/A/T")]

    class _M:
        def generate(self, messages, max_tokens):
            return "answer [1]"

    store = JobStore(str(tmp_path / "jobs.db"))
    worker = Worker(store, Policies.load(str(pol)), _R(), _M())
    return create_app(cfg, worker=worker, start_loop=False), worker, lib


def _login(client, name="alice"):
    client.post("/api/auth/enroll", json={"username": name, "password": "correct-horse"})


def test_range_request_returns_206_with_correct_bytes(tmp_path, monkeypatch):
    app, _, lib = _media_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        _login(c)
        full = c.get("/media/audio/music/a.mp3")
        assert full.status_code == 200
        assert len(full.content) == 5000
        assert full.headers["accept-ranges"] == "bytes"

        r = c.get("/media/audio/music/a.mp3", headers={"Range": "bytes=10-19"})
        assert r.status_code == 206
        assert r.content == b"0123456789"
        assert r.headers["content-range"] == "bytes 10-19/5000"
        assert r.headers["content-length"] == "10"

        tail = c.get("/media/audio/music/a.mp3", headers={"Range": "bytes=-10"})
        assert tail.status_code == 206 and len(tail.content) == 10

        bad = c.get("/media/audio/music/a.mp3", headers={"Range": "bytes=99999-"})
        assert bad.status_code == 416


def test_rejected_file_is_never_served_or_listed(tmp_path, monkeypatch):
    app, _, _ = _media_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        _login(c)
        listing = c.get("/api/media/library?folder=video").json()
        assert [i["rel_path"] for i in listing["items"]] == ["video/v.mp4"]
        assert c.get("/media/video/bad.mkv").status_code == 404


def test_caveats_file_is_offered_with_its_reasons(tmp_path, monkeypatch):
    app, _, _ = _media_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        _login(c)
        items = c.get("/api/media/library?folder=audio/music").json()["items"]
        odd = next(i for i in items if i["rel_path"].endswith("odd.opus"))
        assert odd["tier"] == CAVEATS and odd["caveats"] == ["Opus"]


def test_video_cap_returns_a_human_message_not_a_raw_503(tmp_path, monkeypatch):
    app, _, _ = _media_app(tmp_path, monkeypatch, cap=2)
    with TestClient(app) as c:
        _login(c)
        toks = []
        for _ in range(2):
            r = c.post("/api/media/video/slot", params={"rel_path": "video/v.mp4"})
            assert r.status_code == 200
            toks.append(r.json()["token"])
        busy = c.post("/api/media/video/slot", params={"rel_path": "video/v.mp4"})
        assert busy.status_code == 503
        body = busy.json()
        assert body["ok"] is False
        assert body["message"] == BUSY_MESSAGE
        assert "download" in body["message"].lower(), "offers the airtime-saving option"
        assert body["in_use"] == 2 and body["capacity"] == 2

        # M1: audio and the portal are untouched by a saturated video cap.
        assert c.get("/media/audio/music/a.mp3",
                     headers={"Range": "bytes=0-9"}).status_code == 206
        assert c.get("/").status_code == 200
        assert c.get("/api/forms").status_code == 200

        c.delete(f"/api/media/video/slot/{toks[0]}")
        assert c.post("/api/media/video/slot",
                      params={"rel_path": "video/v.mp4"}).status_code == 200


def test_saturated_media_does_not_block_answering(tmp_path, monkeypatch):
    """M1(c/d): the knowledge path keeps working while media is at capacity."""
    app, worker, _ = _media_app(tmp_path, monkeypatch, cap=1)
    with TestClient(app) as c:
        _login(c)
        assert c.post("/api/media/video/slot",
                      params={"rel_path": "video/v.mp4"}).status_code == 200
        assert c.post("/api/media/video/slot",
                      params={"rel_path": "video/v.mp4"}).status_code == 503
        jid = worker.process(Intake("u1", "medical", "triage",
                                    {"symptom": "fever"}, consent_egress=True))
        assert jid
        r = c.post("/api/intake", json={"domain": "general", "subintent": "info",
                                        "fields": {"question": "what is a solar panel"}})
        assert r.status_code == 202


def test_media_disabled_hides_everything_but_never_breaks_the_box(tmp_path, monkeypatch):
    app, worker, _ = _media_app(tmp_path, monkeypatch, enabled=False, video=False)
    with TestClient(app) as c:
        _login(c)
        assert c.get("/api/media/config").json()["enabled"] is False
        assert c.get("/api/media/library").status_code == 404
        assert c.get("/media/audio/music/a.mp3").status_code == 404
        assert c.get("/").status_code == 200
        assert c.post("/api/intake", json={"domain": "general", "subintent": "info",
                                           "fields": {"question": "q"}}).status_code == 202


def test_missing_manifest_degrades_media_only(tmp_path, monkeypatch):
    """M1(c): no manifest on disk must not stop the box booting or answering."""
    app, _, lib = _media_app(tmp_path, monkeypatch)
    manifest_path_for(lib).unlink()
    with TestClient(app) as c:
        _login(c)
        assert c.get("/").status_code == 200
        assert c.get("/api/media/library").json()["items"] == []
        assert c.post("/api/intake", json={"domain": "general", "subintent": "info",
                                           "fields": {"question": "q"}}).status_code == 202


def test_admin_is_operator_only_and_carries_remediation(tmp_path, monkeypatch):
    app, _, _ = _media_app(tmp_path, monkeypatch)
    with TestClient(app) as c:
        _login(c, "operator1")                     # first user is operator
        admin = c.get("/api/media/admin")
        assert admin.status_code == 200
        body = admin.json()
        assert body["counts"]["rejected"] == 1 and body["counts"]["caveats"] == 1
        rejected = next(p for p in body["problems"] if p["rel_path"].endswith(".mkv"))
        assert "ffmpeg -i" in rejected["remediation"]
        assert rejected["reasons"]
        assert body["slots"]["capacity"] == 2
        assert "available_bytes" in body["storage"]
    with TestClient(app) as c2:
        _login(c2, "operator1")
        c2.post("/api/auth/logout")
        c2.post("/api/auth/enroll", json={"username": "bob", "password": "correct-horse"})
        assert c2.get("/api/media/admin").status_code == 403


def test_m1a_media_serving_modules_never_reach_the_knowledge_path():
    """M1(a) as an import-graph fact, not a promise: no media serving module
    may reference the queue, the dispatcher, or the retriever."""
    forbidden = ("import worker", "from worker", "import dispatcher",
                 "from dispatcher", "librarybox.retrieve", "librarybox.queue_worker",
                 "qdrant", "JobStore", "Intake(")
    for name in ("media.py", "media_index.py", "media_config.py",
                 "media_serve.py", "media_api.py", "stations.py"):
        src = (ROOT / "librarybox" / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in src, f"{name} reaches the knowledge path via {token!r}"


def test_m3_no_transcoding_in_the_serving_path():
    """M3: the only permitted ffmpeg use is stream-COPY cover art at index
    time. No serving module may invoke an encoder at all."""
    for name in ("media_api.py", "media_serve.py", "stations.py", "media.py"):
        src = (ROOT / "librarybox" / name).read_text(encoding="utf-8")
        assert "subprocess" not in src, f"{name} shells out on the serve path"
    index_src = (ROOT / "librarybox" / "media_index.py").read_text(encoding="utf-8")
    for encoder_flag in ("libx264", "-crf", "libmp3lame", "-b:a"):
        assert encoder_flag not in index_src.split("REMEDIATION")[0], \
            "the indexer must never invoke an encoder (M3)"


def test_installer_scaffolds_empty_folders_with_instructions():
    """Task D5. The installer itself is gated (network-facing phases), so this
    checks the script's content statically; that the folders actually appear is
    a needs-hardware item for the first real run."""
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "phase_media()" in src
    for folder in ("audio/music", "audio/spoken", "video", "stations"):
        assert folder in src, f"installer does not create {folder}"
    # The README an operator meets at the moment they copy files in.
    assert "README.txt" in src
    assert "ffmpeg -i" in src and "-movflags +faststart" in src
    assert "-profile:v main" in src
    assert "ON YOUR OWN COMPUTER" in src, "must say the box does not convert (M3)"
    assert ".mkv" in src and "Safari refuses" in src
    # M2: the two different questions, only one of which the box can answer.
    assert "SHARED, INSTITUTIONAL network" in src
    # M2: no acquisition path anywhere in the installer's media phase.
    media_phase = src.split("phase_media()")[1].split("\n# ====")[0]
    for token in ("curl http", "wget", "yt-dlp", "torrent"):
        assert token not in media_phase, f"installer media phase fetches content: {token}"


def test_nginx_video_extension_list_cannot_drift_from_the_indexer():
    """The cap's extension list lives in nginx AND in librarybox.media. The
    installer templates it from Python at install time; this asserts the
    hardcoded FALLBACK also still matches, because two lists that agree today
    are the next silent divergence."""
    from librarybox.media import VIDEO_EXTS, video_ext_pattern

    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    m = re.search(r'MEDIA_VIDEO_EXTS_FALLBACK="([^"]+)"', src)
    assert m, "installer has no fallback video extension list"
    fallback = set(m.group(1).split("|"))
    assert fallback == {e.lstrip(".") for e in VIDEO_EXTS}, (
        "librarybox-install.sh MEDIA_VIDEO_EXTS_FALLBACK has drifted from "
        f"librarybox.media.VIDEO_EXTS: {fallback ^ {e.lstrip('.') for e in VIDEO_EXTS}}"
    )
    assert m.group(1) == video_ext_pattern(), "fallback must be the emitted form"
    # And it must actually template from Python, not just carry a literal.
    assert "video_ext_pattern()" in src


def test_video_cap_is_box_wide_and_audio_is_uncapped():
    """The nginx zone must count connections box-wide, and the cap must apply
    to video only — audio is cheap and deliberately uncapped."""
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "limit_conn_zone $server_name zone=videoconn:1m;" in src, (
        "$binary_remote_addr would cap each phone at N, not the box at N"
    )
    # The string may appear in the comment explaining why it is wrong; what
    # matters is that no zone is actually keyed on it.
    zones = re.findall(r"^\s*limit_conn_zone\s+(\S+)", src, re.M)
    assert zones and all(z == "$server_name" for z in zones), zones
    # video location: regex, capped
    assert "location ~* ^/media/(?<videopath>" in src
    assert "limit_conn videoconn ${MEDIA_MAX_VIDEO};" in src
    # audio location: prefix, no cap and no rate limit
    # Close on a line-level brace: `}` also appears inside ${MEDIA_PATH}.
    after = src.split("location /media/ {", 1)[1]
    audio_block = after.split("\n    }", 1)[0]
    assert "limit_conn" not in audio_block, "audio must not be capped"
    assert "limit_rate" not in audio_block, "audio must not be rate-limited"
    assert "sendfile on;" in audio_block, "static serving stays static"


def test_nginx_503_is_not_rewritten_to_200():
    """A <video> that asked for bytes and got HTML fails whatever the status;
    rewriting to 200 only makes a range response lie."""
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "error_page 503 /media-busy.html;" in src
    assert "error_page 503 =200" not in src


def test_the_cap_has_one_source_of_truth_with_headroom():
    """policies.yaml is authoritative; nginx sits above it so a granted slot is
    never pre-empted by the backstop."""
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "derive_media_settings" in src
    assert "max_concurrent_video" in src, "installer must read the policy value"
    assert 'MEDIA_MAX_VIDEO="${MEDIA_MAX_VIDEO:-}"' in src, "no independent default"
    assert "MEDIA_APP_CAP + MEDIA_CAP_HEADROOM" in src
    assert _called_in_phase_web(src), "derive_media_settings must run in phase_web"


def _called_in_phase_web(src: str) -> bool:
    start = src.index("phase_web() {")
    body = src[start:src.index("\n}", start)]
    return re.search(r"^\s*derive_media_settings\b", body, re.M) is not None


def test_installer_media_priority_and_limits_are_present_but_gated():
    """M1(b): media below portal/dispatcher. Applying it is confirm()-gated
    because it is network-facing."""
    src = (ROOT / "librarybox-install.sh").read_text(encoding="utf-8")
    assert "limit_rate" in src and "limit_conn" in src
    assert "sendfile on;" in src and "Accept-Ranges bytes" in src
    assert "error_page 503" in src, "a raw 503 reads as a broken box"
    assert "tc qdisc add" in src
    before_tc = src.split("tc qdisc add")[0].split("phase_media()")[-1]
    assert 'confirm "' in before_tc, \
        "the tc change must sit behind a confirmation prompt (network-facing)"
    assert "traffic-priority" in before_tc
    assert "airtime_mode=1" in src


def test_m2_nothing_fetches_content():
    """M2: the box never downloads, fetches, syncs, or bundles media."""
    for name in ("media.py", "media_index.py", "media_config.py",
                 "media_serve.py", "media_api.py", "stations.py"):
        src = (ROOT / "librarybox" / name).read_text(encoding="utf-8")
        for token in ("urllib.request", "requests.get", "http://", "https://",
                      "yt-dlp", "youtube", "torrent"):
            assert token not in src, f"{name} contains a fetch path: {token!r}"


def test_station_endpoint_returns_a_clock_position(tmp_path, monkeypatch):
    items = [
        MediaItem(rel_path="audio/music/a.mp3", kind=AUDIO, tier=DIRECT_PLAY,
                  duration_s=100.0, title="A", size_bytes=10),
        MediaItem(rel_path="audio/music/b.mp3", kind=AUDIO, tier=DIRECT_PLAY,
                  duration_s=100.0, title="B", size_bytes=10),
    ]
    app, _, _ = _media_app(tmp_path, monkeypatch, items=items)
    with TestClient(app) as c:
        _login(c)
        r = c.get("/api/media/stations/music/now")
        assert r.status_code == 200
        body = r.json()
        assert body["station"] == "music"
        assert body["track"].startswith("audio/music/")
        assert 0 <= body["offset_s"] < 100.0
        assert body["cycle_length_s"] == 200.0
        assert body["src"] == "/media/" + body["track"]
        assert c.get("/api/media/stations/nope/now").status_code == 404
