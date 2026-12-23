#!/usr/bin/env bash
#
# librarybox-install.sh — portable, phase-aware provisioner for the Library Box
# serving/inference tiers. Detects Pi vs generic Linux and provisions the role
# you select. Network-facing phases are gated behind explicit confirmation.
#
# ROLES:
#   single-box  serving + local inference (Ollama on localhost)   [Pi 5 8GB etc.]
#   serving     everything EXCEPT inference; calls a remote endpoint
#   inference   ONLY the OpenAI-compatible generation endpoint
#
# USAGE:
#   sudo ./librarybox-install.sh --role single-box
#   sudo ./librarybox-install.sh --role serving --phase network
#   sudo ./librarybox-install.sh --role inference --yes        # non-interactive
#
# Phases run in order unless you name one with --phase.
# This script is idempotent where practical and never proceeds through a
# network hijack or a payload wipe without confirmation.
#
set -euo pipefail

# ---------------------------------------------------------------------------
# CONFIG — review before running. These are the site-specific knobs.
# ---------------------------------------------------------------------------
ROLE=""                                   # single-box | serving | inference
PHASE="all"                               # all | preflight | packages | payload
                                          #     | inference | network | web
                                          #     | media | services | verify
ASSUME_YES=0

# Access-point topology (serving / single-box)
#   onboard_ap      this node IS the AP (hostapd on a wlan interface)
#   external_router a separate router/AP provides the radio; this node serves
#                   over Ethernet. Put the router in AP/bridge mode with its OWN
#                   DHCP DISABLED so this node's dnsmasq is authoritative (that
#                   is what makes the captive portal work). No hostapd here.
#                   NOTE: this script cannot configure the router's radio — in
#                   external_router mode YOU must set the router itself to
#                   WPA2-PSK, or the app's username/password self-enrollment
#                   crosses the air in cleartext (see AP_SECURITY below).
AP_MODE="${AP_MODE:-onboard_ap}"          # onboard_ap | external_router
# Addendum B1 serving role. ap ≈ onboard_ap; wired-ap ≈ external_router; kiosk = localhost.
SERVING_ROLE="${SERVING_ROLE:-}"          # ap | wired-ap | kiosk  (optional override)

AP_IFACE="${AP_IFACE:-}"                  # onboard_ap: wlan iface (e.g. wlan1,
                                          #   USB adapter). Auto-picked if empty.
WIRED_IFACE="${WIRED_IFACE:-eth0}"        # external_router: NIC facing the router
AP_SSID="${AP_SSID:-LibraryBox}"          # onboard_ap only (router owns its SSID)
AP_CHANNEL="${AP_CHANNEL:-6}"             # onboard_ap only
AP_ADDR="${AP_ADDR:-10.10.0.1}"           # this node's address on the serve segment
AP_DHCP_RANGE="${AP_DHCP_RANGE:-10.10.0.10,10.10.0.200,255.255.255.0,12h}"
# onboard_ap radio security. Default WPA2-PSK: the app uses username/password
# self-enrollment, so an open AP would put login credentials on the air in
# cleartext (invariant I8, inbox privacy). AP_SECURITY=open is only for
# no-login, read-only kiosk/info-hotspot deployments and requires interactive
# confirmation at network-phase time. Leave AP_PASSPHRASE empty to have the
# network phase auto-generate one and print where it was saved.
AP_SECURITY="${AP_SECURITY:-wpa2}"        # wpa2 | open
AP_PASSPHRASE="${AP_PASSPHRASE:-}"        # wpa2: 8-63 chars; auto-generated if empty

# Payload locations (built elsewhere, staged here before install)
# Operator-supplied media library (M1-M5). Ships DISABLED with EMPTY folders:
# the box never downloads, fetches, or bundles content (M2) and never
# re-encodes it (M3). Media is strictly subordinate to answering (M1) - it gets
# a lower tc priority class than portal and dispatcher traffic.
# Serving embedder. MUST match the embedder the Qdrant collection was built
# with (I5) — `e5` for a real index, `hash` only for a fixture/dry-run box.
LIBRARYBOX_EMBEDDER="${LIBRARYBOX_EMBEDDER:-e5}"
# Jobs/identity SQLite lives outside APP_DIR so redeploying the app payload
# does not delete every account and inbox.
JOBS_DB="${JOBS_DB:-/var/lib/librarybox/librarybox_jobs.db}"

MEDIA_PATH="${MEDIA_PATH:-/srv/media}"
MEDIA_RATE="${MEDIA_RATE:-1500k}"          # per-connection limit_rate on video
# The video cap has ONE source of truth: media.max_concurrent_video in
# policies.yaml (it is profile-derived, and the profile is chosen at install
# time). nginx gets that number plus headroom, because the two limits do
# different jobs:
#   app tier  = ADMISSION CONTROL. The portal asks "can I start?" before it
#               renders a player, so a refusal is a human sentence with a
#               download offer, delivered as HTML to a top-level navigation.
#   nginx     = RADIO BACKSTOP. A real 503, no status rewrite. It should only
#               ever fire for something that bypassed admission control.
# With headroom, a viewer legitimately granted a slot is never 503'd by a race,
# and the app-tier slot bookkeeping stays load-bearing instead of vestigial.
MEDIA_CAP_HEADROOM="${MEDIA_CAP_HEADROOM:-2}"
MEDIA_MAX_VIDEO="${MEDIA_MAX_VIDEO:-}"     # leave empty: derived from policies.yaml
# Video extensions nginx must cap. Templated from librarybox.media.VIDEO_EXTS
# at install time; this literal is only the fallback and a test asserts the two
# agree, because two lists that match today are the next silent divergence.
MEDIA_VIDEO_EXTS_FALLBACK="avi|m4v|mkv|mov|mp4|webm|wmv"

STAGE_DIR="${STAGE_DIR:-/opt/librarybox/stage}"   # where you copied artifacts
ZIM_DIR="${ZIM_DIR:-/library/zims}"
QDRANT_DIR="${QDRANT_DIR:-/opt/librarybox/qdrant}"
APP_DIR="${APP_DIR:-/opt/librarybox/app}"

# Inference (single-box / inference)
# Measured on a Pi 5 8GB (pi5-local-ai-server.md): gemma4:e2b fits at num_ctx=1024.
# gemma4:e4b is the 16GB pin (refused on 8GB, ~9.9GB resident). Always constrain ctx.
OLLAMA_MODEL="${OLLAMA_MODEL:-}"
INFERENCE_ENDPOINT="${INFERENCE_ENDPOINT:-http://localhost:11434/v1}"  # serving overrides this

