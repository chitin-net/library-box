# Library Box — Two-Tier Architecture

The whole design rests on one fact: the only heavy component in the stack is
LLM generation. Everything else — the AP, the captive portal, ZIM serving,
vector search, form intake, the job queue — is light enough to run on 2–4 GB
hardware. So the architecture separates a **serving tier** (light, runs almost
anywhere Linux runs) from an **inference tier** (heavy, runs only where there's
RAM and CPU/GPU for it), joined by an OpenAI-compatible HTTP contract.

The single-box Pi 5 appliance is not a different design. It is this exact
design with the inference endpoint pointed at `localhost`.

```
                 ┌───────────────────────────────────────────┐
                 │  SERVING NODE  (Pi 5 / old laptop / NUC)    │
   Wi-Fi         │                                             │
  clients ─────► │  hostapd ─ dnsmasq ─ nginx (captive portal) │
  (browse +      │      │                                      │
   submit форм)  │      ├─ kiwix-serve      (ZIM browse)       │
                 │      ├─ Qdrant           (vector search)    │
                 │      ├─ MiniLM / ONNX    (query embedding)  │
                 │      └─ FastAPI app      (intake + queue    │
                 │             │             + inbox)          │
                 └─────────────┼───────────────────────────────┘
                               │  POST /v1/chat/completions
                               │  (OpenAI-compatible, over LAN)
                               ▼
                 ┌───────────────────────────────────────────┐
                 │  INFERENCE NODE  (Mac Studio / x86 box /   │
                 │                   Hermes router)            │
                 │      Ollama or llama.cpp server             │
                 │      generation only                        │
                 └───────────────────────────────────────────┘
```

---

## Tier 1 — Serving node

Runs the entire user-facing experience and the retrieval half of RAG. Never
generates. Because vector search and static serving are cheap, this tier is
comfortable on genuinely old hardware.

| Component | Role | Resident RAM |
|---|---|---|
| hostapd | Wi-Fi AP (on an AP-capable USB adapter) | negligible |
| dnsmasq | DHCP + DNS, captive-portal redirect | negligible |
| nginx | reverse proxy, landing page, portal | ~50–100 MB |
| kiwix-serve | ZIM browsing (memory-mapped) | ~0.3–0.5 GB |
| Qdrant | vector search, INT8 on-disk | ~0.5–1.0 GB |
| MiniLM (ONNX) | query-time embedding, kept warm | ~0.4 GB |
| FastAPI app | form intake, job queue, worker, inbox | ~0.3 GB |

Total serving-tier footprint is roughly **1.5–2.5 GB**, which is why this tier
runs on a Pi 4, a thin client, or a 4 GB laptop without straining.

The worker in the FastAPI app is the only thing that talks to Tier 2. It pulls
a job, embeds the composed query locally, runs the filtered Qdrant search,
assembles the prompt (system scaffold + retrieved chunks + structured form
fields), and POSTs to the inference endpoint. It does **not** run a model.

---

## Tier 2 — Inference node

Runs generation and nothing else. Exposes an OpenAI-compatible endpoint on the
LAN. This is the only box that needs real RAM.

Two concrete backends:

- **Ollama** — endpoint at `http://<host>:11434/v1`. Simplest. Remember it
  binds to `127.0.0.1` by default; to serve the LAN it needs
  `OLLAMA_HOST=0.0.0.0` in a systemd override followed by
  `daemon-reload && restart`. Do **not** set `OLLAMA_MODELS` on a fresh
  install — it makes pulled models vanish from the list.
- **llama.cpp server** (incl. the PrismML fork for Bonsai low-bit builds) —
  endpoint at `http://<host>:8080/v1`, standard `tools` array supported.

---

## The endpoint contract

The serving node's worker issues a standard chat-completion call. Nothing about
it is Library-Box-specific, which is the point — any OpenAI-compatible server
satisfies it.

**Request**

```
POST http://{INFERENCE_HOST}:{INFERENCE_PORT}/v1/chat/completions
Content-Type: application/json

{
  "model": "{MODEL}",
  "messages": [
    { "role": "system", "content": "<template scaffold + guardrails>" },
    { "role": "user",   "content": "<structured form fields>\n\n<retrieved chunks with provenance>" }
  ],
  "temperature": 0,
  "max_tokens": null,      // unset for the medical template — never truncate
  "stream": false          // true only when a user is actively waiting
}
```

