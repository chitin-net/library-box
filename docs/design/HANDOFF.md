# Library Box — HANDOFF (build spec for the coding agent)

This is the contract for building Library Box v1. Read `ARCHITECTURE.md` for the
design and rationale; this document says what to build, in what order, and — most
importantly — **what you may not change.** The existing code (`policies.yaml`,
`policy.py`, `worker.py`, `dispatcher.py`, `librarybox-install.sh`) is a skeleton
with the safety invariants already enforced. Your job is to fill the flesh
*without* regressing those invariants.

If any decision below is ambiguous in practice, STOP and ask the human. Do not
resolve a safety-relevant ambiguity by guessing.

---

## 0. DO NOT VIOLATE — invariants (the whole point of the system)

These are enforced somewhere in the current code. Keep them enforced. A change
that weakens any of these is a defect even if tests pass.

- **I1 — Corpus-tag contract.** The indexer writes a `domain` payload tag on every
  chunk. These tags MUST exactly equal the `corpus` values in `policies.yaml`
  (`simple_wikipedia`, `hesperian`, `wikimed`, `first_aid`, `wash`, `agriculture`,
  `engineering`, `rights`, `legal_aid`, `disaster_response`). If a tag drifts, the
  domain-filtered search returns empty, and because medical is ground-or-refuse it
  will **silently refuse every medical query.** Add a startup validation that
  cross-checks the tags present in Qdrant against `policies.yaml` and fails loudly.
- **I2 — Ground-or-refuse.** For any domain whose profile grounding is
  `ground_or_refuse`, empty filtered retrieval returns an explicit refusal. Never
  fall back to parametric/model knowledge. Never truncate answers whose profile has
  `truncate: false` (leave `max_tokens` unset).
- **I3 — H1 egress barrier.** `local_only` jobs never leave the box. Protection-class
  content is `local_only` and this is NOT overridable by user consent. Enforced at
  intake, worker, and dispatcher. **Protection-class forms must not even render an
  egress-consent control** (offering it implies it could be granted).
- **I4 — H2 refuse-to-compute.** Safety-critical numbers (medical dosing,
  structural/electrical loads, agrochemical concentrations) are never emitted by the
  local model. Return reference material; escalate to a capable tier for the figure.
- **I5 — Same embedding model at index time and query time.** v1 uses
  `multilingual-e5-small` on BOTH sides. Never embed the corpus with one model and
  queries with another.
- **I6 — Generation serialized, retrieval concurrent.** Retrieval may run in
  parallel. Local generation must be single-consumer (one in flight at a time) via a
  mutex or a single worker process. This is a core resource guarantee on constrained
  hardware.
- **I7 — Durable, idempotent jobs.** Jobs survive reboot/link loss (SQLite, WAL
  mode). The dispatcher reconciles outstanding remote submissions BEFORE sending new
  ones. A dropped link must not double-send or lose results.
- **I8 — Inbox privacy.** Reading an inbox requires a server-side auth check tied to
  the authenticated user. Never rely on URL secrecy alone. User A can never read user
  B's answers.
- **I9 — Consent fails safe.** A `consented`-egress job with no consent recorded is
  treated as `local_only`. Absence of consent is never treated as permission.
- **I10 — High-stakes translation.** LLM translation of answers is allowed for
  general content only. Medical/legal/WASH answers are never machine-translated by the
  local small model — use human-translated packs or a frontier tier, or answer in the
  source language.
- **I11 — No computed medical doses.** The local tier never emits a specific
  medical dose. A medical query with dosing intent (see detection below) returns
  the archive's dosing *reference* — the source table/guidance, cited — and never
  a computed or personalized number, **at any tier, local or frontier.** (Engineering
  and agricultural dosing may still escalate-to-compute for an operator applying
  judgment; medical-to-layperson never does.)
