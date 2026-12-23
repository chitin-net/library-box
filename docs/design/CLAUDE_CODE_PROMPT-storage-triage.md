# Claude Code prompt — Library Box NVMe storage-fault triage

Copy everything below the line into a Claude Code session started in the
repo directory (`Desktop/AI In A Box`).

---

You are running the storage-fault triage for the Library Box. Two Raspberry
Pi 5 boards have died with the same signature eight days apart, and the root
cause is not established. Your job is to execute the ordered plan, bank
evidence, and record results — not to get the box back into service.

## Read first, in this order

1. `STORAGE-FAULT-INVESTIGATION.md` — the complete case file. Start with the
   **RESUME block at the very top**, then **§18–§20**, which are the current
   status. ⚠️ §12–§15 argue for an APST cause that §19 **disproved** — read
   them as history only, never as instructions.
2. `INSTALL-PI-TEST.md` §P12 (storage triage field guide), P13 (sudo over
   ssh), P14 (persistent journald), P15 (`cmdline.txt` is one line).
3. `HANDOFF.md` §0a — hardware inventory.

## Situation — UPDATED 2026-08-22 (supersedes the original brief below)

- Box: Pi 5 8 GB (`d04170`), EDILOCA EN680E 512 GB NVMe (MAXIO MAP1202,
  DRAM-less) in an Argon NEO 5 case, official 27 W PSU, at `192.0.2.83`.
- **FIVE failures. The box is POWERED OFF pending an SD card.**
- **APST is EXCLUDED, not the leading hypothesis.** `…=20000` failed in ~17
  then ~10 minutes; `…=0` failed in **38 seconds**. Anything in this prompt or
  in investigation §12–§15 that treats APST as the cause is **superseded**.
- **The failure was captured** via netconsole (investigation §18): the endpoint
  resets itself — `CSTS=0xffffffff`, COMMAND register back to `0x0000`, no AER,
  no link-down. On-box logging cannot capture this; netconsole is mandatory.
- **Leading hypothesis now: bus-side power management** (`pcie_aspm=off`, then
  `pcie_port_pm=off`), which can reset an endpoint without AER or link-down.

### Start here, in this order

1. Read the **RESUME block at the top of `STORAGE-FAULT-INVESTIGATION.md`**,
   then §18, §19, §20. Skip §12–§15 except as history.
2. Build the **SD rig** (§20): Pi OS Lite 64-bit **Trixie**, NVMe attached but
   unmounted, no fstab entry. Boot order needs no change.
3. Re-arm **netconsole + kmsg beacon** (§17.3, §20.3) — their configs live on
   the NVMe and do not carry over. Start the listener on the driving machine.
4. **Rung 3:** add `pcie_aspm=off`, keeping `…=0`. One variable.
5. Then the **destructive write test** (§9 Step 3), now safe and still unrun.

⚠️ Phases 0–5 below were written for the original APST plan and are retained
for their *method* (gating, evidence banking, one-variable discipline), not
their conclusions. Phase 5's APST soak is complete and negative.

## HARD RULES — do not violate

- **Never reboot or power-cycle the box on your own.** Every reboot is
  proposed to the human first, with the reason. If the failure signature
  appears mid-session (`Input/output error` on fresh reads, ssh resets with
  no banner), STOP issuing commands, record timestamps and exact output, and
  ask the human for a console photo **before anyone touches power**.
- **No destructive command without an explicit 🚦 gate.** Anything that
  writes to the NVMe (the `dd` write test, reflash, fsck without `-n`)
  requires the human's explicit yes, and never before salvage (Phase 2) and
  evidence banking (Phase 4) are complete.
- **Diagnostics never run from a root filesystem on the suspect drive.**
  All triage from Phase 3 onward runs on an SD-booted rig with the NVMe as
  an unmounted data device. This mistake destroyed the evidence twice.
- `/boot/firmware/cmdline.txt` is a **single space-separated line**; a stray
  newline bricks the boot (P15). Show the human the exact before/after line
  and get confirmation before writing it.
- SMART and the controller error log must be pulled over the **PCIe link**,
  never through a USB bridge (bridges eat NVMe admin commands; a blank
  result over USB is not a result).
- Non-interactive ssh has no `/usr/sbin` on PATH (P11) and no sudo tty
  (P13) — use absolute paths and the documented sudo pattern; use one
  ControlMaster connection, not dozens of one-shots.
- **Bank every piece of evidence off-box** (into the repo on the driving
  machine, e.g. `triage-2026-08/`) the moment you collect it. Assume the box
  can die at any time, because it has, twice.
- Record results as you go in `STORAGE-FAULT-INVESTIGATION.md` §12 and, for
  the final verdict, `docs/hardware-compat.md`. State claims at the strength
  the evidence earns — "consistent with", not "proves", unless it proves.

## Phase 0 — state check and volatile evidence (box is up)

1. Confirm reachability and uptime. Do not start any Library Box services or
   resume project work on this box.
2. `journalctl --list-boots`. If a previous boot exists, immediately bank
   `journalctl -b -1 -k` (full, plus a `grep -iE 'nvme|ext4|pcie|aer'`
   extract) off-box — that is the lost failure-time console, recovered.