**Response** — parse `choices[0].message.content`. Attach the provenance the
worker already holds (each retrieved chunk carries `source_zim`,
`article_title`, `section_path`, `zim_article_url`) as citations before writing
the result to the user's inbox.

**Health / readiness** — `GET /v1/models` (or backend `/health`). The worker
checks this before dequeuing; see failure modes below.

---

## Collapsing to a single box

Set `INFERENCE_ENDPOINT=http://localhost:11434/v1` (or `:8080`) and run Ollama
on the same machine. The worker code path is identical; the HTTP call just
never leaves the box. This is the Pi 5 appliance. The tight 8 GB RAM budget and
the E2B-class model ceiling are consequences of co-residency in this mode only
— they disappear the moment inference moves to its own node.

---

## Pointing at Hermes instead of a node

The cleanest composition: set `INFERENCE_ENDPOINT` to the **Hermes** router's
OpenAI-compatible endpoint rather than any individual inference box. The
Library Box then knows nothing about the fleet — it makes one chat-completion
call and Hermes decides which node (M2 Studio ternary Bonsai, M1 Mini, a Pi
heartbeat model, whatever) actually generates. Adding or retiring inference
hardware becomes a Hermes routing change with zero Library-Box redeploys.

---

## Failure modes

- **Endpoint unreachable** — the worker leaves the job `queued`, backs off, and
  retries. Jobs are durable (see inbox persistence), so a downed inference node
  delays answers rather than losing them. Users reconnect later and find
  results waiting.
- **Optional local fallback** — the serving node may keep a tiny always-warm
  model (the heartbeat pattern, e.g. `qwen3:0.6b`) for a degraded-but-online
  answer path when the main endpoint is down. For the **medical template this
  fallback must be disabled** — a low-capability ungrounded answer is worse than
  "answer pending, inference node offline."
- **Retrieval empty after domain filter** — ground-or-refuse: return "no
  relevant information found in the offline archives," never fall through to
  parametric generation. This is enforced at the serving tier, before any call
  to Tier 2.

---

## Three layers of portability (why this runs on mixed hardware)

1. **Payload — fully portable, architecture-independent.** ZIM files, the built
   Qdrant collection, and GGUF weights are just data. Build the index once on
   the M2, copy it to a Pi or an x86 laptop unchanged. (Both arm64 and x86_64
   are little-endian; no byte-order trap.)
2. **Binaries — per-architecture, but a non-event.** Install the arm64 build on
   the Pi, the x86_64 build on the laptop. Same software, different download,
   no code changes.
3. **Provisioning — the only genuinely target-specific layer.** A flashable
   `.img` is Pi-only; generic Linux gets the install script instead. Both drop
   the identical payload on top. The installer in this bundle detects which
   case it's in and provisions accordingly.

---

## Deployment matrix

| Hardware | Natural role | Notes |
|---|---|---|
| Pi 5 8 GB + NVMe | single-box **or** serving | E2B-class model if single-box |
| Pi 4 / thin client / 4 GB laptop | serving only | too light to generate; point at remote endpoint |
| Intel Mac Mini / mid x86 | serving **or** inference | CPU inference beats a Pi; runs Linux natively |
| Apple Silicon Mini/Studio | inference only | Metal-accelerated Ollama; poor captive-portal host — keep it behind the endpoint, Linux box out front |

The one thing re-solved on every serving node is the Wi-Fi AP: standardize on a
single known AP-capable USB adapter across the fleet so the hostapd config is
identical everywhere regardless of host.

---

## Tier 3 — Intermittent cloud uplink

A cloud API (Anthropic, OpenAI, or Hermes fronting one) is the same
architectural slot as the LAN inference node, filled by a backend with a
*different reachability guarantee*. The LAN node is "reachable now or not." The
cloud is "reachable sometimes, and worth batching for when it is." The design
absorbs both by making the queue durable, the router local, and connectivity an
*input to routing* rather than an assumption.

### The dispatcher (connectivity-aware store-and-forward)

A separate process from the local worker. The local worker always runs and
answers from Tier 0/1. The dispatcher exists only to opportunistically use an
uplink when one appears.

- **Reachability check is behavioral, not link-state.** "Interface up" is not
  "requests complete" — Starlink obstruction, cell captive-portal APNs, and
  flapping signal all look up while failing. Probe by completing a tiny real
  request to the target endpoint before declaring the uplink usable.
