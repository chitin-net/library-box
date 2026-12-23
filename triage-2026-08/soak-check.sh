#!/bin/bash
# Library Box APST soak check — run from the driving machine, any time.
#
#   ./soak-check.sh            # evaluate and print PASS/FAIL/RUNNING
#   ./soak-check.sh --bank     # also append a timestamped snapshot to soak-log.txt
#
# Soak started 2026-08-22 ~02:24 BST with nvme_core.default_ps_max_latency_us=20000
# (PS4 forbidden, PS3 allowed). Pass bar: 7 consecutive clean days — see
# STORAGE-FAULT-INVESTIGATION.md §12.3.
#
# A "fresh exec from disk" is itself part of the test: ssh running a command is
# the first thing that fails when the drive wedges, so a connection failure here
# is a RESULT, not a tooling problem.

set -uo pipefail
HOST="${1:-librarybox83}"
[ "${HOST}" = "--bank" ] && HOST=librarybox83
SOAK_START="2026-08-22T02:24:00+01:00"

echo "=== Library Box APST soak check — $(date -Is) ==="
echo "target: ${HOST}   started: ${SOAK_START}   ceiling: 20000 (PS4 forbidden)"
echo

if ! ping -c 2 -W 2000 192.0.2.83 >/dev/null 2>&1; then
  echo "RESULT: ❌ BOX UNREACHABLE (no ping) — treat as a possible recurrence."
  echo "        Do NOT power-cycle. Photograph the console first, then read"
  echo "        journalctl -b -1 -k (persistent journald IS enabled now)."
  exit 2
fi

OUT=$(ssh -o ConnectTimeout=10 -o BatchMode=yes "${HOST}" 'bash -s' <<'EOF' 2>&1
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
echo "UPTIME=$(cut -d' ' -f1 /proc/uptime)"
echo "APST_CEILING=$(cat /sys/module/nvme_core/parameters/default_ps_max_latency_us 2>&1)"
echo "EXT4_ERRORS=$(cat /sys/fs/ext4/nvme0n1p2/errors_count 2>&1)"
echo "HEARTBEAT_LINES=$(wc -l < /var/log/soak-heartbeat.log 2>/dev/null || echo 0)"
echo "HEARTBEAT_LAST=$(tail -1 /var/log/soak-heartbeat.log 2>/dev/null)"
echo "HEARTBEAT_FIRST=$(head -1 /var/log/soak-heartbeat.log 2>/dev/null)"
echo "--- kernel faults (should be empty) ---"
dmesg 2>/dev/null | grep -iE 'I/O error|reset controller|timeout, abort|nvme.*timeout|EXT4-fs error|AER:.*error' | tail -10
echo "--- boots recorded ---"
journalctl --list-boots 2>/dev/null | tail -3
EOF
)
RC=$?

if [ $RC -ne 0 ] || ! grep -q 'UPTIME=' <<<"$OUT"; then
  echo "$OUT"
  echo
  echo "RESULT: ❌ SHELL FAILED WHILE THE BOX PINGS — this is the signature."
  echo "        'Input/output error' or a no-banner reset means the drive wedged."
  echo "        STOP. Photograph the console BEFORE touching power."
  exit 2
fi

echo "$OUT"
echo

FAULTS=$(grep -icE 'I/O error|reset controller|EXT4-fs error|nvme.*timeout' <<<"$OUT" || true)
# portable parsing: macOS BSD grep has no -P/\K
CEIL=$(sed -n 's/^APST_CEILING=//p' <<<"$OUT" | tr -d '[:space:]')
EXT4=$(sed -n 's/^EXT4_ERRORS=//p' <<<"$OUT" | tr -d '[:space:]')
UP=$(sed -n 's/^UPTIME=//p' <<<"$OUT" | cut -d. -f1)
DAYS=$(awk -v s="${UP:-0}" 'BEGIN{printf "%.2f", s/86400}')

echo "--- verdict ---"
echo "uptime: ${DAYS} days   apst ceiling: ${CEIL}   ext4 errors_count: ${EXT4}   fault lines: ${FAULTS}"

if [ "${CEIL}" != "20000" ]; then
  echo "RESULT: ⚠️  APST ceiling is not 20000 — the mitigation is NOT in effect."
  echo "        A clean run under these conditions proves nothing."
  exit 1
fi
if [ "${FAULTS}" != "0" ] || [ "${EXT4}" != "0" ]; then
  echo "RESULT: ❌ FAIL — faults present. Record them, then move to the next"
  echo "        discriminator (=0 → pcie_aspm=off → Gen 1 → drive swap)."
  exit 1
fi
if awk -v d="${DAYS}" 'BEGIN{exit !(d>=7)}'; then
  echo "RESULT: ✅ PASS — 7+ clean days with PS4 forbidden."
  echo "        Claim earned: 'APST-class fault, mitigated by forbidding PS4.'"
  echo "        NOT earned: that the drive is fit for fleet use — see §12.4."
else
  echo "RESULT: 🕓 RUNNING — clean so far, ${DAYS} of 7 days."
  echo "        Note: an uptime reset means a reboot happened; the 7 days must"
  echo "        be continuous, so restart the count if the box was rebooted."
fi

if [ "${2:-}" = "--bank" ] || [ "${1:-}" = "--bank" ]; then
  { echo "########## $(date -Is) ##########"; echo "$OUT"; } >> "$(dirname "$0")/soak-log.txt"
  echo "(snapshot appended to soak-log.txt)"
fi
