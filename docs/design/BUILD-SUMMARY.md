# Library Box — build summary

> **Historical record from August 2026.** Some of this is out of date. In
> particular, the I4 medical dosing gap listed as open below has since been
> closed by a deterministic dosing check (I11): see `match_dosing` in
> `policy.py` and `tests/test_i11_dosing.py`.

**Dates:** 13–14 August 2026  
**Builder:** Grok (xAI), continuing from Claude Chat planning documents  
**Repo:** `Desktop/AI In A Box`  
**Tests:** 97 passing (was 58 after the first build wave; dispatcher/worker `--selftest` still green)

This note is for sharing. It records what was built, what got in the way, how those problems were handled, and what the tree looks like now.

---

## 1. Starting point

The folder was a **planning packet plus a safety skeleton**, not an application.

| Present | Missing |
|---|---|
| `ARCHITECTURE.md`, `HANDOFF.md`, later the uplink and x86 addenda | Indexing, real retrieval, FastAPI, identity, portal |
| `policies.yaml` + `policy.py` (profile table as data) | Durable HTTP intake / inbox |
| `worker.py` + `dispatcher.py` (mocks, `--selftest`) | Crash-safe batch reconciliation, spend cap, tiers |
| `librarybox-install.sh` (Pi-oriented, open AP, `gemma2:2b` default) | Language, ops view, dish power policy, x86 path |

The handoff was explicit: **the invariants are the product.** Features exist so people can reach those invariants without weakening them. The first required confirmations (corpus tags, local model pin, hybrid uplink, laptop-as-serving-node) were given in chat before code moved past P0.

Decisions that steered the build:

- Personal PoC first, hardened toward a remote clinic
- Self-enroll username/password (argon2), not PIN slips
- English default, `multilingual-e5-small` now so a later language pack does not force a re-index
- Cloud / answer-and-upgrade **in v1**
- Hybrid dish policy; solar/battery assumed for **both** compute and Starlink
- Serving node may be a Pi **or** an old laptop; inference may be off-box
- Pi 5 8GB measurements in `pi5-local-ai-server.md` override guesswork about what fits

---

## 2. Work completed (in order)

### P0 — Scaffold

Repo layout (`librarybox/`, `tests/`, `app.py`, `requirements.txt`). SQLite WAL (I7). Startup **I1 tag-contract**: the frozen corpus list, `policies.yaml` `corpus` values, and observed index/fixture tags must be identical or the process refuses to start. A drifted medical tag would otherwise silently refuse every medical query.

### P1 — Index pipeline (runs on a capable machine)

ZIM or HTML fixture → prune disambiguation/list/short pages → `selectolax` clean (keep headings) → wiki chunks (~250–400 tokens, `Title › Section` prefix) vs whole procedures → embed → Qdrant points with `domain`, `source_zim`, `article_title`, `section_path`, `zim_article_url`. Tests use a hash stand-in so a 4 GB laptop can still build a fixture collection. Real index: `python -m librarybox.index --embedder e5`.

### P2 — Retriever + local model

`QdrantRetriever` uses the **same** embedder as the indexer (I5) and a score floor so “no match” is empty, not a random neighbor. Empty medical retrieval → `REFUSED`, and the local model is **never called** (I2). `OllamaLocalModel` is a plain `POST /v1/chat/completions` client — localhost, LAN box, or Hermes. A down endpoint raises; it does not invent an answer.

### P3 — Durable queue (I6)

`POST /api/intake` writes `QUEUED` and returns **202** without waiting. A `QueueWorker` retrieves in parallel and holds a mutex around `generate()`. HTTP never blocks on inference.

### P4 — Identity + inbox (I8)

Self-enroll, session cookie, recovery code shown once, first user is operator, operator password reset. Inbox is session-gated: user B cannot read A’s job by any URL. TTL 30 days (7 for protection-class). “Delete my inbox” wipes that user’s jobs.

### P5 — Portal + forms + consent (I3)