3. Enable persistent journald if it is off (P14).
4. Bank the current boot's `dmesg` — journal-recovery and fsck lines show
   what the power-cycle did to the filesystem.
5. Ask the human, and record the answers in investigation §11:
   - Was the drive reflashed between build 1 and build 2, or booted as-is?
   - Does the Argon40 case route the Pi's power through its own board?
   - Do they have the boot-console photo? Transcribe anything relevant.
   - Is a spare NVMe drive available for the eventual swap test?

## Phase 1 — salvage 🚦 (reads only, but gate the mount)

While the box is up and reads work, copy the ZIM corpus and anything else
expensive to rebuild off-box (`rsync -a` to the driving machine). Verify the
copy (file count + spot checksums) before declaring it done.

## Phase 2 — build the SD rig

The human flashes a fresh SD card with Pi OS and boots the Pi from it, NVMe
present but unmounted. You verify: root is on the SD, the NVMe is visible as
`/dev/nvme0n1` and unmounted, persistent journald is on. From here on, this
is the only rig you run tests from.

## Phase 3 — bank non-destructive evidence (highest value in the case)

Over the PCIe link, in this order, banking each output off-box:

```bash
lspci -vv | grep -A12 -i 'non-volatile'   # negotiated link speed/width — never recorded
sudo nvme list                             # model + firmware revision
sudo nvme smart-log /dev/nvme0             # expect unsafe_shutdowns >= 2; note critical_warning, media_errors, temp
sudo nvme error-log /dev/nvme0 | head -60  # controller's own record — survives power cycles, never read
sudo dumpe2fs -h /dev/nvme0n1p2            # fs error history as it stands post-reboot
sudo dmesg | grep -iE 'nvme|pcie|aer'
```

Interpret each result against investigation §6 before moving on. If SMART or
the error log already convicts something (e.g. `media_errors > 0`,
controller-internal errors at the failure times), say so and re-plan with the
human.

## Phase 4 — the write test 🚦 (destructive — destroys the filesystem)

Only after Phases 1–3 are complete and the human explicitly approves
(the salvage copy is the only surviving data after this):

```bash
sudo dmesg -w &      # watch the link live
sudo dd if=/dev/zero of=/dev/nvme0n1 bs=1M count=8192 oflag=direct status=progress
```

The result is not the throughput number — it is whether `dmesg` shows
`nvme nvme0: I/O tag … timeout, reset controller`, an AER error, or a link
retrain. Also check `nvme smart-log` temperature across the run.

## Phase 5 — discriminator 1: disable APST, then soak

1. Reflash the NVMe with a fresh OS (settles open question 1 for build 3).
2. Add `nvme_core.default_ps_max_latency_us=0` to the **single line** of
   `/boot/firmware/cmdline.txt` (🚦 show the human the exact line before and
   after). After boot, verify it took: `grep -o 'nvme_core[^ ]*' /proc/cmdline`.
3. Enable persistent journald, then set up the soak per investigation §12.3:
   - cron on the box, every 5 min: `date >> /var/log/soak-heartbeat.log && sync`
     (the bait — a small write landing after the drive has idled);
   - hourly probe from the driving machine:
     `ssh box 'cat /proc/loadavg && tail -1 /var/log/soak-heartbeat.log'`
     (a fresh exec from disk — the first thing to fail);
   - daily `dmesg | grep -iE 'nvme|timeout|reset|aer'` sweep, banked off-box.
4. **Pass:** 7 consecutive clean days (no EIO, no no-banner ssh resets, no
   nvme timeout/reset lines, gapless heartbeat log). Record as "APST-class
   fault, mitigated by the parameter" — not as proof against the platform
   combination.
5. **Fail:** signature or nvme timeout recurs → stop, console photo before
   power, then next discriminator with the same soak protocol each time:
   `pcie_aspm=off` → `dtparam=pciex1_gen=1` (config.txt) → swap in the spare
   NVMe (same case/cable/PSU) → run the original drive bare-board outside
   the Argon case.

## Phase 6 — record the verdict

Whatever the outcome:

- Update `STORAGE-FAULT-INVESTIGATION.md` §12 with dates, raw outputs, and
  the conclusion at its earned strength.
- Add a row to `docs/hardware-compat.md`: EN680E, firmware revision, failure
  signature, required parameter, soak result — and the standing
  recommendation that the **EN680E is disqualified as a fleet part** for
  unattended deployments even if the workaround holds (investigation §12.4).
- If the workaround is kept on the bench rig, propose (do not silently
  implement) a preflight check that verifies
  `nvme_core.default_ps_max_latency_us=0` is present in `/proc/cmdline` for
  this drive model, so a reflash cannot silently reintroduce the fault.

## First thing to do

Read the **RESUME block at the top of `STORAGE-FAULT-INVESTIGATION.md`**, then
§18–§20. Confirm with the human where the hardware actually is (box off? SD
card written? NVMe still attached?) and start at the earliest incomplete step
in the "Start here" list above. Do not act on the APST conclusions in §12–§15 —
they are disproven.
