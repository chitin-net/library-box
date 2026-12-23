# Library Box — common install (Pi and x86)

Ollama, Qdrant, Kiwix, the portal, and the dispatcher are the same on every
architecture. The payload (ZIMs + Qdrant collection) is little-endian files.

## Memory tiers (I14)

Memory capacity is detected, never assumed — see `docs/design/HANDOFF.md` §0 I14 for the
full invariant. In short: `python -m librarybox.preflight.memtier --record`
measures usable memory at install and records the result as a *tier*
(`tier-4g` / `tier-8g` / `tier-16g`, boundaries in `policies.yaml`
`hardware.memory_tiers`) in the deployment profile; the service re-verifies
the detected tier against the recorded one at every start; and a mismatch (a
board swap, a cgroup change) is a drift condition that refuses to start
rather than run on stale settings. Nothing below in this doc hardcodes a RAM
number for that reason — it points at the tier's posture in `policies.yaml`
instead.

## Ollama

1. Install, then write `/etc/systemd/system/ollama.service.d/override.conf`:

```
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
Environment="OLLAMA_KEEP_ALIVE=5m"
```

2. `systemctl daemon-reload && systemctl restart ollama` — **restart**, not
   only `enable --now` (a running unit keeps `127.0.0.1`).
3. Confirm `ss -tln | grep 11434` shows `*:11434`.
4. Do **not** set `OLLAMA_MODELS` on a fresh install.
5. `num_ctx`, `keep_alive`, and the pinned model tag are not hand-set — they
   come from the deployment profile's recorded memory tier (I14, see the
   Memory tiers section below). `pi5-local-ai-server.md` records the
   measurement that produced the `tier-8g` numbers.
6. If you launch a pull via `systemd-run`, pass `--setenv=HOME=/root`.

## Models

