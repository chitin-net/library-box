# Turning a Raspberry Pi 5 into an Always-On Local AI Node

*A writeup of an actual build — including the parts that went sideways. An 8GB Pi 5
serving small quantized LLMs over the home network: how to do it, what bites you on
current Raspberry Pi OS, what it's good for, and what 10 models actually clock at.*

---

## The idea

I wanted a small, always-on box that could answer low-priority, non-time-sensitive AI
requests without running up API or token costs — liveness "heartbeats," intent
classification, and the occasional background job I deliberately want kept off my main
machines. Not an interactive chat replacement. A cheap, isolated, low-power node that an
orchestration layer can hand throwaway work to.

A Raspberry Pi 5 with 8GB of RAM is a legitimate home for exactly that, as long as you go
in with honest expectations: **this is CPU-only inference. You are trading speed for
isolation and zero marginal cost.** Featherweight models feel responsive; 3B-class models
are batch-only (send work, come back later).

The setup itself was more of a fight than I expected, almost entirely because current
Raspberry Pi OS (Trixie) changed how headless first-boot works and most guides online are
still written for the old way. The actual *inference* part was easy. The **provisioning**
is where the hours went. This writeup front-loads the traps so yours doesn't.

---

## Hardware

- Raspberry Pi 5, **8GB** (required — 4GB won't run the 3B–4B models)
- Argon ONE V5 case (active cooling is not optional — sustained inference thermal-throttles a bare board)
- 128GB NVMe SSD (in the case's M.2 slot)
- A separate computer to flash the SSD from (I used an Apple Silicon Mac)
- **A microHDMI-to-HDMI cable.** Buy this *before* you start. See trap #1 — not having one cost me roughly three hours.

Models live on the SSD, never the SD card — they're large and the read pattern chews
through SD endurance.

---

## What I ended up with

- **Raspberry Pi OS Lite (64-bit, Debian Trixie base), booting from NVMe** (PCIe Gen 3, EEPROM boot order set to NVMe-first)
- **Ollama** bound to `0.0.0.0:11434`, exposing the standard OpenAI-compatible API
- **Tailscale** for a stable cross-device hostname (the LAN IP is DHCP and can change; the tailnet name doesn't)
- **SSH key-only** auth, password login disabled
- A small **status OLED** on the Argon case cycling system info including live `ollama ps` output
- **10 small models** pre-pulled (~25GB on disk)

Any machine on the network — or anywhere on the tailnet — can now POST to
`http://<host>:11434/v1/chat/completions` and get a completion back. That OpenAI-shaped
endpoint matters: an orchestration layer points at the Pi as just another backend, no
special client code.

---

## The traps (read this before you build)

These are in rough order of how much time each one cost. Most are specific to **Raspberry
Pi OS Trixie**; if you're on an older release, your mileage differs.

**1. Get a monitor on it early.** The Pi 5's diagnostic LED tells you "power good" and "not
crashed" — nothing about whether boot is *progressing*. A solid green activity LED means
either "hung in early boot" or "booted and idle," and you cannot tell which without a
console. I re-imaged the SSD and opened the case repeatedly chasing what looked like a
corrupted boot; plugging in HDMI revealed the Pi was fine and just stuck in a service that
hangs (see #2). One microHDMI cable converts a multi-hour mystery into a 30-second glance.

**2. On Trixie, skip cloud-init for headless first boot — and skip the old `firstrun.sh`
trick too.** This is the big one. Older Bookworm-era guides tell you to inject a
`systemd.run=...firstrun.sh` into `cmdline.txt`; on Trixie that's silently ignored and
never fires. Trixie moved to cloud-init — but cloud-init's network stage reliably *hangs*
for 10+ minutes on first boot of Pi OS Lite Trixie (a known issue). Net result with either
modern or legacy automation: hostname half-applied, SSH never enabled, no way in. The
reliable path is to disable cloud-init and fall back to the legacy trigger files:
   - append `cloud-init=disabled` to `cmdline.txt`
   - drop an empty file named `ssh` in the boot partition
   - add `userconf.txt` containing `username:passwordhash` to create the user

**3. The legacy `ssh` trigger file is *also* a no-op on Trixie Lite.** Even with the empty
`ssh` file in place, SSH didn't auto-enable — the Pi booted to a login prompt with port 22
closed. There's no avoiding one physical console login on first boot: HDMI + USB keyboard,
log in once, run `sudo systemctl enable --now ssh`, and you're remote from then on. (This
is why #1 matters even if everything else goes right.)

**4. Generating the password hash on macOS.** Pi OS wants a SHA-512 crypt hash, but macOS
ships LibreSSL, where `openssl passwd -6` errors with "unknown option." Use MD5 crypt
instead, which both sides accept:
```
openssl passwd -1 -salt $(openssl rand -hex 4) yourpassword
```

**5. Don't paste heredocs into an SSH session.** A multi-line `bash <<'EOF' … EOF` block
gets mangled when the terminal wraps a long line mid-string, breaking the heredoc
("delimited by end-of-file"). Push SSH keys with one `echo '<key>' >> ~/.ssh/authorized_keys`
per line instead.

**6. EEPROM boot order lives on the Pi, not the SSD.** You can't set NVMe-first by editing
the SSD. If your Pi has never NVMe-booted, boot it once from an SD card and run
`sudo rpi-eeprom-config --edit` to put NVMe first (e.g. `BOOT_ORDER=0xf416`, read
right-to-left as NVMe → SD → USB). Mine happened to already be set, so confirm yours
before assuming you need to.

---

## How to replicate it

Two phases: image prep on your Mac/Linux box, then a one-time console first boot on the
Pi, then everything else over SSH.

### Phase 1 — flash and pre-configure the SSD (on your computer)

The single most dangerous step is writing the OS image to the **wrong disk**. Everything
else is recoverable; that isn't. Use Raspberry Pi Imager's CLI to write Pi OS Lite 64-bit,
then drop the legacy trigger files into the boot partition:

- empty `ssh` file
- `userconf.txt` with `username:hash` (hash from the `openssl passwd -1` command above)
- append `cloud-init=disabled` to `cmdline.txt`

### Phase 2 — first boot on the Pi (one time, with a console)

Plug in HDMI, a USB keyboard, and ethernet. Log in at the console, then:

```bash
sudo systemctl enable --now ssh          # the boot-partition 'ssh' file is a no-op on Trixie
sudo hostnamectl set-hostname pi-ai      # or whatever you like
```

From your laptop, push your SSH public key(s):

```bash
echo '<your-public-key>' >> ~/.ssh/authorized_keys   # one echo per key, never a heredoc
chmod 600 ~/.ssh/authorized_keys
```

Lock SSH down (`/etc/ssh/sshd_config.d/99-local.conf` with `PasswordAuthentication no`,
then reload). Now the monitor and keyboard come back out — you're fully headless.

### Phase 3 — install Ollama (ordering matters)

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

Create the systemd override **before** pulling any models, at
`/etc/systemd/system/ollama.service.d/override.conf`:

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
Environment="OLLAMA_KEEP_ALIVE=5m"
```

Then — and this is a real trap — **restart, don't just enable**:

```bash
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

`systemctl enable --now` will *not* restart an already-running unit, so Ollama keeps its
default `127.0.0.1` binding and stays invisible on the network. Verify the bind before
pulling anything:

```bash
ss -tln | grep 11434     # must show *:11434, not 127.0.0.1:11434
```

**Do NOT set `OLLAMA_MODELS=` unless you are deliberately moving an existing model
directory.** Setting it after pulling models sends Ollama looking in an empty path and
your models "vanish." It's a foot-gun with no upside for a fresh install — leave it
unset and models land in the default location.

### Phase 4 — pull the models

```bash
# Featherweight / heartbeat tier
ollama pull qwen3:0.6b

# Light tier
ollama pull qwen2.5:1.5b
ollama pull qwen3:1.7b
ollama pull gemma4:e2b        # constrain context when calling — see model gotchas

# 3B-4B tier (batch work)
ollama pull qwen2.5:3b
ollama pull llama3.2:3b
ollama pull phi3.5
ollama pull phi4-mini
ollama pull qwen3:4b
ollama pull gemma3:4b-it-qat
```

Verify tags against `ollama.com/library` first (they drift), and check the **RAM**
estimate fits 8GB, not just the disk size — see the E4B gotcha below.

### A prompt for your coding assistant

If you'd rather drive this with a coding assistant, the part it can safely own is Phase 1
(image prep) and Phase 3–4 (Ollama, over SSH). Phases 2 is physical and stays yours.
Give it hard guardrails on the disk write:

```
Help me provision a Raspberry Pi 5 (8GB, NVMe SSD) as a headless Ollama server.
I've attached the SSD to THIS machine via USB; it is the only external drive.

HARD RULES:
- You are writing an OS image to a block device. List all disks, show me the full
  output, identify the external ~128GB SSD, and WAIT for my explicit confirmation
  before any write. NEVER write to the internal system disk. If ambiguous, STOP.

PHASE 1 (now, on this machine):
- Write Raspberry Pi OS Lite 64-bit with rpi-imager --cli.
- This is Pi OS Trixie: do NOT rely on cloud-init or firstrun.sh/systemd.run for
  headless setup — both fail. Instead drop into the boot partition: an empty 'ssh'
  file, a 'userconf.txt' with username:hash (hash via `openssl passwd -1` since macOS
  LibreSSL lacks -6), and append 'cloud-init=disabled' to cmdline.txt.
- Tell me that first boot still requires a one-time console login to run
  `systemctl enable --now ssh`, because the 'ssh' trigger file is a no-op on Trixie.

PHASE 3-4 (after I have SSH working, give me commands to run or run them over SSH):
- Install Ollama. Create the systemd override (OLLAMA_HOST=0.0.0.0:11434,
  OLLAMA_KEEP_ALIVE=5m) BEFORE pulling models. Then `daemon-reload && restart ollama`
  (NOT enable --now — it won't restart a running unit). Verify ss shows *:11434.
- Do NOT set OLLAMA_MODELS on a fresh install — it's a foot-gun.
- If you ever launch a pull via systemd-run, pass --setenv=HOME=/root or the Ollama
  CLI panics with "$HOME is not defined".
- Pull the model list, verifying tags and that the RAM estimate fits 8GB.
```

A couple of things worth doing right after it's up: change the default password
(`passwd`), and set a DHCP reservation for the Pi (or address it only by hostname) so a
lease change doesn't silently break anything pointed at the raw IP.

---

## Model & runtime gotchas

**Gemma 4 E4B does not fit 8GB.** The time-waster. On a Pi 5 8GB, `gemma4:e4b` fails to
load — it needs ~9.9GB once OS, Ollama, and KV cache are counted, and Ollama refuses to
start it. Only `gemma4:e2b` fits. E4B-class quality is a job for a machine with more
unified memory.

**Constrain Gemma 4 E2B's context.** Ollama defaults Gemma 4 to a large context window,
which inflates the KV cache and eats RAM you don't have. Set `num_ctx` to ~1024–2048 when
calling it. Silent until a long prompt OOMs the box — pin it at the routing layer.

**Qwen3 is a hybrid-thinking model.** With thinking on it emits a pile of reasoning tokens
before answering; at Pi token rates that's painful for quick tasks. Turn thinking off for
the heartbeat/classification path.

**"Effective 2B/4B" is not Mixture-of-Experts.** Gemma 4's E2B/E4B edge models use a
nested (MatFormer-style) architecture — full weights on disk, but effective inference
compute of ~2B/4B params. The *26B* Gemma 4 is the actual MoE model (and it loads all 26B
into RAM regardless of active params, so it doesn't fit 8GB either). Don't expect MoE
behavior from E2B; do expect it to punch faster than its disk size suggests.

**Only one 3B+ model fits comfortably at a time.** Switching models is a full eviction +
reload. Plan workloads to "park" on one model rather than fanning out.

**Watch RAM when running models back-to-back.** With `OLLAMA_KEEP_ALIVE=5m`, consecutive
requests to different models keep stacking resident models until a larger one OOM-kills the
inference process. For batch jobs or benchmarking, pass `keep_alive: 0` per request to
force an unload after each response.

---

## The benchmarks

All ten models, single Pi 5 8GB with active cooling, CPU-only, sorted by generation speed.

**Method:** `/api/generate`, `num_ctx=1024`, `num_predict=120`, `seed=42`,
`temperature=0`, `keep_alive=0`. Reported `tok/s = eval_count / eval_duration`, which
**excludes** load time — the right number for repeated use. (`total_duration` includes the
cold load and overstates the cost of a warm model.)

| Rank | Model            | tok/s | Cold load (s) | Notes |
|------|------------------|-------|---------------|-------|
| 1    | qwen3:0.6b       | 24.84 | 3.3           | The speed king — featherweight tier |
| 2    | qwen2.5:1.5b     | 11.21 | 5.4           | |
| 3    | qwen3:1.7b       | 9.40  | 6.6           | Solid mid for its size |
| 4    | gemma4:e2b       | 6.53  | 26.5          | Faster than its size suggests; steep cold load |
| 5    | qwen2.5:3b       | 5.62  | 9.1           | |
| 6    | llama3.2:3b      | 4.71  | 10.5          | |
| 7    | phi3.5           | 4.39  | 7.4           | |
| 8    | phi4-mini        | 3.85  | 12.1          | |
| 9    | qwen3:4b         | 3.78  | 12.1          | |
| 10   | gemma3:4b-it-qat | 3.34  | 13.5          | Slowest |

---

## Takeaways

**The curve is almost purely dense scaling.** Tokens/sec tracks parameter count nearly
monotonically. The one outlier is `gemma4:e2b`, which lands faster than the genuine 3B
dense models because its effective inference compute is ~2B — at the cost of a steep
26-second cold load, so it specifically wants to stay resident once warmed.

**This box has two clear lanes.** Featherweight (`qwen3:0.6b` at ~25 tok/s) is responsive
enough for short-prompt classification, intent routing, and heartbeats where latency
matters more than depth. Everything 3B+ runs at 3–6 tok/s — fine for "summarize this and
write it somewhere" jobs you don't watch live, miserable for anything interactive.

**A keep-warm trick falls out of the data.** `qwen3:0.6b` is small enough (~0.5–1GB
resident) that it needn't join the eviction churn the bigger models do. Bump
`OLLAMA_MAX_LOADED_MODELS` to 2 and you can likely keep the 0.6b permanently warm as the
heartbeat/routing model *while* a larger model loads and evicts underneath it for heavier
one-off jobs — both under 8GB as long as the big one's context stays small. Test it at
your chosen context size before relying on it.

**Newer models buy quality-per-token, not throughput.** A Qwen3 4B runs at the same speed
as any other 4B dense model on this hardware; what you gain over the previous generation is
how good each slow token is. The ceiling is fixed (~5–15 tok/s for 1.5B, ~2–5 tok/s for
3B); model choice moves quality within it.

**The provisioning is harder than the inference.** Budget your time accordingly. Running a
model on a Pi is a solved problem; getting a current Pi OS to boot headless and expose the
service the way you want is where the surprises live. A monitor on first boot and an
awareness of the Trixie cloud-init situation collapse most of that.

**Frame it correctly in any routing layer.** This is a fallback / cron-tier backend that
sits *below* faster hardware (Apple Silicon, a real GPU) in priority. It earns its place
for work you want always-on, low-power, isolated, or deliberately off your main machines —
not for anything where latency or quality competes with what those machines already do
well.

---

*Built with a Raspberry Pi 5 (8GB), an Argon ONE V5 case, a 128GB NVMe SSD, and Ollama,
on Raspberry Pi OS Lite (Trixie). Total marginal cost per request after setup: electricity.*