# ---------------------------------------------------------------------------
# plumbing
# ---------------------------------------------------------------------------
c_red=$'\e[31m'; c_grn=$'\e[32m'; c_yel=$'\e[33m'; c_dim=$'\e[2m'; c_rst=$'\e[0m'
log()  { printf '%s[*]%s %s\n'  "$c_grn" "$c_rst" "$*"; }
warn() { printf '%s[!]%s %s\n'  "$c_yel" "$c_rst" "$*"; }
die()  { printf '%s[x]%s %s\n'  "$c_red" "$c_rst" "$*" >&2; exit 1; }
step() { printf '\n%s=== %s ===%s\n' "$c_dim" "$*" "$c_rst"; }

confirm() {
  local prompt="$1"
  [[ "$ASSUME_YES" == "1" ]] && { log "auto-yes: $prompt"; return 0; }
  local ans; read -r -p "$(printf '%s%s%s [y/N] ' "$c_yel" "$prompt" "$c_rst")" ans
  [[ "$ans" =~ ^[Yy]$ ]]
}

require_root() { [[ "$(id -u)" -eq 0 ]] || die "run with sudo/root."; }

ARCH="$(uname -m)"                        # aarch64 | x86_64
is_pi() { [[ -f /proc/device-tree/model ]] && grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null; }
# B1: one script, arch-detected. pi5 | x86
PLATFORM="${PLATFORM:-}"
detect_platform() {
  if [[ -n "$PLATFORM" ]]; then return; fi
  if is_pi; then PLATFORM=pi5
  elif [[ "$ARCH" == "x86_64" ]]; then PLATFORM=x86
  else PLATFORM="$ARCH"
  fi
}
has_avx2() { grep -qw avx2 /proc/cpuinfo 2>/dev/null; }

os_id=""; os_codename=""
load_os() { . /etc/os-release; os_id="${ID:-}"; os_codename="${VERSION_CODENAME:-}"; }

# Which interface is our SSH session riding on? We must NEVER convert it to an AP.
ssh_iface() {
  [[ -n "${SSH_CONNECTION:-}" ]] || return 0
  local cip; cip="$(awk '{print $1}' <<<"$SSH_CONNECTION")"
  ip -o route get "$cip" 2>/dev/null | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n1
}

# Generate a random 16-char lowercase-alnum WPA2 passphrase (16 chars is
# comfortably inside hostapd's 8-63 range and easy to read off a screen).
# Called lazily from phase_network — never at preflight — so we don't burn
# entropy or write files for a phase that may never run.
gen_ap_passphrase() {
  local pp=""
  if [[ -r /dev/urandom ]]; then
    pp="$(tr -dc 'a-z0-9' </dev/urandom 2>/dev/null | head -c 16 || true)"
  fi
  if [[ "${#pp}" -lt 16 && -n "${RANDOM:-}" ]]; then
    # Fallback if /dev/urandom is unavailable: bash $RANDOM, base36-ish.
    pp=""
    local i
    for ((i = 0; i < 16; i++)); do
      pp+="$(printf '%x' $((RANDOM % 16)))"
    done
  fi
  [[ "${#pp}" -ge 8 ]] || die "could not generate an AP_PASSPHRASE (no /dev/urandom, no \$RANDOM). Set AP_PASSPHRASE= explicitly."
  echo "$pp"
}

# Pick an AP interface: prefer a USB wlan that is NOT the SSH interface.
pick_ap_iface() {
  local sshi; sshi="$(ssh_iface || true)"
  local cand=""
  for i in $(ls /sys/class/net | grep -E '^wl' || true); do
    [[ "$i" == "$sshi" ]] && continue
    cand="$i"; break
  done
  echo "$cand"
}

# ---------------------------------------------------------------------------
# arg parsing
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --role)  ROLE="${2:-}"; shift 2 ;;
    --phase) PHASE="${2:-}"; shift 2 ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) die "unknown arg: $1" ;;
  esac
done
[[ "$ROLE" =~ ^(single-box|serving|inference)$ ]] || die "must pass --role single-box|serving|inference"
if [[ -n "$SERVING_ROLE" ]]; then
  [[ "$SERVING_ROLE" =~ ^(ap|wired-ap|kiosk)$ ]] || die "SERVING_ROLE must be ap|wired-ap|kiosk"
  case "$SERVING_ROLE" in
    ap) AP_MODE=onboard_ap ;;
    wired-ap) AP_MODE=external_router ;;
    kiosk) AP_MODE=external_router ;;  # no hostapd unless kiosk_also_ap (not auto)
  esac
fi
[[ "$AP_MODE" =~ ^(onboard_ap|external_router)$ ]] || die "AP_MODE must be onboard_ap|external_router"
[[ "$AP_SECURITY" =~ ^(wpa2|open)$ ]] || die "AP_SECURITY must be wpa2|open"
if [[ -n "$AP_PASSPHRASE" ]]; then
  pplen="${#AP_PASSPHRASE}"
  (( pplen >= 8 && pplen <= 63 )) || die "AP_PASSPHRASE must be 8-63 chars (hostapd WPA2-PSK requirement); got $pplen."
fi

run_phase() { [[ "$PHASE" == "all" || "$PHASE" == "$1" ]]; }
role_has_serving()   { [[ "$ROLE" == "single-box" || "$ROLE" == "serving" ]]; }
role_has_inference() { [[ "$ROLE" == "single-box" || "$ROLE" == "inference" ]]; }

# The interface the serve segment lives on: the AP's wlan (onboard) or the NIC
# facing the router (external). dnsmasq + the static serve IP bind here; hostapd
# runs only in onboard_ap mode.
serve_iface() {
  if [[ "$AP_MODE" == "external_router" ]]; then echo "$WIRED_IFACE"; else echo "$AP_IFACE"; fi
}

