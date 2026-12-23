# Pi trip checklist — what only hardware can settle

Things that cannot be resolved from a laptop, collected so one trip to the
hardware settles all of them. Ordered by what blocks the most downstream work.

Each item says what to do, what to record, and what the answer changes. If an
item comes back different from what the repo assumes, that is a finding, not a
formality — write it down even when it matches.

---

## 1. Does media actually stay out of the way? (M1 — needs-hardware)

The queue separation is absolute and enforced by an import-graph test: no media
module may reference the worker, the dispatcher, `JobStore`, the queue, or
Qdrant. That part needs no hardware.

The **process** separation is a different claim, and it is currently unproven.
In production nginx serves `/media/` directly from disk with `sendfile` and
never proxies it, so media bytes never enter the app process. But that nginx
location is **staged, not applied** — it lives in `librarybox-install.sh` behind
the network gate, and neither the bench nor the test suite has ever run it. So
"process separation holds in production" rests on the one component nothing has
exercised. It has the same status as the airtime number below, and should be
checked on the same trip rather than assumed because the config exists.

**Do:** run the network + web phases, enable media, then
`python -m librarybox.media_bench --streams 4` from a second machine on the AP,
plus a real phone streaming.

**Record:** portal page-load median/p95 and answer latency, idle vs under load,
with nginx in front. Compare against the app-tier bench numbers
(portal 1.1 → 2.7 ms median with four in-process streams).

**Changes:** whether M1(b) is satisfied by configuration or needs the `tc`
classes to actually be applied. Also settles whether the `tc` step should stop
being optional.

---

## 2. Video cap — decided in software, one number left to measure

The cap design is now settled and implemented; what remains is a measurement
that sets one constant.

**What was decided** (see `librarybox-install.sh` and `librarybox/media.py`):

- **Two enforcement points, two different jobs.** The app tier is *admission
  control*: the portal asks "can I start?" before it renders a player, so a
  refusal is a human sentence with a download offer, delivered as HTML to a
  top-level navigation where HTML is the right answer. nginx `limit_conn` is a
  *radio backstop*: a real 503, no status rewrite, firing only for something
  that bypassed admission control.
- **nginx sits above the app cap** by `MEDIA_CAP_HEADROOM` (default 2), so a
  viewer legitimately granted a slot is never 503'd by a race, and the app-tier
  slot bookkeeping stays load-bearing rather than vestigial.
- **The zone is box-wide**: `limit_conn_zone $server_name`. Keying on
  `$binary_remote_addr` capped each phone at N while the box served N×phones,
  which is not what `max_concurrent_video` means.
- **Split by extension, not folder.** Folder discipline belongs to the operator,
  and a video dropped in an audio folder would serve uncapped — failing open on
  exactly the contention M1/M5 exist to prevent. Extension matching fails
  closed: an audio-only `.mkv` gets capped, which is rare and mild.
- **`error_page 503` no longer rewrites to 200.** A `<video>` that asked for
  bytes and got HTML fails whatever the status, so the rewrite only made a range
  response lie about what it was.
- **One source of truth.** `media.max_concurrent_video` in `policies.yaml` is
  authoritative; the installer templates the nginx number from it, and the video
  extension list is templated from `librarybox.media.VIDEO_EXTS` (with a test
  asserting the fallback literal has not drifted).

### The one measurement: connections per viewer

The headroom constant assumes roughly one connection per active viewer. That is
an assumption, and it is five minutes of observation to replace with a number.
Media players open, abandon and re-open connections during seeks, and a phone
that backgrounds a tab may hold one open or drop it.

With whatever phones will actually be on the box, record the connections
observed per active viewer in each state (`ss -tn state established '( sport = :80 )' | wc -l`,
or nginx `stub_status`, minus a baseline):

| Client / state | Playing | Paused | Backgrounded tab | Mid-seek | Walked out of range |
|---|---|---|---|---|---|
| iPhone / Safari | | | | | |
| Android / Chrome | | | | | |
| (other) | | | | | |

