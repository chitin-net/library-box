# Library Box — Raspberry Pi bench install (test rig)

**Status: usable. The three blocking gaps found while writing this are now
fixed in the repo; what remains is 8 things that need the hardware in hand.**
Every path, unit name, port,
and command below was checked against this repository. Anything that could not
be verified from the repo or from a machine in hand is marked

> ⚠️ **UNVERIFIED** — what could not be determined — confirm before running.

Nothing in this manual is inferred from "how projects like this usually work."
If a line is not marked UNVERIFIED, it came out of a file in this repo, and the
file is named.

---

## 1. What this builds — and what it does not

You will end up with a Pi 5 that serves a captive-portal web app over its own
Wi-Fi AP: a user connects, signs in, asks a question, and gets an answer
composed from an on-box vector index and a local Ollama model, with a source
list linking back to the on-box archive. Media serving (`M1`–`M5`) exists but
ships **off**.

**Not built, do not go looking for it:** the uplink power-management work —
the `uplink:` block in `policies.yaml`, dish control (`librarybox/dish.py`),
the power profiler, and phases **P-A1 … P-A5** in
`docs/design/HANDOFF-ADDENDUM-UPLINK.md` — is **not part of this install**. The code is
present and unit-tested against a `FakeDish`, and it is gated shut:
`librarybox/dish.py` refuses every real driver unless
`LIBRARYBOX_DISH_CONFIRMED=1`. Leave it unset. There is no dish, no battery
telemetry, and no measured power model on a bench rig.

Also not part of this install: the cloud/uplink answer-upgrade path. It stays
inert while `LIBRARYBOX_SPEND_CAP_USD` is `0` (its default in
`librarybox/config.py`) and no `ANTHROPIC_API_KEY` is set. Keep both that way
on a bench rig.

---

## 2. Bill of materials and prerequisites

From `pi5-local-ai-server.md` §Hardware, which is a record of an actual build:

| Item | Note |
|---|---|
| Raspberry Pi 5, **8 GB** | **4 GB will not run the pinned model — now measured, not assumed.** See "4 GB boards" below. |
| Argon ONE V5 case | active cooling is **not** optional — sustained inference thermal-throttles a bare board |
| 512 GB NVMe SSD in the case's M.2 slot (as-built: MAXIO MAP1202, `1e4b:1202`, DRAM-less — see STORAGE-FAULT-INVESTIGATION.md §13.3) | models and the index live here, never on an SD card. **Leave PCIe at Gen 2** — see P12; `dtparam=pciex1_gen=3` is a common tweak and a common cause of I/O errors under sustained write. |
| Power supply that can actually feed a Pi 5 + NVMe | an underspecified supply browns out under inference |
| **microHDMI-to-HDMI cable** | **required, not optional** — see P2 |
| **USB keyboard** | **required** — see P2 |
| **A monitor** | **required** — see P2 |
| An SD card | only needed if your Pi has never NVMe-booted (see P1) |
| A second computer to flash the SSD and to SSH from | |

**The monitor, keyboard and HDMI cable are required.** Buy the microHDMI cable
before you start. Not having one cost the author of `pi5-local-ai-server.md`
about three hours, because the Pi 5's LED tells you "power good" and "not
crashed" and *nothing* about whether boot is progressing — a solid green
activity LED means either "hung in early boot" or "booted and idle," and you
cannot tell which without a console.

### 4 GB boards — what actually happens

The first real run of this manual was on a **Pi 5 4 GB** (`Revision c04170`),
and the arithmetic is not close:

| | |
|---|---|
| `gemma4:e2b` weights | **6.67 GiB** (registry manifest, confirmed 2026-08-15) |
| Board RAM | **4.0 GiB** total, ~3.7 GiB available at idle |
| Swap | **2 GiB of `/dev/zram0`** — compressed RAM, **not** disk |

The model is larger than the machine. `zram` does not help: it is a compressed
block device living *in* the RAM it is extending, so it cannot back an mmap of
already-compressed model weights — it buys a little for ordinary anonymous
pages and nothing at all here. Confirm what your board actually has, because
"2 GB of swap" reads like disk and behaves nothing like it:

```
$ swapon --show
NAME       TYPE      SIZE USED PRIO
/dev/zram0 partition   2G   0B  100
```

The installer's preflight already refuses to pretend otherwise:

```
[*] usable RAM ~3 GB; target model 'gemma4:e2b' (num_ctx=1024)
[!] under 6 GB RAM — skip local inference; point INFERENCE_ENDPOINT off-box.
```

(Two cosmetic things it gets slightly wrong: it prints `~3 GB` for a 4 GB board
because the integer division truncates, and it still names a target model in
the same breath as telling you not to run one locally.)

**So on a 4 GB board:** either point `INFERENCE_ENDPOINT` at another machine,
or run a heartbeat-tier model only — `qwen3:0.6b` is ~0.5 GB and measured at
24.84 tok/s on this hardware, which is enough to prove the whole pipeline end
to end. It is explicitly **never for medical use** (`librarybox/models.py`
says so, and this manual is not the place that changes).

**Second machine, OS caveat (P4):** if you generate the password hash on
macOS, `openssl passwd -6` fails — macOS ships LibreSSL, which does not
support `-6`. Use `-1` (MD5 crypt), which Pi OS also accepts. Covered at the
imaging step.

---

## 3. Disk space and time budget

Numbers from the repo. **Assume nothing has hung until it exceeds these.**

| Thing | Size / time | Source |
|---|---|---|
| `gemma4:e2b` on disk | **7.16 GB (6.67 GiB) — CONFIRMED 2026-08-15** | Ollama registry manifest, model layer 7162.39 MB. The ~7.2 GB figure in `docs/design/BUILD-SUMMARY.md` was right; it is **not** a cross-up with the Bonsai ternary number. The tag also still resolves. |
| `gemma4:e2b` cold load | 26.5 s | measured, `pi5-local-ai-server.md` benchmark table |
| `gemma4:e2b` throughput | 6.53 tok/s at `num_ctx=1024` | same table |
| `qwen3:0.6b` (heartbeat only) | 24.84 tok/s, 3.3 s cold | same table |
| Fixture index build | seconds (11 articles, 17 chunks) | `librarybox/fixtures/corpus/manifest.yaml`; a fixture build in this repo produces `chunks=17 articles=11` |
| Real ZIM corpus size | ⚠️ **UNVERIFIED** — no corpus sizes recorded anywhere in the repo | you must size this yourself from whatever ZIMs you download |
| Real ZIM index build time | ⚠️ **UNVERIFIED** — never measured. The CLI can now do it (`--zim`), so this is a number to record on the first real run. | |
| Whole bench install, fixture corpus | ⚠️ **UNVERIFIED** end-to-end; budget an evening for the first run | |

The single slowest step is the model pull (multi-GB over your uplink), and it
is gated — you will be asked before it runs.

**You can size a model without pulling it.** The registry manifest is a few
hundred bytes and settles both "does this tag still exist" and "how big is it",
which is worth doing *before* committing an evening of download on a board that
may not be able to run it:

```bash
curl -s -H "Accept: application/vnd.docker.distribution.manifest.v2+json" \
  https://registry.ollama.ai/v2/library/gemma4/manifests/e2b |
  python3 -c 'import json,sys; d=json.load(sys.stdin); \
    print(sum(l["size"] for l in d["layers"])/2**30, "GiB")'
```

---

## 4. Phase-by-phase install

Every phase ends with a **checkpoint**. Do not continue past a failed one.

🚦 = **confirmation gate.** These come from the guardrails in
`pi5-local-ai-server.md` §"A prompt for your coding assistant" and from
`librarybox-install.sh`, which calls `confirm` before anything network-facing
or destructive. If you are driving this with an assistant, it must stop and
ask at each one.

---

### Phase 1 — EEPROM boot order, **on the Pi itself** (P1)

**Do this before you install anything on the NVMe.** The EEPROM lives on the
Pi, not on the SSD — you cannot set NVMe-first by editing the SSD, so doing
this after imaging means starting over.

**What you boot to do it** — the manual used to skip this. You need a running
Pi OS that is *not* on the NVMe you are about to image. Either:

- **SD card with any Pi OS** (what was used on the first real run): flash a
  normal Pi OS image to an SD card, boot from it with the NVMe present, and
  edit the EEPROM from there; or
- **the Raspberry Pi Imager "Bootloader" utility image** (Misc utility images →
  Bootloader → NVMe/USB boot), which writes the boot order and then just sits
  there with a green screen. No login, nothing to edit — it is a fire-and-forget
  option when you only need the order changed.

With an SD-booted Pi OS:

```bash
sudo rpi-eeprom-config --edit
```

**Check the value, do not copy it.** What matters is only that **NVMe comes
first**, which is the *least-significant* nibble — read right to left, `6` =
NVMe, `4` = USB, `1` = SD card, `f` = restart the loop. Both of these are
correct and either may be what your Pi already has:

| Value | Order | Seen |
|---|---|---|
| `0xf416` | NVMe → SD → USB | `pi5-local-ai-server.md` trap #6 |
| `0xf146` | NVMe → USB → SD | the 2026-08-15 test board, as shipped |

An operator comparing literally against one printed constant will think a
perfectly good board is misconfigured. Confirm the last nibble is `6`; the
rest is fallback order and does not matter here.

Your Pi may already be set; check before changing anything.

Read it back without an editor:

```bash
sudo rpi-eeprom-config | grep BOOT_ORDER
```

**Checkpoint.** `sudo rpi-eeprom-config | grep BOOT_ORDER` prints a value
ending in `6`. On the test board:

```
BOOT_ORDER=0xf146
```

With no SD card inserted and the NVMe blank, the Pi should attempt NVMe boot
and fail to find an OS, rather than sitting dark.

---

### Phase 2 — Image the SSD (on your second computer)

⚠️ 🚦 **GATE — writing an OS image to the wrong block device is the one
unrecoverable step in this manual.** List every disk, read the full output,
identify the external SSD by size, and confirm explicitly before any write. If
it is at all ambiguous, stop.

Write **Raspberry Pi OS Lite 64-bit (Trixie base)** with `rpi-imager --cli`.

Then, in the boot partition (`pi5-local-ai-server.md` traps #2 and #3):

1. Create an empty file named `ssh`.
2. Create `userconf.txt` containing one line, `username:passwordhash`.
3. Append `cloud-init=disabled` to `cmdline.txt`.

Generate the hash (**P4** — on macOS `-6` fails, `-1` works):

```bash
openssl passwd -1 -salt $(openssl rand -hex 4) yourpassword
```

**Why:** on Trixie the Bookworm-era `firstrun.sh` / `systemd.run=` trick in
`cmdline.txt` is **silently ignored and never fires**, so anything you expect
it to do simply does not happen.

**The cloud-init step is version-scoped — do not apply it blindly (P3).**

| Image | cloud-init | `cloud-init=disabled` needed? |
|---|---|---|
| the Pi OS Lite Trixie build in `pi5-local-ai-server.md` | present; network stage **hangs 10+ min** on first boot | **yes** — that is the workaround verified there |
| `2026-06-18-raspios-trixie-arm64-lite.img.xz` (first real run) | no `cloud-init.service` unit (see below) | **no** — first boot was clean |

Observed on the test board, which booted normally with no such flag:

```
$ systemctl is-enabled cloud-init
not-found
$ grep -o "cloud-init=disabled" /boot/firmware/cmdline.txt
(no match — the flag was never added)
```

⚠️ The evidence here is mixed and worth stating precisely rather than
over-claiming: `systemctl is-enabled cloud-init` returns `not-found`, but the
boot console on the same image prints cloud-init-style stage messages —

```
sh[853]: Completed socket interaction for boot stage config
sh[885]: Completed socket interaction for boot stage final
```

— so some cloud-init machinery may be present under newer unit names. **What is
certain is the behaviour:** this image reached a login prompt normally, with no
`cloud-init=disabled` flag and no 10-minute hang. That is the thing to check on
your own image; the presence or absence of a particular unit name is not.

So: check before you add it. Adding the flag is harmless but pointless if
nothing hangs. If cloud-init *is*
installed, append `cloud-init=disabled` to `cmdline.txt` — that remains the
fix for the hang.

**The `ssh` and `userconf.txt` files are not version-scoped — always do those.**

**Do not rely on Imager's OS-customization panel (P2).** Its hostname / user /
SSH / Wi-Fi settings are unreliable on Trixie, and when they silently fail you
get the same symptom as everything else here: a box you cannot log into. Fill
it in if you like, but **plan on a physical console for first boot regardless**
and verify every setting once you are in.

**Checkpoint.** Before ejecting: `ls` the boot partition and see `ssh`,
`userconf.txt`, and a `cmdline.txt` whose single line ends with
`cloud-init=disabled`.

---

### Phase 3 — First boot, at a physical console (P2, P3)

**Headless first boot does not work on Trixie.** The `ssh` trigger file you
just created is *also* a no-op there — the Pi boots to a login prompt with
port 22 closed. Plug in the monitor, the USB keyboard and ethernet, and log in
at the console. There is no way around this one console session.

```bash
sudo systemctl enable --now ssh
sudo hostnamectl set-hostname librarybox     # or whatever you prefer
ip -4 addr show                              # note the address for SSH
```

**P10 — changing the hostname breaks `sudo` until you also edit `/etc/hosts`.**
`hostnamectl` does not update `/etc/hosts`, so the old name stays mapped and
every `sudo` does a failing DNS lookup first: it still works, but it stalls and
prints a warning on every single invocation — and the installer calls `sudo`
constantly. Observed on the test board:

```
$ sudo raspi-config nonint get_wifi_country
sudo: unable to resolve host librarybox: Name or service not known
```

Fix it now, with an editor (P5 — no heredocs over SSH):

```bash
sudo nano /etc/hosts      # change the 127.0.1.1 line to your new hostname
```

**Also set the Wi-Fi country now, or the AP phase fails confusingly.** A fresh
Pi OS soft-blocks the radio until a regulatory domain is set — nothing in the
AP phase will tell you that is why hostapd would not start:

```bash
$ rfkill list
1: phy0: Wireless LAN
	Soft blocked: yes
	Hard blocked: no
```

```bash
sudo raspi-config nonint do_wifi_country GB   # your actual country code
rfkill list                                   # Soft blocked: no
```

**Checkpoint.** From your second machine, `ssh <user>@<address>` succeeds;
`sudo true` returns with no "unable to resolve host" warning; `rfkill list`
shows the WLAN **not** soft-blocked. Only now do the monitor and keyboard come
out.

---

### Phase 4 — SSH keys and lockdown (P5)

Push your public key with **one `echo` per key** — never a heredoc:

```bash
echo '<your-public-key>' >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

**Why:** a multi-line `bash <<'EOF' … EOF` block gets mangled when the terminal
wraps a long line mid-string, and you get "delimited by end-of-file" instead of
a file. **This applies to every multi-line file in this manual**: create them
with an editor on the box (`nano`, `vi`) or `scp` them in. There are
deliberately no heredocs below.

**P13 — `sudo` over SSH has no tty, and a cached timestamp will lie to you.**
On Pi OS Trixie the first user is in the `sudo` *group* (password required);
there is no `NOPASSWD` drop-in the way older Pi images had for `pi`. If someone
has recently run `sudo` at the console, your SSH commands silently inherit that
cached timestamp and appear to work — until it expires or the box reboots, at
which point every `sudo` fails with:

```
sudo: a terminal is required to read the password; either use the -S option
      to read from standard input or configure an askpass helper
```

That is a *state* difference, not a config change, so it looks like something
broke. Pick one deliberately before you start:

```bash
# per command, no box changes (what this run used):
ssh box "echo '<password>' | sudo -S <command>"

# or an interactive tty for a long phase:
ssh -t box 'sudo ./librarybox-install.sh --role single-box --phase payload'
```

Note the installer itself is invoked with a **single** `sudo`, so the whole
script runs as root and cannot expire mid-phase. It is the surrounding
one-off commands that bite.

**P14 — Pi OS Trixie Lite keeps no persistent logs, so a failure that needs a
reboot destroys its own evidence.** `journalctl` is volatile by default and
there is no `/var/log/auth.log` (no rsyslog). On the first real run, sshd
wedged (P12), the recovery was a power-cycle, and the reason was gone forever:

```
$ journalctl -u ssh -b -1
Specifying boot ID or boot offset has no effect, no persistent journal was found.
$ ls -l /var/log/auth.log
(no such file)
```

🔴 **The obvious fix does not work on Raspberry Pi OS, and this cost us the
build-2 evidence.** Editing `Storage=` in `/etc/systemd/journald.conf` has *no
effect*, because Pi OS ships a vendor drop-in that overrides it:

```
$ cat /usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf
[Journal]
Storage=volatile
```

Drop-ins merge in **lexicographic order of filename**, across both directories,
and the last assignment wins. So a file named `10-…` in `/etc` still loses to
the vendor's `40-…`. Your drop-in must sort **after 40**. Verified on the 8 GB
board, 2026-08-22.

**Turn this on before anything else**, on any box you expect to debug:

```bash
printf '[Journal]\nStorage=persistent\n' \
  | sudo tee /etc/systemd/journald.conf.d/99-librarybox-persistent.conf
sudo mkdir -p /var/log/journal
sudo systemctl restart systemd-journald
sudo journalctl --flush                  # REQUIRED: migrates /run -> /var now
```

**Verify all three of these, or you do not have persistence:**

```bash
# 1. the effective config really says persistent (shows every drop-in, in order)
systemd-analyze cat-config systemd/journald.conf | grep -E '^Storage|conf.d/'
# 2. journald is actually writing under /var, not /run
sudo journalctl --header | grep 'File path'      # must show /var/log/journal/...
# 3. a marker survives
sudo logger -t persistence-check "marker $(date -Is)"
sudo journalctl -t persistence-check | tail -1
```

⚠️ `journalctl --list-boots` showing a single boot is **not** proof persistence
is off — but `File path:` pointing at `/run/log/journal/...` **is** proof it is.
Check the path, not the boot count. And note the restart alone is not enough:
without `--flush`, journald keeps writing to the runtime journal until the next
boot, so a box that fails in between still loses everything.

**P15 — `MemoryMax=` is accepted and silently ignored on stock Pi OS.**
Raspberry Pi OS ships `cgroup_disable=memory` on the kernel command line, so
the cgroup v2 memory controller does not exist. Verified on the 8 GB board,
2026-08-21:

```
$ tr ' ' '\n' < /proc/cmdline | grep cgroup
cgroup_disable=memory
$ cat /sys/fs/cgroup/cgroup.controllers
cpuset cpu io pids
```

`systemd-run --property=MemoryMax=3G …` returns success and then applies
nothing — there is no `memory.max` file anywhere in the tree, not even at the
root. Three consequences:

1. systemd cannot cap a runaway process's memory on this platform. Any
   hardening that leans on `MemoryMax=` is decorative until the controller is
   enabled.
2. The I14 tier detector reads a cgroup ceiling *when one exists* (that is what
   makes a containerised deployment resolve the right tier), but on a Pi there
   is nothing to read, so that branch is untested here and the tier always
   reflects the whole board.
3. **You cannot fake a smaller box by imposing a ceiling.** The `tier-4g`
   regression must run on real 4 GB hardware (`docs/design/HANDOFF.md` §0a), and the
   ceiling tests in `tests/test_i14_memory_tier.py` skip with this reason
   rather than pass vacuously.

Enabling it costs a little RAM for page accounting and needs a reboot. Edit
`/boot/firmware/cmdline.txt` — it is **one single line**, space-separated;
adding a newline makes the box unbootable. Remove the `cgroup_disable=memory`
token and append:

```
cgroup_enable=memory cgroup_memory=1
```

Then reboot and confirm `memory` appears in
`/sys/fs/cgroup/cgroup.controllers`. Keep a monitor and keyboard, or the SD
card reader, within reach the first time you do this.

**P12 — "sshd resets with no banner" is usually the *storage* dying, not ssh.**
This one was misdiagnosed on the first real run and the correction is the
lesson.

> 📄 **Full case file: `STORAGE-FAULT-INVESTIGATION.md`** — complete timeline of
> both failures, every hypothesis eliminated and why, the gaps that remain, and
> the ordered plan. This section is the field guide; that document is the
> record.

The symptom was:

```
$ ssh -vv admin@<box> 'echo ok'
debug1: Connection established.
debug1: Local version string SSH-2.0-OpenSSH_10.2
kex_exchange_identification: read: Connection reset by peer
```

with the box answering ping in 0.4 ms and nginx still serving on port 80
throughout. The obvious reading — sshd rate-limiting (`MaxStartups`) after a
long run of one-shot `ssh box '...'` commands — was wrong.

After a power-cycle SSH came back for a few minutes and then commands began
failing like this:

```
$ ssh box 'free -h'
bash: line 1: /usr/bin/free: Input/output error
$ ssh box 'echo hi'
/bin/bash: Input/output error
```

**That is the tell.** Anything already resident in RAM keeps working — the
kernel routes packets, nginx serves from page cache — while anything that needs
a *fresh read from disk* fails. sshd could accept the TCP connection (kernel)
but could not fork and exec its child (disk), so it closed before ever writing
its version banner. The two symptoms are the same fault at different stages.

**What it looks like at the console** (first real run, 2026-08-15 — this is
the ground truth the remote symptoms were pointing at all along):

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

`error -5` is `EIO`: the block layer returned a hard I/O error, ext4 gave up
and aborted its journal, and from that moment nothing that touches the disk
can succeed. The repeated bare `login:` prompts are `/bin/login` failing to
exec a shell it cannot read.

Two details worth noting for anyone matching this pattern:

- It fired **68 seconds after a clean boot**, under a trivial write (creating
  `/var/log/journal`). Do not wait for a heavy job to "prove" the fault — a
  drive or link this sick will fail on almost any write.
- The supply was the **official 27 W USB-C PD** unit, so this was not a
  brown-out. That is why the cause list below leads with the PCIe generation
  rather than with power.

**It happened again on the replacement board — 2026-08-21.** This is the most
important entry in this section, because it removes a suspect.

The 8 GB board (`d04170`) had been up and healthy for a full working session:
the I14 detector ran, the deployment profile was written to
`/var/lib/librarybox/deployment-profile.json`, the drift gate was exercised, and
an `rsync` of the whole repo completed cleanly. Minutes later, mid-session and
with no reboot, no power event, and no heavy job running, the same signature
appeared and then deepened within a single command:

```
$ ssh box '... systemctl list-unit-files | grep -i librarybox ...'
bash: line 1: ls: command not found
bash: line 1: /usr/bin/grep: Input/output error
bash: line 1: python3: command not found
$ ssh box 'echo alive'                 # ~1 minute later
/bin/bash: Input/output error
$ sftp box                             # sftp-server unreadable too
Connection closed
```

Meanwhile the box stayed **fully alive at every layer that does not touch the
disk**: 4/4 ping at 0.53 ms, TCP 22 and TCP 80 both accepting, and nginx still
answering HTTP from page cache:

```
$ curl -i http://<box>/
HTTP/1.1 404 Not Found
Server: nginx
```

Note the progression inside one session — `command not found` (the shell could
not even read the directory to resolve the name) arriving *alongside*
`Input/output error` on a path it did resolve, and then bash itself becoming
unreadable once its pages were evicted. Nothing "broke" at the moment you see
the error; you are watching page cache drain on a filesystem that is already
dead underneath.

**What this eliminates.** The first failure was on the 4 GB board (`c04170`),
and that board later suffered mechanical damage to its PCIe FFC connector
during a reseat attempt. It was tempting to treat that as the explanation. This
recurrence on a *different, undamaged board* rules that out: **the fault is not
in the Pi that broke.** Carry the elimination only as far as the evidence goes —
what it points at depends on what was reused between the two builds:

| If the replacement build reused… | Then the surviving suspects are |
|---|---|
| the same NVMe drive **and** the same HAT/FFC cable | drive, controller, cable, or the thermal/power envelope around them |
| the same drive, a **new** cable/HAT | the drive or its controller |
| a **different** drive entirely | the shared remainder: PSU, case thermals, the ZIM-scale write workload, or the OS image |

Record which of those applies before condemning any part. Two boards showing
one signature is a strong signal, and it is wasted if the shared component is
not identified.

**Answered, 2026-08-21.** The replacement build reused **the same NVMe drive**,
**the same Argon40 case**, and **the same PSU**; the FFC cable was **brand new**
and visually undamaged. So the shared set is:

| Component | Shared across both failures? | Standing |
|---|---|---|
| Pi 5 board | ❌ different | **exonerated** |
| FFC cable | ❌ new for build 2 | mostly cleared — but "new" is not "tested", and seating still counts |
| **NVMe drive + controller** | ✅ | **prime suspect** |
| **Argon40 case M.2 carrier board** | ✅ | **prime suspect** — the case's own adapter is a shared part that is easy to miss when you are thinking about "the cable" |
| **Argon40 thermal path** (pad contact on the NVMe) | ✅ | plausible, but see the timing note below |
| PSU (official 27 W USB-C PD) | ✅ | possible; note some Argon cases route power through the case's own board, so "same PSU" and "same case" are not fully independent |
| OS image / filesystem | ✅ if the drive was booted as-is rather than reflashed | **must be established** — the build-1 filesystem was left with an aborted journal and `orphan_present`, and `fsck -n` writes nothing, so it was never repaired |

**Timing argues against a load-driven cause.** Failure 1 fired 68 s after a
clean boot under a trivial write; failure 2 fired shortly after a repo `rsync`
with the box otherwise idle. Neither was under sustained heavy I/O. Thermal
runaway and PSU sag both predict *failure under load*, so neither fits.

**The drive was new at the start of build 1**, and `dumpe2fs` put lifetime
writes at only 10 GB — so wear-out is off the table too, and "new" is doing no
work as an exoneration either: infant mortality is real, and a bad unit is a
bad unit regardless of hours.

🔑 **Both failures happened at or near idle. That is the signature of NVMe
power-state transition, not of a drive wearing out.** APST (Autonomous Power
State Transition) lets the drive drop into a deep low-power state when idle;
a drive whose deepest state is buggy — common on budget DRAM-less controllers,
and a long-standing source of exactly this bug class on Linux — never wakes
back up. What you see when it doesn't is a controller timeout and reset,
followed by `EIO` on everything, followed by ext4 aborting its journal. That is,
line for line, what both consoles showed.

This hypothesis has three things going for it that the others do not: it
explains the *low-load* timing, it explains why a nearly-new drive would do
this, and it survives a board swap and a cable swap because the drive and its
firmware came along both times. **Test it first — it is free, non-destructive,
and reversible.** Add to `/boot/firmware/cmdline.txt` (single line, P15):

```
nvme_core.default_ps_max_latency_us=0
```

That caps the drive at power states with no meaningful exit latency, i.e.
disables the deep-sleep transitions. If the box then runs for days under the
same workload that killed it twice in minutes, you have your answer without
buying a single part. `pcie_aspm=off` is the adjacent test if that alone is not
enough — same idea one layer down, at the PCIe link rather than the drive.

**Do not power-cycle to "get back in".** That is what destroyed the evidence the
first time (see P14). The box cannot diagnose itself once binaries are
unreadable, so the next move is a **monitor and keyboard on the HDMI console**
to read the EXT4/NVMe errors directly, or pulling the media and inspecting it
from another machine with the read-only triage below. Everything you can learn
remotely, you have already learned by the time bash stops loading.

**Diagnosis pattern to keep:**

| Observation | Reading |
|---|---|
| ping fine, nginx serving, sshd resets with no banner | suspect storage, not ssh |
| `Input/output error` on any binary | root filesystem or NVMe is failing **now** |
| works right after boot, degrades minutes later | drive dropping off the bus, or fs erroring |
| console shows `login:` but a correct password returns you straight to `login:` | `/bin/login` cannot exec the shell — same fault, and the box can no longer diagnose itself |

**Triage that actually separates "bad drive" from "bad slot"** — run from an
SD-booted Pi with the suspect drive attached over **USB**, which deliberately
tests the media on a *different* interface from the one that failed. All of
this is read-only:

```bash
sudo fsck.ext4 -n -f /dev/sda2        # structure; -n writes nothing
sudo dumpe2fs -h /dev/sda2            # the filesystem's own error history
# sampled surface read across the whole device:
for off in 0 50000 100000 150000 200000 250000 300000 350000 400000 450000; do
  sudo dd if=/dev/sda bs=1M count=64 skip=$off of=/dev/null || echo "ERROR at ${off}MB"
done
sudo dmesg | grep -iE 'error|reset|timeout'
```

What the first real run found, and what each result meant:

| Check | Result | Reading |
|---|---|---|
| `fsck.ext4 -n -f` | clean in 3.2 s, only `orphan_present` leftover | filesystem was **aborted, not corrupted** — ext4 protecting itself |
| sampled read, 20 × 64 MB over 476 GB | 0 errors, 0 kernel messages | media reads fine on a different interface |
| `Lifetime writes` | **10 GB** | nearly-new drive; not wear-out |
| `Last write time` | **`Wed Dec 31 18:00:11 1969`** | garbage — the final superblock write itself failed |
| `FS Error count` | absent entirely | ext4 could not even write its own error record |

That combination — **reads fine, writes failing** — is the useful signal. It
points away from worn-out media and toward the write path: the M.2 slot, the
HAT ribbon, seating, or the drive's controller under sustained write. It is
also consistent with **NVMe thermal shutdown** under a long write if the case's
thermal pad is not making contact, which is worth a look on an Argon-style case
before you condemn the drive.

🔴 **Correction — that conclusion was half-earned, and the gap matters.** Every
command in the block above is read-only *by design*, so "writes failing" was
**inferred** from the build-1 wreckage (the garbage superblock timestamp, the
missing error record) and was **never tested on the alternate interface**. The
triage proved reads succeed over USB. It never once attempted a write to the
drive off the PCIe link. That is precisely the experiment that would separate
"the drive cannot write" from "the PCIe path cannot carry writes", and it is
still missing after two failures. Read-only triage is the right *first* move on
a box you might still recover; it is not sufficient to condemn or clear a part.
See the write-path triage below.

⚠️ A USB enclosure may negotiate **USB 2.0** (this one did: ~39 MB/s, attached
via `usb-storage` rather than `uas`). That is a property of the enclosure, not
a verdict on the drive — do not read a slow number here as evidence of failure,
and do not attempt a full-surface scan over such a link (476 GB at 39 MB/s is
over three hours).

Once the console login bounces, **stop trying from the box**. It cannot read
the binaries needed to tell you what is wrong. Move the drive to another
machine, or boot the Pi from an SD card and inspect the NVMe as a second
device.

---

#### Write-path triage — the experiment neither failure ran

The structural mistake in both attempts was **putting the root filesystem on
the device under investigation**. When it dies, the diagnostic tools die with
it, which is exactly why P12 and P14 kept losing their own evidence. Fix that
first, then test writes.

**Step 0 — salvage, because reads still work.** Before anything writes to this
drive, copy off whatever is expensive to rebuild (the ZIM corpus above all).
Mount read-only from another machine and pull it:

```bash
sudo mount -o ro,noload /dev/sda2 /mnt/suspect     # noload: skip the aborted journal
rsync -a --info=progress2 /mnt/suspect/opt/librarybox/zim/ /somewhere/safe/
```

**Step 1 — a rig that survives the fault.** Flash **a fresh SD card** with Pi
OS and boot the Pi from it, leaving the NVMe attached in the Argon case but
*unmounted and unused by the OS*. Enable the persistent journal (P14) on the SD
card immediately. Now the drive can fail without taking your shell, your logs,
or your ability to read `dmesg` with it.

**Step 2 — non-destructive evidence, captured first.** Everything after this
step destroys the build-1 filesystem state, so bank this now:

```bash
lspci -vv | grep -A12 -i 'non-volatile'      # link speed/width actually negotiated
sudo nvme list
sudo nvme smart-log /dev/nvme0               # critical_warning, media_errors,
                                             # unsafe_shutdowns, percentage_used, temperature
sudo nvme error-log /dev/nvme0 | head -40
sudo dumpe2fs -h /dev/nvme0n1p2              # fs error history, before it is overwritten
sudo dmesg | grep -iE 'nvme|pcie|aer'
```

SMART is the evidence that has never once been collected on this drive across
two failures. `media_errors` > 0, a non-zero `critical_warning`, or a high
`unsafe_shutdowns` count each point somewhere quite different, and all three are
free to read.

⚠️ Pull SMART with the drive on the **PCIe link**, not through a USB enclosure —
most USB-to-NVMe bridges do not pass NVMe admin commands through, so `smartctl`
over USB usually returns nothing useful and that silence is not a result.

**Step 3 — actually write to it.** 🚦 Destructive; do Steps 0–2 first.

```bash
sudo dmesg -w &                              # watch the link while it runs
sudo dd if=/dev/zero of=/dev/nvme0n1 bs=1M count=8192 oflag=direct status=progress
```

The interesting outcome is not the throughput number, it is whether `dmesg`
emits `nvme nvme0: I/O tag … timeout, reset controller`, a PCIe AER correctable
/ fatal error, or a link retrain. Watch the drive's temperature across the run
(`nvme smart-log`) if it survives long enough to matter.

**Step 4 — the two discriminators.** Run whichever is cheaper for you first;
either one splits the remaining suspects cleanly.

| Test | Change | If it becomes stable | If it still fails |
|---|---|---|---|
| **Disable APST** 🥇 free, do this first | `nvme_core.default_ps_max_latency_us=0` in `cmdline.txt`, reboot, then idle the box for hours | **drive power-state firmware bug** — keep the parameter, and record it as a required deployment setting for this drive model | power states are not the variable; continue down this table |
| **Disable PCIe ASPM** | `pcie_aspm=off` in `cmdline.txt` | link-level power management — same class of fault, one layer down | not a power-management issue at all |
| **Force PCIe Gen 1** | add `dtparam=pciex1_gen=1` to `/boot/firmware/config.txt`, reboot, repeat Step 3 | **signal integrity** — cable seating, or the Argon carrier board. Not the media. | link speed is not the variable; suspicion moves to drive or power |
| **Swap the NVMe** | a different drive, same case + cable + PSU | **the drive is guilty**, and everything else is cleared in one move | drive is cleared — remaining: Argon carrier board, case power path, PSU |

The first two cost nothing but a reboot and a wait, and they are the only
entries here that explain *idle-time* failure. Exhaust them before spending
money on a replacement drive.

Note that build 1 ran at the Pi 5 default (Gen 2) throughout — `config.txt` had
no `pciex1_gen` line at all, which was confirmed and is why "PCIe Gen 3 was too
aggressive" was eliminated as a theory. Gen 1 is therefore a genuine *downward*
step that has never been tried, not a repeat of a prior condition.

**Step 5 — if the drive is cleared.** Then the fault is in the Argon40 case's
own M.2 carrier board, its power path, or the PSU. Test by running the same
drive on the Pi's PCIe link **outside the case** — bare board, official HAT or
a plain FFC to the M.2 adapter, no Argon hardware in the loop. That is the only
way to separate "Argon case" from "Pi 5 + this drive", and it is the test that
the reused-case column of the table above has been pointing at all along.

On a Pi 5 with NVMe, in the order worth checking:

1. **M.2 seating / HAT ribbon.** Reseat both ends of the FPC cable and the
   card itself. Intermittent PCIe under vibration or heat is indistinguishable
   from a failing drive at the ext4 layer, and it costs nothing to rule out.
2. **The drive or its controller.** Read-test the whole device and pull SMART
   (see below). On the first real run the drive was an **EN680E 512GB**.
3. **PCIe generation.** `dtparam=pciex1_gen=3` in `/boot/firmware/config.txt`
   is a popular speed tweak, and the Pi 5's lane is only certified for **Gen
   2** — some drive/HAT combinations merely *appear* to tolerate Gen 3 and then
   throw I/O errors under load. Worth checking, **but it was NOT the cause
   here**: the failing board's `config.txt` had no `pciex1_gen` line at all, so
   it was already running at the Gen 2 default when it died. Do not stop at
   this one just because it is the famous answer.
4. **Power.** An underpowered supply browns out under exactly this load — but
   the first real run was on the **official 27 W USB-C PD** unit, so this was
   not it either.

**Outcome on the first real run: the fault was never diagnosed.** The board's
PCIe FFC connector was destroyed mechanically *during* a reseat attempt, which
ended the investigation before it reached an answer. So the honest record is:

- the **drive was exonerated for reads** (clean `fsck`, zero read errors across
  476 GB, 10 GB lifetime writes) and **never cleared for writes**;
- **seating / the ribbon** remains a live suspect and is now untestable on that
  board;
- the drive's controller under sustained write, and NVMe thermal shutdown,
  remain untested.

Do not let a later reader infer that the broken connector was the cause. It was
damage sustained during diagnosis, after the failure.

⚠️ **Two popular explanations were eliminated on the first real run** (Gen 3,
and power). That is worth knowing before you spend an evening on them: this
hardware can fail at stock settings on the official supply, and if it does, the
answer is the card or the slot.

Check from an SD-booted Pi with the NVMe back in the M.2 slot — that keeps it
a native NVMe device, so SMART and PCIe link errors are both visible (a USB
enclosure hides SMART behind the bridge and changes the interface you are
trying to test):

```
grep -n pciex1_gen /boot/firmware/config.txt   # absent = running at Gen 2 default
sudo dmesg | grep -iE 'nvme|pcie'
sudo nvme smart-log /dev/nvme0n1               # apt install nvme-cli
sudo fsck.ext4 -n /dev/nvme0n1p2               # -n reports, writes nothing
sudo badblocks -sv -b 4096 /dev/nvme0n1        # read-only surface scan (slow)
```

Look for `nvme nvme0: I/O ... timeout, aborting`, `Removing after probe
failure`, `nvme0: Does not support Autonomous Power State Transitions`, or
`EXT4-fs error ... remounting filesystem read-only`.

**Do not power-cycle first.** It is the natural reflex and it was what this run
did; it destroys the evidence (see P14) and, if the filesystem is mid-write, it
can turn a recoverable fault into a corrupt root. Read the console first.

**Separately, still worth doing:** reuse one SSH connection rather than opening
dozens, so that connection count is never a variable you have to rule out:

```
# ~/.ssh/config on the machine you drive from
Host librarybox
    HostName 192.0.2.50
    User admin
    ControlMaster auto
    ControlPath ~/.ssh/cm/%r@%h:%p
    ControlPersist 30m
    ServerAliveInterval 30
```

**P11 — `/usr/sbin` is not on `PATH` for a non-interactive SSH command.** A
login shell on the box finds `swapon`, `rfkill`, `ss`, `rpi-eeprom-config` and
friends; `ssh box 'swapon --show'` does not:

```
$ ssh admin@<box> 'swapon --show'
bash: line 1: swapon: command not found
$ ssh admin@<box> 'echo $PATH'
/usr/local/bin:/usr/bin:/bin:/usr/games
```

This bites hardest when you are driving the install over SSH from a script or
an assistant, and it reads like the tool is missing rather than unreachable.
Use `sudo` (which resets `PATH` to a root default including `sbin`) or an
absolute path: `/usr/sbin/swapon --show`.

Then disable password auth in `/etc/ssh/sshd_config.d/99-local.conf`
(`PasswordAuthentication no`) — created with an editor, not a heredoc — and
reload sshd.

**Checkpoint.** A new SSH session authenticates by key; `ssh -o
PubkeyAuthentication=no <user>@<host>` is refused.

---

### Phase 5 — Get this repository onto the box

The installer expects the app payload staged on the box. From
`librarybox-install.sh`:

- `STAGE_DIR` — default `/opt/librarybox/stage`
- `APP_DIR` — default `/opt/librarybox/app`
- `ZIM_DIR` — default `/library/zims`
- `QDRANT_DIR` — default `/opt/librarybox/qdrant`
- `MEDIA_PATH` — default `/srv/media`

`phase_payload` copies `$STAGE_DIR/app/.` → `$APP_DIR/`, `$STAGE_DIR/zims/.` →
`$ZIM_DIR/` (gated), and `$STAGE_DIR/qdrant/.` → `$QDRANT_DIR/` (gated). So:

```bash
sudo mkdir -p /opt/librarybox/stage/app
sudo chown -R $USER /opt/librarybox/stage
# from your second machine:
rsync -a --stats --exclude .venv --exclude '__pycache__' \
      --exclude .pytest_cache --exclude 'qdrant-data' --exclude '*.zip' \
      "./AI In A Box/" <user>@<host>:/opt/librarybox/stage/app/
```

⚠️ **macOS ships openrsync, not GNU rsync** (`rsync version 2.6.9 compatible`).
`--info=stats2` and other modern flags fail with a usage dump that buries the
real error. `-a --stats` works on both. The payload is ~1.2 MB and takes under
a second on a LAN.

⚠️ **UNVERIFIED:** this repo is **not a git checkout** (there is no `.git`
directory), so there is no clone command and no commit hash to record. Decide
how you will version what you copied — see §8.

**Checkpoint.** `ls /opt/librarybox/stage/app/app.py
/opt/librarybox/stage/app/librarybox-install.sh` lists both files.

---

### Phase 6 — Packages and the Python environment

```bash
cd /opt/librarybox/stage/app
chmod +x librarybox-install.sh          # see below — often needed
sudo ./librarybox-install.sh --role single-box --phase preflight
```

**The executable bit does not always survive the copy.** On the first real run
the script arrived mode `644` and the very first command in this phase failed:

```
$ sudo ./librarybox-install.sh --role single-box --phase preflight
sudo: ./librarybox-install.sh: command not found
```

That message is badly misleading — the file is right there. `chmod +x` fixes
it; `sudo bash librarybox-install.sh …` works regardless of mode and is the
safer form if you are scripting this.

`phase_preflight` is read-only and makes no changes. It prints arch, platform,
OS, role, the AP interface it would use, and the RAM-derived model choice.

Then packages:

```bash
sudo ./librarybox-install.sh --role single-box --phase packages
```

This installs `curl ca-certificates jq` plus, for a serving role, `hostapd
dnsmasq nginx kiwix-tools python3-venv python3-pip`, and installs Ollama via
the upstream script.

**Qdrant.** This phase now installs it, but it will never pick a version for
you. Two supported paths:

```bash
# a) offline / reproducible: stage a tarball first
#    $STAGE_DIR/qdrant-bin/qdrant-aarch64-unknown-linux-musl.tar.gz
sudo ./librarybox-install.sh --role single-box --phase packages

# b) pinned download (asks before fetching; optional checksum)
sudo QDRANT_VER=<x.y.z> QDRANT_SHA256=<sha> \
     ./librarybox-install.sh --role single-box --phase packages
```

With neither a staged tarball nor `QDRANT_VER`, the phase fails loudly and
tells you both options rather than leaving a unit that cannot start.

**Release URL shape and target triple — CONFIRMED 2026-08-15** against the
qdrant `v1.19.0` listing:

```
https://github.com/qdrant/qdrant/releases/download/v1.19.0/qdrant-aarch64-unknown-linux-musl.tar.gz
```

⚠️ **aarch64 Linux publishes a `musl` build only — there is no
`aarch64-unknown-linux-gnu` asset.** The installer asked for `-gnu` until this
run and would have 404'd on the project's own primary platform. x86_64
publishes both `gnu` and `musl`; the installer keeps `gnu` there.

Assets in that release (arm64-relevant):

| Asset | Size |
|---|---|
| `qdrant-aarch64-unknown-linux-musl.tar.gz` | 30.0 MB |
| `qdrant-x86_64-unknown-linux-gnu.tar.gz` | 31.8 MB |
| `qdrant_1.19.0-1_amd64.deb` | 24.2 MB (amd64 only) |

You can list them yourself without downloading anything:

```bash
curl -s https://api.github.com/repos/qdrant/qdrant/releases/latest |
  python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["tag_name"]); \
    [print(" ", a["name"]) for a in d["assets"]]'
