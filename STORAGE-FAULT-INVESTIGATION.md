# Library Box — NVMe storage fault investigation

> Network addresses, MAC addresses, the drive serial, machine ID and partition
> IDs were replaced with placeholders here and in `triage-2026-08/` before
> publication. Nothing else in the captures was changed.

> ## ▶︎ RESUME HERE — read this block first
>
> **State: PAUSED 2026-08-22. Box is POWERED OFF. Investigation OPEN, 5 failures, root cause not yet found.**
>
> **⚠️ Sections 1–15 are a historical record and contain a hypothesis that was
> later DISPROVEN.** §12–§15 build the case that NVMe **APST** was the cause.
> It was tested and **excluded** in §19. Do not act on §12–§15 recommendations.
> If you read only three things, read **§18** (the captured failure), **§19**
> (APST excluded), **§20** (the SD build sheet).
>
> ### What is actually known
>
> An **EDILOCA EN680E 512 GB** (MAXIO **MAP1202**, DRAM-less, `1e4b:1202`, fw
> `GTe03120`) has killed the box **five times**, across **two different Pi 5
> boards** and **two different ribbon cables**, always with the same drive,
> Argon NEO 5 case and official 27 W PSU.
>
> The failure, captured via netconsole (§18):
> ```
> nvme nvme0: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0x10
> nvme 0001:01:00.0: enabling device (0000 -> 0002)   ← COMMAND was 0x0000
> nvme nvme0: Disabling device after reset failure: -19
> ```
> **The endpoint resets itself.** Config space still answers, MMIO returns
> all-ones, and there are **no AER errors, no link-down, no retrain** — the PCIe
> link does not drop. The drive's own error log is empty after five failures.
>
> ### Eliminated (each on evidence, not argument)
>
> media/wear · thermals · both Pi 5 boards · both FFC cables · PSU sag ·
> PCIe link *integrity* · **APST entirely** (`=20000` → ~17 min then ~10 min;
> `=0` → **38 s**)
>
> ### Still live
>
> **Bus-side power management** — `pcie_aspm=off`, then `pcie_port_pm=off`.
> This can reset an endpoint *without* producing AER or link-down, which is why
> the absence of those demotes link integrity but not link power management
> (§18.3). Behind it: the Argon carrier board, then signal integrity, then
> hardware isolation.
>
> ### Next actions, in order
>
> 1. **Build the SD rig — §20.** Pi OS Lite **64-bit Trixie** (match the
>    existing install exactly). Boot order needs no change (`0xf461` tries SD
>    first). NVMe stays attached but **unmounted**, no fstab entry.
> 2. **Re-arm instrumentation** — netconsole (§17.3) and the kmsg beacon; both
>    configs live on the dying NVMe and will not carry over. Start the listener:
>    `python3 triage-2026-08/netconsole-listener.py 6666`
> 3. **Rung 3: add `pcie_aspm=off`**, keeping `nvme_core.default_ps_max_latency_us=0`
>    (now a known-excluded variable, so this is still one change).
> 4. **Run the destructive write test (§9 Step 3)** — deferred since day one for
>    want of a safe rig; the drive holds nothing worth keeping.
>
> ### Two standing rules, learned the hard way
>
> - **Never power-cycle before capturing.** It destroyed evidence twice.
> - **One variable per test.** The kernel suggests
>   `…=0 pcie_aspm=off pcie_port_pm=off` together; applying all three gives a
>   working box and no answer.
>
> ### Where everything lives
>
> | | |
> |---|---|
> | This case file | `~/Desktop/AI In A Box/STORAGE-FAULT-INVESTIGATION.md` |
> | Raw evidence, 2 captured failures | `triage-2026-08/netconsole.log` (2120 lines) |
> | Listener / beacon / soak tooling | `triage-2026-08/` |
> | Field guide | `INSTALL-PI-TEST.md` **P12** (triage), **P14** (journald trap), **P15** (cgroup) |
> | Parts verdict | `docs/hardware-compat.md` — EN680E **disqualified, no known workaround** |
> | Session prompt | `docs/design/CLAUDE_CODE_PROMPT-storage-triage.md` |
>
> ⚠️ **This directory is not a git repository.** Everything above exists only on
> disk on the M4. Nothing is backed up.
>
> ### Project impact
>
> Library Box work is **not** actually blocked by this — the project never
> needed this NVMe. Once the OS is on SD, §10's blanket "blocked until storage
> is resolved" can be lifted for everything except tier-8g-on-NVMe claims.
> Test suite green throughout: **317 passed, 6 skipped**.


**Status as of 2026-08-22: UNRESOLVED. Two boards down, one signature, root
cause not established. The build-2 box was power-cycled on 2026-08-22 and
restarted — the failed-state evidence has expired; see §12.**

The Library Box has suffered the same catastrophic storage failure twice, on two
different Raspberry Pi 5 boards, eight days apart. This document is the complete
record: what happened, what was tested, what each result eliminated, what was
never tested, and what to do next.

Companion material:
- `INSTALL-PI-TEST.md` **P12** — the field-guide version, with the diagnosis
  table and the step-by-step triage procedure.
- `INSTALL-PI-TEST.md` **P14** — volatile journald, which destroyed the build-1
  evidence.
- `docs/design/HANDOFF.md` **§0a** — hardware inventory and rig status.
- `docs/design/CLAUDE_CODE_PROMPT-storage-triage.md` — the ready-to-run prompt for the
  Claude Code session that executes the plan in §12.

---

## 1. One-paragraph summary

A brand-new NVMe SSD, in an Argon40 case, on an official 27 W PSU, has twice
taken down a Pi 5 with hard block-layer I/O errors (`error -5` / `EIO`) leading
to an aborted ext4 journal and an unusable system. The first failure was on a
4 GB Pi 5; the second, after a board swap and a **new** ribbon cable, on an 8 GB
Pi 5. Both failures occurred at or near **idle**, not under load. The board and
the cable are therefore largely exonerated; the drive, the Argon40 case (which
contains its own M.2 carrier board), and the PSU are what carried across. The
leading hypothesis is now an **NVMe power-state (APST) firmware fault**, because
it is the only candidate that explains idle-time failure on nearly-new media
surviving a board swap. It has not yet been tested. §12 strengthens this case
and defines the test protocol.

---

## 2. Hardware under investigation

| Component | Detail | Shared across both failures? |
|---|---|---|
| Pi 5, 4 GB | board revision `c04170` | ❌ build 1 only |
| Pi 5, 8 GB | board revision `d04170` | ❌ build 2 only |
| NVMe SSD | **EN680E 512 GB** (476 GB usable), **new** at the start of build 1, 10 GB lifetime writes | ✅ **both** |
| PCIe FFC cable | build 1: original. build 2: **brand new**, visually undamaged | ❌ different cable each time |
| Case | **Argon40**, including its own M.2 carrier board and power path | ✅ **both** |
| PSU | **official 27 W USB-C PD** | ✅ **both** |
| OS image / filesystem | ⚠️ unestablished whether build 2 reflashed or booted the build-1 filesystem as-is | ❓ **must be answered** |

⚠️ **Documentation discrepancy to resolve:** `INSTALL-PI-TEST.md` line 49 lists
the parts as a "128 GB NVMe SSD", but the triage evidence and the drive model
both say 512 GB. One of the two is wrong. This matters only for the parts list,
not for the diagnosis, but it should be corrected.

---

## 3. Timeline

### Build 1 — 4 GB Pi 5 (`c04170`), 2026-08-15

1. Install proceeded through the manual. Box reachable, services coming up.
2. SSH began refusing connections with **no banner**:
   ```
   debug1: Connection established.
   debug1: Local version string SSH-2.0-OpenSSH_10.2
   kex_exchange_identification: read: Connection reset by peer
   ```
   Throughout this, ping answered in 0.4 ms and nginx kept serving on port 80.
3. **Misdiagnosis #1:** read as sshd rate-limiting (`MaxStartups`) after a long
   run of one-shot `ssh box '...'` commands. Wrong.
4. **Wrong turn #1:** a power-cycle was recommended to recover access. SSH came
   back for a few minutes, then:
   ```
   $ ssh box 'free -h'
   bash: line 1: /usr/bin/free: Input/output error
   $ ssh box 'echo hi'
   /bin/bash: Input/output error
   ```
   The power-cycle destroyed the journal (see §7, Wrong turns).
5. Box became unusable; console showed a login prompt that bounced straight back
   after a correct password.
6. Console capture (HDMI, photographed) gave the ground truth:
   ```
   [   68.641510] EXT4-fs error (device nvme0n1p2) in ext4_reserve_inode_write:6357: IO failure
   [   68.641582] EXT4-fs error (device nvme0n1p2) in ext4_dirty_inode:6562: IO failure
   [   68.641618] EXT4-fs error (device nvme0n1p2) in ext4_reserve_inode_write:6357: Journal has aborted
   [   68.641693] EXT4-fs error (device nvme0n1p2) in ext4_do_writepages:2954: IO failure
   [   68.641722] EXT4-fs (nvme0n1p2): failed to convert unwritten extents to written extents
                  -- potential data loss! (inode 32307, error -5)
   [   68.641759] EXT4-fs error (device nvme0n1p2): ext4_journal_check_start:87: Detected aborted journal

   librarybox login:
   librarybox login:
   ```
   **It fired 68 seconds after a clean boot, under a trivial write** (creating
   `/var/log/journal`).
7. Read-only triage run from an SD-booted Pi with the drive attached over **USB**
   — deliberately a different interface from the one that failed. Results in §5.
8. **Wrong turn #2:** during a reseat attempt intended to test the cable, the
   board's **PCIe FFC connector was mechanically destroyed**. The 4 GB board
   lost its NVMe path permanently. This damage happened *after* and *because of*
   the fault — it is not a candidate cause, though it was briefly and wrongly
   treated as one.