**Changes:** if the worst-case multiplier is greater than 1, `MEDIA_CAP_HEADROOM`
must rise to at least `app_cap × (multiplier − 1) + 2`, or the backstop will
start pre-empting legitimately admitted viewers — the exact failure the headroom
exists to prevent. Record the number even when it is 1; that is the finding that
justifies the default.

**Also confirm while you are there:** that a real 503 from the video location
serves `media-busy.html` (it is marked `internal;`), and that audio streams are
genuinely unaffected while video is at the cap.

---

## 3. Confirm the media profile defaults

`librarybox/media_config.py` carries the per-profile table as
`provisional_unconfirmed`: household video on / cap 4, school on / 3, clinic and
village off / 2. These came from the brief and were implemented verbatim rather
than assumed correct.

**Do:** run a realistic session per profile and see whether the cap is the right
number for the hardware.

**Changes:** flip `PROFILE_DEFAULTS_STATUS` to confirmed, or change the numbers.
Nothing else depends on it, so this is cheap to settle and cheap to defer.

---

## 4. Power: the media load case (A4/A6)

The power model assumes idle-plus-occasional-inference. Sustained Wi-Fi TX plus
NVMe reads is a materially different duty cycle and will likely dominate daily
Wh in a media-enabled deployment.

**Do:**

```bash
python -m librarybox.measure --out power.csv --phase media_audio --streams 4 --seconds 300 --watts <meter>
python -m librarybox.measure --out power.csv --phase media_video --streams 2 --seconds 300 --watts <meter>
```

**Until those rows exist with real meter readings, the profiler must not present
media-inclusive numbers as measured.**

---

## 5. The bench-install unknowns

From `INSTALL-PI-TEST.md` §10, all of which are "record a number" rather than
"solve a problem":

- `gemma4:e2b` real on-disk size (`ollama list`) — the ~7.2 GB figure is
  unconfirmed and may be a cross-up.
- Whether the `gemma4:e2b` tag still resolves upstream (tags drift).
- Whether `sentence-transformers`/torch installs cleanly on Trixie arm64, and
  what it costs in disk and time. Needed only for an `e5` index. If it does not
  install, the installer now resolves that as a decision rather than skipping
  it: accept the portal-only posture, or abort. Record which you took and what
  the install cost — that number decides whether e5 on a Pi is realistic at all.
- Real ZIM corpus size and index build time.
- The Qdrant release URL shape and target triple, or use the staged tarball.
- `kiwix-manage … add` syntax for the shipped version.
- Whether the app unit settles rather than crash-loops while Qdrant starts
  (`LIBRARYBOX_REQUIRE_LIVE_TAGS=1` makes startup depend on it).
- End-to-end Kiwix tap-through from a source link (I12b) with real ZIMs. On a
  fixture rig the envelope renders but the link 404s.

---

## 6. Things a real corpus gates, not the trip itself

Listed so nobody mistakes them for hardware problems:

- **Retrieval floors** must be recalibrated on the production index before
  medical use (`python -m librarybox.calibrate`, status → `calibrated_real`).
- **The sentence-support threshold** likewise, and note the fixture-derived e5
  margin is thin (supported min 0.8622 vs unsupported max 0.8548), so treat its
  flags as checkability aids rather than verdicts.
- **Real ZIM indexing is now wired** (`--zim PATH --domain TAG`, with
  `--limit N` for a smoke run). Bring at least one real archive to the trip: it
  is what turns the I12b smoke test from "the envelope renders" into an actual
  tap-through, and it is what makes the disk/time numbers in §5 real rather
  than measured against 11 fixture articles.
  The **book name** coupling is closed in software: the indexer records
  `archive -> corpus tag` next to the ZIMs, and the installer sets those names
  in `library.xml`, so the link builder and the served name read one source
  (`librarybox.kiwix_library`, with a test asserting every generated name is a
  tag the link builder emits). Nothing to check by hand — but if a link does
  404, look for a `librarybox-books.json` that never travelled with the ZIMs.