- **I12 — Every answer declares its evidentiary basis.** No dispensed answer is
  presented as authoritative without verifiable provenance to on-box material.
  (a) `ground_or_refuse` domains cite retrieved on-box sources or refuse — never
  answer uncited. (b) Every answer ships a structural source list (retrieved
  chunks' title/section + Kiwix link to the on-box original), independent of the
  model's inline citations, so the primary source is always reachable. (c) Inline
  `[n]` citations are validated against actually-retrieved chunks; invalid ones are
  stripped/flagged. (d) For catastrophic-severity domains, each answer sentence is
  checked for support against its cited source; unsupported content is
  flagged/suppressed. (e) Any answer with no on-box basis (parametric or permitted
  empty retrieval) is explicitly labeled "not from a source on this device," never
  presented as archive-backed.
- **I13 — Remote answers carry reachable evidence.** Verifiability must not depend
  on connectivity the user lacks. (a) When local retrieval is non-empty, escalation
  runs RAG-over-remote: the on-box chunks are sent up, the remote model is
  constrained to answer from and cite them, and the returned answer is validated and
  support-checked against those on-box chunks exactly as a local answer — citations
  stay on-box and offline-verifiable. (b) When there is no on-box source, the remote
  call returns its supporting evidence as excerpts that travel back with the answer
  into the inbox (quoted passages, not bare URLs the offline user cannot open).
  (c) Every answer is labeled with its grounding mode: `local_archive` /
  `remote_on_local_sources` / `remote_web_sourced` / `remote_general`. (d) A remote
  answer that returns no verifiable source is treated as unverified opinion, labeled
  as such, and for catastrophic-severity domains is never presented with
  archive-equivalent authority; where the box holds related content, the remote
  answer is cross-checked against it and any contradiction with an on-box authority
  (e.g. Hesperian) is flagged. I11 holds at every tier — a remote model returns the
  dosing reference, never a computed dose.

- **I14 — Memory capacity is detected, never assumed.** The deployment's usable
  memory is measured at install, recorded in the deployment profile as a *tier*,
  and re-verified at service start. Every component decision that depends on
  capacity — embedder residency, Qdrant quantization and mmap posture, pinned model
  tag, `num_ctx`, `keep_alive`, concurrent resident model count — reads the recorded
  tier and never a constant embedded in code or documentation.
  (a) A host that does not meet the minimum of its recorded tier fails the install
  or refuses to start, with the shortfall stated; it never degrades silently into a
  configuration that will OOM under load.
  (b) A host whose detected tier differs from the recorded tier at service start is
  a **drift condition**: the service refuses to start and directs the operator to
  re-run preflight. Hardware swaps are expected in this project, and a profile
  silently outliving its board is the failure this clause exists to prevent.
  (c) Tier minimums are enforced against *measured* memory under the real service
  command line, not against a value injected into a test process (see M6).

- **M1 — Media never preempts knowledge.** Media serving is strictly subordinate to
  the knowledge path. (a) It never enters the generation queue and never issues
  retrieval against Qdrant. (b) Media traffic sits below captive-portal and dispatcher
  traffic in the traffic-priority classes; under contention media degrades first. (c)
  Media being unavailable, disabled, or saturated never affects answering. (d) Answering
  load is permitted to degrade media; the reverse is a defect. A stalled answer reads as
  a broken box; a stalled song reads as a stalled song.
- **M2 — The box ships no content.** The appliance ships empty media folders and
  zero media files. It never downloads, fetches, syncs, or bundles media, and it makes
  no determination about the operator's right to the files they load. The operator
  supplies content they own; the device's posture is that of a NAS or a USB drive. Do
  not build consent walls, license checks, or rights metadata — that machinery would be
  theater and would imply a responsibility the project cannot discharge.
- **M3 — No transcoding on the box.** The Pi never re-encodes audio or video, at
  index time, at request time, or on a schedule. Incompatible files are diagnosed and
  excluded, never converted. Permitted exceptions, both text/metadata only: SubRip →
  WebVTT subtitle conversion, and cover-art extraction into a thumbnail cache.
- **M4 — Compatibility is diagnosed, not guessed.** Every file entering the library
  is probed and classified before it is offered. A file that will not play on the target
  client class is never listed as playable; it is listed as rejected, with the reason and
  the exact remediation command the operator can run on their own machine. Silent
  failure on a user's phone is a worse outcome than an unlisted file.
- **M5 — Media is opt-in and profile-scoped.** Media serving is disabled unless
  explicitly enabled. Video is gated separately from audio, because it is a different
  resource class. Concurrency limits and defaults are inherited from the deployment
  profile, not hardcoded to a single conservative value that is wrong for most sites.
- **M6 — Manifest order is load-bearing.** The library scan emits items in a
  deterministic order (sorted by relative path), and the **sequential** station clock
  takes its play order directly from that manifest. Any change to the indexer —
  parallel probing, incremental rescan, a cache, a different walk — must re-establish
  that sort before the manifest is written. A scan that returns items in filesystem
  order or thread-completion order silently reshuffles an audiobook or a lecture
  series, and the damage presents as a content problem rather than a code problem, so
  nobody looks at the indexer. This coupling is not obvious at either end: enforce it
  with a test asserting manifest order equals sorted order, never with a comment at
  the sort site.

---

## 0a. Hardware inventory and test rigs

Physical facts live here. Everywhere else in this document and its addenda,
capacity is referred to by **tier** (I14), never by a RAM number.

| Rig | Role | Notes |
|---|---|---|
| Pi 5, 8 GB (`d04170`) | **Reference target.** `tier-8g`. | Current Library Box board. ⚠️ **Storage failed 2026-08-21** — see below. |
| Pi 5, 4 GB (`c04170`) | **Constrained-target regression rig.** `tier-4g`. | PCIe FFC connector destroyed; **no NVMe path**. Boots from SD or USB. Still the project's only honest `tier-4g` witness. |
| x86 laptop / micro PC | Alternate target, see `HANDOFF-ADDENDUM-X86.md`. | Tier detected the same way; CMA adjustment is a no-op. |

**The `tier-4g` live regression runs on the 4 GB board before any release that
claims 4 GB support.** cgroup ceilings (`MemoryMax=`) approximate *capacity*
but not memory bandwidth, not thermal behaviour, and not the storage path — so
they are a development convenience, not evidence for a support claim.

**If 4 GB support is ever dropped, say so here explicitly.** It must not lapse
by neglect: an unmaintained tier that still appears in `policies.yaml` is worse
than a tier that was deliberately removed, because the box will happily select
it. As of 2026-08-21, 4 GB support is **claimed** and the rig above is the
thing that has to keep it honest.

⚠️ The 4 GB board's original storage fault was **never diagnosed** (see
`INSTALL-PI-TEST.md` P12); the connector broke during the reseat attempt that
was meant to test it. Its NVMe path is gone, so `tier-4g` regressions there run
from SD or USB.