# ===========================================================================
# PHASE 0 — preflight (always runs; read-only, no changes)
# ===========================================================================
phase_preflight() {
  step "preflight"
  require_root
  load_os
  detect_platform
  log "arch=$ARCH  platform=$PLATFORM  os=${os_id} ${os_codename}  pi=$(is_pi && echo yes || echo no)  role=$ROLE  serving=${SERVING_ROLE:-$AP_MODE}"
  if [[ "$PLATFORM" == "x86" ]] && role_has_inference; then
    has_avx2 || die "x86 preflight: CPU has no AVX2 (B1). Pre-Haswell / Atom-class is not a target."
    log "AVX2: yes"
  fi
  [[ "$os_id" =~ ^(debian|ubuntu|raspbian)$ ]] || warn "untested OS '$os_id' — Debian/Ubuntu family expected."

  if role_has_serving; then
    local sshi; sshi="$(ssh_iface || true)"
    [[ -n "$sshi" ]] && warn "SSH session is on interface '$sshi' — it is protected from takeover."
    log "AP_MODE=$AP_MODE  AP_SECURITY=$AP_SECURITY"
    if [[ "$AP_MODE" == "onboard_ap" ]]; then
      [[ -z "$AP_IFACE" ]] && AP_IFACE="$(pick_ap_iface || true)"
      if [[ -z "$AP_IFACE" ]]; then
        warn "no AP-capable wlan interface auto-detected. Set AP_IFACE=... explicitly,"
        warn "  or use AP_MODE=external_router with a router providing the radio."
      else
        log "AP interface: $AP_IFACE (SSID '$AP_SSID', channel $AP_CHANNEL, addr $AP_ADDR)"
        [[ "$AP_SECURITY" == "open" ]] && warn "AP_SECURITY=open — login credentials will cross the air in cleartext (I8). Only for no-login kiosk deployments."
      fi
    else  # external_router
      log "serve interface: $WIRED_IFACE (router provides the radio; this node serves over Ethernet)"
      warn "external_router: this script cannot enforce it — set the ROUTER itself to WPA2-PSK,"
      warn "  or login credentials will cross the air in cleartext (I8)."
      ip link show "$WIRED_IFACE" >/dev/null 2>&1 || warn "wired iface '$WIRED_IFACE' not found — set WIRED_IFACE=..."
      warn "external_router: put the router in AP/bridge mode with its OWN DHCP DISABLED,"
      warn "  and LAN-bridge it to '$WIRED_IFACE', or this node's captive portal won't own DNS/DHCP."
    fi
    # Whichever interface we're about to take over must not be the SSH uplink.
    local si; si="$(serve_iface)"
    if [[ -n "$sshi" && -n "$si" && "$si" == "$sshi" ]]; then
      die "refusing to reconfigure the SSH interface '$sshi' ($AP_MODE) — you would lose this session."
    fi
    [[ -d "$STAGE_DIR" ]] || warn "stage dir $STAGE_DIR missing — payload phase will have nothing to install."
  fi

  # I14: preflight REPORTS memory; it does not choose anything from it. The
  # tier is resolved against policies.yaml and recorded in the payload phase,
  # once the app venv exists — and every capacity-dependent decision after that
  # reads the recorded tier. There is deliberately no RAM arithmetic here: a
  # threshold in this script is exactly the assumption I14 removes.
  if role_has_inference; then
    local mem_kb; mem_kb="$(awk '/MemTotal/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"
    log "MemTotal: ${mem_kb} kB (raw). Tier is assigned in the payload phase."
    if [[ -n "$OLLAMA_MODEL" ]]; then
      log "OLLAMA_MODEL override present: '$OLLAMA_MODEL' (skips the tier's pin)"
    fi
  fi
  log "preflight OK — no changes made yet."
}

# --- I14: memory tier ------------------------------------------------------
# Detect usable memory, resolve it against hardware.memory_tiers in
# policies.yaml, write the deployment profile, and export the tier's posture so
# the rest of this script configures the box from the same source the service
# reads at start. No RAM thresholds live in this file.
MEM_TIER=""
MEM_MODEL_TAG=""
MEM_NUM_CTX=""
MEM_KEEP_ALIVE=""
MEM_MAX_LOADED_MODELS=""
MEM_LOCAL_INFERENCE="0"

record_memory_tier() {
  local py="$APP_DIR/.venv/bin/python"
  [[ -x "$py" ]] || py="python3"
  local out
  if ! out="$(cd "$APP_DIR" && "$py" -m librarybox.preflight.record --shell 2>&1)"; then
    die "I14: memory tier detection failed.
   $out
   The box cannot be configured without knowing its usable memory — every
   capacity decision would fall back to a guess."
  fi
  eval "$out"
  log "I14 memory tier: $MEM_TIER  (profile: $MEM_PROFILE_PATH)"
  log "I14   model_tag=${MEM_MODEL_TAG:-<unset for this tier>} num_ctx=$MEM_NUM_CTX keep_alive=$MEM_KEEP_ALIVE max_loaded=$MEM_MAX_LOADED_MODELS"
  log "I14   embedder_resident=$MEM_EMBEDDER_RESIDENT qdrant_on_disk=$MEM_QDRANT_ON_DISK quantization=$MEM_QDRANT_QUANTIZATION"
}

# --- embedder preflight ---------------------------------------------------
# Import the configured embedder in the app venv and fail HERE, not at boot.
PORTAL_ONLY="${PORTAL_ONLY:-0}"

preflight_embedder() {
  local py="$APP_DIR/.venv/bin/python"
  [[ -x "$py" ]] || { warn "no app venv yet; skipping embedder preflight"; return 0; }
  if (cd "$APP_DIR" && "$py" -c "from librarybox.index.embed import load_embedder; load_embedder('$LIBRARYBOX_EMBEDDER')" >/dev/null 2>&1); then
    log "embedder preflight OK: $LIBRARYBOX_EMBEDDER (portal_only=$PORTAL_ONLY)"
  else
    die "embedder '$LIBRARYBOX_EMBEDDER' cannot be loaded in $APP_DIR/.venv.
   The app service would fail on every start. Fix the dependency or pick
   another posture, then re-run this phase."
  fi
}

# --- Qdrant binary --------------------------------------------------------
# librarybox-qdrant.service hard-codes ExecStart=/usr/local/bin/qdrant, so the
# install is not optional. Two supported paths, in order:
#   1. a tarball you staged yourself at $STAGE_DIR/qdrant-bin/*.tar.gz
#      (works on a box with no internet, and is the reproducible option)
#   2. a PINNED release download — QDRANT_VER must be set explicitly; this
#      never fetches "latest", so an install cannot silently change versions
# If neither is available it fails loudly rather than leaving a unit that
# cannot start.
QDRANT_VER="${QDRANT_VER:-}"                # e.g. 1.12.4 — no default on purpose
QDRANT_SHA256="${QDRANT_SHA256:-}"          # optional, verified when provided
QDRANT_URL_BASE="${QDRANT_URL_BASE:-https://github.com/qdrant/qdrant/releases/download}"