```

Record the version you pinned in §9.

**Checkpoint.**
`python3 -c "import sys; print(sys.version)"`, `nginx -v`, `kiwix-serve
--version`, and `command -v ollama` all succeed. `command -v qdrant` will fail
until you do the manual step above.

---

### Phase 7 — Ollama: bind, then pull (P6, P7, P8, P9)

`phase_inference` in the installer writes
`/etc/systemd/system/ollama.service.d/override.conf` with
`Environment="OLLAMA_HOST=0.0.0.0"`, then runs `systemctl daemon-reload`,
`systemctl enable --now ollama`, **and** `systemctl restart ollama`.

**P6 — you need both `daemon-reload` and `restart`.** `systemctl enable --now`
will not restart an already-running unit, so Ollama silently keeps its default
`127.0.0.1` binding and stays invisible on the network. If you do this by hand:

```bash
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

**P7 — do not set `OLLAMA_MODELS=`.** On a fresh install it sends Ollama
looking in an empty path and your models appear to vanish. The installer
deliberately does not set it (there is a comment saying so). Leave it unset.

⚠️ Note a small divergence: `pi5-local-ai-server.md` uses
`OLLAMA_HOST=0.0.0.0:11434` *and* `OLLAMA_KEEP_ALIVE=5m`; the installer sets
only `OLLAMA_HOST=0.0.0.0`. Both bind to all interfaces on the default port.
Add `OLLAMA_KEEP_ALIVE=5m` yourself if you want the doc's behavior.