Single-file captive portal (`public/index.html`) so phone splash pages do not fetch a missing JS bundle. D2 form schemas as data. Consent checkbox is rendered **only** when policy egress is `consented`. Protection forms have no control; a forged `consent_egress: true` is stripped at intake. Life-safety keywords still short-circuit to `disaster.acute_life_safety`. Nginx `/api/` prefix is no longer stripped.

### P6 — Dispatcher hardening (I7, F3)

Kill-mid-submit no longer double-sends: jobs stay `SUBMITTING`, the next pass **lists provider batches and matches `custom_id = job_id`**. Spend cap `LIBRARYBOX_SPEND_CAP_USD` (default **0** = no remote spend). Key is `ANTHROPIC_API_KEY` in the environment, never in `policies.yaml`. Tiers: budget / standard / frontier.

### P7 — Language (I10)

Per-user language (`PUT /api/me/language`). Spanish fixture proves non-English retrieval against the same `hesperian` tag. Local-model translation is allowed for general content only. Medical, WASH, legal, first-aid, and protection answers stay in the archive language.

### P8 — Ops, fairness, disclaimers

`GET /api/ops` is operator-only. Under load, **non-medical jobs are shed first**; medical/life-safety are always claimed. Medical/legal answers carry the disclaimer and an uplink indicator.

### Uplink addendum A1 (software only)

Hybrid is the default in `policies.yaml`. Window validation (overlap / too-short) was already in. Added:

- Pluggable dish (`none` / `fake` / gated `starlink_local` / gated relays)
- State machine: OFF / STANDBY / WAKING / ACTIVE / COOLDOWN
- Local RAG never waits on the dish (A1)
- Wake failure commands the dish off and stays local (A2)
- Upgrade queue survives process restart; stale upgrades expire (A3)
- Measurement harness: `python -m librarybox.measure`
- Power profiler with **placeholder** constants (A6). Pi constants will not run against an `x86` deployment (B4)

### x86 addendum B1 (docs + installer hooks)

`HANDOFF-ADDENDUM-X86.md` copied into the repo. `serving.role`: `ap` | `wired-ap` | `kiosk`. Installer detects `pi5` vs `x86`, **fails x86 without AVX2**, skips EEPROM on laptops. Docs: `docs/install-common.md`, `install-pi5.md`, `install-x86.md`, `hardware-compat.md`.

### Model pins (from the Pi 5 8GB write-up)

At the time of this build, model selection was written as a RAM number per
host. Per I14 (`HANDOFF.md` §0, added later), the pin is now per **tier**
in `policies.yaml` `hardware.postures`, detected at install rather than
hardcoded — the table below is kept as the historical record of the
measurement that produced the `tier-8g` pin.

| Host measured | Tag | Why |
|---|---|---|
| Pi 5 **8 GB** single-box (`tier-8g`) | `gemma4:e2b` | Measured fit at `num_ctx=1024` (6.53 tok/s). E4B refused to load (~9.9 GB resident). |
| Pi 5 16 GB single-box (`tier-16g`) | `null` in `policies.yaml` | E4B's refusal was observed on the 8 GB rig, not proof it fits at `tier-16g` — that tier's model tag is deliberately left unset until measured on its own hardware, not inherited from this write-up |
| Heartbeat only | `qwen3:0.6b` | Never for medical |
| Serving-only laptop | none | `INFERENCE_ENDPOINT` points off-box |

Every Ollama call sends `options.num_ctx=1024`.

---

## 3. Obstacles and how they were handled