install_qdrant() {
  local qarch="$1" tarball="" tmp
  tmp="$(mktemp -d)"

  # (1) staged tarball
  local staged
  staged="$(ls "$STAGE_DIR"/qdrant-bin/*.tar.gz 2>/dev/null | head -n1 || true)"
  if [[ -n "$staged" ]]; then
    log "installing Qdrant from staged tarball: $staged"
    tarball="$staged"
  elif [[ -n "$QDRANT_VER" ]]; then
    # NOTE: verify this URL shape for the release you pin before trusting it.
    local url="${QDRANT_URL_BASE}/v${QDRANT_VER}/qdrant-${qarch}.tar.gz"
    warn "downloading a pinned Qdrant: $url"
    confirm "Download Qdrant v${QDRANT_VER} for ${qarch}?" || {
      warn "Qdrant download declined — librarybox-qdrant.service will not start."
      rm -rf "$tmp"; return 1
    }
    curl -fsSL "$url" -o "$tmp/qdrant.tar.gz" || {
      warn "download failed. Check that v${QDRANT_VER} publishes a ${qarch} asset,"
      warn "  or stage a tarball at $STAGE_DIR/qdrant-bin/ and re-run this phase."
      rm -rf "$tmp"; return 1
    }
    tarball="$tmp/qdrant.tar.gz"
  else
    warn "Qdrant is NOT installed and librarybox-qdrant.service cannot start."
    warn "Do ONE of these, then re-run:  sudo $0 --role $ROLE --phase packages"
    warn "  a) stage a tarball:  $STAGE_DIR/qdrant-bin/qdrant-${qarch}.tar.gz"
    warn "  b) pin a version:    QDRANT_VER=<x.y.z> sudo $0 --role $ROLE --phase packages"
    rm -rf "$tmp"; return 1
  fi

  if [[ -n "$QDRANT_SHA256" ]]; then
    echo "${QDRANT_SHA256}  ${tarball}" | sha256sum -c - || {
      warn "Qdrant checksum MISMATCH — refusing to install."; rm -rf "$tmp"; return 1
    }
    log "Qdrant checksum verified"
  else
    warn "no QDRANT_SHA256 given — installing without checksum verification."
  fi

  tar -xzf "$tarball" -C "$tmp" || { warn "could not unpack Qdrant"; rm -rf "$tmp"; return 1; }
  local bin
  bin="$(find "$tmp" -maxdepth 2 -type f -name qdrant | head -n1)"
  [[ -n "$bin" ]] || { warn "no 'qdrant' binary inside the tarball"; rm -rf "$tmp"; return 1; }
  install -m 0755 "$bin" /usr/local/bin/qdrant
  rm -rf "$tmp"
  log "installed $(/usr/local/bin/qdrant --version 2>/dev/null || echo /usr/local/bin/qdrant)"
}

# ===========================================================================
# PHASE 1 — packages
# ===========================================================================
phase_packages() {
  step "packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  local pkgs=(curl ca-certificates jq)
  role_has_serving && pkgs+=(hostapd dnsmasq nginx kiwix-tools python3-venv python3-pip)
  log "installing: ${pkgs[*]}"
  apt-get install -y "${pkgs[@]}"

  local qdrant_failed=0
  if role_has_serving; then
    # Qdrant native binary (leaner than Docker on appliance hardware).
    # VERIFIED against the v1.19.0 release listing on 2026-08-15: aarch64 Linux
    # ships **musl only** — there is no aarch64-unknown-linux-gnu asset, and
    # asking for one builds a URL that 404s. x86_64 publishes both; keep gnu.
    case "$ARCH" in
      aarch64) qarch="aarch64-unknown-linux-musl" ;;
      x86_64)  qarch="x86_64-unknown-linux-gnu"   ;;
      *) die "unsupported arch for Qdrant: $ARCH" ;;
    esac
    if ! command -v qdrant >/dev/null 2>&1 && [[ ! -x /usr/local/bin/qdrant ]]; then
      # Do NOT let this abort the phase: under `set -e` a failure here skipped
      # the Ollama install entirely, so an operator who had not staged Qdrant
      # got a half-done phase and no hint that inference was missed too.
      # Record it, finish the phase, then fail loudly at the end.
      install_qdrant "$qarch" || qdrant_failed=1
    else
      log "qdrant already present: $(command -v qdrant || echo /usr/local/bin/qdrant)"
    fi
  fi

  if role_has_inference && ! command -v ollama >/dev/null 2>&1; then
    log "installing Ollama (installer auto-detects arch)"
    curl -fsSL https://ollama.com/install.sh | sh
  fi

  if (( qdrant_failed )); then
    warn "packages phase finished, but Qdrant was NOT installed (see above)."
    warn "Everything else in this phase completed; re-run just this phase once"
    warn "  you have staged a tarball or picked QDRANT_VER."
    return 1
  fi
  log "packages done."
}

# ===========================================================================
# PHASE 2 — payload (serving/single-box): ZIMs, Qdrant collection, app
# ===========================================================================
phase_payload() {
  role_has_serving || { log "role has no payload; skipping."; return 0; }
  step "payload"
  mkdir -p "$ZIM_DIR" "$QDRANT_DIR" "$APP_DIR" "$(dirname "$JOBS_DB")"
  if [[ -d "$STAGE_DIR" ]]; then
    if [[ -d "$STAGE_DIR/zims" ]]; then
      confirm "copy ZIMs from $STAGE_DIR/zims into $ZIM_DIR (may overwrite)?" \
        && cp -av "$STAGE_DIR/zims/." "$ZIM_DIR/"
    fi
    if [[ -d "$STAGE_DIR/qdrant" ]]; then
      confirm "install prebuilt Qdrant collection into $QDRANT_DIR (may overwrite)?" \
        && cp -av "$STAGE_DIR/qdrant/." "$QDRANT_DIR/"
    fi
    [[ -d "$STAGE_DIR/app" ]] && cp -av "$STAGE_DIR/app/." "$APP_DIR/"
  else
    warn "no $STAGE_DIR — build the index on a capable node and stage it here first."
  fi
  # App venv (embedding + FastAPI). App code itself is your existing stack.
  if [[ -f "$APP_DIR/requirements.txt" ]]; then
    python3 -m venv "$APP_DIR/.venv"
    "$APP_DIR/.venv/bin/pip" install --upgrade pip
    "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
    # Serving an e5-built collection needs the real embedder at QUERY time, and
    # sentence-transformers is deliberately absent from requirements.txt (it
    # pulls torch, which requirements.txt calls out as too heavy for a lean
    # node). Without it, LIBRARYBOX_EMBEDDER=e5 cannot start.
    if [[ "$LIBRARYBOX_EMBEDDER" == "e5" ]]; then
      warn "LIBRARYBOX_EMBEDDER=e5 needs sentence-transformers (pulls torch:"
      warn "  large download, long build on a Pi)."
      if confirm "Install sentence-transformers into the app venv now?"; then
        "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements-index.txt" \
          || die "sentence-transformers install FAILED. Re-run this phase, or re-run with LIBRARYBOX_EMBEDDER=hash to take the portal-only path."
      else
        # Declining is a DECISION to resolve here, not a step to skip: pinning
        # e5 anyway would leave a unit that boots straight into failure.
        warn "Without it this node CANNOT answer medical, WASH, dosing or other"
        warn "  ground-or-refuse questions. Rebuilding the index with 'hash' is"
        warn "  NOT a workaround — the retrieval floors were calibrated in the"
        warn "  e5 embedding space and stop meaning anything on a hash index."
        if confirm "Configure this box as an explicitly PORTAL-ONLY node instead?"; then
          LIBRARYBOX_EMBEDDER="hash"
          PORTAL_ONLY=1
          warn "portal-only: archives, media and general questions only."
        else
          die "e5 was declined and portal-only was declined — nothing to install. Re-run this phase and accept one of them."
        fi
      fi
    fi
    # Prove the chosen posture can actually load BEFORE writing a unit that
    # depends on it: install time is a better place to find this than boot.
    preflight_embedder
    record_memory_tier
  fi
  log "payload done."
}