🔴 **The same storage fault recurred on the 8 GB replacement board on
2026-08-21.** Full case file: **`STORAGE-FAULT-INVESTIGATION.md`**. It happened
mid-session, with no reboot and no heavy job: `Input/output
error` on `/usr/bin/grep`, then on `/bin/bash` itself, then on `sftp-server`,
while ping, TCP 22, TCP 80 and nginx-from-page-cache all stayed healthy. Full
record in `INSTALL-PI-TEST.md` P12.

**This retires the theory that the 4 GB board was the faulty component.** Two
different boards, one signature — so the fault lives in something shared
between the two builds (drive, HAT/FFC cable, PSU, case thermals, OS image, or
the write workload itself). *Which* of those is still open, and it cannot be
narrowed until someone records what was reused between the two builds; the
table in P12 maps each answer to its surviving suspects. **Do not treat any
board as exonerated or condemned until that is written down.**

Consequence for this section: the 8 GB board is the reference target *by
intent*, but as of 2026-08-21 it is **not a working rig**, and no live
`tier-8g` claim should be refreshed against it until its storage is resolved.
The I14 results already banked from it (detection, profile record, drift
refusal) were captured before the failure and remain valid — they are recorded
in the I14 verification notes rather than needing a re-run.

---

## 1. Resolved decisions (from the human)

