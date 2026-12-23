# Library Box — HANDOFF ADDENDUM A1: Uplink power management & deployment power profiler

This addendum extends `HANDOFF.md`. It does not replace it. All invariants in
`HANDOFF.md` §0 remain in force; this document adds invariants A1–A6 below.
Where this addendum and `HANDOFF.md` conflict, `HANDOFF.md` wins — stop and ask
the human rather than resolving the conflict yourself.

**Resolved for this build**
- Default uplink policy is **`hybrid`**. Remote deployments are assumed to have
  solar, batteries, or another power source for **both the computer and the
  dish**. That is true of a Pi kit and of an old laptop on the same battery bus.
- Serving hardware is **not Pi-only**. An old laptop / thin client / NUC is a
  first-class serving node. The payload (ZIMs + Qdrant collection) is
  architecture-independent. Inference may be absent on that node —
  `INFERENCE_ENDPOINT` points at a LAN box, Hermes, or the cloud dispatcher.
- Dish control is **pluggable and must not assume Pi GPIO.** Preference order:
  (1) Starlink Mini local API, (2) a network smart-relay (works on a laptop),
  (3) GPIO/DC relay as a Pi-only fallback. Verification is still A5-gated.

**Scope of this addendum**
- Uplink (satellite dish) power-state awareness in the dispatcher
- Per-deployment uplink policy (on-demand / windowed / hybrid) in `policies.yaml`
- A deployment power profiler that recommends and writes the uplink policy
- The measurement protocol that produces the power constants the profiler uses

**Explicitly out of scope** (separate workstreams, do not build):
- Sponsor registry, key issuance, and org vetting (E3 program side)
- Hardware kit BOM, enclosure, solar wiring
- Any custom hardware

---

## A0. Addendum invariants — do not violate

- **A1 — Local answering never waits on the uplink.** No query's local-RAG
  answer path may block on dish wake, dish state queries, or remote calls.
  Uplink work is always concurrent with, never in front of, local answering.
- **A2 — Uplink failure is silent-safe, never silent.** Any dish-control
  failure (wake timeout, API unreachable, power fault) resolves to: dish
  commanded off/standby, deployment continues in local mode, user-visible
  "answered locally" indicator on affected answers, event logged. Never retry
  loops that hold the dish active.
- **A3 — Queued escalations survive restart.** In windowed mode, queued
  remote-tier requests persist to disk and are replayed after reboot or power
  loss. A queued item is either answered, expired with a logged reason, or
  still queued — never dropped.
- **A4 — Power policy never truncates answers.** Per `HANDOFF.md` (high-stakes
  answers are never truncated): an approaching window close or battery
  threshold may *defer* an escalation to the next window (with fallback to the
  local answer meanwhile) but may never cut off an in-flight generation.
- **A5 — Dish control is a confirmation-gated capability during provisioning.**
  Any provisioning step that configures dish credentials, dish network access,
  or relay/GPIO control of dish power requires explicit human confirmation
  before execution, consistent with the existing gate policy for
  network-facing operations.
- **A6 — Profiler constants are measured, not assumed.** The profiler ships
  with a constants file clearly marked as placeholder until populated by the
  measurement protocol in §A4. The UI must show whether it is running on
  measured or placeholder constants.

---

## A1. Uplink state machine (dispatcher)

New module owned by the dispatcher (do not fork routing logic into a second
daemon). States:

| State | Meaning |
|---|---|
| `OFF` | Dish unpowered or commanded fully off. Zero draw target. |
| `STANDBY` | Dish in its low-power/standby mode. Fast wake available. |
| `WAKING` | Wake commanded; not yet usable. Bounded by `wake_timeout_s`. |
| `ACTIVE` | Link usable; remote calls permitted. |
| `COOLDOWN` | Grace period after last remote call before returning to STANDBY/OFF (`cooldown_s`), so bursts don't thrash the dish. |

Transitions are driven by the active policy:

- **`on_demand`** — rest state `STANDBY`. A remote-tier query triggers
  `STANDBY → WAKING → ACTIVE`; after `cooldown_s` idle, return to `STANDBY`.
  If wake exceeds `wake_timeout_s`, apply A2 and answer locally.
- **`windowed`** — rest state `OFF`. Remote-tier queries queue (A3). At each
  configured window: `OFF → WAKING → ACTIVE`, drain queue oldest-first, run
  any sync tasks, then `ACTIVE → OFF` at window end — subject to A4 (an
  in-flight generation finishes; new drains stop).
- **`hybrid`** — rest state `OFF` outside windows, but a query whose domain is
  flagged `urgent_escalation: true` in `policies.yaml` may trigger an
  on-demand wake. Everything else queues for the next window.

Requirements:
- Uplink state is queryable by the rest of the system (single source of truth;
  no other component talks to the dish directly).
- Every state transition is logged with timestamp, cause, and battery voltage
  if available.
- The user-facing answer indicator distinguishes: answered locally (by
  design), answered locally (uplink unavailable), answered remotely, queued
  for next window (with the window time shown).

### Dish control path — verify before building
The reference hardware is a **Starlink Mini**. Do not assume a control API.
First task in P-A2 is to verify, on the actual device, which of these works,
in order of preference: (1) the dish's local gRPC API for entering/leaving
its power-save/standby state, (2) a documented app/API sleep schedule the
dispatcher can align windows to, (3) hard power control via smart
relay/GPIO-switched DC as the fallback (which makes `STANDBY`
unavailable — the state machine must run correctly with only
`OFF/WAKING/ACTIVE/COOLDOWN`). Record what was verified and the measured
wake-to-usable time in the constants file (§A4). This verification is
gated per A5.