| Obstacle | Why it mattered | Resolution |
|---|---|---|
| Planning lived in **Claude Chat**, not Claude Code | No local session to resume; `INTERVIEW.md` was initially missing | Worked from the exported packet; filled interview answers once provided |
| **ARCHITECTURE.md vs HANDOFF.md** still mentioned MiniLM | I5 requires the same embedder both sides | Followed HANDOFF: `multilingual-e5-small`. MiniLM treated as stale |
| Installer pin `gemma2:2b` vs handoff `gemma4:e2b` | Wrong default would waste a re-pull | Human chose e2b "if it fits"; later the Pi write-up **proved** e2b fits on the 8 GB rig (now `tier-8g`) if context is capped. E4B's refusal was measured on that same 8 GB rig — it is not evidence for what fits at `tier-16g`, which stays unpinned until measured there |
| Official `gemma4:e2b` is ~7.2 GB on disk | Looked like it would not coexist with Qdrant+Kiwix on the 8 GB rig | Constrained `num_ctx`; user's own 6.53 tok/s number is the authority |
| Hash embedder used `sha256 % 32` across 384 dims | Unrelated queries scored ~0.25 — I2 (empty medical retrieval) could not fire | Full-width per-token hashes; unmatched queries dropped below the 0.20 floor |
| Worker query was `symptom: fever \| age: 4` | Field names diluted the small embedder; real fever queries refused | Query is values only |
| Life-safety short-circuit resolved the right profile but **wrote** `medical.routine` | Dispatcher would see the wrong policy key | Job is stamped `disaster.acute_life_safety` |
| `qdrant-client` 1.16 dropped `.search` | P1 sample query crashed | Switched to `query_points` |
| Nginx `proxy_pass …/api/ → :8000/` **stripped** `/api` | Portal calls `/api/forms` would 404 behind nginx | Proxy to `:8000/api/` |
| Batch submit crash after provider accept | Old code reverted `SUBMITTING` → job would send **twice** | Leave `SUBMITTING`; next pass list-and-matches `custom_id` |
| Two JobStore connections / thread use | HTTP enqueue + worker drain on one SQLite file | WAL + `check_same_thread=False` + a lock |
| Starlink Mini control path unknown | Addendum forbids assuming an API; A5 requires a human yes | Driver exists but **refuses to run** without `LIBRARYBOX_DISH_CONFIRMED=1`. State machine tested on `FakeDish` |
| No real ZIMs on the build Mac | Could not run P1 against production corpora | Fixture HTML, one article per I1 tag, plus a Spanish Hesperian page |
| Overnight instruction vs gated hardware | User asked to keep going without them | Built everything that does not need a live dish, a meter, or a laptop on the desk. Stopped at A5 |

No safety-relevant ambiguity was guessed. Where the handoff said stop, the work either waited for an answer or was stubbed behind an explicit gate.

---

## 4. State of the repo

**Not a git history to publish yet** (no requirement to commit). It is a runnable Python tree with a venv-local test suite.

```
AI In A Box/
  HANDOFF.md, ARCHITECTURE.md, INTERVIEW.md
  HANDOFF-ADDENDUM-UPLINK.md
  HANDOFF-ADDENDUM-X86.md
  pi5-local-ai-server.md          # measured 8GB Pi numbers
  policies.yaml                   # profiles, hybrid uplink, tiers, serving.role
  app.py                          # FastAPI: auth, intake, inbox, forms, ops
  worker.py / dispatcher.py / policy.py
  librarybox-install.sh           # arch-detect, AVX2, e2b/e4b by RAM
  public/index.html               # captive portal
  docs/                           # install-common, install-pi5, install-x86, hardware-compat
  librarybox/                     # package (index, retrieve, identity, uplink, …)
  tests/                          # 58 tests, one file per phase
```

**What works without extra hardware**

- App boots only if I1 holds
- Fixture index + worker path, including ground-or-refuse and H2 reference-only
- Queue, auth, portal forms, I3 (no protection consent)
- Dispatcher mock: H1 barrier, kill-mid-submit, spend cap
- Language persist + I10 block
- Ops view + medical-first scheduling
- Uplink state machine on a fake dish
- Profiler on placeholder constants

**What is not done (needs a human or a machine in the room)**

