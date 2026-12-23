# Library Box — x86 (used laptops / micro PCs)

See `docs/design/HANDOFF-ADDENDUM-X86.md` for invariants B1–B4 and the hardware shortlist.
See `install-common.md` for Ollama / Qdrant / portal.

## OS

Debian 13 (Trixie) netinst, amd64. Laptops have a console — first-boot is
ordinary. In UEFI: restore-on-AC if present; disable Secure Boot if it
blocks the install.

**AVX2 is required on a machine that runs the model** (`--role single-box` or
`inference`). Pre-Haswell / Atom-class fails preflight there (not a warning).
`--role serving` does not check for it, though no older machine has been tested.

## Serving roles (`SERVING_ROLE` or `policies.yaml serving.role`)

| Role | Users |
|---|---|
| `ap` | Wi-Fi from this machine (radio must support AP; prefer a USB MT7612U) |
| `wired-ap` | External AP in **bridge / dumb-AP** mode, DHCP **off**. This box is DHCP/DNS. A competing DHCP server on the segment is a hard fail. |
| `kiosk` | Full-screen browser at `http://localhost`. No client devices required. |

A missing AP radio is not a rejection — use `wired-ap` or `kiosk` (B2a).

Known-good cheap radio: GL.iNet travel router or any OpenWrt AP in **bridge
mode, its own DHCP disabled**, LAN-bridged to this machine's ethernet.

**AP security:** `ap` (onboard_ap) defaults to WPA2-PSK — see
`install-common.md#ap-security` for the join-password location and the
`AP_SECURITY=open` no-login exception. `wired-ap` (external_router) puts the
radio on the GL.iNet/OpenWrt router, so **you must set WPA2-PSK on the
router itself** — this installer cannot reach into it.

## Laptop as a UPS, not a bank (B3)

- `HandleLidSwitch=ignore` in `logind.conf`
- Charge threshold 60–80% where sysfs exposes it (ThinkPad, many Dells)
- `powersave`/`schedutil` + `powertop --auto-tune` oneshot
- Shutdown below ~15% on AC-loss

Do **not** enter the laptop battery Wh as profiler autonomy.

## Kiosk

A systemd user (or system) unit that runs Chromium/Firefox
`--kiosk http://127.0.0.1/` with `Restart=always`. Accept test: kill the
browser, it comes back, a query completes on the local screen.

## Installer

```
sudo SERVING_ROLE=wired-ap ./librarybox-install.sh --role serving
```

`PLATFORM=x86` is auto-detected from `uname -m`. EEPROM / `config.txt` /
`vcgencmd` steps are skipped.

## Power constants

Run `python -m librarybox.measure` on **this** machine and write a
`power_constants.yaml` with `platform: x86`. The profiler refuses a Pi
constants file on an x86 deployment (B4).