- **Two lanes by urgency:**
  - *Sync lane* — when a live uplink exists AND the job is urgent, call the
    standard synchronous API for an authoritative answer now.
  - *Batch lane* — everything else. Accumulate jobs and submit as one batch when
    a link appears. The 24 h SLA is a hard ceiling, so only jobs no one is
    actively awaiting go here — which, in the async-inbox model, is nearly all.
- **Batch reconciliation via `custom_id = job_id`.** Results arrive later as a
  flat JSONL, possibly during a *different* connectivity window (results persist
  29 days), so submit and retrieve are decoupled events. The dispatcher matches
  returned `custom_id`s back to jobs and writes each answer to its inbox.
- **Idempotency.** A link that drops mid-submit must not double-send. The
  `submitted_remote` state records the batch/request id; on reconnect the
  dispatcher first *reconciles outstanding submissions* before sending anything
  new.

### Job state machine

```
  queued
    │  (worker: embed query, filtered Qdrant search)
    ▼
  retrieving ──► [empty after domain filter] ──► refused (ground-or-refuse)
    │
    ▼
  prompt_ready
    │  (router picks tier from urgency + egress policy + link state)
    ├──────────────► answered_local        (T0/T1 — always available)
    │                     │
    │                     │  answer written to inbox as "preliminary"
    │                     ▼
    │                (upgrade eligible? egress allowed? link up?)
    │                     │ yes
    │                     ▼
    │                submitted_remote ──► awaiting_remote ──► answered_remote
    │                                                              │
    │                                          inbox entry upgraded to
    │                                          "reviewed against online model"
    │
    ├──────────────► submitted_remote        (sync lane, urgent + link up)
    │                     └► awaiting_remote ─► answered_remote ─► delivered
    │
    └──────────────► egress_blocked          (protection-class: local-only,
                                              never leaves the box — terminal
                                              at T0/T1, no upgrade path)
```

**answer-and-upgrade rule:** never *delay* the immediate local answer waiting
for cloud. Answer now at T0/T1, mark preliminary, upgrade later if a better tier
becomes reachable and policy permits egress. For the sync lane, the local answer
may be skipped only when the uplink is already confirmed live at intake.

### Egress is a first-class job field

Every job carries `egress: local_only | consented | open`, set by the domain
policy (below) and, where the policy allows a choice, by explicit user consent
at intake. The dispatcher treats `local_only` as an absolute barrier — it is
**not** overridable by user consent (see hard rule E1). Only the composed prompt
(form fields + retrieved chunks) would ever leave the box; the corpus never
does. Queries are kilobytes, so even a narrow cell link suffices.

---

## Per-domain query policy

Medical is one profile along a set of axes. Naming the axes lets any domain —
including ones not yet imagined — slot in by declaring a profile, rather than
accreting bespoke rules. A template declares its profile; some domains fork into
sub-intents at intake, each with its own profile.

### Policy axes

- **Lane / urgency** — does delay cause harm? Drives sync-vs-batch and whether a
  local answer must be instant.
- **Egress** — sensitivity of the query if it leaves the box (`local_only` /
  `consented` / `open`).
- **Grounding** — `ground-or-refuse` (no parametric fallback) vs
  `grounded-preferred` vs `parametric-ok`.
- **Error severity** — consequence if the answer is wrong.
- **Truncation** — may the answer be cut short? Procedures never truncate.
- **Local sufficiency** — is a small-model local answer adequate, or must it
  escalate to a capable tier for trust?

### Profiles