1. **Starlink Mini (A5).** Confirm whether local gRPC, a sleep schedule, or a smart relay is the path. Then set `LIBRARYBOX_DISH_CONFIRMED=1` and measure wake-to-usable.
2. **Power constants.** Run `python -m librarybox.measure` with a meter; set `status: measured` and the real platform (`pi5` or `x86`).
3. **Production index.** Point `python -m librarybox.index --embedder e5` at real ZIMs on the M2; copy the Qdrant directory to the box.
4. **Live cloud.** `ANTHROPIC_API_KEY` + a non-zero `LIBRARYBOX_SPEND_CAP_USD`.
5. **Live x86 accept tests.** AP radio (or USB MT7612U), competing-DHCP fail on a mis-bridged router, kiosk browser kill/restart.
6. **Out of v1.** Donated inference, donated hardware kit, human-translated medical packs, full clinic console.

**How to check it**

```bash
cd "Desktop/AI In A Box"
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/pytest -q
.venv/bin/python dispatcher.py --selftest
.venv/bin/python worker.py --selftest
```

Portal only, no worker (UI work; every question answers 503):
`.venv/bin/uvicorn app:app --port 8000`.

A box that can actually answer runs **`serve:app`**, which wires the worker and
the drain loop — that is what `librarybox-app.service` executes:
`.venv/bin/uvicorn serve:app --port 8000`. `app:app` is `create_app()` with no
worker; `LIBRARYBOX_WORKER=1` does not change that. Real answers still need a
reachable retriever and model; the tests inject mocks.

---

## 5. Invariants — still enforced

| ID | Rule | Where it shows up |
|---|---|---|
| I1 | Corpus tags = `policies.yaml` | Startup validation + indexer payload |
| I2 | Empty medical retrieval refuses; no parametric leak | Worker + score floor |
| I3 | Protection never egresses; form has no consent control | Policy, intake strip, portal `show_consent` |
| I4 / H2 | No local dosing / load numbers | `refuse_to_compute` → reference only |
| I5 | Same embedder index and query | Shared `librarybox.index.embed` |
| I6 | One generation at a time | `SerializedLocalModel` |
| I7 | WAL + list-and-match; no double-send | JobStore + dispatcher |
| I8 | Server-side inbox auth | Session cookie, 404 for the other user |
| I9 | Missing consent ⇒ local_only | Worker + intake |
| I10 | No local MT of medical/legal/WASH | `librarybox.i18n` |
| A1–A6 | Local never waits on dish; fail-safe; placeholder constants marked | `uplink.py`, `dish.py`, profiler |
| B1–B4 | One script, role-verified serving, laptop ≠ battery bank, per-platform constants | installer + docs + profiler platform check |

---

## 6. Suggested next session (updated 14 Aug)

**Decide first — I4 medical dosing (open safety gap).**  
`refuse_to_compute` is only on `agricultural.dosing` and `engineering.safety_critical`. A dosing question sent through `medical.triage` / `medical.routine` reaches the local model with no H2 clamp. Two honest options; do not ship medical without picking one:

- **A.** Treat all medical local answers as reference-only (H2 on the whole medical domain). Safest, blunter.
- **B.** Add a deterministic dosing classifier / `medical.dosing` subintent and form. Narrower, more work, still no model deciding the fork.

Then, in the room:

1. Real-corpus e5 calibration: build the ZIM index, then `python -m librarybox.calibrate --status calibrated_real` (the harness refuses that flag on fixture-built indexes). This is the gate before medical use.
2. `ollama list` for e2b size under concurrent Qdrant+Kiwix (the 6.53 tok/s number was measured without them resident).
3. Live WPA2 join test; Starlink Mini path (A5); power meter (A6); one x86 benchmark row.

---

## 7. Remediation wave (14 Aug) — seven tasks

A second pass closed gaps found after the 58-test baseline. **97 tests passing.** Installer `bash -n` clean.

### Task 1 — e5 score floor (I2) — *provisional, not production-done*

Prefixes were already consistent (I5): `query:` / `passage:` live inside the embedder; indexer calls `embed_passages`, retriever `embed_queries`.

The **floor** was the defect. `0.20` was hash-tuned. Real `multilingual-e5-small` on the fixture index scored irrelevant queries up to **0.802**, so the old floor passed everything and I2 could never fire.

