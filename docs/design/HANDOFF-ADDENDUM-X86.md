# Library Box — HANDOFF ADDENDUM B1: x86 build variant (used laptops / micro PCs)

This addendum extends `HANDOFF.md` and coexists with Addendum A1. All
invariants in `HANDOFF.md` §0 and A1–A6 remain in force. Nothing here changes
architecture — the dispatcher/worker pipeline, RAG concurrency rules, and
answer-length invariants are platform-independent and stay untouched.

**Goal:** the same Library Box software stack deploys onto a used x86 machine
(business laptop, micro/tiny PC, or capable thin client) with a single arch
switch in the deployment script. One repo, one config format, two targets.

---

## B0. Addendum invariants

- **B1 — One codebase, arch-detected.** No forked install scripts. The
  deployment script detects `uname -m` (`aarch64` vs `x86_64`) and branches
  only where hardware genuinely differs. Everything above the OS layer
  (FastAPI, dispatcher, Qdrant, Kiwix, captive portal) is identical.
- **B2 — Serving capability is verified per role, never assumed.** Every
  deployment declares a serving role (§B1a). For the `ap` role, the radio
  must pass an explicit AP-mode check (`iw list` shows AP support AND a live
  hostapd smoke test) before provisioning proceeds; on failure the script
  requires the designated USB adapter (MT7612U-class) or a role change, and
  refuses to continue on an unverified radio. For `wired-ap`, the check is
  link + DHCP lease served over the ethernet segment. For `kiosk`, the check
  is the kiosk browser reaching the portal on localhost and auto-restarting
  after a forced kill. A Library Box that boots but can't serve its users is
  a silent field failure — the accept test must exercise the actual serving
  path for the declared role.
- **B2a — A missing radio is a role constraint, not a rejection.** Machines
  that fail the AP radio check remain valid targets for `wired-ap` and
  `kiosk` roles. The preflight reports which roles the hardware supports;
  it never marks a machine unusable solely for lacking AP-capable Wi-Fi.
- **B3 — Laptop batteries are a UPS, not a battery bank.** On laptop targets,
  configure for permanent-AC operation: charge thresholds capped (~60–80%)
  where the platform supports it, lid-close ignored, and clean shutdown on
  low battery. Do not model the laptop battery as deployment autonomy in the
  power profiler — it covers brownouts and transfer gaps only.
- **B4 — Power constants are per-platform.** The A4 measurement protocol
  applies per hardware target. Pi constants are never reused for an x86
  build; the profiler constants file gains a `platform` field and the
  profiler refuses to run with a platform mismatch.

---

## B1a. Serving roles

One new top-level field in the deployment profile:

```yaml
serving:
  role: ap          # ap | wired-ap | kiosk
  kiosk_also_ap: false   # kiosk only; run AP stack too if radio passes B2
```

| Role | Radio needed | Network stack | Interface to users |
|---|---|---|---|
| `ap` (default, = Pi behavior) | Yes (verified) | hostapd + dnsmasq + nginx portal | Users' own devices over Wi-Fi |
| `wired-ap` | No | dnsmasq + nginx over ethernet → **external AP in bridge/dumb-AP mode** | Users' own devices via the external AP |
| `kiosk` | No | nginx on localhost only (plus AP stack iff `kiosk_also_ap` and B2 passes) | The machine's own screen/keyboard |

**`wired-ap` rules:**
- The external device MUST be a dumb AP (bridge mode). The laptop remains
  the DHCP/DNS authority on the segment. If the external device NATs or
  serves DHCP, captive-portal redirect and same-origin behavior break —
  provisioning must detect a competing DHCP server on the segment and stop.
- Config delta from `ap` is only the interface dnsmasq binds to (ethernet
  instead of wlan). Portal, addressing, and paths are unchanged.
- Reference external APs are cheap and often better radios than any laptop
  card (dedicated AP silicon, real antennas): a used OpenWrt-capable AP or
  a GL.iNet-class travel router in AP mode. Document one known-good model
  and its bridge-mode setting in `install-x86.md`.

**`kiosk` rules:**
- Browser in kiosk mode (no URL bar, no tabs) pointed at the portal on
  `http://localhost`, launched by a systemd user service with
  auto-restart on exit/crash.
- Screen blanks after idle timeout (this is a power feature — display draw
  is measurable in the A4/B4 constants; measure screen-on and screen-off
  separately).
- Suits the clinic scenario directly: zero client-device dependency, no
  onboarding, fixed physical point of access. This is a first-class
  deployment mode, not a degraded one.
- `kiosk_also_ap: true` composes both: terminal at the desk, Wi-Fi for
  staff devices — only if the radio passes the B2 `ap` check; otherwise
  the flag is refused at validation, not silently ignored.

Roles interact with Addendum A1 only through the answer indicator: in
`kiosk` mode the "answered locally / remotely / queued" indicator renders
on the kiosk screen itself; the indicator semantics are unchanged.

---

## B1. What changes in the install/automation docs

