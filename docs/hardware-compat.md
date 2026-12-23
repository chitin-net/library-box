# Hardware compatibility — Library Box

Parts that have been run on real hardware, with the verdict each earned.
Capacity is referred to by **tier** (I14); see `docs/design/HANDOFF.md` §0a for rigs.

## NVMe SSDs

| Model | Controller | Firmware | Verdict | Notes |
|---|---|---|---|---|
| **EDILOCA EN680E 512 GB** | MAXIO **MAP1202**, DRAM-less (`1e4b:1202`) | `GTe03120` | 🔴 **DISQUALIFIED — no known workaround** | Killed two Pi 5 boards with `EIO` → ext4 journal abort. **Five failures; APST disabling does NOT fix it** (see correction below). Full case: `STORAGE-FAULT-INVESTIGATION.md` |

### EDILOCA EN680E — detail

**Failure signature.** Hard block-layer I/O errors after the drive has idled;
everything resident in RAM keeps working while any fresh disk read returns
`Input/output error`. Recovers on power-cycle, which is why it presents as
intermittent. Occurred 2026-08-15 (Pi 5 4 GB) and 2026-08-21 (Pi 5 8 GB) —
different boards, different ribbon cables, same drive.

**Mechanism (measured 2026-08-22).** APST enabled; the drive enters PS3 after
100 ms idle and **PS4 after 2 s idle**. PS4 has a **45 ms exit latency** and
saves 0.02 W over PS3. Linux's default ceiling is 100 ms, so PS4 is permitted
by default and the drive uses it.

**Firmware quality flags** — both independent of the failure, both bad:
- Linux applies a quirk on probe: `nvme nvme0: Ignoring bogus Namespace Identifiers`.
- SMART reports `power_on_hours: 0` after 16 power cycles and 6.5 GB read —
  a mandatory field the firmware simply does not maintain.

🔴 **CORRECTION 2026-08-22 — the APST workaround does not work.** An earlier
revision of this file recommended `nvme_core.default_ps_max_latency_us=20000`
(or `=0`) as the required setting. **Both were tested and both failed:**

| Setting | Effect verified in the drive's own APST table | Time to failure |
|---|---|---|
| `=20000` | PS4 transition removed, PS3 retained | ~17 min, then ~10 min |
| `=0` | **all** non-operational states forbidden | **38 s** |

Do not carry the earlier recommendation anywhere. There is **no known
mitigation** for this drive on this platform at present; investigation
continues down the PCIe power-management path (`pcie_aspm=off`,
`pcie_port_pm=off`).

**Failure signature at the kernel level** (captured via netconsole, since
on-box logging cannot survive the event):

```
nvme nvme0: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0x10
nvme 0001:01:00.0: enabling device (0000 -> 0002)     ← COMMAND register was 0x0000: the endpoint reset itself
nvme nvme0: Disabling device after reset failure: -19
```

Config space still answers (`PCI_STATUS=0x10`, no error bits) and there are **no
AER errors, no link-down, no retrain** — so the PCIe link does not drop; the
endpoint resets and does not come back.

**Why disqualified even if the workaround holds.** The Library Box is an
unattended appliance at a remote site. A drive whose idle power states can hard
-kill the root filesystem, held back only by a kernel parameter that a reflash
would silently drop, is the wrong part for that role. Prefer a drive with no
Pi 5 APST history and, ideally, DRAM rather than a host memory buffer.

**Recommended follow-up (not yet implemented):** a preflight check that asserts
`nvme_core.default_ps_max_latency_us` is present on this drive model and refuses
or warns if absent — the same discipline as I14, where required settings are
measured rather than assumed.

## Cases

| Model | Verdict | Notes |
|---|---|---|
| Argon NEO 5 M.2 NVMe | ⚪ not implicated | Contains its own M.2 carrier board in the PCIe path (a suspect until §14). Does **not** route Pi power through the case board, so PSU and case are independent variables. Thermals cleared: drive ran 39–40 °C with zero thermal-management transitions. |

## Power supplies

| Model | Verdict | Notes |
|---|---|---|
| Official Raspberry Pi 27 W USB-C PD | ⚪ not implicated | In use for both failures; both occurred at **idle**, when draw is lowest, which is the opposite of a supply-sag profile. |