---

## A2. Configuration schema additions (`policies.yaml`)

Add a top-level `uplink` block per deployment profile:

```yaml
uplink:
  policy: hybrid              # on_demand | windowed | hybrid  (v1 default: hybrid)
  dish_backend: starlink_local  # starlink_local | network_relay | gpio_relay | none
                                # gpio_relay is Pi-only; laptops use the first two
  windows:                    # windowed/hybrid only; local time
    - "07:00-07:15"
    - "13:00-13:15"
    - "19:00-19:15"
  wake_timeout_s: 180         # placeholder — replace with measured value
  cooldown_s: 120
  queue_max_age_h: 24         # queued items expire with logged reason after this
  battery_floor_pct: 20       # below this, uplink policy degrades to OFF;
                              # local serving continues (A1)
```

Per-domain, add the optional flag `urgent_escalation: true` (hybrid mode
only). Validate the whole block in the existing tag-contract/config
validation step; reject overlapping windows and windows shorter than
measured wake time + 2 minutes.

---

## A3. Deployment power profiler

A tool inside the existing deployment configuration flow (same place tier
profiles are set), not a separate app.

**Inputs** (operator-provided): solar panel rated watts, effective sun
hours/day, battery capacity Wh, expected worst-case cloudy-day streak
(days), expected escalations/day, windows/day if windowed.

**Constants** (from §A4 measurement, one file, versioned):
compute average and peak draw under inference; dish active, standby, and
wake-surge draw; measured wake-to-usable seconds; solar derating factor;
usable battery depth-of-discharge.

**Model** (keep it this simple; do not add simulation):
- Daily solar in = panel × sun hours × derating.
- Daily out (on-demand) = compute×24h + dish_active×(escalations × (wake +
  avg call) time) + dish_standby×(remaining hours).
- Daily out (windowed) = compute×24h + dish_active×(windows × window length).
- Autonomy days = (battery × usable depth) ÷ daily out, checked against the
  cloudy-streak input.

**Outputs**: per-policy daily Wh, net surplus/deficit, autonomy days, and a
recommendation. The recommendation may be accepted by the operator, which
**writes the `uplink` block into the deployment profile** — the profiler
advises and configures; it never silently changes a live deployment's policy.
If neither policy is sustainable, say so plainly and state the deficit; do
not recommend the "less bad" option as if it works.

**Acceptance criterion**: given the constants file and a set of inputs, the
profiler's numbers are reproducible by hand from the model above (unit test
with fixed inputs), and accepting a recommendation produces a `policies.yaml`
that passes validation.

---

## A4. Measurement protocol (human-run; agent builds the harness)

Same philosophy as the existing benchmarking methodology: fixed parameters,
reported raw, cold paths excluded or measured separately.

The agent builds a logging harness (timestamped CSV, one row per second is
fine); the human runs the meters. Measure, at minimum:

1. **Compute**: Pi 5 draw at idle, and averaged over a fixed inference run —
   use the established benchmark settings (`num_ctx=1024`, `num_predict=120`,
   `seed=42`, `temperature=0`) against the pinned local model, 10 runs,
   report mean and peak.
2. **Dish**: draw in standby, in active idle (linked, no traffic), during a
   representative remote call, and the wake surge profile from
   standby/off to usable. Record wake-to-usable seconds across 10 wakes;
   report median and worst.
3. **Battery/solar path**: measured usable capacity at the deployment's
   actual load (not nameplate), and conversion losses if an inverter or
   buck converter is in the path.

Results land in the profiler constants file with date, hardware revision,
and firmware versions noted. Until then, A6 applies.

---

## A5. Build phases (append after existing phases; same gate discipline)

- **P-A1 — Config schema & validation.** `uplink` block parsing, validation
  rules, `urgent_escalation` flag. *Accept:* invalid configs (overlapping
  windows, window < wake time) are rejected with clear errors; valid config
  round-trips.
- **P-A2 — Dish control verification & driver.** Verify control path on the
  real Mini (gated, A5), implement the single dish-control module, measured
  wake time recorded. *Accept:* state machine transitions demonstrated live
  in whichever mode set the hardware supports; A2 failure path demonstrated
  by unplugging the dish mid-wake.
- **P-A3 — Dispatcher integration.** Policy-driven state machine, persistent
  queue, answer indicators. *Accept:* A1 proven (local answers unaffected
  with dish disconnected); A3 proven (queue survives a hard reboot);
  windowed drain respects A4.
- **P-A4 — Measurement harness.** Logging harness + constants file format.
  *Accept:* a human can run §A4 and produce a constants file the profiler
  loads without edits.
- **P-A5 — Power profiler.** Model, UI in the config flow, write-back.
  *Accept:* criteria in §A3; placeholder-vs-measured status visible (A6).

Order is fixed: P-A2 before P-A3 (the state machine must be built against
verified hardware behavior, not assumptions).

---

## A6. First thing to do

Read `HANDOFF.md` §0 again. Then confirm with the human: (1) the dish control
path verification plan and its confirmation gate (A5), (2) whether the
reference deployment profile starts as `windowed` or `hybrid`, and (3) the
pinned local model tag currently in use, so the measurement harness targets
the right model.