| Domain / sub-intent | Lane | Egress | Grounding | Error severity | Truncate | Local sufficiency |
|---|---|---|---|---|---|---|
| **Medical — triage-critical** | sync if link, else instant-local | consented; some categories local_only | ground-or-refuse | catastrophic | never | preliminary only; upgrade |
| **Medical — routine** | batch | consented | ground-or-refuse | high | never | preliminary; upgrade |
| **Disaster — acute life-safety** (first aid, CPR, drowning) | instant-local, pre-LLM keyword short-circuit | open (generic procedure); situational details consented | ground-or-refuse to first-aid corpus | catastrophic | never | local is the answer; deliver immediately |
| **Disaster — coordination** (water, shelter, signaling, nearest clinic) | sync if urgent + link, else batch | consented | grounded-preferred | high | never for procedures | local ok; upgrade for complex |
| **Disaster — protection** (fleeing, hiding, undocumented, persecution) | instant-local only | **local_only (hard)** | grounded to rights corpus | catastrophic (to persons) | never | local only; **no upgrade path** |
| **WASH** (purification, latrine siting, outbreak response) | sync if outbreak + link, else batch | consented | ground-or-refuse | high (mass illness) | never | preliminary; upgrade |
| **Agricultural — general** (pests, planting, soil) | batch | open | grounded-preferred | moderate | advice ok; procedures never | local often sufficient |
| **Agricultural — dosing** (pesticide/herbicide/vet-drug concentrations) | batch | open | ground-or-refuse | high (poisoning, livestock loss) | never | escalate for exact figures (see H2) |
| **Engineering — safety-critical** (structural loads, electrical, generators) | batch, prefer escalation | open (unless reveals critical-infra layout → consented) | ground-or-refuse | catastrophic (collapse, fire, electrocution) | never | **refuse-to-compute locally (H2)**; escalate for numbers |
| **Engineering — repair / how-to** (pumps, roofs, solar upkeep) | batch | open | grounded-preferred | moderate | never for procedures | local ok |
| **Legal / rights** (documentation, aid navigation, status) | batch | **local_only or consented (context-dependent)** | grounded to legal corpus | high (deportation, lost aid) | never | grounded local; cautious upgrade |
| **General / educational** (the Simple-English-Wikipedia lane) | batch | open | parametric-ok | low | fine | local sufficient; upgrade optional |

### Two hard cross-cutting rules (override everything above)

- **H1 — Protection-class egress is non-overridable.** Any query whose *content*
  reveals that a person is hiding, fleeing, undocumented, or otherwise at risk is
  `local_only` and never egresses, **even with user consent and even with a live
  link.** Rationale: the user may not understand the risk of egress, and the
  threat model includes the physical box being seized — so consent cannot be the
  gate. This is the strongest restriction in the system and it beats the
  answer-and-upgrade pattern: these jobs terminate at T0/T1.
- **H2 — Safety-critical numbers are refuse-to-compute when only the local model
  is available.** For quantitative outputs where a confident-but-wrong number
  injures or kills — medical dosing, structural/electrical calcs, agrochemical
  concentrations — a small local model must **not** emit a specific figure.
  Instead it returns the relevant reference material (formula, table, guideline)
  from the corpus for a human to apply, and the exact figure is produced only by
  a capable tier when reachable. Ground-or-refuse extends here to
  *refuse-to-compute, provide the reference.*

### Sub-intent forking at intake

Domains marked with sub-intents (disaster, engineering, agricultural) are
classified at the form/intake stage, before the LLM, by two mechanisms working
together:

1. **Deterministic pre-LLM classifiers** for the highest-stakes forks — acute
   life-safety keywords short-circuit straight to the instant-local first-aid
   path and never enter the queue; protection-class markers set `local_only`
   before any routing decision. Determinism here is a safety property: you do not
   want a probabilistic model deciding whether a query is a protection case.
2. **The structured form itself** — the field set differs per sub-intent, so
   choosing "structural / load-bearing" vs "general repair" on an engineering
   form *is* the fork, and it selects the profile directly.

### Enforcement points

- **Router** enforces lane and egress + link state → picks the tier.
- **Worker** enforces grounding (empty-filter → refuse), truncation (`max_tokens`
  unset for no-truncate profiles), and citation attachment.
- **Dispatcher** enforces the egress barrier — `local_only` never enters either
  remote lane — and reconciles batch results to inboxes.
- **Intake** enforces sub-intent forking and the deterministic short-circuits.

The profile table is data, not code paths: adding a domain is adding a row plus,
if it forks, an intake classifier. The four enforcement points already know how
to read every column.

---

## Serving on small / old hardware (inference offloaded)

The 8 GB floor and the E2B model ceiling were properties of *co-residency* — the
generation model owning ~half of RAM on a single box. Point `INFERENCE_ENDPOINT`
off-box (LAN node, cloud, or Hermes) and that floor disappears, because nothing
left on the serving node is memory-hungry: kiwix-serve is memory-mapped
(~0.3–0.5 GB resident regardless of ZIM size), Qdrant is INT8 on-disk, MiniLM via
ONNX is ~0.4 GB, and hostapd/dnsmasq/nginx/FastAPI are rounding error. Warm
serving footprint is ~1.5–2.5 GB.

