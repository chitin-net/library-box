# Library Box — Raspberry Pi 5

See `install-common.md` for Ollama / Qdrant / portal. This page is Pi-only.

**Doing a bench install from scratch?** Use
[`../INSTALL-PI-TEST.md`](../INSTALL-PI-TEST.md) — a full phase-by-phase test
manual with verification checkpoints, the hard-won Trixie pitfalls inline, and
an explicit list of the gaps that will stop a first run-through (Qdrant binary,
the app service's missing worker, `library.xml`). This page stays the terse
reference.

## First boot (Trixie)

Do **not** rely on cloud-init or `firstrun.sh`. On the boot partition:

- empty file `ssh` (still enable SSH once at a console — the trigger is a no-op on Trixie Lite)
- `userconf.txt` with `username:hash`
- append `cloud-init=disabled` to `cmdline.txt`

EEPROM boot order is set **on the Pi** (`rpi-eeprom-config`), not on the SSD.
Boot from NVMe/USB-SSD, not microSD.

Active cooling is required for sustained inference.

## Models

Measured on a Pi 5 8GB (`pi5-local-ai-server.md`): `gemma4:e2b` at
`num_ctx=1024` is 6.53 tok/s — the measurement behind the `tier-8g`
`model_tag` in `policies.yaml`. `gemma4:e4b` refused to load on that same
board (~9.9 GB resident); that failure is why `tier-16g`'s `model_tag` is
left `null` in `policies.yaml` rather than pinned to e4b — a `tier-16g`
board must be measured on its own before a model is pinned there, not
inherit a number that was only ever proven to fail at `tier-8g`. Run
`python -m librarybox.preflight.memtier --record` on this board to detect
and record its tier (I14, see `install-common.md#memory-tiers-i14`); do not
read a RAM number off this page instead.

## Installer

```
sudo ./librarybox-install.sh --role single-box
# or SERVING_ROLE=ap|wired-ap
```

The script sets `PLATFORM=pi5` when `/proc/device-tree/model` says Raspberry Pi.

`SERVING_ROLE=ap` (onboard AP) defaults to WPA2-PSK — see
`install-common.md#ap-security`. `SERVING_ROLE=wired-ap` hands the radio to
an external router, which you must set to WPA2-PSK yourself.


## `MemoryMax=` does nothing on stock Raspberry Pi OS

Verified on the 8 GB board, 2026-08-21: Pi OS ships `cgroup_disable=memory` on
the kernel command line, so the cgroup v2 **memory controller is absent**:

```
$ cat /proc/cmdline | tr ' ' '\n' | grep cgroup
cgroup_disable=memory
$ cat /sys/fs/cgroup/cgroup.controllers
cpuset cpu io pids
```

`systemd-run --property=MemoryMax=…` and `MemoryMax=` in a unit are **accepted
and then silently ignored** — there is no `memory.max` anywhere in the tree, not
even at the root. Consequences worth knowing before you rely on any of it:

- systemd cannot cap a runaway process's memory on this platform.
- The I14 tier detector reads a cgroup limit when one exists (which is what
  makes container deployment correct), but on a Pi there is nothing to read, so
  that path is untested here and the tier always reflects the whole board.
- Testing a constrained tier by imposing a ceiling does not work as shipped;
  the `tier-4g` regression needs the 4 GB board (see `docs/design/HANDOFF.md` §0a), not a
  ceiling on a bigger one.

To enable it (costs a little RAM for page accounting, and needs a reboot), add
to `/boot/firmware/cmdline.txt` — one line, space-separated, and **remove the
`cgroup_disable=memory` token**:

```
cgroup_enable=memory cgroup_memory=1
```

Then `cat /sys/fs/cgroup/cgroup.controllers` should list `memory`.