| Item | Decision |
|---|---|
| Primary target | Personal PoC first, hardened toward remote-clinic |
| Concurrency | 5–30 users per site |
| Connectivity | Build toward intermittent uplink (may be never/always in practice) |
| Identity | **Self-enroll username/password** via portal; argon2-hashed; offline recovery code at enrollment; operator-assisted reset in clinic mode |
| AP security | WPA2-PSK on the AP (printed join password) so the RF link is encrypted, in addition to app login. Revisit the open-network default in the installer. |
| Inbox access | Server-side auth check per read (I8) |
| Retention | Operator-configurable TTL (default 30d); user "delete my inbox" action; shorter TTL for protection-class |
| Language | English default; language **selection** in UI; `multilingual-e5-small` embedder chosen NOW to avoid re-index; optional language packs; optional LLM translation (subject to I10) |
| Corpus (v1) | Default ZIM set as listed in `policies.yaml` |
| Domains (v1) | medical (triage+routine), general/info, disaster (acute+coordination), agricultural (general) |
| Forms | Starter schemas in `INTERVIEW.md` D2, as accepted |
| Local model | Measured on a Pi 5 8GB (`pi5-local-ai-server.md`): **`gemma4:e2b`** at `num_ctx=1024` (6.53 tok/s, fits). **`gemma4:e4b`** is the 16GB Pi pin (E4B refused on 8GB at ~9.9GB). Heartbeat only: `qwen3:0.6b` — never for medical. Always send `num_ctx=1024`. |
| Cloud tier | **In v1.** Include the batch/sync uplink and answer-and-upgrade |
| Remote model tiers | Per-deployment tier profiles (budget/standard/frontier); tool suggests a fit. Donated-inference + donated-hardware program = separate future workstream (see §6) |
| Egress/consent | Draft consent copy below; protection forms show no consent control (I3) |
| API key | Scoped/rotatable key + hard provider spend cap; server-side proxy where a server exists |
| Topology / AP / storage | Single-box Pi 5 **or** serving-only old laptop/NUC for build; `onboard_ap`; NVMe/USB-SSD not microSD. Inference may be off-box. Remote sites assume solar/battery for compute **and** dish. |
| Governance | Medical disclaimer below; minimal logging; consider full-disk encryption for clinic/protection contexts |

**Draft consent copy (general/consented domains):**
> "To give a fuller answer, this question can be sent over the internet to an outside
> AI service, which will see what you entered. You'll get an answer from this device
> either way. Send for a fuller answer? [Send] [Keep on this device only]"

**Draft medical/legal disclaimer:**
> "This is information from offline reference materials, not a diagnosis or
> professional advice. If this is an emergency or you can reach a health worker or
> qualified person, seek in-person help."

---

## 2. Current state — built vs. stubbed

**Built (keep the contracts):** policy layer (`policies.yaml` + `policy.py`);
job state machine, two-lane dispatch, H1 backstop, batch reconciliation skeleton
(`dispatcher.py`); worker pipeline with classifiers, grounding, H2, prompt
composition (`worker.py`); phase-aware installer with both AP modes
(`librarybox-install.sh`). Self-tests demonstrate the invariants.

**Stubbed / missing (your work):** the indexing pipeline; the real retriever and
local-model bindings; the FastAPI intake+inbox web tier and captive-portal landing;
the worker as a durable queue loop; identity/auth; crash-safe batch reconciliation;
language selection + translation layer; observability, fairness, governance UI.

---

## 3. Ordered build plan

Each phase lists acceptance criteria. Do not advance until they pass. Every phase
must respect §0.

**P0 — Scaffolding.** Repo layout, config loading, enable SQLite WAL (I7), wire
`policy.py` load at startup with the I1 tag-contract validation (initially against a
fixture). *Accept:* app boots, refuses to start if corpus tags mismatch.

**P1 — Indexing pipeline (runs on the M2, not the box).** `python-libzim` stream →
prune disambiguation/list/short pages → clean HTML (`selectolax`) stripping
nav/infobox/references while preserving section headings → per-source chunking
(procedural sources keep procedures whole; wiki variants split at paragraphs
~250–400 tokens, prepend `Title › Section` to each chunk) → embed with
`multilingual-e5-small` → write Qdrant points carrying `source_zim`, `article_title`,
`section_path`, `zim_article_url`, and the `domain` tag (I1). *Accept:* collection
builds; tag-contract validation passes against the real collection; a sample query
returns chunks with full provenance.

**P2 — Real retriever + local model.** Implement the `Retriever` interface (Qdrant
filtered search by `domain` tag + `multilingual-e5-small` query embedding, I5) and
the `LocalModel` interface (Ollama call to the pinned E2B model). *Accept:*
`worker.py` pipeline runs against the real retriever on a small real corpus; a truly
unmatched medical query yields a real refusal (I2).