**Checkpoint — verify the bind, not just the service state:**

```bash
ss -tln | grep 11434     # must show *:11434 — NOT 127.0.0.1:11434
```

`systemctl is-active ollama` returning `active` is **not** sufficient; that is
exactly the failure P6 describes.

🚦 **GATE — model pull.** This is multi-GB. Confirm before running it.

**P9 — pin the tag. Do not substitute a larger variant.**

```bash
ollama pull gemma4:e2b
```

`gemma4:e2b` is `PINNED_8GB` in `librarybox/models.py`, and
`recommend_local_model()` returns it for anything under 14 GB of RAM.
**`gemma4:e4b` does not fit an 8 GB Pi**: it needs ~9.9 GB once the OS, Ollama
and the KV cache are counted, and Ollama refuses to load it
(`pi5-local-ai-server.md` §Model & runtime gotchas). An operator who sees free
disk space and "upgrades" gets an OOM that looks like a software bug. The
constraint is *runtime* RAM, not disk footprint.

**P8 — if you launch any Ollama CLI call through `systemd-run`, pass
`--setenv=HOME=/root`**, or the CLI panics with `$HOME is not defined`:

```bash
sudo systemd-run --setenv=HOME=/root --unit=ollama-pull ollama pull gemma4:e2b
```

⚠️ **UNVERIFIED:** whether the tag `gemma4:e2b` currently resolves on
ollama.com. `pi5-local-ai-server.md` warns that tags drift and says to verify
against `ollama.com/library` first. This machine has no network access to
check.