| Serving hardware | RAM | Fit | Watch-outs |
|---|---|---|---|
| Pi 4 | 2–4 GB | comfortable serving node | boot from USB-SSD, not microSD |
| Pi Zero 2 W | 512 MB | small deployments only | keep corpus lean (Simple-Eng first); few clients; tightest option |
| Old x86 laptop | 4 GB+ | sweet spot for a fixed install | internal disk + battery = free UPS |
| Thin client / NUC | 4 GB+ | robust fixed install | verify AP path (see below) |

**The constraint inverts: storage/IO, not RAM.** Kiwix serving and vector search
are disk-bound. A SATA/USB SSD or a laptop's internal disk is fine; a Pi booting
from microSD is bottlenecked on random-read latency under concurrent browsing and
also wears the card under write load. Guidance flips from the single-box case: you
may skimp on RAM once inference is gone, but do not skimp on the storage medium.

### The Wi-Fi AP is the real gating item — three ways to solve it

Whether a given machine's radio supports AP/master mode under hostapd is the thing
most likely to disqualify it, especially old laptop internal cards.

1. **Onboard radio + hostapd** — works only if the chipset supports AP mode
   (coin flip). Metal cases (e.g. Argon) also attenuate an internal PCB antenna.
2. **AP-capable USB Wi-Fi adapter (RP-SMA)** — the single-box workaround; one
   external antenna, lower power draw, but you must pick a known-good chipset.
3. **External router / access point** — offload the AP entirely. The serving node
   connects to the router by Ethernet and *stops being an AP at all* — it's just a
   host on the router's LAN. This removes the chipset gamble, gives real radios,
   more concurrent clients, and genuine external/detachable antennas (the coverage
   goal the Pi 5 can't meet directly, since its M.2 slot is taken by the NVMe).

**Two ways to integrate a router:**

- **Router as a dumb AP / bridge (simplest).** Router in AP/bridge mode, DHCP
  disabled, LAN-port-bridged to the serving node's Ethernet. The serving node
  keeps DHCP + DNS + captive portal exactly as the installer already writes them —
  just bound to the wired interface instead of a `wlan` AP interface. The router
  is a pure radio. Preserves all existing config; the only installer change is
  binding dnsmasq/nginx to `eth0` and skipping hostapd.
- **OpenWrt / GL.iNet router owns the edge (most capable).** The router runs the
  AP, DHCP, and captive portal (e.g. nodogsplash), and is also the natural home
  for an intermittent Starlink/cell **WAN uplink** — unifying the AP question and
  the Tier-3 uplink in one device. Best for field kits; GL.iNet travel routers run
  OpenWrt out of the box, are tiny, low-power, and effectively purpose-built for
  this. Do **not** run inference on the router.

**Tradeoff:** a router is a second device to power — real cost in a solar/battery
deployment — bought in exchange for range, client capacity, and eliminating the
adapter gamble. A USB adapter is lower power and single-box but weaker and
chipset-dependent.

### The offload tradeoff: RAM requirement → network dependency

Offloading trades a memory requirement for a network dependency. A single-box Pi 5
answers with no LAN and no uplink. A serving-only node still browses Kiwix and runs
retrieval fully offline, but its *generated* answers now depend on reaching the
inference node:

- **LAN inference node** → a robust local dependency, no internet needed. Instant
  generation preserved.
- **Cloud-only** → generation degrades to the store-and-forward batch path when the
  link is down (the dispatcher handles this), so "instant local generation" is lost
  unless a tiny heartbeat model stays reachable on the LAN.

### Cheapest fully-offline configuration

Two boxes beat one fused box for cost and resilience:

- **Serving node:** Pi 4 or an old laptop (4 GB), light stack, boots from SSD.
- **LAN inference node:** one modest machine that only generates over the
  OpenAI-compatible endpoint (an Intel Mini / mid x86, or a Mac Studio for
  ternary-Bonsai-class quality).
- **Optional router:** a GL.iNet/OpenWrt unit for radio + many clients + (if ever
  present) the WAN uplink.

One capable brain, many cheap serving mouths, an optional dedicated radio. The
payload is architecture-independent, so the identical Qdrant collection built once
on the M2 drops onto every serving node whether it's arm64 or x86.