### OS & first boot
| Concern | Pi 5 (current) | x86 target |
|---|---|---|
| Base OS | Raspberry Pi OS Trixie Lite | Debian 13 (Trixie) netinst, amd64 |
| First-boot pitfalls | cloud-init hang, dead `firstrun.sh`, console-only SSH enable | Mostly gone — preseed or manual install works; laptops have a built-in console |
| Boot config | EEPROM boot order (set on-device), `config.txt` | UEFI settings: AC power-loss → power on ("restore on AC" where present), disable secure boot if needed |
| Storage | NVMe HAT / SD | Internal SATA/NVMe — no change to layout script |

The Trixie pitfall list in the current docs gets split into a **Pi-specific**
section and a **common** section. Ollama's `daemon-reload && restart` to
rebind `0.0.0.0`, the `OLLAMA_MODELS=` fresh-install trap, and
`systemd-run --setenv=HOME=/root` are all common — they follow Ollama, not
the Pi.

### Deployment script (`deploy.sh` or equivalent)
- Add an arch-detect block at the top; set `$PLATFORM` to `pi5` / `x86`.
- **Skip on x86:** EEPROM boot-order step, `config.txt` edits, Pi firmware
  checks, `vcgencmd`-based thermal/undervolt monitoring.
- **Add on x86:**
  - `intel_pstate`/`amd_pstate` governor set to `powersave`
    (or `schedutil`), plus `powertop --auto-tune` applied via a systemd
    oneshot at boot — this is worth 2–5W idle on most laptops.
  - Laptop-specific: `HandleLidSwitch=ignore` (+`ExternalPower` variant) in
    `logind.conf`; charge threshold via `/sys/class/power_supply/BAT0/
    charge_control_end_threshold` where exposed (ThinkPads, most Dells;
    fall back gracefully where absent).
  - UPS behavior: a small systemd service watching battery percentage on
    AC-loss; below a floor (e.g. 15%), clean shutdown. Log AC-loss events —
    they're free brownout telemetry for the deployment site.
- **Role-aware serving verification (B2)**, ordered *before* network config:
  - `ap`: (1) `iw list` → AP in supported interface modes; (2) throwaway
    hostapd on 2.4GHz, confirm beacon via a second interface or operator
    phone confirmation; (3) on failure, print the exact verdict, name the
    supported USB adapter (MT7612U-class) **and the alternative roles the
    machine still supports** (B2a), then exit. Prefer the USB adapter over
    the internal card when both are present.
  - `wired-ap`: confirm ethernet link, scan the segment for a competing
    DHCP server (fail hard if found — the external AP is misconfigured as
    a router), then serve and confirm a test lease.
  - `kiosk`: confirm the kiosk browser service reaches the portal at
    localhost and restarts after a forced kill.

### hostapd / dnsmasq / nginx / captive portal
No changes — interface names are already discovered, not hardcoded (verify
this; if the current script assumes `wlan0`, fix it to enumerate, since USB
adapters commonly come up as `wlx…` MAC-named interfaces under predictable
naming). Same-origin relative-path portal behavior is unaffected.

### Ollama & models
- Same install path. Add a platform note: on x86, verify AVX2 with
  `grep avx2 /proc/cpuinfo` during preflight; warn-and-continue is not
  acceptable — no-AVX2 machines (pre-Haswell, Atom-class) fail preflight.
  AVX2 is a CPU-capability check, separate from the memory-tier check below
  (I14) — the two must not be merged into one preflight gate.
- The x86 build path is explicitly heterogeneous: this addendum puts the
  same software stack on a fixed-8GB thin client and on a used laptop an
  operator has upgraded to 32GB. That is exactly why the model tag,
  `num_ctx`, `keep_alive`, and `OLLAMA_MAX_LOADED_MODELS` cannot be a single
  doc-level constant for "x86" — a doc-level RAM number would be wrong for
  most of this fleet by construction. Instead, `python -m
  librarybox.preflight.memtier` detects the installed memory tier
  (`tier-4g` / `tier-8g` / `tier-16g`, boundaries in `policies.yaml`
  `hardware.memory_tiers`) the same way it does on the Pi, and every
  capacity-dependent setting is read from that tier's posture in
  `policies.yaml` `hardware.postures` (I14). CMA adjustment is a Pi-only
  concept and is a no-op on x86; the detection logic is otherwise identical.
- `tier-8g`'s posture pins `gemma4:e2b`; `tier-16g` ships a deliberately
  `null` model tag in `policies.yaml` — an operator with a 16GB-class
  machine chooses and measures a model for that tier rather than inheriting
  a number proven only on the Pi 5 8GB rig. Do not hardcode a "16GB machines
  get a bigger model" rule in this doc; that decision lives in the posture.

### Benchmark & measurement
- Run the standard fleet benchmark (`num_ctx=1024`, `num_predict=120`,
  `seed=42`, `temperature=0`, `keep_alive=0`, report
  `eval_count/eval_duration`) on each new x86 model *before* it's accepted
  as a deployment target; record results in a hardware compatibility table
  in the docs.
- A4 measurement protocol runs per-platform (B4). Laptop targets add one
  measurement: draw while charging the internal battery vs. battery-full
  float, since post-brownout recharge is a real load the solar model must
  absorb.

