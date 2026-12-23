# Media library (M1–M5)

An operator-supplied media library: passive listening "stations", on-demand
playback, and download-to-device. It exists because the box is a knowledge
appliance deployed to whoever needs it, and a household riding out a four-day
outage needs generator repair guidance, first-aid reference, **and** something
to keep children occupied. Disaster radio has always been half information,
half company. Media is a first-class feature with a hard subordination rule,
not a bolt-on and not an apology.

## The rules, in one place

- **M1 — media never preempts knowledge.** No media path enters the generation
  queue or touches Qdrant (enforced as an import-graph test, not a promise).
  Media sits in a lower `tc` class than portal and dispatcher traffic and is
  rate-limited in nginx. Answering may degrade media; the reverse is a defect.
- **M2 — the box ships no content.** Empty folders, zero files, no fetch path
  of any kind. The device's posture is a NAS or a USB drive: the operator
  supplies content they own, and the box makes no determination about their
  right to it. There are deliberately no consent walls or licence checks —
  that machinery would be theatre and would imply a duty this project cannot
  discharge.
- **M3 — no transcoding on the box.** Ever, for any reason. Incompatible files
  are diagnosed and excluded, never converted. The only exceptions are text /
  metadata: SubRip → WebVTT, and cover-art extraction by stream copy.
- **M4 — compatibility is diagnosed, not guessed.** Everything is probed before
  it is offered. A file that will not play is never listed as playable; it is
  listed as rejected with the reason and the exact command to fix it.
- **M5 — opt-in and profile-scoped.** Media is off unless enabled; video is
  gated separately from audio; the concurrency cap comes from the deployment
  profile.

## Enabling it

```yaml
media:
  enabled: true
  profile: household        # household | school | clinic | village
  audio_enabled: true
  video_enabled: false      # separate gate — a different resource class
  max_concurrent_video: 4
  allow_download: true
  library_path: /srv/media
  stations:
    - name: music
      folder: audio/music
      mode: shuffled
    - name: stories
      folder: audio/spoken
      mode: sequential      # spoken word must never be shuffled
```

Profile defaults (**provisional — awaiting confirmation**, see
`librarybox/media_config.py`):

| Profile | video | cap | why |
|---|---|---|---|
| household | on | 4 | few devices, mostly-idle box |
| school | on | 3 | push downloads hard; a second AP beats throttling |
| clinic | off | 2 | audio stations on; video opt-in per site |
| village | off | 2 | same |

Validation refuses: a station folder that does not exist or holds no
`direct_play` audio, `video_enabled: true` with `enabled: false`, a cap below
1, an unknown profile or station mode, and duplicate station names. A missing
`media:` block is not an error — it means off, with documented defaults.

## What plays

Target client: a low-end Android phone and an iPhone on default Safari.

| Tier | What | Behaviour |
|---|---|---|
| `direct_play` | MP3; AAC/m4a; H.264 baseline/main ≤ L4.0 + AAC in MP4 **with faststart** | offered normally |
| `caveats` | Opus, FLAC, Vorbis, WAV; H.264 high profile or > L4.0; MP4 without faststart | offered, flagged with the reason |
| `rejected` | any MKV (Safari refuses it regardless of contents), AV1, HEVC/H.265, VP9, WMV, unparseable files | never offered |

Rejected files appear **only** in the operator admin view, each with:

```
ffmpeg -i "input.mkv" -c:v libx264 -profile:v main -crf 23 \
       -c:a aac -b:a 128k -movflags +faststart "output.mp4"
```

Run that on your own computer — never on the box (M3) — then copy the result in
and press **Rescan library**.

## Stations

A station is a derived clock over static files, not a broadcast stream. There
is no Icecast, no Liquidsoap, no encoder: Wi-Fi multicast is unusable in
practice, so a "broadcast" would still be one unicast connection per listener —
no airtime saved — while costing on-box re-encoding (M3) and losing
pause/seek/resume, which matters when a listener has to stop and talk to
someone in the room.

Position is `(now - cycle_epoch) % cycle_length_s`. The client fetches
`/api/media/stations/<name>/now` **once** on tune-in, seeks with a byte range,
and self-advances on `ended` using `next`. No polling, no persistent
connection, no per-listener server state. Re-fetching resyncs to live after a
pause. Shuffled stations use a deterministic per-station shuffle so every
listener independently computes the same order.

## Downloads are the point

A download is one transfer, after which playback is local and off the radio
entirely. It is the single largest airtime lever in the feature and is presented
as a peer of Play, never as a hidden fallback. When the video cap is reached the
box says so in a sentence and offers the download instead of failing.

## Operating it

```bash
python -m librarybox.media_index --library /srv/media --rescan   # or the admin button
python -m librarybox.media_bench --streams 4                     # M1 contention check
```

Free space is surfaced in the admin view. There is deliberately no quota
enforcement and no auto-eviction — storage will be dominated by video long
before it is dominated by ZIM archives, and silently deleting an operator's
files is not something this box does.

## Not built, on purpose

- No acquisition path of any kind: no fetch, no torrent, no yt-dlp, no "starter
  pack", no curated public-domain index however well licensed. The clean
  redistributable image is worth more than any bundled content (M2).
- No LLM-driven entertainment (text adventures, quiz generation over the ZIM
  corpus). Plausible later, but it would need its own lowest-priority,
  first-to-shed queue class — the opposite of M1's guarantee if bolted on
  carelessly.
- No interaction with the uplink policy (Addendum A1): media is local-only by
  construction and must never trigger, extend, or hold a dish wake.

## How the video cap actually works

Two enforcement points doing two different jobs:

- **App tier — admission control.** The portal asks `/api/media/video/slot`
  *before* it renders a player. A refusal is a human sentence plus a download
  offer, as HTML, to a top-level navigation. Slots expire, so a phone that walks
  out of range cannot hold one.
- **nginx `limit_conn` — radio backstop.** A real 503 (no status rewrite: a
  `<video>` that asked for bytes and got HTML fails whatever the status). It
  should only fire for something that bypassed admission control, so it is set
  to the app cap **plus headroom** (`MEDIA_CAP_HEADROOM`, default 2).

The nginx zone is keyed on `$server_name`, which counts box-wide;
`$binary_remote_addr` would cap each phone at N while the box served N×phones.
The cap applies to a **video-extension** location, not a folder, because an
operator populates folders like a NAS and a video in an audio folder must not
serve uncapped. `media.max_concurrent_video` in `policies.yaml` is the single
source of truth; the installer templates nginx from it, and the extension list
is templated from `librarybox.media.VIDEO_EXTS`.

One number is still a measurement rather than a decision: connections observed
per active viewer, which sets the headroom. See
[`pi-trip-checklist.md`](pi-trip-checklist.md) §2.

## Needs hardware

The power model in `docs/design/HANDOFF-ADDENDUM-UPLINK.md` §A4 assumes idle-plus-occasional
-inference. Sustained Wi-Fi TX plus NVMe reads is a materially different duty
cycle and will likely dominate daily Wh in a media-enabled deployment. The
harness hook exists:

```bash
python -m librarybox.measure --out power.csv --phase media_audio --streams 4 --seconds 300 --watts <meter>
python -m librarybox.measure --out power.csv --phase media_video --streams 2 --seconds 300 --watts <meter>
```

Until those rows exist with real meter readings, the profiler must not present
media-inclusive numbers as measured.