### Interim — 2026-08-15 → 2026-08-21

Replacement 8 GB Pi 5 ordered and received. Work continued off-hardware on
**I14 (memory capacity is detected, never assumed)**, prompted directly by the
board swap.

### Build 2 — 8 GB Pi 5 (`d04170`), 2026-08-21

1. Box built with the **same drive, same Argon40 case, same PSU, new FFC cable**.
2. Healthy for a **full working session**, verified by real work completing:
   - I14 memory detection ran and matched hand arithmetic
   - deployment profile written to `/var/lib/librarybox/deployment-profile.json`
   - drift-refusal gate exercised successfully
   - a full `rsync` of the repository completed cleanly
3. Then, **mid-session — no reboot, no power event, no heavy job running**:
   ```
   $ ssh box '... systemctl list-unit-files | grep -i librarybox ...'
   bash: line 1: ls: command not found
   bash: line 1: /usr/bin/grep: Input/output error
   bash: line 1: python3: command not found
   ```
   Roughly one minute later:
   ```
   $ ssh box 'echo alive'
   /bin/bash: Input/output error
   $ sftp box
   Connection closed
   ```
4. Everything not touching the disk stayed healthy:
   ```
   4 packets transmitted, 4 packets received, 0.0% packet loss
   round-trip min/avg/max/stddev = 0.391/0.527/0.636/0.103 ms
   tcp/22: OPEN     tcp/80: OPEN
   $ curl -i http://<box>/
   HTTP/1.1 404 Not Found
   Server: nginx
   ```
5. **No power-cycle at the time.** The box was deliberately left in the failed
   state to preserve evidence, and was re-verified still in that state on
   2026-08-21.

### Build 2, continued — 2026-08-22: power-cycled

The box was power-cycled in an attempt to bring it back, and it restarted. The
failed-state evidence (console capture of the second failure's kernel messages,
pre-reboot filesystem state) is **gone** — see §12 for exactly what expired,
what survives, and the revised first actions. The operator is attempting to
photograph whatever the console shows on this boot.

---

## 4. The signature, and how to read it

Anything already resident in RAM keeps working. Anything needing a **fresh read
from disk** fails. That single rule explains every symptom:

| Observation | Why |
|---|---|
| ping fine, nginx serving | kernel and nginx pages already resident |
| sshd accepts TCP then resets with no banner | sshd (resident) accepts the connection, then cannot read its child binary from disk to `fork`/`exec` — closes before writing a version string |
| `Input/output error` on a specific binary | that binary's pages were evicted and cannot be re-read |
| `command not found` for a binary that exists | the shell could not read the *directory* to resolve the name |
| bash itself fails last | its pages were hottest and were evicted last |
| console `login:` loops after a correct password | `/bin/login` cannot exec a shell it cannot read |

**Build 2 showed the progression inside a single command** — `command not found`
and `Input/output error` arriving together, then bash going unreadable a minute
later. Nothing "breaks" at the moment you see the error; you are watching page
cache drain on a filesystem that is already dead underneath.

`error -5` is `EIO`: the block layer returned a hard I/O error, ext4 gave up and
aborted its journal, and from that moment nothing touching the disk can succeed.

---

## 5. Evidence collected

### Build-1 read-only triage (SD-booted Pi, drive over USB)

```bash
sudo fsck.ext4 -n -f /dev/sda2        # -n writes nothing
sudo dumpe2fs -h /dev/sda2
for off in 0 50000 100000 150000 200000 250000 300000 350000 400000 450000; do
  sudo dd if=/dev/sda bs=1M count=64 skip=$off of=/dev/null || echo "ERROR at ${off}MB"
done
sudo dmesg | grep -iE 'error|reset|timeout'
```

| Check | Result | Reading |
|---|---|---|
| `fsck.ext4 -n -f` | clean in 3.2 s, only `orphan_present` leftover | filesystem **aborted, not corrupted** — ext4 protecting itself |
| sampled read, 20 × 64 MB over 476 GB | 0 errors, 0 kernel messages | **media reads fine on a different interface** |
| `Lifetime writes` | **10 GB** | nearly-new drive; **not wear-out** |
| `Last write time` | **`Wed Dec 31 18:00:11 1969`** | garbage — the final superblock write itself failed |
| `FS Error count` | **absent entirely** | ext4 could not even write its own error record |

⚠️ The USB enclosure negotiated **USB 2.0** (~39 MB/s, attached via
`usb-storage` rather than `uas`). That is a property of the enclosure, not a
verdict on the drive, and it makes a full-surface scan impractical (476 GB at
39 MB/s is over three hours).

### Build-2 evidence

Remote symptom capture only (§3). **No console capture was taken while the box
was in the failed state, and the 2026-08-22 power-cycle has now closed that
window** (§12). The evidence that survives a power-cycle — the drive's own
SMART data and controller error log — has still never been collected and is now
the highest-value outstanding item.

---

## 6. Hypotheses — eliminated, standing, and untested

### Eliminated

| Hypothesis | How it was eliminated |
|---|---|
| **sshd rate-limiting (`MaxStartups`)** | `Input/output error` on binaries; the fault is below ssh entirely |
| **Drive wear-out** | 10 GB lifetime writes; drive was new at build 1 |
| **Filesystem corruption** | `fsck -n` came back clean in 3.2 s; ext4 aborted deliberately |
| **Bad media / unreadable sectors** | 20 × 64 MB sampled read across the whole device, 0 errors |
| **PCIe Gen 3 too aggressive** | `config.txt` contained **no `pciex1_gen` line at all** — build 1 ran at the Pi 5 default (Gen 2) throughout |
| **Brown-out from an underpowered supply** | official 27 W USB-C PD unit in use |
| **The Pi 5 board itself** | failure recurred on a different, undamaged board |
| **The FFC ribbon cable** | build 2 used a brand-new cable — though "new" is not "tested", and seating still counts |
| **The 4 GB board's destroyed connector** | that damage occurred *after* the fault, during a reseat attempt; and the fault then recurred on hardware that never had it |

### Standing suspects

| Suspect | Case for | Case against |
|---|---|---|
| **NVMe drive / controller firmware** 🥇 | present in both failures; budget DRAM-less class; explains everything the board swap didn't clear | drive was new and reads perfectly |
| **Argon40 M.2 carrier board** 🥈 | present in both; the case's *own* adapter sits in the PCIe path and is easy to overlook when thinking about "the cable" | never independently tested |
| **Argon40 / PSU power path** | present in both; note some Argon cases route power through the case's own board, so "same PSU" and "same case" are **not fully independent variables** | failures happened at idle, when current draw is lowest |
| **Thermal (pad contact on the NVMe)** | Argon-style cases are known for marginal pad contact | thermal predicts failure *under load*; both failures were at idle |
| **OS image / filesystem carried over** | unknown whether build 2 reflashed; the build-1 filesystem was left with an aborted journal and `orphan_present`, and `fsck -n` **writes nothing**, so it was never repaired | `EIO` is a block-layer error, not an fs-metadata error |

### 🔑 Leading hypothesis: NVMe APST (Autonomous Power State Transition)

**Both failures occurred at or near idle.** Build 1 fired 68 seconds after a
clean boot under a trivial write; build 2 fired after an rsync had already
finished, with the box otherwise quiet. Neither was under sustained I/O.

Thermal runaway and PSU sag both predict failure **under load**. Neither fits.

APST lets an NVMe drive drop into a deep low-power state when idle. A drive
whose deepest state is buggy — common on budget DRAM-less controllers, and a
long-standing source of exactly this bug class on Linux — never wakes back up.
What follows is a controller timeout and reset, then `EIO` on everything, then
ext4 aborting its journal. **That is, line for line, what both consoles showed.**

This hypothesis has three things the others do not:
1. it explains the **idle-time** timing,
2. it explains a **nearly-new** drive failing this way,
3. it **survives both a board swap and a cable swap**, because the drive and its
   firmware came along both times.

It is **free, non-destructive, and reversible** to test. It has not been tested.
**§12 sharpens the timing argument and adds external corroboration.**

---

## 7. What has never been done — the real gaps

These are the holes in the investigation after two failures. They are listed
first because they matter more than anything already tried.

1. **No write has ever been attempted on the alternate interface.** The build-1
   triage concluded "reads fine, writes failing" — but every command in that
   block is read-only *by design*. The write half was **inferred** from the
   wreckage (garbage superblock timestamp, missing error record) and never
   tested. This is exactly the experiment that separates *"the drive cannot
   write"* from *"the PCIe path cannot carry writes"*, and it is still missing.
2. **SMART data has never been collected.** `nvme smart-log` gives
   `critical_warning`, `media_errors`, `unsafe_shutdowns`, `percentage_used`,
   and temperature. Each points somewhere different. All are free to read.
3. **`nvme error-log` has never been read.**
4. **The negotiated PCIe link speed and width were never recorded** (`lspci -vv`).
5. ~~**No console capture from build 2**, though the box is still in the failed
   state and this remains possible right now.~~ **Expired 2026-08-22** — the box
   was power-cycled before a capture was taken (§12). Items 2–4 survive the
   power-cycle and are now the highest-value evidence.
6. **Whether build 2 reflashed the drive or booted the damaged build-1
   filesystem was never established.**
7. **The Argon40 case has never been taken out of the loop.**

### The structural mistake behind gaps 1–5

**Both attempts kept the root filesystem on the device under investigation.**
When it died, the diagnostic tools, the shell, and the logs died with it. That
is why P12 and P14 each lost their own evidence. Every future test must boot
from a **separate SD card** and treat the NVMe as an unmounted data device.

---

## 8. Wrong turns and lessons