# ===========================================================================
# PHASE 3 — inference (single-box/inference): Ollama on the LAN
# ===========================================================================
phase_inference() {
  role_has_inference || { log "role has no inference; skipping."; return 0; }
  step "inference"
  command -v ollama >/dev/null 2>&1 || die "ollama not installed (run packages phase)."

  # Bind to LAN. Ollama defaults to 127.0.0.1; override + daemon-reload + restart.
  # NOTE: deliberately NOT setting OLLAMA_MODELS — doing so on a fresh install
  # makes pulled models disappear from the list.
  # I14: residency knobs come from the recorded tier, not from this script.
  [[ -n "$MEM_TIER" ]] || record_memory_tier
  local ovr=/etc/systemd/system/ollama.service.d/override.conf
  mkdir -p "$(dirname "$ovr")"
  cat > "$ovr" <<EOF
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
# Tier ${MEM_TIER}: how long a model stays resident after answering, and how
# many may be resident at once (hardware.postures.${MEM_TIER} in policies.yaml).
Environment="OLLAMA_KEEP_ALIVE=${MEM_KEEP_ALIVE}"
Environment="OLLAMA_MAX_LOADED_MODELS=${MEM_MAX_LOADED_MODELS}"
EOF
  systemctl daemon-reload
  systemctl enable --now ollama
  systemctl restart ollama
  # The tag is the tier's pin unless the operator overrode it explicitly.
  if [[ -z "$OLLAMA_MODEL" ]]; then
    if [[ "$MEM_LOCAL_INFERENCE" != "1" ]]; then
      warn "I14: tier $MEM_TIER is marked local_inference_supported: false."
      warn "  Not pulling a model. Point INFERENCE_ENDPOINT at another machine,"
      warn "  or set OLLAMA_MODEL explicitly if you have measured one that fits."
      return 0
    fi
    if [[ -z "$MEM_MODEL_TAG" ]]; then
      die "I14: hardware.postures.$MEM_TIER.model_tag is null in policies.yaml.
   No local model has been measured for this tier. Choose one deliberately and
   measure it on this hardware — do not inherit another tier's tag. If this box
   should not run local inference, point INFERENCE_ENDPOINT off-box."
    fi
    OLLAMA_MODEL="$MEM_MODEL_TAG"
    log "I14: model '$OLLAMA_MODEL' from hardware.postures.$MEM_TIER.model_tag"
  fi
  log "pulling model '$OLLAMA_MODEL' (this is the one slow bit)"
  ollama pull "$OLLAMA_MODEL"
  log "inference endpoint should now answer on http://0.0.0.0:11434/v1"
}

# ===========================================================================
# PHASE 4 — network (serving/single-box): hostapd + dnsmasq   [GATED]
# ===========================================================================
phase_network() {
  role_has_serving || { log "role has no AP; skipping."; return 0; }
  step "network  ($AP_MODE — network-facing, gated)"

  local si; si="$(serve_iface)"
  [[ -n "$si" ]] || die "no serve interface (AP_MODE=$AP_MODE). Set AP_IFACE or WIRED_IFACE."
  local sshi; sshi="$(ssh_iface || true)"
  [[ -n "$sshi" && "$si" == "$sshi" ]] && die "serve interface '$si' == SSH interface. Aborting to protect your session."

  warn "This will take over interface '$si', assign $AP_ADDR, and start dnsmasq$( [[ "$AP_MODE" == onboard_ap ]] && echo '+hostapd' )."
  warn "If you are connected THROUGH '$si' you will be disconnected."
  confirm "Proceed with reconfiguring '$si' ($AP_MODE)?" || { warn "network phase skipped by user."; return 0; }

  # Static IP on the serve interface (this node owns the serve segment).
  cat > "/etc/systemd/network/10-${si}.network" <<EOF
[Match]
Name=${si}
[Network]
Address=${AP_ADDR}/24
EOF

  # dnsmasq: DHCP + captive-portal DNS (resolve everything to us). Same in both
  # modes — in external_router the router MUST have its own DHCP disabled so this
  # stays authoritative.
  cat > /etc/dnsmasq.d/librarybox.conf <<EOF
interface=${si}
bind-interfaces
dhcp-range=${AP_DHCP_RANGE}
# Captive portal: point all names at the box.
address=/#/${AP_ADDR}
EOF

  systemctl enable --now systemd-networkd
  systemctl restart systemd-networkd
  systemctl enable --now dnsmasq
  systemctl restart dnsmasq

  if [[ "$AP_MODE" == "onboard_ap" ]]; then
    if [[ "$AP_SECURITY" == "wpa2" ]]; then
      if [[ -z "$AP_PASSPHRASE" ]]; then
        AP_PASSPHRASE="$(gen_ap_passphrase)"
        log "AP_PASSPHRASE not set — generated one for this install."
      fi
      local pplen="${#AP_PASSPHRASE}"
      (( pplen >= 8 && pplen <= 63 )) || die "AP_PASSPHRASE must be 8-63 chars (hostapd WPA2-PSK requirement); got $pplen."
      cat > /etc/hostapd/hostapd.conf <<EOF
interface=${si}
driver=nl80211
ssid=${AP_SSID}
hw_mode=g
channel=${AP_CHANNEL}
auth_algs=1
wmm_enabled=1
# WPA2-PSK: the app uses username/password self-enrollment; an open AP would
# put login credentials on the air in cleartext (invariant I8).
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=${AP_PASSPHRASE}
EOF
      mkdir -p /opt/librarybox
      printf '%s\n' "$AP_PASSPHRASE" > /opt/librarybox/ap-passphrase.txt
      chmod 600 /opt/librarybox/ap-passphrase.txt
      log "AP join password saved to /opt/librarybox/ap-passphrase.txt (mode 600) — read it to give operators the join password."
    else
      warn "AP_SECURITY=open: the app's username/password self-enrollment will cross the air IN CLEARTEXT."
      warn "  Only use open mode for a read-only, no-login kiosk/info-hotspot deployment."
      confirm "Really provision an OPEN (no WPA2) access point '$AP_SSID'?" \
        || die "open AP not confirmed. Re-run with AP_SECURITY=wpa2 (default), or confirm interactively."
      cat > /etc/hostapd/hostapd.conf <<EOF
interface=${si}
driver=nl80211
ssid=${AP_SSID}
hw_mode=g
channel=${AP_CHANNEL}
auth_algs=1
wmm_enabled=1
# Open network — confirmed interactively. No credentials should ever be
# submitted over this AP (no-login, read-only kiosk/info-hotspot use only).
EOF
    fi
    sed -i 's|^#\?DAEMON_CONF=.*|DAEMON_CONF="/etc/hostapd/hostapd.conf"|' /etc/default/hostapd || true
    systemctl unmask hostapd || true
    systemctl enable --now hostapd
    systemctl restart hostapd
    log "AP '$AP_SSID' up on $si ($AP_ADDR), security=$AP_SECURITY."
  else
    # Router provides the radio; make sure we are not also running hostapd here.
    systemctl disable --now hostapd 2>/dev/null || true
    log "serving over Ethernet on $si ($AP_ADDR); router supplies the radio."
    log "reminder: router in AP/bridge mode, its DHCP disabled, LAN-bridged to $si."
    warn "this script cannot configure the router's radio — set the router itself to WPA2-PSK,"
    warn "  or the app's username/password self-enrollment will cross the air in cleartext (I8)."
  fi
}