**Checkpoint.**

```bash
ollama list                                   # gemma4:e2b present; record its real size for §3
curl -s http://127.0.0.1:11434/v1/models      # returns JSON listing the model
```

---

### Phase 8 — Build the vector index

The indexer runs on a capable machine and the resulting Qdrant directory is
copied to the box; it does not have to run on the Pi.

```bash
cd /opt/librarybox/stage/app
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/pip install -r requirements-index.txt      # adds sentence-transformers
.venv/bin/python -m librarybox.index \
    --manifest librarybox/fixtures/corpus/manifest.yaml \
    --qdrant-path /opt/librarybox/qdrant \
    --embedder e5
```

Flags verified from `librarybox/index/__main__.py`: `--manifest`,
`--qdrant-path`, `--policies`, `--collection`, `--embedder` (`hash` or `e5`).

**Use `--embedder e5` for anything you will actually query.** `hash` is a
stand-in for tests. The two are not interchangeable: the collection is stamped
with the embedder that built it and `QdrantRetriever` raises
`EmbedderMismatchError` rather than serve mismatched vectors (I5).

**Indexing a real `.zim`.** Install the extra dep (`libzim` — note the PyPI
project is `libzim`, not `python-libzim`) and point the CLI at the archive:

```bash
.venv/bin/pip install -r requirements-index.txt
.venv/bin/python -m librarybox.index \
    --zim /library/zims/wikimed_en.zim --domain wikimed \
    --qdrant-path /opt/librarybox/qdrant --embedder e5 \
    --limit 200 --no-tag-contract        # smoke run; drop both for the real build
```