Recorded because the corrections are more useful than the conclusions.

| Wrong turn | Consequence | Lesson (now in the manual) |
|---|---|---|
| Diagnosed sshd `MaxStartups` | chased ssh config while the disk was dying | P12 leads with storage, not ssh |
| **Recommended a power-cycle to regain access** | destroyed the only copy of the journal; the reason was gone forever | P14: enable persistent journald **before** anything else; do not power-cycle first |
| Reseated the FFC cable to test it | **destroyed the board's PCIe connector** | reseating is not free on a Pi 5 FFC; treat it as a real risk, not a zero-cost first move |
| Blamed the destroyed connector for the fault | nearly closed the investigation on a false cause | the damage post-dated the fault; the recurrence proved it irrelevant |
| Concluded "writes failing" from read-only evidence | a load-bearing claim with no experiment behind it | read-only triage cannot condemn *or* clear a part; §7 item 1 |
| Ran diagnostics from the failing root filesystem | tools died with the disk, twice | boot from SD, NVMe as data device |
| **Power-cycled the build-2 box before a console capture (2026-08-22)** | the second failure's kernel messages are unrecoverable unless build 2 had persistent journald | the same lesson a third time: the reflex to "get it back" costs the evidence. The next failure, if any, gets a console photo **before** anyone touches power |

On volatility: Pi OS Trixie Lite keeps **no persistent logs** by default and has
no `/var/log/auth.log` (no rsyslog). Turn this on before debugging anything:

```bash
sudo mkdir -p /var/log/journal
sudo sed -i 's/^#\?Storage=.*/Storage=persistent/' /etc/systemd/journald.conf
sudo systemctl restart systemd-journald
journalctl --list-boots
```

---

## 9. The plan, in order

Full procedure with commands: `INSTALL-PI-TEST.md` → P12 → "Write-path triage".
**§12 supersedes Step 0.5 and prepends the post-restart checks; Steps 0–5
otherwise stand as written.**

**Step 0 — salvage first.** Reads still work. Copy off anything expensive to
rebuild, above all the ZIM corpus, before any write touches this drive:
```bash
sudo mount -o ro,noload /dev/sda2 /mnt/suspect     # noload: skip the aborted journal
rsync -a --info=progress2 /mnt/suspect/opt/librarybox/zim/ /somewhere/safe/
```

**Step 0.5 — ~~capture the build-2 console~~ EXPIRED 2026-08-22.** The box was
power-cycled before a capture was taken. Replaced by the post-restart checks in
§12.

**Step 1 — build a rig that survives the fault.** Fresh SD card, Pi OS, boot from
it, NVMe attached but unmounted. Enable persistent journald immediately.

**Step 2 — non-destructive evidence** (bank before anything writes):
```bash
lspci -vv | grep -A12 -i 'non-volatile'
sudo nvme list
sudo nvme smart-log /dev/nvme0
sudo nvme error-log /dev/nvme0 | head -40
sudo dumpe2fs -h /dev/nvme0n1p2
sudo dmesg | grep -iE 'nvme|pcie|aer'
```
⚠️ Pull SMART over the **PCIe link, not USB** — most USB-to-NVMe bridges do not
pass NVMe admin commands, so a blank result over USB is not a result.

**Step 3 — the missing write test.** 🚦 Destructive; do Steps 0–2 first.
```bash
sudo dmesg -w &
sudo dd if=/dev/zero of=/dev/nvme0n1 bs=1M count=8192 oflag=direct status=progress
```
The interesting output is not throughput — it is whether `dmesg` emits
`nvme nvme0: I/O tag … timeout, reset controller`, a PCIe AER error, or a link
retrain.

**Step 4 — discriminators, cheapest first:**

| Test | Change | Stable ⇒ | Still fails ⇒ |
|---|---|---|---|
| **Disable APST** 🥇 | `nvme_core.default_ps_max_latency_us=0` in `cmdline.txt`, reboot, run the §12 soak | **drive power-state firmware bug** — keep the parameter and record it as required for this drive model | continue down the table |
| **Disable PCIe ASPM** | `pcie_aspm=off` in `cmdline.txt` | link-level power management, same class one layer down | not a power-management issue |
| **Force PCIe Gen 1** | `dtparam=pciex1_gen=1` in `config.txt` | **signal integrity** — cable seating or the Argon carrier board | link speed is not the variable |
| **Swap the NVMe** | different drive, same case + cable + PSU | **drive guilty**, everything else cleared at once | drive cleared — Argon carrier, case power path, or PSU |

The first two cost nothing but a reboot and a wait, and they are the **only**
entries that explain idle-time failure. Exhaust them before buying a drive.

**Step 5 — if the drive is cleared**, run it on the Pi's PCIe link **outside the
Argon case** — bare board, plain FFC or official HAT, no Argon hardware in the
loop. That is the only way to separate "Argon case" from "Pi 5 + this drive".

⚠️ `/boot/firmware/cmdline.txt` is a **single line**, space-separated. A stray
newline makes the box unbootable. See P15.

---

## 10. Project impact — what this blocks

| Item | Status |
|---|---|
| **I14 live verification on `tier-8g`** | ✅ **banked before the failure and still valid** — detection matched hand arithmetic (found an 8 MiB GPU split; adjusted 8,374,337,536 B → `tier-8g`), profile recorded to the system path, drift refusal fired correctly against a fabricated `tier-16g` profile with both tiers named |
| **`tier-4g` live regression** | ❌ blocked — the only 4 GB board has no NVMe path (destroyed connector); runs from SD/USB when attempted |
| **`tier-16g`** | ❌ no witness at all; cgroup ceilings only constrain downward |
| **Task D cgroup ceiling tests** | ⚠️ inert on Pi OS (`cgroup_disable=memory` — see P15); tests now **skip with the reason** rather than fail misleadingly |
| **Qdrant `on_disk` / int8** | ❌ still inert in the embedded client; needs a real Qdrant server |
| **`OnDemandEmbedder`** | ❌ never run with real torch/e5 |
| **`keep_alive` / `max_loaded_models`** | ❌ never observed against a live Ollama |
| **Task E** | 🔒 remains a documented manual gate — **not to be marked complete** |
| **Any further live Library Box work** | ❌ blocked until storage is resolved |

Test suite is green off-hardware: **317 passed, 6 skipped**.

---

## 11. Open questions requiring an answer

1. **Was the drive reflashed for build 2, or booted as-is** with the build-1
   filesystem (aborted journal, `orphan_present`, never repaired)?
2. **Does the Argon40 case route the Pi's power through its own board?** If so,
   "same PSU" and "same case" are not independent, and the two must be
   separated in testing.
3. **Is the parts list wrong** — 128 GB (line 49) or 512 GB (drive model and
   triage evidence)?
4. **Is a spare NVMe available** for the swap test, or should the free
   power-management tests be exhausted first? (Recommended: exhaust the free
   tests — they cost a reboot and fit the evidence better.)
5. *(added 2026-08-22)* **Did build 2 have persistent journald enabled?**
   → **ANSWERED 2026-08-22: no.** `journalctl` on the restarted box reported
   "no persistent journal was found." The second failure's kernel messages
   are unrecoverable. The drive-side evidence (SMART + controller error log,
   §12.1) is now the *only* surviving record of either failure.

---

## 12. Status addendum — 2026-08-22

### 12.1 The box was power-cycled; what that changed

On 2026-08-22 the box was power-cycled in an attempt to recover it, and it
restarted. The operator is photographing whatever the console shows on this
boot.

**Evidence that expired with the power-cycle:**
- The console capture of the second failure's kernel messages (§9 Step 0.5) —
  the one chance to see the NVMe layer (`nvme nvme0: I/O tag … timeout, reset
  controller` / AER / link retrain) under the EXT4 errors. **Confirmed lost
  2026-08-22:** the restarted box reported "no persistent journal was found"
  (open question 5 answered — build 2 ran the Trixie volatile default).
- The pre-reboot on-disk state: mounting at boot replays or touches the
  journal, so the second failure's `dumpe2fs -h` snapshot can no longer be
  taken as it stood.

**Evidence that survives the power-cycle — and is still uncollected:**
- **The drive's own SMART data** (`nvme smart-log`): `critical_warning`,
  `media_errors`, `percentage_used`, temperature, and above all
  `unsafe_shutdowns`, which should now read ≥ 2 and corroborates the record.
- **The drive's controller error log** (`nvme error-log`): stored in the
  controller across power cycles. If the controller logged internal errors or
  resets at either failure, they are still in there.
- Both must be pulled with the drive on the **PCIe link**, not through a USB
  bridge. These two reads are now the highest-value evidence in the whole
  investigation.

**One inference the restart itself supports:** if the box comes back and runs
normally after a power-cycle — as it did after build 1's cycle too — that is
itself consistent with the APST hypothesis. A power-cycle hard-resets the
drive's controller out of whatever state it wedged in, which is exactly why the
fault presents as "intermittent" and why the box keeps "coming back" until the
next idle spell.

**What to look for in the boot photo:** journal recovery lines
(`EXT4-fs … recovering journal`, orphan cleanup), any fsck output, or — worse —
an NVMe probe failure. A clean, unremarkable boot is also a data point: it
confirms the fault is not present at power-on, only after idle.

### 12.2 The APST case, strengthened

Two refinements on §6, both worth recording:

**The timing is sharper than "at idle."** Both failures fired on the *first
I/O after a quiet spell*, not during activity. Build 1: boot completed, the
disk went quiet, and the first trivial write afterward (creating
`/var/log/journal`) hit a dead controller 68 seconds in. Build 2: the rsync
finished, the box sat idle for some minutes, and the next command to need the
disk failed. "Fails on the first touch after the drive has been allowed to
doze" is the precise fingerprint of a deep autonomous power state the
controller cannot exit — not merely a fault that happens to occur at low load.