Model tag, `num_ctx`, `keep_alive`, and `OLLAMA_MAX_LOADED_MODELS` are
per-tier in `policies.yaml` `hardware.postures.<tier>` — never chosen by
reading the machine's RAM off a doc table. `python -m
librarybox.preflight.memtier` detects the installed tier and prints it;
`--record` writes it to the deployment profile, and every capacity-dependent
setting downstream is read from that tier's posture, not re-derived from RAM.

| Tier | Model tag | Notes |
|---|---|---|
| `tier-4g` | `null` (posture: `local_inference_supported: false`) | No local model by default — heartbeat/portal-only, or choose and measure one deliberately |
| `tier-8g` | `gemma4:e2b` | Measured fit at `num_ctx=1024`; see `pi5-local-ai-server.md` |
| `tier-16g` | `null` (choose and measure) | Do not inherit the `tier-8g` pin — a `tier-16g` posture is deliberately unset until measured on that tier |
| (any tier) | `qwen3:0.6b` heartbeat | Never used for medical |

Optional: raise `max_loaded_models` in the tier's posture so the heartbeat
model can stay warm alongside the pinned model.

## App

Stage ZIMs + Qdrant collection into `$STAGE_DIR`, then run
`librarybox-install.sh --role serving|single-box`. Portal lives in `public/`.
Set `ANTHROPIC_API_KEY` and `LIBRARYBOX_SPEND_CAP_USD` only if the cloud
tier should send. Default spend cap is 0 (no remote spend).

## AP security

`AP_SECURITY=wpa2` is the **default** for `onboard_ap`. The app's identity
model is username/password self-enrollment, so an open radio would put login
credentials on the air in cleartext — that undercuts invariant I8 (inbox
privacy). When `AP_PASSPHRASE` is left unset, the network phase generates a
16-character passphrase at run time and writes it to
`/opt/librarybox/ap-passphrase.txt` (root-only, mode 600). The install
summary tells you where to find it; read that file to hand operators the
join password — the installer never prints the passphrase itself.

`AP_SECURITY=open` still exists, but only for deployments with **no login**
at all — a read-only kiosk or public info hotspot. Requesting it triggers an
interactive confirmation prompt at network-phase time (logged and
auto-accepted under `--yes`, same as the script's other gated prompts), so
choosing it is always a visible, deliberate downgrade.

`AP_MODE=external_router` (the `wired-ap` serving role) hands the
radio to a separate router — this script has no way to configure that
router's Wi-Fi security. **You must set the router itself to WPA2-PSK.**
The installer only prints a reminder; it cannot enforce it.

## Operator recovery

For a clinic deployment set `LIBRARYBOX_OPERATOR_MODE=provisioned` and run
`python -m librarybox.identity provision-operator` during setup — see
[`operator-recovery.md`](operator-recovery.md) for all three recovery layers,
including the physical-console last resort.

## Languages

Missing medical/legal/WASH/first-aid answers in a user's language are fixed by
installing a language-specific ZIM pack — **never** by enabling machine
translation for those domains (I10). See
[`multilingual-medical.md`](multilingual-medical.md).

## Retrieval score floors (I2)

The retriever refuses medical queries on the real e5 embedder until
`retrieval_floors.yaml` carries `status: calibrated_real` floors derived from
the production index — run `python -m librarybox.calibrate` after building the
real index. Fixture-derived floors are marked `provisional_fixture` and only
warn for non-medical domains.

## Answer provenance (I11 / I12 / I13)

- **No computed medical doses (I11), at any tier.** Dosing intent on a medical
  form (deterministic markers, the `dose_question` field, or drug+number)
  returns the archive's cited dosing reference, never a computed number, and
  is never escalated. An output guard also redacts dose-like patterns from any
  medical answer — local or remote — unless the dose text appears verbatim in
  a retrieved chunk. Extend `classifiers.dosing_markers` /
  `dosing_drug_names` in `policies.yaml` per site formulary.
- **Every answer declares its basis (I12).** Answers with retrieval carry a
  "Sources on this device" list with on-box Kiwix links; invalid `[n]`
  citations are stripped; sourceless answers are labeled "not from a source on
  this device". Sentence-level support checking (`verify_support` profiles)
  needs a threshold in `retrieval_floors.yaml` — run
  `python -m librarybox.calibrate --support-only`. Like the retrieval floors,
  the threshold is `provisional_fixture` until re-derived from the production
  archives; that calibration is a remaining gate before medical deployment.
  Note the fixture-derived e5 margin is THIN (supported min 0.8622 vs
  unsupported max 0.8548): e5-small weakly separates plausible-but-absent
  claims, so treat the flags as checkability aids, not truth verdicts.
- **Remote answers carry reachable evidence (I13).** Escalation with on-box
  chunks is RAG-over-remote and re-validated locally; without on-box sources
  the remote call uses web search and quoted excerpts travel back into the
  inbox. Every answer carries a `grounding_mode`
  (`local_archive` / `local_general` / `remote_on_local_sources` /
  `remote_web_sourced` / `remote_general`); the portal renders
  `remote_general` as the weakest tier and keeps upgraded answers next to the
  local preliminary. Live web-search behavior is unverified until a session
  with connectivity and a spend cap is authorized.

## How the portal shows an answer's basis

`portal-confidence-mockup.html` is the rendering reference; `public/index.html`
implements it. The pipeline emits a **render model** per answer
(`librarybox.provenance.build_render_model`, served as `render` on the inbox
API) and the portal renders it structurally — it never re-splits sentences or
parses answer text, so the display cannot drift from what the verifier decided
and model output cannot become markup.

Rules the rendering must keep (they are covered by tests, not just convention):

- **No green, and no "verified" affordance anywhere.** Teal states the *basis*
  ("grounded — you can open the source"), never correctness. A citation lets a
  reader check an answer; it never proves the answer right.
- **Asymmetric.** Neutral is the default; a clean answer carries zero
  per-sentence marks. Only `advisory` (and, later, `contradicted`) is marked.
- **Colour is never alone.** Every state is colour + glyph + text label +
  shape, so it survives greyscale, colour-blindness, and a screen reader.
- **Three separate families, never merged:** basis badge (answer level),
  sentence support (inline chip), dose removal (its own slate notice — a
  deliberate removal, not a confidence level).
- **The tap-through is the point.** `Open on this device` links to the on-box
  Kiwix original and stays the most prominent control; returned web URLs are
  shown as text marked unreachable offline, never as the sole evidence.

`contradicted` is wired end to end but **nothing emits it today** — cosine
similarity cannot tell "unsupported" from "contradicted". It lights up when an
entailment verifier lands, with no front-end change. Sentence support is
advisory: a hint to go read the source, never a gate that suppresses text.

Portal tests: `.venv/bin/pytest tests/test_render_model.py tests/test_portal_seam.py`
(the latter renders real pipeline output through the shipped portal code via
`node`, no node_modules required).

## Bench install from scratch

[`../INSTALL-PI-TEST.md`](../INSTALL-PI-TEST.md) walks a Pi 5 from bare board
to a working test rig, with checkpoints and the known gaps marked.
[`pi-trip-checklist.md`](pi-trip-checklist.md) collects everything that can
only be settled with the hardware powered on, so one trip closes all of it.

The serving node runs **`uvicorn serve:app`**, not `app:app` — the latter has
no worker wired and answers 503 to every question. See `serve.py`.

## Portal-only nodes

Serving a real (e5) index needs `sentence-transformers` on the box. If you
decline that install, the installer resolves the choice rather than skipping
it: either abort, or configure an explicitly **portal-only** node
(`LIBRARYBOX_EMBEDDER=hash` + `LIBRARYBOX_PORTAL_ONLY=1`). Such a node serves
the archives, media and general questions, and **refuses ground-or-refuse
domains** (medical, WASH, dosing, safety-critical) with a plain explanation.
Every answer it *does* give carries a limited-search caveat, because those
answers are searched with a stand-in embedder and would otherwise be
indistinguishable from a fully set-up box's. The caveat is about coverage —
what may have been missed — not about the quotes, which are still real.

Rebuilding the index with `hash` to dodge the dependency is not a supported
workaround, and `serve.py` refuses to start on that combination: the retrieval
score floors (I2) were calibrated in the e5 embedding space, so on a hash
collection "no relevant match" stops meaning anything and ground-or-refuse
degrades silently.

## Media library (optional)

Off by default. `sudo ./librarybox-install.sh --role serving --phase media`
creates the EMPTY `audio/`, `video/`, and `stations/` folders under
`library_path` with a `README.txt` in each stating the codec rules and the
ffmpeg command, then offers (gated, network-facing) the `tc` priority class
that puts media below portal and dispatcher traffic. See
[`media.md`](media.md) for the full feature, and note the box ships no content
and never converts files.

## Dispatcher

`python -m librarybox.queue_worker` drains local jobs. The dispatcher
`run_forever` loop is optional and only useful with a key + spend cap +
reachable uplink. Local RAG never waits on the dish (A1).