# --- media cap + extension list, derived from the app payload -------------
# Both values come from the Python that also enforces them, so nginx cannot
# drift from policies.yaml or from the indexer's notion of "video".
media_py() {
  local py="$APP_DIR/.venv/bin/python"
  [[ -x "$py" ]] || py="python3"
  (cd "$APP_DIR" 2>/dev/null && "$py" -c "$1" 2>/dev/null)
}

derive_media_settings() {
  local cap ext
  cap="$(media_py 'import sys
from librarybox.media_config import load_media_config
from policy import Policies
print(load_media_config(Policies.load("policies.yaml").media).max_concurrent_video)')"
  if [[ "$cap" =~ ^[0-9]+$ ]] && (( cap >= 1 )); then
    MEDIA_APP_CAP="$cap"
  else
    MEDIA_APP_CAP=4
    warn "could not read media.max_concurrent_video from policies.yaml; using $MEDIA_APP_CAP"
  fi
  # nginx sits ABOVE the app cap so it never pre-empts a granted slot.
  MEDIA_MAX_VIDEO="${MEDIA_MAX_VIDEO:-$(( MEDIA_APP_CAP + MEDIA_CAP_HEADROOM ))}"

  ext="$(media_py 'from librarybox.media import video_ext_pattern
print(video_ext_pattern())')"
  if [[ "$ext" =~ ^[a-z0-9|]+$ ]]; then
    MEDIA_VIDEO_EXTS="$ext"
  else
    MEDIA_VIDEO_EXTS="$MEDIA_VIDEO_EXTS_FALLBACK"
    warn "could not read video extensions from librarybox.media; using the fallback list"
  fi
  log "media cap: app=$MEDIA_APP_CAP nginx=$MEDIA_MAX_VIDEO (headroom $MEDIA_CAP_HEADROOM)"
  log "media video extensions: $MEDIA_VIDEO_EXTS"
}