**This is a known, well-documented Pi 5 + NVMe bug class**, with the same
signature (drive drops off the bus at idle, `EIO`, journal abort, recovers on
power-cycle) and the same first-line fix, reported across many drive models —
disproportionately budget DRAM-less controllers:

- Raspberry Pi Forums — "Raspberry Pi 5: NVMe I/O errors on many setups"
  (<https://forums.raspberrypi.com/viewtopic.php?t=367297>)
- Raspberry Pi Forums — "Pi5 NVMe (boot) drive goes offline randomly"
  (<https://forums.raspberrypi.com/viewtopic.php?p=2308652>)
- Raspberry Pi Forums — "NVMe useful commands and disabling APST"
  (<https://forums.raspberrypi.com/viewtopic.php?t=368054>)
- Raspberry Pi Forums — "Kingston NV2 2 TB IO errors in Pi 5"
  (<https://forums.raspberrypi.com/viewtopic.php?t=382664>)

None of this *proves* APST for this drive — that is what the soak below is for
— but it upgrades the hypothesis from "best fit to our evidence" to "best fit
to our evidence *and* a known failure mode of exactly this platform + drive
class combination."

### 12.3 Soak protocol — define pass/fail before testing

The discriminator table (§9 Step 4) says "idle for hours." That is not a
criterion. Both failures occurred within minutes-to-one-session of idle time,
so the test condition must reproduce *idle with occasional small writes* — the
exact condition that killed it twice — and the pass bar must be long enough to
mean something.

**Setup** (on the NVMe-booted box, after the APST parameter is applied and
verified present in `/proc/cmdline`):
- persistent journald ON (P14) before the soak starts;
- a small periodic write, e.g. cron every 5 minutes:
  `date >> /var/log/soak-heartbeat.log && sync` — this is the bait: each write
  lands just after the drive has had time to enter its idle state;
- an hourly health probe **from the driving machine**, e.g.
  `ssh box 'cat /proc/loadavg && tail -1 /var/log/soak-heartbeat.log'` — a
  fresh exec from disk, which is exactly what fails first when the signature
  appears;
- a daily `dmesg | grep -iE 'nvme|timeout|reset|aer'` sweep, banked off-box.

**Pass:** 7 consecutive days with no `Input/output error`, no ssh
no-banner resets, no nvme timeout/reset lines in dmesg, and the heartbeat log
gapless. Given the prior time-to-failure (minutes to hours, twice), 7 clean
days under the same conditions is strong — though not absolute — evidence the
parameter is the fix.

**Fail:** any recurrence of the signature or any nvme timeout in dmesg — stop,
photograph the console **before touching power**, then move to the next
discriminator (ASPM off → Gen 1 → drive swap → bare board outside the Argon
case).

**Verdict discipline:** one clean soak supports "APST-class fault, mitigated by
the parameter." It does not by itself convict the drive versus the platform
combination — record the claim at the strength the evidence earns, per the
project's own rules.

### 12.4 Fleet verdict on the EN680E — regardless of soak outcome

Even if the APST parameter fully stabilizes this drive, the **EN680E should be
treated as disqualified for fleet deployment**. The Library Box's whole posture
is an unattended appliance at a remote site; a drive whose idle power states
can hard-kill the root filesystem — held back only by a kernel parameter that
must never be lost across a reflash — is the wrong part for that job even when
the workaround works. Concretely:

- Record in `docs/hardware-compat.md`: drive model, firmware revision (from
  `nvme list`), the failure signature, the required parameter, and the soak
  result — whatever it is.
- If the workaround is kept for the bench rig, the installer or preflight
  should **verify** `nvme_core.default_ps_max_latency_us=0` is present in
  `/proc/cmdline` on this drive model and warn if absent, so a reflash cannot
  silently reintroduce the fault. (Same spirit as I14: measured/required
  settings are checked, never assumed.)
- The fleet standard drive should be selected from models with no known
  Pi 5 APST history, and that choice belongs in the hardware shortlist docs
  next to the laptop table.

### 12.5 Revised immediate plan (supersedes §9 Step 0.5; prepend to Steps 0–5)

1. **On the restarted box, before anything else:** ~~check for a previous-boot
   journal~~ — **done 2026-08-22: "no persistent journal was found."** Nothing
   to recover. **Enable persistent journald now** (P14 commands), so that if
   the fault recurs before the triage rig is built, it documents itself this
   time. Do **not** resume Library Box work on this box.
2. **Photograph the current boot console** (operator, in progress) and file
   what it shows here.
3. **Salvage the ZIM corpus off-box now**, while the box is up and reads work —
   before the next failure, not after it.
4. **Answer open questions 1, 2, and 5** (reflash?, Argon power routing?,
   persistent journald on build 2?) and record the answers in §11.
5. Proceed with §9 Steps 1–5: SD rig, SMART + error-log over PCIe, the write
   test, then the discriminators with the §12.3 soak as the APST criterion.

---

## 13. Phase 0 executed — 2026-08-22

Box reachable, shell healthy, 12 min uptime, load 0.00. Raw captures banked in
`triage-2026-08/`. Nothing was started, no Library Box work resumed.

### 13.1 The boot is clean — and that is itself a result

`dmesg` for the current boot shows **no EXT4 recovery, no fsck output, no I/O
errors, no controller resets**. The NVMe enumerated normally and the filesystem
mounted `rw`. Combined with the box then sitting idle at load 0.00, this
confirms what §12.1 predicted: **the fault is not present at power-on.** It
appears only after the drive has been allowed to idle. Consistent with APST.

### 13.2 Gap #4 closed — the PCIe link, recorded for the first time

```
brcm-pcie 1000110000.pcie: clkreq-mode set to safe
brcm-pcie 1000110000.pcie: link up, 5.0 GT/s PCIe x1 (!SSC)
pci 0001:01:00.0: [1e4b:1202] type 00 class 0x010802 PCIe Endpoint
pci 0001:01:00.0: 4.000 Gb/s available PCIe bandwidth, limited by 5.0 GT/s PCIe x1 link
                  (capable of 31.504 Gb/s with 8.0 GT/s PCIe x4 link)
```

**Gen 2 (5.0 GT/s) × 1**, exactly the Pi 5 default — confirming for the second
time that no Gen 3 overclock was ever in play. `clkreq-mode set to safe` on the
NVMe bridge is also recorded. Kernel cmdline carries `pci=pcie_bus_safe` and
`nvme.max_host_mem_size_mb=32`.

### 13.3 🔑 The drive identifies itself — and the kernel already distrusts it

```
pci 0001:01:00.0: [1e4b:1202]
nvme nvme0: allocated 16 MiB host memory buffer (1 segment).
nvme nvme0: Ignoring bogus Namespace Identifiers
```

- **`1e4b:1202` = MAXIO Technology MAP1202** — a **DRAM-less** budget NVMe
  controller. The 16 MiB host memory buffer confirms DRAM-less operation (it
  borrows system RAM because it has none of its own). This is precisely the
  controller class §12.2 named as disproportionately represented in the Pi 5
  idle-dropout reports; we now have it as **measured fact, not inference**.
- **"Ignoring bogus Namespace Identifiers"** is the kernel applying a
  quirk because this drive's firmware reports invalid namespace identifiers.
  Linux ships a specific workaround for this device because its firmware is
  known to be wrong. That is independent, on-box evidence of firmware quality —
  and it materially strengthens the case against the drive.
- **The kernel cmdline contains no `nvme_core.default_ps_max_latency_us`**, so
  APST is at its default and has never been constrained on this box.

### 13.4 ext4's own error counters are zero — and that is not reassuring

```
/sys/fs/ext4/nvme0n1p2/errors_count      = 0
/sys/fs/ext4/nvme0n1p2/first_error_time  = 0
/sys/fs/ext4/nvme0n1p2/last_error_time   = 0
```

Two catastrophic failures and the filesystem's persistent error counter records
**nothing**. This mirrors build 1 exactly (`FS Error count` absent from
`dumpe2fs`). The reading is not "no errors occurred" — it is that **ext4 could
not write its own error record**, because the write path was already gone. It
corroborates a hard block-layer failure rather than progressive fs damage.

### 13.5 Open questions answered

| # | Question | Answer |
|---|---|---|
| 1 | Reflashed for build 2, or booted as-is? | **Booted as-is.** Root dirs date from the **Jun 18** image; `/opt/librarybox` from **Aug 16** (build-1 era). No fresh install happened for build 2 — the same filesystem carried across both failures. |
| 3 | Parts list — 128 GB or 512 GB? | **512 GB.** `nvme0n1 476.9G`, p2 = 476.4G, `df` 470G with 5.7G used. `INSTALL-PI-TEST.md` line 49 is wrong. |
| 5 | Persistent journald on build 2? | **No** — and §13.6 explains why the usual fix would not have helped. |

Still open: **#2** (does the Argon40 case route power through its own board?)
and **#4** (is a spare NVMe available?).

### 13.6 🔴 P14's remediation was broken — this is why the evidence was lost

Pi OS ships a **vendor drop-in** that overrides `journald.conf` outright:

```
/usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf
    [Journal]
    Storage=volatile
```

P14 told you to `sed` `Storage=` in `/etc/systemd/journald.conf`. **That has no
effect** — the drop-in wins. A drop-in placed in `/etc` also loses unless its
filename sorts after `40-`, because drop-ins merge in lexicographic filename
order across both directories. Our first attempt (`10-librarybox-persistent`)
was silently overridden; renaming it `99-` fixed it.

A restart alone was *still* not enough: journald kept writing to
`/run/log/journal` until an explicit `journalctl --flush`.

**Now enabled and verified on the box** — effective config resolves to
`Storage=persistent`, `journalctl --header` reports
`/var/log/journal/<machine-id>/system.journal`, a `logger` marker was written
and read back, and `/var/log/journal` holds 17 MB. If the fault recurs, **it
will document itself this time.** P14 in the manual has been corrected,
including a three-point verification that checks the journal *path* rather than
the boot count.

### 13.7 Phase 1 (salvage) is a no-op — nothing to lose

```
find / -xdev -name '*.zim'   → (nothing)
/opt/librarybox              → 1.4 MB, contains only stage/
df /                         → 5.7 GB used of 470 GB
```

**There is no ZIM corpus on this box and no user data worth preserving.** Build
2 never got that far. This removes the salvage constraint entirely: the
filesystem is disposable, so the destructive write test (§9 Step 3) and a
reflash can proceed as soon as the evidence in Phase 3 is banked.

### 13.8 Blocker for the highest-value evidence

`nvme` and `smartctl` are **not installed** (`lspci` and `dumpe2fs` are). SMART
data and the controller error log — §12.1's "only surviving record of either
failure" — therefore need `nvme-cli`, which is a **gated package install**.
Awaiting authorization. It can equally be installed on the SD rig in Phase 2,
which keeps writes off the suspect drive; that is the better option if the SD
card is ready soon.

---

## 14. Phase 3 evidence — SMART and the controller error log, 2026-08-22

`nvme-cli` installed with authorization; all reads over the **PCIe link**. Raw
output banked in `triage-2026-08/phase3-smart-and-errorlog.txt`. **This is the
evidence that had never been collected across two failures, and it is
conclusive enough to reorder the suspect list.**

### 14.1 The drive, fully identified

```
Model    : EDILOCA EN680E 512GB
Serial   : REDACTED-SERIAL
Firmware : GTe03120
Vendor   : 0x1e4b (MAXIO Technology) — controller MAP1202, DRAM-less
npss     : 4          (5 power states, 0–4)
apsta    : 0x1        (APST SUPPORTED)
```

### 14.2 🔴 The smoking gun: APST is enabled, and it is aggressive

```
get-feature:0x0c (Autonomous Power State Transition), Current value:0x00000001
	APSTE: Enabled
	Entry[0..2]: Idle Time Prior to Transition (ITPT):  100 ms → state 3
	Entry[3]   : Idle Time Prior to Transition (ITPT): 2000 ms → state 4
```

And the states those entries point at:

| PS | Power | Type | Entry latency | **Exit latency** |
|---|---|---|---|---|
| 0–2 | 6.50 / 5.80 / 3.60 W | operational | 0 | 0 |
| **3** | 0.7460 W | **non-operational** | 5 ms | **10 ms** |
| **4** | 0.7260 W | **non-operational** | 8 ms | **45 ms** |

**Read that together:** this drive drops into a *non-operational* state after
**100 milliseconds** of idle, and into its **deepest** non-operational state,
PS4, after just **2 seconds** of idle. PS4 costs 45 ms to exit — and saves all
of **0.02 W** over PS3, which is a wretched trade even when it works.

This is the mechanism §12.2 predicted, now measured on the actual hardware
rather than argued from timing. Any I/O arriving after ≥2 s of quiet must wake
the controller out of PS4. Both failures occurred on exactly that transition.

Linux's default `nvme_core.default_ps_max_latency_us` is **100000** (100 ms).
PS4's 45 ms exit latency sits comfortably under that ceiling, **so the driver
permits PS4 and the drive uses it.** Nothing on this box has ever prevented it.

### 14.3 The controller logged *nothing* — which is itself the finding

```
critical_warning     : 0        media_errors         : 0
available_spare      : 100%     num_err_log_entries  : 0
percentage_used      : 0%       Error Log: 64 entries, ALL zero / "Successful Completion"
temperature          : 39 °C    (sensors 39 °C / 40 °C)
Data Units Written   : 11027 (5.65 GB)
power_cycles         : 15       unsafe_shutdowns     : 10
power_on_hours       : 0        ← firmware does not track this at all
```

Two catastrophic filesystem-killing events and **the controller's own error log
is completely empty**. That is not the profile of failing media or a dying
controller — a drive with bad flash logs media errors, and a drive hitting
internal faults logs them. **A drive that wedges in a sleep state and is then
hard-reset by a power cycle has nothing to report, because from its own point
of view nothing went wrong.** The silence corroborates the power-state
hypothesis rather than undermining it.

Supporting details:
- **`unsafe_shutdowns: 10` of 15 power cycles** — the physical record of this
  investigation's forced power-cycles, and consistent with the timeline.
- **`power_on_hours: 0`** despite 6.53 GB read and 15 power cycles — the
  firmware does not maintain a mandatory SMART field. Another concrete quality
  signal, alongside the kernel's `Ignoring bogus Namespace Identifiers` quirk
  (§13.3). Two independent indicators that this firmware is not trustworthy.
- **39–40 °C, `Thermal Management T1/T2 Trans Count: 0`, `Warning Temperature
  Time: 0`** — the drive has never once throttled or hit a thermal threshold.
  **Thermal is now eliminated**, not merely deprioritised, and with it the
  Argon40 pad-contact theory.
- **`media_errors: 0`, `available_spare: 100%`, `percentage_used: 0%`** — the
  media is pristine. **Wear-out and bad flash are eliminated on-device**, no
  longer only by inference from the build-1 read sample.

### 14.4 Revised suspect list

| Suspect | Standing after Phase 3 |
|---|---|
| **APST / PS4 exit on EN680E firmware GTe03120** | 🥇 **Leading, and now mechanistically supported** — APST enabled, PS4 after 2 s idle, 45 ms exit, permitted by the driver's default ceiling |
| Argon40 M.2 carrier board (signal integrity) | still open, but demoted — nothing in the PCIe log shows AER errors or link retrains on this boot |
| Argon40 / PSU power path | demoted — case is a **Argon NEO 5 M.2 NVMe** (per operator), which does not route Pi power through its own board, so PSU and case are largely independent after all |
| **Thermal / pad contact** | ❌ **eliminated** — 39 °C, zero thermal-management transitions |
| **Media / wear-out** | ❌ **eliminated on-device** — 0 media errors, 100% spare, 0% used |
| OS image carried over | open, but no longer interesting: `errors_count = 0` and a clean boot say the fs is not the driver of this |

### 14.5 A sharper test than "APST off"

Because we now have the actual latencies, the discriminator can be made
*specific* instead of blunt:

| Setting | Effect | What a clean soak proves |
|---|---|---|
| `nvme_core.default_ps_max_latency_us=0` | forbids **all** non-operational states (PS3 and PS4) | APST-class fault, but does not say which state |
| **`nvme_core.default_ps_max_latency_us=20000`** | permits PS3 (10 ms exit), forbids **PS4** (45 ms exit) | 🎯 **isolates PS4 specifically** — and keeps most of the idle power saving |

Running `=20000` first is the more informative experiment: if the box is stable
with PS3 allowed but PS4 forbidden, the fault is pinned to the deepest state,
which is both a stronger claim and a cheaper mitigation. If `=20000` still
fails, fall back to `=0`, and if *that* fails the hypothesis is wrong and the
Argon carrier board moves back up.

⚠️ Do not "fix" this with `nvme set-feature -f 0x0c -v 0 -s`, which writes the
change into the drive's own saved settings. Keep the mitigation in the kernel
command line where it is visible, greppable, and reversible — and where a
preflight check can assert it (§12.4).

### 14.6 What this does **not** yet establish

- No write test has been run (§7 item 1 is still open). SMART shows the drive
  *believes* it is healthy; that is not the same as demonstrating it can sustain
  writes across an idle transition.
- No soak has been run, so "APST causes this" remains **strongly supported and
  unproven**. The §12.3 protocol is what converts it.
- The `Ignoring bogus Namespace Identifiers` quirk and `power_on_hours: 0` are
  evidence of *firmware quality*, not of this specific failure mechanism. They
  raise prior probability; they do not close the case.
- §12.4 stands regardless: **the EN680E is disqualified as a fleet part** for an
  unattended appliance even if a kernel parameter fully stabilises it.

---

## 15. Mitigation applied and soak started — 2026-08-22 02:24 BST

### 15.1 What was changed

`/boot/firmware/cmdline.txt`, backed up first to `cmdline.txt.bak-pre-apst`:

```
BEFORE (132 bytes, 1 line):
console=serial0,115200 console=tty1 root=PARTUUID=00000000-02 rootfstype=ext4 fsck.repair=yes rootwait cfg80211.ieee80211_regdom=US

AFTER  (174 bytes, 1 line):
… cfg80211.ieee80211_regdom=US nvme_core.default_ps_max_latency_us=20000
```

Verified before rebooting: exactly 1 line, `root=PARTUUID=` intact, no CR or
stray whitespace (checked with `od -c`). Box rebooted gracefully and **returned
in ~15 s**.

### 15.2 The mitigation demonstrably took effect

Not assumed — measured at three levels:

```
/proc/cmdline                                        → nvme_core.default_ps_max_latency_us=20000
/sys/module/nvme_core/parameters/default_ps_max_latency_us → 20000
```

And, decisively, **the drive's APST table was reprogrammed by the driver**:

| | Entry[0–2] | **Entry[3]** |
|---|---|---|
| **Before** | 100 ms → PS3 | **2000 ms → PS4** |
| **After** | 100 ms → PS3 | **0 ms → PS0** (disabled) |

**PS4 is gone.** The driver excluded it because its 45 ms exit latency exceeds
the 20 ms ceiling, while PS3 (10 ms) is still permitted. This is exactly the
targeted change intended in §14.5 — the deepest state is forbidden, the shallow
one retained.

### 15.3 Boot was clean

```
EXT4-fs (nvme0n1p2): orphan cleanup on readonly fs
EXT4-fs (nvme0n1p2): mounted filesystem … ro with ordered data mode
EXT4-fs (nvme0n1p2): re-mounted … r/w
```

No I/O errors, no controller resets, no AER events. SMART after reboot:
`power_cycles 16` (was 15) with **`unsafe_shutdowns` still 10** — confirming a
graceful shutdown does not increment that counter, which retrospectively
validates using it as the record of forced power-cuts.

### 15.4 Persistent journald survived — a first for this investigation

```
File path: /var/log/journal/00000000000000000000000000000000/system.journal
IDX  BOOT ID                           FIRST ENTRY                  LAST ENTRY
 -1  664d3052c58743e39215867af24d33db  Sat 2026-08-22 02:00:21 BST  02:23:14 BST
  0  009eae8c92314425a0bda51182ff9b3e  Sat 2026-08-22 02:23:27 BST  …
```

**A previous boot is now retrievable.** Three times this investigation lost its
own evidence to volatile logging; that failure mode is closed.

### 15.5 The soak, now running

Per §12.3, installed via `/etc/cron.d/librarybox-soak`:

- **`*/5 * * * *`** — `librarybox-soak-heartbeat.sh`: appends a timestamp to
  `/var/log/soak-heartbeat.log` and `sync`s. Five minutes of quiet between
  writes means every heartbeat lands *after* a deep idle — the exact condition
  that killed both boards.
- **`17 * * * *`** — `librarybox-soak-sweep.sh`: banks the dmesg fault grep,
  ext4 `errors_count`, the live APST ceiling, and SMART counters to
  `/var/log/soak-sweep.log`.
- Marker written: `SOAK START apst_ceiling=20000 fw=GTe03120`.

**Check it from the driving machine at any time:**

```bash
./triage-2026-08/soak-check.sh          # PASS / FAIL / RUNNING
./triage-2026-08/soak-check.sh --bank   # also snapshot to soak-log.txt
```

The check treats **its own ssh failure as a result, not a tooling problem** — a
fresh exec from disk is the first thing to die when the drive wedges, so it
reports the signature and tells you not to power-cycle before photographing the
console. It also refuses to return PASS unless the APST ceiling still reads
20000, so a clean run under an inactive mitigation cannot be mistaken for
evidence.

**Pass bar: 7 continuous clean days.** Current status at time of writing:
RUNNING, clean, uptime ~0.00 days.

### 15.6 Claim status — deliberately not overstated

What is now **established by measurement**: this drive is a DRAM-less MAXIO
MAP1202 (EDILOCA EN680E, fw GTe03120) whose firmware Linux already distrusts;
APST was enabled with PS4 entry after 2 s idle and a 45 ms exit; media, wear,
thermals and the controller error log are all clean; and the mitigation has
verifiably removed PS4 from the drive's transition table.

What is **not yet established**: that PS4 caused the two failures. The evidence
is strong and mechanistically coherent, but the soak is the test, and it has
just started. If it passes, the earned claim is *"APST-class fault, mitigated
by forbidding PS4"* — not *"the drive is fixed"*, and not *"the platform is
exonerated"*. §12.4 stands: **the EN680E remains disqualified as a fleet part.**

Still never run: the destructive write test (§7 item 1). It was deliberately
deferred — with the mitigation now in place, running it would test the mitigated
configuration rather than reproduce the fault, so it belongs *after* a soak
verdict, or on a deliberately unmitigated boot.

---

## 16. 🔴 SOAK FAILED — third occurrence, 2026-08-22 ~03:16 BST

**The fault recurred with `nvme_core.default_ps_max_latency_us=20000` in force
and PS4 verifiably removed from the drive's APST table.**

⚠️ **Correction (established after recovery, §17.1): the soak lasted ~17
minutes, not the ~53 minutes first recorded here.** 03:16 was when the failure
was *detected*; the box had already been dead for ~35 minutes. The heartbeat log
and the previous boot's journal both stop at **02:40:01, uptime 996 s**. The
shorter true figure matters: it makes the fault cheap to reproduce.

### 16.1 Observations (box is in the failed state as of 03:16 BST)

```
Boot (from persistent journal):     02:23:27 BST
Last confirmed-healthy interaction: ~02:26 BST
Failure detected:                    03:16 BST

$ ssh librarybox83 'echo alive'
kex_exchange_identification: read: Connection reset by peer
Connection reset by 192.0.2.83 port 22          ← x3, fresh non-multiplexed connections

$ nc -w 6 192.0.2.83 22 | od -c
(zero bytes — sshd emits NO banner at all)

$ ping -c 3 192.0.2.83      → 3/3, 0.447 ms avg
$ nc -z 192.0.2.83 22       → OPEN
$ curl -i http://192.0.2.83/ → HTTP/1.1 404, Server: nginx
```

Kernel routes packets, sshd accepts TCP, nginx serves from page cache — and
sshd cannot read its child binary to `fork`/`exec`, so it closes before writing
a version string. §4's rule, third time.

**Ruled out as an artifact:** the ssh ControlMaster for this host was killed
shortly beforehand, so a stale multiplexing socket was the obvious alternative
explanation. It is not that — `~/.ssh/cm/` is **empty** (no stale socket), and
three connections made with `ControlMaster=no ControlPath=none` failed
identically. This is the box, not the client.

### 16.2 What this does and does not kill

**The discriminating test discriminated — that was the point of choosing
`=20000` over `=0`.** We now know something we could not have learned from the
blunt setting:

- ❌ **Forbidding PS4 alone is NOT sufficient.** Whatever is wrong survives with
  the deepest state disabled.
- ⚠️ **APST is wounded but not dead as a hypothesis.** PS3 was still permitted
  (100 ms idle → PS3, 10 ms exit) and PS3 is *also* a **non-operational** state.
  A controller with broken low-power exit handling can hang leaving PS3 just as
  well as PS4. The next test — `=0` — forbids every non-operational state and is
  the one that actually settles APST as a class.
- ⬆️ **The Argon40 NEO 5 M.2 carrier board and PCIe signal integrity move back
  up** the list, since they were only ever demoted on the strength of the APST
  story.
- ✅ Still eliminated regardless: media/wear (SMART clean), thermals (39–40 °C,
  zero throttle events), the Pi boards, the cables, PSU sag (failure at idle).

**Timing note:** 53 minutes is far longer than build 1's 68 seconds but similar
in character to build 2 (a full working session, then death while quiet). The
box was doing nothing but the 5-minute heartbeat. Roughly ten heartbeats landed
before it stopped.

### 16.3 What to capture — the payoff and its limit

🚦 **Do not power-cycle before the console is photographed.** That is the
standing instruction from P12/P14 and it has now cost this investigation
evidence twice.

**Two records should exist this time:**

1. **`/var/log/soak-heartbeat.log`** pins the death to within 5 minutes — the
   last successful line is the last moment the drive accepted a write.
2. **The persistent journal** (§15.4) holds this boot's kernel messages up to
   the point the disk stopped accepting writes.

⚠️ **Honest limit on point 2, correcting my earlier optimism:** journald writes
to the same dying disk. It will hold the *lead-up* — which is genuinely new and
valuable — but the messages at the exact moment of failure may never have been
flushed. **The HDMI console remains the only reliable capture of the final
kernel output**, because it is written to a framebuffer, not to storage. Persistent
journald improved the situation; it did not solve it.

After recovery, before anything else:

```bash
sudo journalctl -b -1 -k | grep -iE 'nvme|ext4|pcie|aer|timeout|reset' 
sudo tail -20 /var/log/soak-heartbeat.log      # last write = time of death
sudo tail -40 /var/log/soak-sweep.log
sudo nvme error-log /dev/nvme0 | head -40      # did the controller log anything THIS time?
sudo nvme smart-log /dev/nvme0 | grep -E 'unsafe_shutdowns|media_errors|num_err_log_entries'
```

`num_err_log_entries` is worth particular attention: it was 0 after two
failures. If it is still 0 after a third, that is a strong, repeated statement
that the controller does not consider anything to have gone wrong — pointing at
the link or the host side rather than the drive's internals.

### 16.4 Next discriminator

Per §9 Step 4, unchanged in order, now with one rung consumed:

| # | Test | Status |
|---|---|---|
| 1 | `nvme_core.default_ps_max_latency_us=20000` (PS4 only) | ❌ **FAILED 2026-08-22** — 53 min |
| 2 | **`nvme_core.default_ps_max_latency_us=0`** (all non-operational states) | ⬅️ **next** |
| 3 | `pcie_aspm=off` | pending |
| 4 | `dtparam=pciex1_gen=1` | pending |
| 5 | Drive swap (no spare on hand — operator confirmed) | deferred |
| 6 | Bare board, outside the Argon case | pending |

Options 2–4 can be applied in one edit if the goal is a *working box* rather
than a *diagnosis*; they must be applied one at a time if the goal is to know
which one matters. Given the Library Box ships as an unattended appliance,
knowing which one matters is the point — and §12.4's fleet verdict on this
drive stands regardless of which rung finally holds.

---

## 17. Post-recovery forensics — 2026-08-22 07:35 BST

Operator power-cycled at ~07:34 after the console produced nothing (see §17.2).
Box returned in 15 s. Evidence banked to `triage-2026-08/failure3-*.txt`.

### 17.1 Time of death, pinned to a five-minute window

```
/var/log/soak-heartbeat.log
  2026-08-22T02:25:16  uptime=111.34
  2026-08-22T02:30:01  uptime=396.27
  2026-08-22T02:35:01  uptime=696.28
  2026-08-22T02:40:01  uptime=996.29     ← LAST SUCCESSFUL WRITE
  2026-08-22T07:35:01  uptime=19.33      ← after the power-cycle

journalctl --list-boots
  -1  … FIRST 2026-08-22 02:23:27 BST   LAST 2026-08-22 02:40:01 BST
```

Boot 02:23:27, last write 02:40:01 → **the drive stopped accepting writes ~16.6
minutes after boot**, between 02:40:01 and the missed 02:45 heartbeat. The
soak survived **four heartbeats**.

This is the first precise time-of-death in the whole investigation, and the
heartbeat design earned its place: a 5-minute write cadence bounds the failure
to a 5-minute window without needing anything to survive the crash.

### 17.2 🔑 Nothing, anywhere, recorded an error

This is the most important result of the session.

| Source | After three failures |
|---|---|
| Previous boot's kernel journal (`journalctl -b -1 -k`) | **ends mid-stride at 02:40:01 with zero error lines** — last kernel message of any kind is a benign `nvme nvme0: using unchecked data buffer` at 02:24:01, caused by our own `nvme-cli` ioctls |
| NVMe controller error log | **all 64 entries empty**, `num_err_log_entries: 0` |
| SMART | `media_errors: 0`, `critical_warning: 0`, `percentage_used: 0%`, 41 °C |
| ext4 superblock | `errors_count: 0` |
| HDMI console (watched live for ~2 min under induced I/O) | **blank, cursor only** |

`unsafe_shutdowns` went 10 → **11** and `power_cycles` 16 → **17**, so the
counters that *do* work incremented correctly. The drive is not failing to
record things in general; it has nothing to record.

**What this means.** Three catastrophic failures have produced not one error
message from either side. Two readings survive:

1. **The messages were generated and could not be persisted.** journald writes
   to the same disk that just died, so the kernel's account of the disk dying
   cannot reach the disk. This is the honest limit flagged in §16.3 — now
   confirmed empirically rather than predicted.
2. **The drive left the bus entirely.** A controller that is gone cannot log
   an error, and a host whose storage vanished cannot write one down.

Both readings converge on the same conclusion: **on-box logging can never
capture this fault, by construction.** Every previous attempt — persistent
journald included — was structurally incapable of working. That is why three
failures produced three blanks.

### 17.3 Netconsole — an out-of-band sink, installed and verified

The fix is to put the log somewhere the failing disk cannot take with it.
`netconsole` ships kernel `printk` output over UDP as it is produced.

**Installed on the box, persistent across reboots:**

```
/etc/modprobe.d/netconsole.conf
    options netconsole netconsole=6666@192.0.2.83/eth0,6666@192.0.2.216/02:00:00:00:00:02
/etc/modules-load.d/netconsole.conf
    netconsole
/etc/sysctl.d/99-librarybox-printk.conf
    kernel.printk = 7 4 1 7        # console loglevel 7: nothing filtered out
```

**Listener** on the driving machine: `triage-2026-08/netconsole-listener.py`,
appending to `triage-2026-08/netconsole.log`, flushing after every datagram
because the next one may never arrive.

**End-to-end verified 07:36:47:**

```
01:36:47.945 192.0.2.83 | [  126.389936] LIBRARYBOX NETCONSOLE TEST 2026-08-22T07:36:47+01:00
```

Restart the listener at any time with:

```bash
python3 triage-2026-08/netconsole-listener.py 6666
```

⚠️ Netconsole captures **kernel messages only** — not userspace, not journald.
That is exactly the layer the answer lives in (`nvme`, `EXT4-fs`, `pcie`,
`AER`), and it is the layer we have never seen.

### 17.4 Next step: reproduce before changing anything

The box is up with **`=20000` still in force** (verified this boot: ceiling
20000, APST `Entry[3]` = ITPT 0 ms / ITPS 0, PS4 still disabled) and the
heartbeat cron still running.

**Deliberately not moving to `=0` yet.** The last failure is reproducible in
~17 minutes under a known configuration, and we now have instrumentation that
can finally see it. Changing the configuration *and* adding instrumentation in
the same step would waste the one cheap, characterised reproduction we have.

So: leave `=20000`, let it fail again, and read the kernel's own account of it
off the netconsole log. Only then choose the next discriminator — and that
choice will be informed by a signature (`controller is down; will reset`? an
AER fatal? a link retrain? total silence?) instead of by elimination.

**If netconsole shows total silence too**, that is itself decisive: it would
mean the kernel never got the chance to say anything, which points hard at the
PCIe link dropping rather than the drive rejecting I/O — and would move the
Argon40 carrier board to the top of the list.

---

## 18. 🎯 THE CAPTURE — fourth failure, observed, 2026-08-22 07:44:41 BST

Netconsole worked. Ten minutes after the reboot (kernel time 596.98 s), the
fault fired and **the kernel's own account of it reached the driving machine.**
Verbatim from `triage-2026-08/netconsole.log`:

```
[  596.976094] nvme nvme0: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0x10
[  596.976131] nvme nvme0: Does your device have a faulty power saving mode enabled?
[  596.976150] nvme nvme0: Try "nvme_core.default_ps_max_latency_us=0 pcie_aspm=off pcie_port_pm=off" and report a bug
[  597.036100] nvme 0001:01:00.0: enabling device (0000 -> 0002)
[  597.036146] nvme nvme0: Disabling device after reset failure: -19
[  597.064117] Aborting journal on device nvme0n1p2-8.
[  597.064154] Buffer I/O error on dev nvme0n1p2, logical block 262144, lost sync page write
[  597.064175] JBD2: I/O error when updating journal superblock for nvme0n1p2-8.
[  597.068158] EXT4-fs error (device nvme0n1p2): ext4_journal_check_start:87: comm systemd-journal: Detected aborted journal
[  597.068204] Buffer I/O error on dev nvme0n1p2, logical block 0, lost sync page write
[  597.068223] EXT4-fs (nvme0n1p2): I/O error while writing superblock
[  597.068239] EXT4-fs (nvme0n1p2): Remounting filesystem read-only
[  597.072692] EXT4-fs (nvme0n1p2): shut down requested (2)
[  620.371943] EXT4-fs warning (device nvme0n1p2): htree_dirblock_to_tree:1051: inode #375592: lblock 0: comm systemd-journal: error -5 reading directory block
```

Three points of method before the analysis. First, this **confirms netconsole's
liveness through the failure** — messages arrived at 596 s *and again at 620 s*,
23 seconds after the filesystem died, so the transport demonstrably survives the
event it is reporting. Second, it explains every previous blank: the whole
sequence completes in **~96 milliseconds**, and everything after it is a
read-only filesystem with nothing left to say. Third, it settles §17.2's
ambiguity in favour of reading 1 — **the messages were always being generated;
they simply could never be written down.**

### 18.1 Reading the registers — what actually happened

| Value | Meaning |
|---|---|
| `CSTS=0xffffffff` | The NVMe Controller Status register is an **MMIO/BAR** read. All-ones is what PCIe returns when a read gets no valid response. **The controller is not answering memory reads at all.** |
| `PCI_STATUS=0x10` | This is a **config-space** read, and 0x10 is a *sane* value (bit 4 = Capabilities List present) — **not** 0xffff. So config space **did** answer. Critically, none of the error bits are set: no Master Abort, no Target Abort, no Signaled System Error, no Detected Parity Error. |
| `enabling device (0000 -> 0002)` | The kernel found the PCI **COMMAND register reading 0x0000** and set bit 1 (Memory Space Enable). COMMAND = 0x0000 is the **post-reset default**. |
| `Disabling device after reset failure: -19` | `-ENODEV`. The controller reset did not bring it back. |

**Synthesis: the endpoint reset itself.** Config space still responds, so the
PCIe link is electrically up and the device is still enumerated — but its
COMMAND register has reverted to power-on defaults, which clears Memory Space
Enable, which is why every MMIO read returns all-ones and CSTS looks like a dead
controller. The kernel re-enabled memory decoding and attempted a controller
reset; the device never came back.

**What is conspicuously absent:** no AER correctable or fatal errors, no
`link down`, no link retrain, no `LnkCtl` renegotiation. The link did not drop.

### 18.2 The kernel diagnosed it independently

Lines 2 and 3 are not our interpretation — they are `nvme_warn_reset()` in the
mainline driver, which fires precisely when CSTS reads all-ones *while
PCI_STATUS shows no error bits*. The kernel's maintainers encoded that exact
combination as "the device vanished, and faulty power-saving is the usual
cause." Our independently-derived hypothesis and the kernel's built-in
heuristic arrived at the same place from the same registers.

### 18.3 What this rules in and out

| Candidate | Status after the capture |
|---|---|
| **PCIe link drop / link-down** | ❌ **excluded** — config space answered, no AER, no retrain, no link-down. The §16.4/§17.4 pre-commitment said link-side evidence would look like AER or retrain messages. It does not. |
| **Signal integrity (Gen 2 marginal, cable, carrier traces)** | ⬇️ **strongly demoted** — a marginal link produces correctable AER errors and retrains long before it produces a clean endpoint reset. We logged none. |
| **Argon40 carrier board** | ⬇️ demoted with it, though not formally cleared: it remains in the power path to the M.2 slot. |
| **Endpoint-side reset (drive firmware / device power state)** | 🥇 **ruled in** — this is what a device-level reset with COMMAND cleared looks like. |
| Media / wear / thermal | ❌ still excluded (§14.3) |

**Honest boundary:** "the endpoint reset itself" does not yet distinguish *why*.
Two live sub-hypotheses remain, and the capture does not separate them:

1. **Drive APST, PS3 branch.** PS4 was disabled, but **PS3 is still permitted**
   (100 ms idle → PS3, non-operational, 10 ms exit). A firmware fault leaving
   PS3 produces exactly this.
2. **Bus-side D-state / L1 substate transition** driving the endpoint into a
   reset — `pcie_aspm` / `pcie_port_pm`. Note this can occur **without** AER or
   link-down, because from the link's point of view nothing went wrong; the
   endpoint simply came back confused. So the absence of AER demotes
   link-*integrity* but does **not** clear link-*power-management*.

### 18.4 Next rung: `=0`, per the pre-commitment

§17.4 committed in advance: *"`nvme … controller is down` with recovery attempts
and no AER → drive side → `=0` next."* That is exactly what landed, so the rung
is chosen by evidence recorded before the evidence existed.

`nvme_core.default_ps_max_latency_us=0` forbids **all** non-operational states,
settling APST as a class rather than as a single state. One variable moves.

- **If `=0` holds** → the fault is the drive's power-state handling, and the
  20000 → 0 step tells us PS3 was implicated as well as PS4.
- **If `=0` also fails** → drive APST is exhausted as an explanation and the
  next rung is `pcie_aspm=off pcie_port_pm=off`, testing bus-side power
  management, which §18.3(2) keeps alive.

⚠️ Deliberately **not** applying the kernel's full suggested triple
(`…=0 pcie_aspm=off pcie_port_pm=off`) at once. That would very likely produce a
working box and an unanswered question — and for an unattended appliance the
answer is the product. The triple is the *fallback for a working bench rig*,
not the experiment.

### 18.5 Reproduction is now fast and characterised

| Failure | Config | Time to death |
|---|---|---|
| 3rd | `=20000` | ~17 min |
| 4th | `=20000` | **~10 min** (596 s) |

Ten to seventeen minutes of idle, fully instrumented, with the kernel's own
account captured off-box. Each rung of the ladder can now be tested in well
under an hour with an unambiguous result.

---

## 19. Rung 2 result — APST is EXCLUDED. Fifth failure, 2026-08-22 08:02 BST

`nvme_core.default_ps_max_latency_us=0` applied and verified. **The drive died
37.87 seconds after boot** — faster than any previous failure, with every
non-operational power state forbidden.

```
[   37.869885] nvme nvme0: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0x10
[   37.869917] nvme nvme0: Does your device have a faulty power saving mode enabled?
[   37.913977] nvme0n1: I/O Cmd(0x2) @ LBA 13790872, 160 blocks, I/O Error (sct 0x3 / sc 0x71)
[   37.914035] I/O error, dev nvme0n1, sector 1373544 op 0x0:(READ) …
[   38.002796] nvme 0001:01:00.0: enabling device (0000 -> 0002)
[   38.002825] nvme nvme0: Disabling device after reset failure: -19
[   38.025947] Aborting journal on device nvme0n1p2-8.
[   38.026407] EXT4-fs (nvme0n1p2): This should not happen!! Data will be lost
```

### 19.1 The verdict

**APST — the hypothesis that led this investigation since §12.2 — is dead.**
`=0` forbids PS3 and PS4 alike; the drive's own transition table had no
non-operational entries left. It failed anyway. Neither PS4 (rung 1, §16) nor
APST as a class (rung 2) is the mechanism.

The APST story was never wrong about the *evidence* — idle-time timing, a
DRAM-less MAXIO controller, a 45 ms PS4 exit, kernel quirks against this
firmware. It was a coherent, well-supported, externally corroborated
hypothesis. It was simply not true, and only a test could tell us that. Two
soaks, ~40 minutes of box time, and it is conclusively excluded.

### 19.2 Two new facts from this capture

**1. It is not purely an idle-time fault.** 37.87 s puts this failure during
post-boot settling, not after a quiet spell. The idle correlation that anchored
the APST theory was real in failures 1–4 but is not a necessary condition.

**2. First sight of the NVMe status codes.**

```
I/O Error (sct 0x3 / sc 0x71)
```

`SCT 0x3` is **Path Related Status**; `SC 0x71` is **Command Aborted By Host**.
These are the host reaping its own in-flight commands after declaring the
controller down — *not* errors reported by the device. Consistent with
§18: the drive never reports a fault because, from its side, nothing failed.
It also explains the perpetually empty controller error log.

### 19.3 Where the ladder stands

| # | Rung | Result |
|---|---|---|
| 1 | `…=20000` (PS4 forbidden) | ❌ failed — ~17 min, then ~10 min |
| 2 | `…=0` (all APST off) | ❌ **failed — 38 s** |
| 3 | **`pcie_aspm=off`** | ⬅️ **next** |
| 4 | `pcie_port_pm=off` | after 3, if needed |
| 5 | `dtparam=pciex1_gen=1` | signal integrity |
| 6 | Drive swap / bare board outside the Argon case | hardware isolation |

Rung 3 keeps `…=0` in place. That is deliberate: APST is now a *known-excluded*
variable, so leaving it disabled removes it from the experiment entirely, and
`pcie_aspm=off` becomes the single change from the configuration that just
failed.

This is also where §18.3(2) said the remaining live sub-hypothesis was — bus-side
power management, which can reset an endpoint without producing AER or link-down.
The kernel's own recommendation (`…=0 pcie_aspm=off pcie_port_pm=off`) has one
term struck off and two to go.

### 19.4 ⚠️ The filesystem is now accumulating real damage

```
EXT4-fs (nvme0n1p2): failed to convert unwritten extents to written extents -- potential data loss!
EXT4-fs (nvme0n1p2): Delayed block allocation failed for inode 375591 … error 30
EXT4-fs (nvme0n1p2): This should not happen!! Data will be lost
```

Five hard crashes have left the root filesystem genuinely damaged — inode
375592 (the journal directory) is now unreadable, and nginx failed to start on
this boot (port 80 refused connections for the first time; previously it always
kept serving from page cache). `fsck.repair=yes` runs at boot and has been
patching it, but each cycle degrades it further.

**Consequence:** the remaining rungs are on a clock. The box may stop booting
before rung 6. Two mitigations, in preference order:

1. **Move the OS to the SD card** and treat the NVMe as an unmounted test
   device. This is what §7's "structural mistake" section has been asking for
   since the beginning, it makes every subsequent rung repeatable without
   risking the boot, and — critically — it **unblocks all Library Box work
   immediately**, since the project does not need this NVMe to run.
2. Accept the fs damage and continue on borrowed time.

Option 1 is strongly preferred and is no longer just good hygiene: it converts
"diagnose the drive before we can work" into two independent tracks.

---

## 20. SD rig — build sheet for the next session

Box powered off 2026-08-22 pending an SD card. This is the prep sheet.

### 20.1 Boot order: probably nothing to do

Pi 5 default is `BOOT_ORDER=0xf461`, read **right-to-left**: SD (1) → NVMe (6)
→ USB (4) → restart (f). A bootable SD card therefore takes priority
automatically, with the NVMe left attached and unbooted.

If it boots to NVMe anyway:

```bash
rpi-eeprom-config                    # inspect
sudo rpi-eeprom-config --edit        # set BOOT_ORDER=0xf461, reboot
```

### 20.2 OS version: match the existing install exactly

**Raspberry Pi OS Lite, 64-bit, Trixie (Debian 13).** Established from the
captured evidence, not assumed: kernel `6.18.34+rpt-rpi-2712`, package stamps
`0+deb13u1` / `+rpt1+deb13u3`, `aarch64`.

Do **not** take a newer or older release. `INSTALL-PI-TEST.md` is verified
line-by-line against this version; P12–P15 are Trixie-specific; and changing
the OS mid-investigation violates the one-variable discipline that has carried
the whole diagnosis.

### 20.3 First-boot checklist

1. **Persistent journald** — P14's trap applies: the drop-in must sort after
   the vendor's `40-rpi-volatile-storage.conf`, and needs an explicit flush.
   ```bash
   printf '[Journal]\nStorage=persistent\n' | sudo tee /etc/systemd/journald.conf.d/99-librarybox-persistent.conf
   sudo mkdir -p /var/log/journal && sudo systemctl restart systemd-journald && sudo journalctl --flush
   sudo journalctl --header | grep 'File path'     # must be /var/log/journal/…
   ```
2. **Re-arm netconsole** (`/etc/modprobe.d/netconsole.conf`,
   `/etc/modules-load.d/netconsole.conf`, `kernel.printk = 7 4 1 7`) — the
   working config is recorded in §17.3. It lives on the NVMe and will not
   carry over.
3. **Re-arm the kmsg beacon** — unit body in `triage-2026-08/beacon-setup.txt`.
4. **No fstab entry for the NVMe.** It stays unmounted; it is the device under
   test, not storage.
5. `nvme-cli` will need reinstalling (gated package install).

### 20.4 What the SD rig unlocks

- **The remaining rungs become safe and repeatable.** An endpoint reset becomes
  a logged event rather than a system death; the shell, the logs and the
  diagnostic tools all survive it. This is what §7's "structural mistake"
  section has been asking for since 2026-08-15.
- **The destructive write test (§9 Step 3) finally becomes runnable** — deferred
  since the start for want of a safe rig, and now unblocked because the NVMe
  holds nothing worth keeping. It is the last unrun experiment from §7's
  original gap list.
- **Library Box work is unblocked independently of the drive.** The project
  never needed this NVMe; §10's blanket "blocked until storage is resolved"
  can be lifted for everything except tier-8g-on-NVMe claims.

If a *working* box is wanted rather than a test rig, physically remove the NVMe
instead — the flaky endpoint then cannot generate noise at all.

---

*Last updated 2026-08-22 08:10 BST. Box **POWERED OFF** by operator pending an
SD card. 5th failure captured at 37.87 s with APST fully disabled; **APST is
excluded**. Next rung: `pcie_aspm=off` (keeping `…=0`, now a known-excluded
variable). Root filesystem on the NVMe is degrading — §20 is the build sheet
for moving the OS to SD first.*