**P3 — Worker as a durable queue loop.** FastAPI intake ENQUEUES a `QUEUED` job and
returns immediately; a separate single-consumer worker drains
`QUEUED → RETRIEVING → …` with a generation mutex (I6). *Accept:* concurrent submits
queue without blocking HTTP; only one generation runs at a time (observable);
retrieval still parallel.

**P4 — Identity + inbox.** Self-enroll username/password (argon2), session auth,
offline recovery code, operator reset. Inbox read gated by per-user server-side
check (I8). Retention TTL + user delete (B3). *Accept:* user B cannot read user A's
inbox by any URL; offline recovery works; TTL expires answers.

**P5 — Web tier: portal + forms + consent.** Captive-portal landing (`APP_DIR/public`,
referenced by nginx, currently absent), per-domain forms from the D2 schemas,
consent UX for `consented` domains, and NO consent control on protection forms (I3).
Deterministic classifiers run at intake before any model (life-safety short-circuit,
protection clamp). *Accept:* forms create jobs with correct policy fields; protection
form renders no egress control; life-safety keywords short-circuit to instant local.

**P6 — Dispatcher hardening + cloud wiring.** Replace the partial `SUBMITTING`-marker
recovery with provider-side list-and-match reconciliation on restart (I7). Wire the
real `AnthropicBackend`; implement tier profiles (budget/standard/frontier);
key handling + spend cap (F3). *Accept:* a kill-mid-submit test reconciles with no
duplicate send and no lost result; spend cap enforced.

**P7 — Language selection + translation layer.** Language selector persists per user;
retrieval works for non-English via the multilingual embedder; optional translation
of general answers, BLOCKED for medical/legal/WASH unless a frontier tier is used
(I10). *Accept:* non-English query retrieves and answers; medical machine-translation
path is disabled by default.

**P8 — Observability, fairness, governance.** Queue-depth and model-liveness view for
operators; fair scheduling that never drops medical jobs to shed load; disclaimers
rendered on medical/legal answers (H1). *Accept:* operator can see queue state; load
test shows medical jobs are never dropped; disclaimers present.

---

## 4. Contracts the agent must not get wrong

- The `domain` payload tag ↔ `policies.yaml` `corpus` values (I1). Canonical list in §0.
- `INFERENCE_ENDPOINT` semantics: raw API → `policies.yaml` `remote_model` is
  authoritative; Hermes → Hermes may override by routing. Don't hardcode.
- Same embedder both sides (I5). Changing the embedder requires a full re-index.
- Generation serialization (I6) and job durability + reconciliation order (I7).
- Consent-absent ⇒ local_only (I9).

---

## 5. Testing expectations

The existing `--selftest` blocks are illustrative invariant demos, not a suite.
Build real tests that assert §0 invariants explicitly, including: I1 tag-mismatch
fails startup; I2 empty retrieval refuses (no parametric leak); I3 protection job
never egresses and its form has no consent control; I4 dosing/structural returns
reference-only locally; I6 only one generation in flight; I7 kill-mid-submit
reconciles without duplication; I8 cross-user inbox access denied.

---

## 6. Out of v1 scope — future workstreams (captured, not built)

- **Donated-inference program.** Frontier-lab inference quotas for registered clinics.
  Architecture hook already present: a donated endpoint is another OpenAI-compatible
  backend behind Hermes with a per-org quota. Needs its own design: sponsor
  onboarding, quota/auth, usage accounting. **Own conversation.**
- **Donated hardware kit.** Small unified-RAM SBC (8–16 GB) + battery + solar +
  Starlink, deployable to remote/poor sites. Needs a BOM, power budget, and a
  provisioning image. **Own conversation.**
- **Full multilingual content.** Human-translated packs (especially medical) beyond
  language selection; per-language classifier marker lists (I10, D3).
- **Clinic-mode operator console** beyond basic observability.

---

## 7. First thing to do

Before writing code: confirm the corpus/domain tag list (§0 I1) and the pinned local
model tag with the human, stand up P0's tag-contract validation, and re-read §0. The
invariants are the product; the features are how users reach them.