# ===========================================================================
# PHASE 5 — web (serving/single-box): nginx portal + reverse proxy
# ===========================================================================
phase_web() {
  role_has_serving || { log "role has no web tier; skipping."; return 0; }
  step "web  (nginx captive portal + proxy)"
  derive_media_settings
  cat > /etc/nginx/sites-available/librarybox <<EOF
server {
    listen 80 default_server;
    server_name _;

    # Landing page (browse ZIMs OR submit a form).
    root ${APP_DIR}/public;
    index index.html;

    # ZIM browsing.
    location /kiwix/ { proxy_pass http://127.0.0.1:3000/; }

    # Keep the /api prefix — the app routes are /api/...
    location /api/   { proxy_pass http://127.0.0.1:8000/api/; }

    # --- media (M1): STATIC serving only, no application code on the byte
    # path. sendfile + byte ranges so seeking inside a 40-minute audiobook
    # chapter works. limit_rate + limit_conn keep media from crowding out the
    # portal; the tc class in phase_media is the other half of M1(b).
    # VIDEO — capped and rate-limited. Split by EXTENSION, not by folder: an
    # operator populates these folders like a NAS, and a video dropped into an
    # audio folder must not serve uncapped (that fails open on the exact radio
    # contention M1/M5 prevent). This regex location is matched before the
    # prefix location below.
    location ~* ^/media/(?<videopath>.+\.(?:${MEDIA_VIDEO_EXTS}))$ {
        alias ${MEDIA_PATH}/\$videopath;
        sendfile on;
        tcp_nopush on;
        aio threads;
        add_header Accept-Ranges bytes;
        limit_rate ${MEDIA_RATE};
        limit_conn videoconn ${MEDIA_MAX_VIDEO};
        # A REAL 503. The portal's human refusal happens at admission control
        # (before a player is rendered); by the time bytes are being requested
        # the client is a <video> element, which fails on an HTML body whatever
        # status it carries — so rewriting to 200 would only make a range
        # response lie about what it is.
        error_page 503 /media-busy.html;
    }

    # AUDIO and everything else under /media/ — deliberately uncapped. Audio is
    # cheap (~28 MB/h Opus, ~55 MB/h MP3) and a cap annoys more than it saves.
    location /media/ {
        alias ${MEDIA_PATH}/;
        sendfile on;
        tcp_nopush on;
        aio threads;
        add_header Accept-Ranges bytes;
    }
    location = /media-busy.html { root ${APP_DIR}/public; internal; }

    # Captive-portal probes (Android/Apple/Windows) -> our landing page.
    location = /generate_204   { return 302 http://${AP_ADDR}/; }
    location = /hotspot-detect.html { return 302 http://${AP_ADDR}/; }
    location = /ncsi.txt       { return 302 http://${AP_ADDR}/; }
}
EOF
  # limit_conn zone lives in the http{} context, not in a server block.
  cat > /etc/nginx/conf.d/librarybox-media.conf <<'EOF'
# Keyed on a CONSTANT, so this counts connections box-wide rather than
# per-client. $binary_remote_addr would cap each phone at N streams while the
# box served N x (phones) — which is not what max_concurrent_video means.
limit_conn_zone $server_name zone=videoconn:1m;
EOF
  ln -sf /etc/nginx/sites-available/librarybox /etc/nginx/sites-enabled/librarybox
  rm -f /etc/nginx/sites-enabled/default
  nginx -t
  systemctl enable --now nginx
  systemctl restart nginx
  log "nginx portal live on http://${AP_ADDR}/"
}

# ===========================================================================
# PHASE 5b — media: EMPTY library folders + operator instructions (M2)
#            and the media traffic-priority class (M1b)          [tc is GATED]
# ===========================================================================
media_readme() {
  # $1 = folder, $2 = one-line "what goes here"
  cat > "$1/README.txt" <<'RDM'
LIBRARY BOX — MEDIA FOLDER
==========================

__WHAT_GOES_HERE__

This box ships EMPTY. It never downloads, fetches, or syncs media, and it
never converts your files. You copy in content you have the right to use;
the box treats them the way a USB drive or a NAS would.

Two different questions, and only you can answer the second one:
  1. Do you personally own / have the right to these files?
  2. Is this content appropriate to offer on a SHARED, INSTITUTIONAL network
     (a clinic, a school, a village hall)?
A file can be perfectly legal for you to own and still be the wrong thing to
put on a shared box. Use your judgement about the deployment.

WHAT PLAYS WITHOUT TROUBLE
--------------------------
Target: a low-end Android phone and an iPhone on default Safari.

  Audio:  MP3, or AAC in an .m4a
  Video:  H.264 (baseline or main profile, level 4.0 or lower)
          + AAC audio, in an .mp4, with "faststart"

Plays but flagged: Opus, FLAC, Vorbis; H.264 high profile or level above 4.0;
an .mp4 whose index is at the end of the file (no faststart — seeking stalls).

NEVER PLAYS — do not bother copying these in:
  Anything .mkv (Safari refuses it no matter what is inside)
  AV1, HEVC / H.265, VP9, WMV

CONVERTING A FILE
-----------------
Run this ON YOUR OWN COMPUTER. The box will not convert anything for you:

  ffmpeg -i "input.mkv" -c:v libx264 -profile:v main -crf 23 \
         -c:a aac -b:a 128k -movflags +faststart "output.mp4"

Then copy the .mp4 in here and press "Rescan library" in the operator view.

The operator view lists every file that was rejected, the reason, and the
exact command to fix that file. Check it after copying anything in.
RDM
  # substitute the per-folder line without a heredoc-in-heredoc
  sed -i "s|__WHAT_GOES_HERE__|$2|" "$1/README.txt" 2>/dev/null \
    || sed -i '' "s|__WHAT_GOES_HERE__|$2|" "$1/README.txt"
}

phase_media() {
  role_has_serving || { log "role has no media tier; skipping."; return 0; }
  step "media  (empty folders + operator instructions)"

  # M2: create the structure, never any content.
  mkdir -p "$MEDIA_PATH/audio/music" "$MEDIA_PATH/audio/spoken" \
           "$MEDIA_PATH/video" "$MEDIA_PATH/stations" \
           "$MEDIA_PATH/.librarybox-cache/thumbs"
  media_readme "$MEDIA_PATH/audio"    "Audio goes here. Sub-folders become browsable sections; audio/music and audio/spoken back the default stations."
  media_readme "$MEDIA_PATH/video"    "Video goes here. Video is OFF by default and is capped separately from audio - it is a different resource class."
  media_readme "$MEDIA_PATH/stations" "Station playlists / extra station folders go here. A station is an ordered folder of audio, played on a shared clock so everyone tuned in hears the same thing."
  chmod -R a+rX "$MEDIA_PATH" || true
  log "media folders ready at $MEDIA_PATH (EMPTY — the box ships no content)"
  log "media stays DISABLED until you set media.enabled: true in policies.yaml"

  # M1(b): media below portal + dispatcher. Network-facing => GATED.
  warn "Next step changes traffic-priority classes (tc/qdisc) on $(serve_iface)."
  warn "This is network-facing. Skipping it leaves media UNPRIORITISED, which"
  warn "means a busy media session can compete with the portal (M1b unmet)."
  if confirm "Apply the media traffic-priority class now?"; then
    local si; si="$(serve_iface)"
    [[ -n "$si" ]] || die "no serve interface for tc"
    # prio qdisc: band 0 = portal/dispatcher (default), band 2 = media.
    tc qdisc del dev "$si" root 2>/dev/null || true
    tc qdisc add dev "$si" root handle 1: prio bands 3
    # Media is served from :80 by nginx under /media/ — mark by source port is
    # not selective enough, so classify by the DSCP mark nginx sets instead.
    tc filter add dev "$si" protocol ip parent 1: prio 1 u32 \
       match ip tos 0x08 0xfc flowid 1:3
    log "media traffic in band 3 (lowest) on $si"
  else
    warn "tc skipped — apply it before a media-enabled deployment (M1b)."
  fi

  # Airtime fairness helps the same goal at the radio layer.
  if [[ "$AP_MODE" == "onboard_ap" ]] && [[ -f /etc/hostapd/hostapd.conf ]]; then
    if ! grep -q '^airtime_mode=' /etc/hostapd/hostapd.conf; then
      warn "hostapd airtime fairness is not enabled; appending it requires a"
      warn "  hostapd restart (network-facing)."
      if confirm "Enable hostapd airtime fairness now?"; then
        printf 'airtime_mode=1\nairtime_update_interval=200\n' >> /etc/hostapd/hostapd.conf
        systemctl restart hostapd
        log "airtime fairness enabled"
      fi
    else
      log "hostapd airtime fairness already configured"
    fi
  fi
}

# --- Kiwix library index --------------------------------------------------
# kiwix.service runs `kiwix-serve --library ${ZIM_DIR}/library.xml`, and nothing
# else in this project creates that file. Generate it from whatever .zim files
# are actually present; an on-box source link (I12b) is unresolvable without it.
build_kiwix_library() {
  local lib="${ZIM_DIR}/library.xml"
  shopt -s nullglob
  local zims=("$ZIM_DIR"/*.zim)
  shopt -u nullglob

  if (( ${#zims[@]} == 0 )); then
    log "no .zim files in $ZIM_DIR — skipping library.xml"
    return 0
  fi
  if ! command -v kiwix-manage >/dev/null 2>&1; then
    warn "kiwix-manage not found (it ships in kiwix-tools) — cannot build library.xml."
    warn "  Install kiwix-tools and re-run this phase."
    return 0
  fi

  # Rebuild from scratch so a removed .zim does not linger as a dead entry.
  rm -f "$lib"
  local added=0 z
  for z in "${zims[@]}"; do
    if kiwix-manage "$lib" add "$z" >/dev/null 2>&1; then
      added=$((added + 1))
    else
      warn "kiwix-manage could not add $(basename "$z") — skipped."
    fi
  done
  if (( added == 0 )); then
    warn "library.xml has no entries; check 'kiwix-manage --help' for your version."
    return 0
  fi
  log "library.xml built with $added ZIM(s) at $lib"

  # kiwix-manage names each book from the ARCHIVE's own metadata, but the
  # source links in every answer are /kiwix/<I1 corpus tag>/... . If those
  # disagree, a perfectly formed link 404s and nothing else looks wrong.
  # Set the names explicitly from the tags the indexer recorded next to the
  # ZIMs, so both sides read one source (librarybox.kiwix_library).
  local py="$APP_DIR/.venv/bin/python"
  [[ -x "$py" ]] || py="python3"
  if (cd "$APP_DIR" 2>/dev/null && "$py" -m librarybox.kiwix_library "$lib" "$ZIM_DIR"); then
    log "library.xml book names set from the I1 corpus tags"
  else
    warn "could not set book names in $lib — source links (I12b) may 404 even"
    warn "  though the answers and the archives are both fine. Index the ZIMs"
    warn "  with '--zim PATH --domain TAG' so the mapping travels with them."
  fi
}

# ===========================================================================
# PHASE 6 — services: kiwix + app under systemd (serving/single-box)
# ===========================================================================
phase_services() {
  role_has_serving || { log "role has no services; skipping."; return 0; }
  step "services"

  cat > /etc/systemd/system/kiwix.service <<EOF
[Unit]
Description=kiwix-serve (Library Box)
After=network.target
[Service]
ExecStart=/usr/bin/kiwix-serve --port=3000 --library ${ZIM_DIR}/library.xml
Restart=on-failure
[Install]
WantedBy=multi-user.target
EOF

  cat > /etc/systemd/system/librarybox-qdrant.service <<EOF
[Unit]
Description=Qdrant (Library Box)
After=network.target
[Service]
Environment=QDRANT__STORAGE__STORAGE_PATH=${QDRANT_DIR}
ExecStart=/usr/local/bin/qdrant
Restart=on-failure
[Install]
WantedBy=multi-user.target
EOF

  # App service. INFERENCE_ENDPOINT is the whole two-tier hinge:
  #   single-box -> localhost ; serving -> remote node or Hermes.
  cat > /etc/systemd/system/librarybox-app.service <<EOF
[Unit]
Description=Library Box app (intake, queue, inbox)
After=network.target librarybox-qdrant.service
[Service]
WorkingDirectory=${APP_DIR}
Environment=HOME=/root
Environment=INFERENCE_ENDPOINT=${INFERENCE_ENDPOINT}
Environment=QDRANT_URL=http://127.0.0.1:6333
# serve:app, NOT app:app. app:app is create_app() with no worker, so intake
# answers 503 and the box serves a portal that cannot answer anything.
Environment=LIBRARYBOX_WORKER=1
# The retriever must use the SAME embedder the collection was built with (I5);
# a mismatch stops this service at boot instead of failing every query.
Environment=LIBRARYBOX_EMBEDDER=${LIBRARYBOX_EMBEDDER}
# Validate the I1 tag contract against the LIVE collection, not the fixture:
# otherwise a drifted index boots clean and silently refuses medical queries.
Environment=LIBRARYBOX_REQUIRE_LIVE_TAGS=1
# I14: the service re-verifies the tier at start and refuses on drift. The
# profile it compares against lives here.
Environment=LIBRARYBOX_PROFILE=/var/lib/librarybox/deployment-profile.json
# 1 only on an explicitly degraded node (chosen in the payload phase).
Environment=LIBRARYBOX_PORTAL_ONLY=${PORTAL_ONLY}
# Keep accounts and inboxes out of APP_DIR so a redeploy does not wipe them.
Environment=LIBRARYBOX_JOBS_DB=${JOBS_DB}
ExecStart=${APP_DIR}/.venv/bin/uvicorn serve:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=5
# Retry long enough to outlast Qdrant coming up, then PARK in `failed` instead
# of crash-looping: a unit that restarts forever hides its own first error, and
# `systemctl status` is where an operator actually looks.
StartLimitIntervalSec=300
StartLimitBurst=10
[Install]
WantedBy=multi-user.target
EOF

  build_kiwix_library

  systemctl daemon-reload
  local units=(librarybox-qdrant librarybox-app)
  # kiwix-serve exits if --library points at nothing, and a crash-looping unit
  # buries the real problem. Only enable it once a library actually exists.
  if [[ -s "${ZIM_DIR}/library.xml" ]]; then
    units=(kiwix "${units[@]}")
  else
    warn "no ${ZIM_DIR}/library.xml — kiwix.service NOT enabled."
    warn "  Add .zim files to ${ZIM_DIR} and re-run: sudo $0 --role $ROLE --phase services"
    warn "  Without it the portal works, but source links (I12b) cannot resolve."
  fi
  for s in "${units[@]}"; do
    systemctl enable --now "$s" || warn "$s failed to start — check its payload/binary."
  done
  log "services registered."
}

# ===========================================================================
# PHASE 7 — verify
# ===========================================================================
phase_verify() {
  step "verify"
  if role_has_inference; then
    curl -fsS "http://127.0.0.1:11434/v1/models" >/dev/null 2>&1 \
      && log "inference endpoint: OK" || warn "inference endpoint not responding."
  fi
  if role_has_serving; then
    curl -fsS "http://127.0.0.1:3000/" >/dev/null 2>&1 && log "kiwix: OK" || warn "kiwix not responding."
    curl -fsS "http://127.0.0.1:8000/api/health" >/dev/null 2>&1 && log "app: OK" || warn "app /api/health not responding."
    # From serving, prove we can reach whatever endpoint we're pointed at.
    curl -fsS "${INFERENCE_ENDPOINT%/}/models" >/dev/null 2>&1 \
      && log "reachable inference endpoint: OK ($INFERENCE_ENDPOINT)" \
      || warn "cannot reach $INFERENCE_ENDPOINT — worker will queue-and-retry."
  fi
  if is_pi; then
    warn "Pi reminder: set NVMe boot order in EEPROM ON THE PI itself (rpi-eeprom-config)."
  fi
  if [[ "$PLATFORM" == "x86" ]]; then
    log "x86: skip EEPROM/config.txt. See docs/install-x86.md (UEFI AC-restore, lid, charge cap)."
  fi
  log "verify complete."
}

# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------
phase_preflight     # always
run_phase packages  && phase_packages
run_phase payload   && phase_payload
run_phase inference && phase_inference
run_phase network   && phase_network
run_phase web       && phase_web
run_phase media     && phase_media
run_phase services  && phase_services
run_phase verify    && phase_verify

step "done"
log "role=$ROLE  phase=$PHASE  ap_mode=$AP_MODE"
if role_has_serving; then
  if [[ "$AP_MODE" == "onboard_ap" ]]; then
    log "portal: http://${AP_ADDR}/   (SSID '$AP_SSID', security=$AP_SECURITY)"
    [[ "$AP_SECURITY" == "wpa2" ]] && log "join password: see /opt/librarybox/ap-passphrase.txt (root-only)"
  else
    log "portal: http://${AP_ADDR}/   (via router SSID; router bridged to $WIRED_IFACE — router must be WPA2)"
  fi
fi
log "Re-run a single phase any time with:  sudo $0 --role $ROLE --phase <name>"