`--domain` must be one of the ten canonical I1 tags and is validated.
`--limit` short-circuits a huge archive for a smoke test. `--no-tag-contract`
is required when you index a **single** domain, because the I1 check demands
all ten tags — it prints a loud warning saying the collection is not servable
as a real index, which is true: a real build indexes every corpus.

**Bring at least one real archive to a bench run if you can.** With the fixture
corpus the source links cannot resolve (see the first-run walkthrough), so the
I12b smoke test only proves the envelope renders.

**Checkpoint.** The command prints a line like
`ok  chunks=17 articles=11 pruned=0 tags=10`. `tags=10` is the important
number — it means all ten corpus tags are present, which is what the I1
contract check will demand at startup.

#### ⚠️ The embedder trap — read this before Phase 10

The collection records which embedder built it, and the retriever refuses to
serve a collection built with a different one (I5,
`EmbedderMismatchError` in `librarybox/retrieve.py`). Meanwhile
`LIBRARYBOX_EMBEDDER` **defaults to `hash`** (`librarybox/config.py`), and
`librarybox-app.service` does not set it. So:

> If you build the index with `--embedder e5` — which you should — you **must**
> also set `LIBRARYBOX_EMBEDDER=e5` in the service environment, or every query
> raises an embedder mismatch.

And serving an `e5` index means the **box** needs `sentence-transformers`,
which is deliberately *not* in `requirements.txt` ("keep this lean — a 4 GB
laptop must still boot"); it lives in `requirements-index.txt` and pulls in
torch.

⚠️ **UNVERIFIED:** whether `sentence-transformers`/torch installs cleanly on
Pi OS Trixie arm64, how long it takes, and how much disk it needs. This was
not run on a Pi. Budget generously and record the result.

If you would rather not put torch on the Pi for a first bench run, build with
`--embedder hash` — but then the box must be configured as an explicitly
**portal-only** node (`LIBRARYBOX_PORTAL_ONLY=1`, which the installer offers
when you decline the e5 dependency). It will serve the archives, media and
general questions and **refuse** medical, WASH, dosing and other
ground-or-refuse domains, with a plain explanation to the user — and every
answer it does give carries a "limited search on this device" caveat, so a
degraded box never looks like a healthy one.

`serve.py` refuses to start on a stand-in embedder without that flag, on
purpose: rebuilding the index with `hash` is the tempting fix, and it silently
puts floors calibrated in the e5 embedding space in charge of a different one,
so "no relevant match" stops meaning anything.

---

### Phase 9 — ZIMs and the Kiwix library

`phase_services` writes `kiwix.service` with
`ExecStart=/usr/bin/kiwix-serve --port=3000 --library /library/zims/library.xml`.

**`phase_services` now builds `library.xml`** from whatever `.zim` files are
in `/library/zims`, using `kiwix-manage` (from the `kiwix-tools` package the
installer already installed). It rebuilds from scratch each run, so a removed
ZIM does not linger as a dead entry. **If there are no ZIMs, `kiwix.service` is
deliberately not enabled** — `kiwix-serve` exits when `--library` points at
nothing, and a crash-looping unit buries the real problem.

⚠️ **UNVERIFIED** — the exact invocation. The conventional form is
`kiwix-manage /library/zims/library.xml add /library/zims/<file>.zim`, but
`kiwix-tools` is not installed on the machine this manual was written on, so
that command has not been run. Confirm with `kiwix-manage --help` on the box.

**On a fixture-only bench rig you may have no ZIMs at all.** That is a valid
bench state — see the honest note in the first-run walkthrough about what the
source links can and cannot do.

**Checkpoint.** `curl -sI http://127.0.0.1:3000/` returns a response (after
Phase 10 starts the service). With no ZIMs loaded, expect an empty library
rather than an error.

---

### Phase 10 — App payload, web tier, and services

```bash
sudo ./librarybox-install.sh --role single-box --phase payload
sudo ./librarybox-install.sh --role single-box --phase web
sudo ./librarybox-install.sh --role single-box --phase services
```

`phase_web` writes `/etc/nginx/sites-available/librarybox`: listens on **80**,
serves `${APP_DIR}/public` as document root, proxies `/kiwix/` →
`http://127.0.0.1:3000/` and `/api/` → `http://127.0.0.1:8000/api/` (the `/api`
prefix is preserved — that is deliberate), redirects the three captive-portal
probe URLs (`/generate_204`, `/hotspot-detect.html`, `/ncsi.txt`) to the
landing page, and adds a static `/media/` location. It also writes
`/etc/nginx/conf.d/librarybox-media.conf` for the media `limit_conn` zone.

`phase_services` writes three units:

| Unit | ExecStart |
|---|---|
| `kiwix.service` | `/usr/bin/kiwix-serve --port=3000 --library /library/zims/library.xml` |
| `librarybox-qdrant.service` | `/usr/local/bin/qdrant` with `QDRANT__STORAGE__STORAGE_PATH=/opt/librarybox/qdrant` |
| `librarybox-app.service` | `${APP_DIR}/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000` |

**The unit serves `serve:app`, not `app:app`** — this matters more than it
looks. `app:app` is `create_app()` with no worker, so `POST /api/intake`
answers `503 worker not configured`: the box serves the portal, takes
sign-ups, and refuses every question. `LIBRARYBOX_WORKER=1` does **not** fix
that; it only decides whether the drain loop runs *if* a worker exists.
`serve.py` builds the worker, runs the same startup validation, and starts the
drain loop. A test boots the unit's literal ExecStart target and asks a real
question, so this cannot regress silently.

The unit also sets:

| Environment | Why |
|---|---|
| `LIBRARYBOX_WORKER=1` | run the single-consumer drain loop in this process (I6) |
| `LIBRARYBOX_EMBEDDER=e5` | must match the embedder the collection was built with, or every query raises `EmbedderMismatchError` (I5). A mismatch now stops the service at boot rather than failing each query. |
| `LIBRARYBOX_REQUIRE_LIVE_TAGS=1` | validate the I1 tag contract against the **live** collection; the fixture fallback would let a drifted index boot clean and then silently refuse every medical query |
| `LIBRARYBOX_JOBS_DB=/var/lib/librarybox/…` | keeps accounts and inboxes out of `APP_DIR`, so redeploying the payload does not wipe them |

If you prefer a separate drain process, set `LIBRARYBOX_WORKER=0` and run
`python -m librarybox.queue_worker` against the **same** `LIBRARYBOX_JOBS_DB`.
Running neither answers nothing; `serve.py` warns when you pick that path.

⚠️ **UNVERIFIED on hardware:** `LIBRARYBOX_REQUIRE_LIVE_TAGS=1` makes startup
depend on Qdrant being reachable. `After=` does not wait for readiness, so
expect the app unit to fail and retry (`Restart=on-failure`, `RestartSec=5`)
until Qdrant is up. Confirm it settles rather than crash-looping.

**Checkpoint.**

```bash
systemctl is-active kiwix librarybox-qdrant librarybox-app
curl -s http://127.0.0.1:8000/api/health
curl -sI http://127.0.0.1/            # nginx serving the portal
```

`/api/health` must answer before you go near the AP phase.

---

### Phase 11 — Access point 🚦

⚠️ 🚦 **GATE — this phase takes over a network interface and will disconnect
you if you are riding on it.** The installer refuses to reconfigure the
interface your SSH session is on, but confirm the interface first anyway:

```bash
sudo ./librarybox-install.sh --role single-box --phase network
```

Defaults from the script: `AP_SSID=LibraryBox`, `AP_CHANNEL=6`,
`AP_ADDR=10.10.0.1`, DHCP range `10.10.0.10,10.10.0.200,255.255.255.0,12h`,
and **`AP_SECURITY=wpa2`** — WPA2-PSK is the default because the portal asks
users for a password and an open AP would put those credentials on the air in
cleartext (I8). If you do not set `AP_PASSPHRASE`, the installer generates one
and writes it to `/opt/librarybox/ap-passphrase.txt`, mode 600. Read it there
to tell people the join password. `AP_SECURITY=open` still exists but requires
an interactive confirmation past a warning.

Optionally, media traffic shaping (also gated, and only relevant if you enable
media later):

```bash
sudo ./librarybox-install.sh --role single-box --phase media
```

That phase creates **empty** `audio/`, `video/`, and `stations/` folders under
`/srv/media` with a `README.txt` in each, then asks before touching `tc` or
hostapd. The box ships no media content and never converts files (M2, M3).

**Checkpoint.** `sudo cat /opt/librarybox/ap-passphrase.txt` prints a
passphrase; `iw dev` shows the AP interface in AP mode; a phone sees the
`LibraryBox` SSID and can join with that passphrase.

---

## 5. Confirmation gates, collected

| # | Gate | Why |
|---|---|---|
| 1 | Writing the OS image to a block device | the only unrecoverable step here |
| 2 | `ollama pull` | multi-GB transfer |
| 3 | Installer `network` phase | takes over an interface; can drop your session |
| 4 | Installer `media` phase `tc`/hostapd steps | network-facing traffic shaping |
| 5 | Installer `payload` phase ZIM/Qdrant copies | overwrite existing payload |
| 6 | Anything with a real `ANTHROPIC_API_KEY` or a non-zero `LIBRARYBOX_SPEND_CAP_USD` | leave both at their defaults on a bench rig |
| 7 | `LIBRARYBOX_DISH_CONFIRMED=1` | not part of this install; leave unset |

⚠️ **Do not use `--yes` / `-y` on a first run-through.** It sets
`ASSUME_YES=1`, which makes `confirm` return true for *every* prompt in the
script — including the interface takeover and the open-AP downgrade. Use it
only when you have already done the run manually and know exactly what each
prompt will approve.

---

## 6. First-run walkthrough (the real smoke test)

1. Join the `LibraryBox` SSID with the passphrase from
   `/opt/librarybox/ap-passphrase.txt`.
2. The captive-portal prompt should open the landing page. If it does not,
   browse to `http://10.10.0.1/`.
3. **Open it in a real browser, not the sign-in mini-window.** The portal
   detects the captive-network mini-browser and shows a banner telling you to
   do this; media in particular behaves badly there.
4. Create an account. **The first account created becomes the operator** —
   that is the PoC default. Write down the recovery code it shows once; there
   is no email reset. (For a real clinic deployment you would instead set
   `LIBRARYBOX_OPERATOR_MODE=provisioned` and pre-create the operator — see
   `docs/operator-recovery.md`.)
5. Ask one retrieval question. With the fixture corpus indexed, a question
   that matches a fixture article works — for example a medical question about
   fever in a child, which matches the `hesperian` fixture.
6. **Confirm the answer carries its source list.** This is the actual smoke
   test: an answer without a reachable source list means provenance is broken
   even if the box "works" (I12b). Under the answer you must see a
   *Sources on this device* block with an entry like
   `Where There Is No Doctor › …` and an **Open on this device** link.

⚠️ **Honest caveat about that link on a fixture-only rig.** Fixture articles
carry synthetic URLs (`/kiwix/hesperian/A/Fever_in_a_child`,
`/kiwix/simple_wikipedia/A/Solar_panel` — see
`librarybox/fixtures/corpus/manifest.yaml`). nginx proxies `/kiwix/` to
kiwix-serve, but unless you have loaded real ZIMs whose article paths match,
**that link will 404**. The envelope rendering is what you are verifying here;
end-to-end tap-through requires real ZIMs and a real `library.xml` (Phase 9).
Do not sign off "I12b works" on a fixture rig — sign off "the envelope
renders."

**Checkpoint.** The answer shows: an evidentiary-basis badge, the answer text,
and a *Sources on this device* list. A medical answer additionally carries the
medical disclaimer.

---

## 7. Troubleshooting, by what you see

**The Pi shows a solid green LED and nothing happens.**
You cannot distinguish "hung in early boot" from "booted and idle" without a
console. Plug in HDMI. (P2 — this is why the monitor is required.)

**First boot: no SSH, hostname wrong or half-applied.**
Trixie: the `ssh` trigger file is a no-op and cloud-init hangs. You need one
physical console login to run `systemctl enable --now ssh` (P2, P3).

**`openssl passwd -6` says "unknown option" on your Mac.**
LibreSSL. Use `openssl passwd -1 -salt $(openssl rand -hex 4) yourpassword`
(P4).

**A file you created over SSH is truncated or bash says "delimited by
end-of-file".**
A heredoc got mangled by line wrapping. Use an editor on the box or `scp`
(P5).

**Ollama is "active" but nothing on the network can reach it.**
It kept the `127.0.0.1` binding. `ss -tln | grep 11434` will show
`127.0.0.1:11434`. Run `daemon-reload` **and** `restart` (P6).

**Your models disappeared from `ollama list`.**
Something set `OLLAMA_MODELS=` and Ollama is looking in an empty directory.
Unset it (P7).

**Ollama CLI panics with `$HOME is not defined`.**
You launched it through `systemd-run` without `--setenv=HOME=/root` (P8).

**The model loads on your laptop but OOMs or refuses to load on the Pi.**
You are probably running `gemma4:e4b`. It needs ~9.9 GB at runtime and does not
fit 8 GB regardless of its disk size. Use `gemma4:e2b` (P9).

**Answers are slow but the box is otherwise fine.**
6.53 tok/s is the measured rate for `gemma4:e2b` on this hardware, and cold
load is 26.5 s. That is expected, not a fault.

**Every question returns `503 worker not configured`.**
Something is running `app:app` instead of `serve:app` — a hand-edited unit, or
a stale copy of the old unit file. The 503 body names the fix. See Phase 10.

**Every query fails with an embedder mismatch.**
You built the index with `--embedder e5` but the service is running the
default `hash` embedder. Set `LIBRARYBOX_EMBEDDER=e5` in
`librarybox-app.service` (and make sure `sentence-transformers` is installed
on the box). See the Phase 8 embedder trap.

**Startup logs "I1 validated against FIXTURE tags … not a live collection".**
Expected with the shipped unit file, and worth fixing: set
`LIBRARYBOX_REQUIRE_LIVE_TAGS=1` so a drifted index cannot boot clean.

**The app unit crash-loops right after Qdrant starts.**
`LIBRARYBOX_REQUIRE_LIVE_TAGS=1` makes startup require a reachable Qdrant, and
`After=` does not wait for readiness. A few restarts are expected; a permanent
loop means Qdrant is not actually coming up — check that unit first.

**The app refuses to start with a tag-contract error.**
`validate_from_paths` raises `TagContractError` when the corpus tags in
`policies.yaml`, the frozen I1 list, and the observed index tags disagree. This
is deliberate: a drifted tag would otherwise make every medical query silently
refuse. Rebuild the index (Phase 8) and check the `tags=` count.

**Medical questions always refuse, everything else works.**
Expected on a real-e5 index whose floors have not been calibrated: the
retriever refuses medical corpora until `retrieval_floors.yaml` carries
`status: calibrated_real`. Run `python -m librarybox.calibrate`. See
`docs/install-common.md`.

**`librarybox-qdrant.service` fails immediately.**
`/usr/local/bin/qdrant` is missing: the packages phase could not install it
because neither a staged tarball nor `QDRANT_VER` was provided. Re-run that
phase with one of them (Phase 6).

**kiwix.service is not enabled / source links 404.**
`library.xml` is missing or empty, which means `/library/zims` had no `.zim`
files when the services phase ran. Add ZIMs and re-run
`--phase services` (Phase 9). On a fixture-only rig this is expected.

**The portal loads but `/api/…` calls 404 behind nginx.**
Check that the `location /api/` block proxies to `http://127.0.0.1:8000/api/`
with the prefix preserved.

---

## 8. Teardown and reflash

A bench rig gets rebuilt often. To reset without reflashing:

```bash
sudo systemctl disable --now librarybox-app librarybox-qdrant kiwix
sudo rm -f /etc/systemd/system/librarybox-app.service \
           /etc/systemd/system/librarybox-qdrant.service \
           /etc/systemd/system/kiwix.service
sudo rm -f /etc/nginx/sites-enabled/librarybox /etc/nginx/conf.d/librarybox-media.conf
sudo systemctl daemon-reload && sudo systemctl restart nginx
sudo rm -rf /opt/librarybox/app /opt/librarybox/qdrant
```

Keep `/library/zims` and the Ollama model store — re-downloading those is the
expensive part.

To reflash: back at Phase 2. The EEPROM boot order (Phase 1) survives a
reflash; you do not need to redo it.

⚠️ Note: the app's SQLite database default is `librarybox_jobs.db` **inside the
app directory** (`REPO_ROOT` in `librarybox/config.py`), so removing
`/opt/librarybox/app` also deletes all accounts and inboxes. Set
`LIBRARYBOX_JOBS_DB` to a path outside `APP_DIR` if you want them to survive a
redeploy.

---

## 9. Version stamp — fill this in on the rig

Record this at the end of every run-through. The uplink measurement harness
needs the model tag (`docs/design/HANDOFF-ADDENDUM-UPLINK.md` §A6), and this is the
natural place it gets captured.

```
FIRST REAL RUN — 2026-08-15   ** ALL NUMBERS BELOW ARE 4 GB NUMBERS **

Board:                Raspberry Pi 5 Model B Rev 1.0, Revision c04170, 4 GB
                      (the docs assume 8 GB — see "4 GB boards" in §2)
Pi OS release:        Debian GNU/Linux 13 (trixie), 2026-06-18-raspios-trixie-arm64-lite
Kernel:               6.18.34+rpt-rpi-2712 (Debian 1:6.18.34-1+rpt1, 2026-06-09)
Root:                 /dev/nvme0n1p2, ext4, 470G (NVMe), /boot/firmware 505M
EEPROM:               BOOT_ORDER=0xf146  (NVMe first; NOT the 0xf416 in the docs)
Swap:                 2.0 GiB /dev/zram0 (COMPRESSED RAM, not disk)
Python on box:        3.13.5
Ollama version:       ____________________   (installed; service not yet configured)
Pinned model tag:     gemma4:e2b — resolves upstream, 7.16 GB / 6.67 GiB
                      >>> DOES NOT FIT THIS BOARD. qwen3:0.6b used instead. <<<
Small model tag:      qwen3:0.6b            (heartbeat tier, NEVER medical)
Qdrant version:       1.19.0  (qdrant-aarch64-unknown-linux-musl.tar.gz, 30.0 MB)
Embedder:             intfloat/multilingual-e5-small   (librarybox PINNED_EMBED_MODEL)
Index: chunks/articles/tags: ____________
Repo commit hash:     N/A — not a git checkout; copied by rsync 2026-08-15

MEMORY / DISK LEDGER (delta from idle baseline)
  idle, Lite, no services      251 Mi used   3.7 Gi avail    3.9 G disk
  + apt packages (18 pkgs)     379 Mi used   3.6 Gi avail    4.0 G disk   (26.8 s)
  + qdrant 1.19.0 + ollama     339 Mi used   3.6 Gi avail    6.0 G disk
  + model pull                 ____          ____            ____
  + e5 / torch                 ____          ____            ____
  + index build (peak)         ____          ____            ____
```

---

## 10. Every ⚠️ UNVERIFIED claim in this manual

The three blocking gaps this manual originally documented — no Qdrant install,
an app service that could not answer, and no `library.xml` — have been fixed in
the repo and are covered by tests, including one that boots the unit's literal
`ExecStart` target and asks a real question. What is left needs hardware or a
network, not code.

| # | Claim | What would settle it |
|---|---|---|
| 1 | `gemma4:e2b` on-disk size (~7.2 GB) | `ollama list` on a box that has it |
| 2 | The tag `gemma4:e2b` still resolves upstream | check `ollama.com/library`; tags drift |
| 3 | Real ZIM corpus sizes and index build time | a real corpus in hand; no numbers exist in the repo |
| 4 | Qdrant release URL shape and target triple | the releases page, or use the staged-tarball path which needs no URL |
| 5 | `kiwix-manage … add` exact invocation for your version | `kiwix-manage --help` on the box; the installer degrades to a warning if it fails |
| 6 | `serve:app` under systemd on a Pi (verified only as a local uvicorn process) | the first real run-through |
| 7 | Whether the media phase's folders/READMEs appear correctly | requires running the installer |
| 8 | End-to-end Kiwix tap-through from a source link | requires real ZIMs + `library.xml` |
| 9 | Total wall-clock for a first run-through | requires a first run-through |
| 10 | Whether `sentence-transformers`/torch installs cleanly on Pi OS Trixie arm64, and its disk/time cost | run the install on the Pi; needed only if you serve an `e5` index |
| 11 | That the app unit settles rather than crash-loops while Qdrant starts | watch `systemctl status librarybox-app` through a cold boot |

None of these will stop a run-through the way the original three did; each one
is a number to record or a behavior to watch. A manual with marked gaps is
usable; a manual with one invented path costs a reflash and an hour, and you
would not know which line lied to you.

See [`docs/pi-trip-checklist.md`](docs/pi-trip-checklist.md) for the wider list
of things that can only be settled with the hardware powered on — including two
questions about the media topology that this manual does not cover.