- `librarybox/calibrate.py` + `librarybox/fixtures/calibration_queries.yaml` derive per-domain floors (0.80–0.88; medical uses 75% of the relevant/irrelevant gap, general 35%).
- Floors in `retrieval_floors.yaml`: `status: provisional_fixture | calibrated_real`.
- Retriever applies per-domain floors. On real e5, medical corpora return empty unless floors are `calibrated_real` (or `LIBRARYBOX_ALLOW_PROVISIONAL_MEDICAL=1` for bench only).
- Indexer stamps the embedder on the collection; a mismatched retriever **raises** instead of serving garbage scores.

**Do not treat as done** until a ZIM-built index is recalibrated with `--status calibrated_real`.

### Task 2 — WPA2 AP — *edit-only, never executed on a radio*

`AP_SECURITY=wpa2` is the default. hostapd gets WPA2-PSK/CCMP. Passphrase is generated if unset and written to `/opt/librarybox/ap-passphrase.txt` (mode 600). Open mode requires interactive confirmation. `external_router` warns that the router itself must be WPA2. Docs updated. Live join test still needs a human.

### Task 3 — `gemma4:e2b` size — *needs hardware*

Ollama was not installed on the build Mac; nothing was pulled. The 7.2 GB claim is still unverified. `docs/hardware-compat.md` notes the 6.53 tok/s Pi figure was **without** Qdrant+Kiwix resident.

### Tasks 4 + 6 — Operator provisioning & recovery — *fixed*

`LIBRARYBOX_OPERATOR_MODE=provisioned` disables first-user-is-operator.  
`python -m librarybox.identity provision-operator` creates the operator (one-time recovery code) before any user connects.  
`reset-operator` is the physical-console last resort (password reset, sessions invalidated, new recovery code). PoC default unchanged. See `docs/operator-recovery.md`.

### Task 5 — Shed semantics — *verified, then fixed for real*

Shedding was already defer-not-drop (jobs stay `QUEUED`). Two production bugs:

1. The threshold was never passed by any production caller (test-only guarantee).
2. An all-non-medical backlog above the threshold would **livelock**.

`LIBRARYBOX_SHED_DEPTH` (default 8) now feeds the real loops. Shedding engages **only while medical work is actually queued**. Tests prove a shed job is delivered later and medical is never shed.

### Task 7 — I10 — *verified + documented*

Local MT remains blocked for `medical.*`, `wash.*`, `legal.*`, first-aid, and protection. `docs/multilingual-medical.md`: missing-language medical answers are fixed with **language packs**, never by turning on machine translation.

### Bonus — I1 live-index seam — *fixed*

Startup used to validate tags against a **static JSON fixture**, not the live collection. A drifted index would boot clean and silently refuse all medical queries — the failure I1 exists to prevent. Startup now scans the live collection when `LIBRARYBOX_QDRANT_PATH` is set (`LIBRARYBOX_REQUIRE_LIVE_TAGS=1` for server mode) and warns loudly on fixture fallback. Tested with a deliberately drifted collection.

### Still not confirmed in code (needs a product call or a machine)

| Item | Status |
|---|---|
| **I4 medical dosing** | Open. No H2 on medical forms. See §6. |
| B2 role-verified serving | Installer still does string validation only — no live AP/`iw`/DHCP probe |
| B3 laptop ≠ battery bank | Docs only; profiler will still compute autonomy from whatever Wh you type |

---

## 8. How to quote the current tree

After remediations the important new paths are:

- `librarybox/calibrate.py`, `librarybox/floors.py`, `retrieval_floors.yaml`
- `docs/operator-recovery.md`, `docs/multilingual-medical.md`
- Installer WPA2 default + operator provision CLI

Same check as before:

```bash
cd "Desktop/AI In A Box"
.venv/bin/pytest -q
.venv/bin/python dispatcher.py --selftest
.venv/bin/python worker.py --selftest
```