### Docs structure
```
docs/
  install-pi5.md          # existing, trimmed of common material
  install-x86.md          # new: preseed notes, UEFI checklist, radio verify
  install-common.md       # Ollama, Qdrant, Kiwix, portal, dispatcher
  hardware-compat.md      # the table below + benchmark results as measured
```

---

## B2. Hardware compatibility shortlist (candidate used laptops)

Screening criteria: AVX2 (Haswell+/Zen+), **two SODIMM slots** (dual-channel
upgradeable) or soldered dual-channel, meets `tier-8g` (`tier-16g` target),
sane Linux support, low idle draw, cheap and abundant used. Tier boundaries
live in `policies.yaml` `hardware.memory_tiers` (I14); the RAM column below
is the physical capacity/upgrade-ceiling of each specific machine, which is
a hardware-inventory fact, not a tier assignment — the installed tier is
still detected at install time on whatever a given unit was bought with.
Prices are typical US used market, mid-2026.

### Tier 1 — recommended defaults
| Model | CPU (typical) | RAM | Idle draw* | ~Price | Notes |
|---|---|---|---|---|---|
| Lenovo ThinkPad T480 | i5-8250U / i5-8350U | 2× SODIMM, to 32GB | 4–6W | $110–160 | Best all-rounder. Dual battery (bridge + hot-swap external) = built-in extended UPS. Charge thresholds fully supported. |
| Lenovo ThinkPad T470 | i5-6300U / i5-7300U | 2× SODIMM, to 32GB | 4–6W | $80–120 | Same dual-battery design, one CPU gen back, cheaper. |
| Dell Latitude 5490 | i5-8250U | 2× SODIMM, to 32GB | 5–7W | $100–150 | Abundant off-lease. Dell exposes charge modes via BIOS/`cctk`. |
| Dell Latitude 5480 | i5-6300U / 7300U | 2× SODIMM, to 32GB | 5–7W | $80–120 | Budget version of the above. |
| HP EliteBook 840 G5 | i5-8250U | 2× SODIMM, to 32GB | 5–7W | $110–160 | Solid Linux support; check BIOS for AC-recovery option. |

### Tier 2 — fine with caveats
| Model | CPU | Caveat |
|---|---|---|
| ThinkPad T480s / X1 Carbon G6 | i5-8250U | Thin/light, but T480s: 1 slot + soldered; X1: all soldered. Buy the config that meets `tier-16g` or don't — soldered RAM means the tier is fixed for life at purchase. |
| HP EliteBook 840 G3/G4 | i5-6200U/7200U | Older battery stock — expect to replace the battery for UPS duty. |
| ThinkPad E480 / E490 | i5-8250U | Cheaper build, single fan, weaker thermals under sustained load. |
| ThinkPad E485 / E495 | Ryzen 5 2500U / 3500U | Zen/Zen+ AVX2-capable and cheap; early AMD firmware quirks — test suspend/AC behavior per unit. |
| Dell Latitude 7490 | i5-8350U | Great machine, slightly pricier for identical inference performance. |

### Tier 3 — avoid for this project
- Anything pre-Haswell (no AVX2): ThinkPad T430/T440, Latitude E6430-era.
- Pentium/Celeron/Atom-derived (N-series, Gemini Lake): many lack AVX entirely.
- Consumer thin-and-lights with single-channel soldered 8GB (many Ideapads,
  Aspires): bandwidth-starved and non-upgradeable.
- 45W H-series gaming laptops: performance is fine but idle draw (10–20W)
  wrecks the solar math for no benefit at e2b model sizes.

\* Idle draw figures assume `powertop --auto-tune`, screen off, radios per
config — verify per A4/B4, never assume.

### Non-laptop honorable mentions
| Model | Why |
|---|---|
| ThinkCentre M720q / M710q Tiny | $70–130, i5-8500T 6-core, dual SODIMM, 8–12W idle — best raw value where a screen/keyboard isn't needed. |
| OptiPlex 3060/7060 Micro | Same class as above; abundant. |
| HP t740 thin client | Ryzen V1756B (Zen+), dual-channel DDR4, near-silent, ~$80–120. The only common thin client worth deploying. |

---

## B3. Suggested phase (append to build plan)

- **P-B1 — x86 install path.** Arch-detect, doc split, role field +
  validation, role-aware preflight (AVX2 + serving verify per B2), laptop
  power config, UPS shutdown service, kiosk browser service.
  *Accept:* clean install on one Tier-1 laptop from `install-x86.md` alone,
  once per role: (`ap`) radio-verify blocks on a non-AP internal card and
  passes with the MT7612U; (`wired-ap`) competing-DHCP detection blocks
  when the external AP is left in router mode, passes in bridge mode, and a
  phone completes a query through the external AP; (`kiosk`) a query is
  completed at the machine's own screen with no radio present, and the
  browser recovers from a forced kill. Standard fleet benchmark recorded
  into `hardware-compat.md`.

P-B1 has no ordering dependency on P-A1…P-A5 and can run in parallel, except
that B4 (per-platform constants) must land before the power profiler (P-A5)
is pointed at an x86 deployment.
