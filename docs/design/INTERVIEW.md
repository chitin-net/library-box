# Library Box — pre-handoff decision interview

These are the decisions a coding agent will otherwise make *for* you by guessing —
and several are ones where a wrong guess breaks a safety property (ground-or-refuse,
the H1 egress barrier, inbox privacy) rather than just costing rework. Answer these
first; the answers become `HANDOFF.md`.

**How to use:** every item has a recommended default — if you agree, just write
"default". The open-ended ones (forms, corpus) are pre-filled; edit in place. Items
marked *(only if cloud tier in v1)* can be skipped if you answer E2 = LAN-only.

---

## A. Deployment context (this cascades into B, C, F, G)

**A1. Primary v1 target.** Shapes identity, language, egress defaults, forms.
Options: a) disaster/refugee response  b) rural/remote clinic  c) educational/school
d) personal/home lab proof-of-concept.
Recommended default: **(d) personal PoC first**, hardened toward (b) clinic — lets you
build and test without the hardest identity/consent constraints, then tighten.
→ Your answer: **D** — personal/home lab PoC first, hardened toward remote-clinic.

**A2. Expected concurrent users at a site.** Drives queue fairness, AP choice, hardware.
Options: a) 1–5  b) 5–30  c) 30+.
Recommended default: **(b)**.
→ Your answer: **B** — 5–30 concurrent users.

**A3. Connectivity reality at the site.** Drives whether the cloud tier matters at all.
Options: a) never any uplink  b) rare/intermittent (Starlink/cell window)  c) usually online.
Recommended default: **(b)** for the target, **(a)** for v1 testing.
→ Your answer: **B** — build toward intermittent (could be never, could be always).

---

## B. Identity & inbox — the biggest open gap

The async-inbox model assumes a stable `user_id` and that only that user can read
their answers. Nothing in the bundle defines this yet. An agent that invents
guessable inbox URLs exposes medical and protection-class answers.

**B1. Identity model.** How a user gets a `user_id`.
Options: a) click-through ephemeral token (cookie, no real login) b) short PIN/passphrase
issued at the portal on a printed slip c) operator-provisioned accounts (clinic staff
create them) d) device fingerprint.
Recommended default: **(b) PIN/passphrase slip** — works offline, no PII, survives
reconnect, and gives real per-user separation. (Clinics may prefer (c).)
→ Your answer: **Self-enroll username/password.** Use of the device already
presumes a phone/tablet/laptop. Argon2-hashed; offline recovery code at
enrollment; operator-assisted reset in clinic mode.

**B2. Inbox access control.** What stops user X reading user Y's answers.
Options: a) unguessable long token in URL only b) identity (B1) + server-side auth check
on every inbox read c) both.
Recommended default: **(c)** — never rely on URL secrecy alone for medical content.
→ Your answer: **C** (and the login from B1). Server-side auth check on every inbox read.

**B3. Answer retention & deletion.** How long answers persist; can a user wipe theirs.
Recommended default: **operator-configurable TTL (e.g. 30 days), plus a user "delete my
inbox" action.** Protection-class answers: shorter default TTL.
→ Your answer: **default**

---

## C. Language & content

**C1. v1 language(s).** Everything is currently implicitly English.
Recommended default: **English-only v1**, but decide now if not — it changes C2, the ZIMs,
and the classifier marker lists.
→ Your answer: **English default.** Users can select another language. Optional
language packs per region. Optional LLM translation of answers, subject to I10
(no local-model translation of medical/legal/WASH).

**C2. Embedding model** (follows from C1). English-only → `all-MiniLM-L6-v2` (384-dim,
light). Multilingual → `multilingual-e5-small` or LaBSE (heavier, but required for non-English).
Recommended default: **MiniLM if C1 is English-only; multilingual-e5-small otherwise.**
> Invariant: the SAME model is used at index time and query time. The agent must not
> swap one side.
→ Your answer: **`multilingual-e5-small` now** (chosen to avoid a later re-index).

**C3. v1 corpus (ZIM selection).** These map 1:1 to the `corpus` tags in `policies.yaml`.
Pre-filled starting set — edit:
- `simple_wikipedia` → Simple English Wikipedia (general lane)
- `hesperian` → Hesperian guides (*Where There Is No Doctor/Dentist*) (medical/WASH)
- `wikimed` → WikiMed medical encyclopedia (medical)
- `first_aid` → a first-aid ZIM (disaster acute)
- `wash`, `agriculture`, `engineering`, `rights`, `legal_aid`, `disaster_response`
> Invariant (most breakable contract in the whole system): the indexer must write these
> EXACT tags as the `domain` payload on each chunk. If a tag drifts, the domain-filtered
> search returns empty, and because medical is ground-or-refuse, it SILENTLY REFUSES.
→ Which of these ship in v1 (drop the rest): **default / full listed set.** Canonical
for this first build; later work may expand the list.

---

## D. Domains & forms

**D1. Domains in v1.** `policies.yaml` defines many; which forms actually ship first.
Recommended default: **medical (triage+routine), general/info, disaster (acute+coordination),
agricultural (general)** — the highest-value set. Defer dosing/engineering/legal to v2 if you
want a smaller surface.
→ Your answer: **default**

**D2. Form field schemas.** Structured intake is safety-relevant (feeds retrieval and the
classifiers). Pre-filled starters — edit fields per domain:
- **medical.triage:** age, sex, main symptom, duration, severity, existing conditions,
  medications, [free-text note]
- **medical.routine:** age, topic/question, relevant history, [free-text note]
- **disaster.coordination:** need type (water/shelter/signal/route), location description,
  people affected (count), [free-text note]
- **agricultural.general:** crop, symptom/issue, growth stage, area affected, [free-text note]
- **general.info:** question, [optional topic tag]
→ Edits: **default** (use the starters as written).

**D3. Classifier marker coverage.** The life-safety and protection marker lists in
`policies.yaml` are English substring matches. If C1 is multilingual, they must be
translated per language — a life-safety FALSE NEGATIVE is dangerous.
Recommended default: **English v1 lists as written; expand + translate when languages are added.**
→ Your answer / additional markers to add: **agree**

---

## E. Models & tiers

**E1. Local model (pin it — governs the whole RAM budget).** Installer currently defaults
to `gemma2:2b`; your Library Box notes point elsewhere.
Recommended default: **pin your intended E2B-class model explicitly** (e.g. the gemma
E2B build you've been running) rather than leave the placeholder.
→ Your answer (exact model tag): **`gemma4:e2b`** if it fits the single-box RAM budget.

**E2. Is the cloud/uplink tier in v1 at all?** If not, Section F is skippable and the
attack/consent surface shrinks a lot.
Options: a) LAN-only v1 (local + optional second LAN inference node, no internet ever)
b) include cloud/batch tier in v1.
Recommended default: **(a) LAN-only v1** — ship the offline core first; add cloud in v2.
→ Your answer: **Yes, include the cloud/batch tier in v1.**

**E3. Remote model tiers** *(only if E2 = b).* `policies.yaml` sets `remote_model` per
domain (opus for high-stakes, sonnet default, haiku for general). Keep or change.
→ Your answer: **Configurable per-deployment tier profiles** (budget / standard /
frontier); the tool suggests a fit. Donated-inference quotas for registered
clinics, and a donated hardware kit (SBC + battery + solar + Starlink), are
separate future workstreams — not built in v1.

**E4. Answer-and-upgrade in v1?** *(only if E2 = b).* Deliver local preliminary now, upgrade
to cloud when a link appears — or skip and answer once.
Recommended default: **include it** (it's the strongest UX win and already coded).
→ Your answer: **Yes, include it.**

---

## F. Egress, consent, secrets *(only if E2 = b)*

**F1. Consent wording.** What the user actually agrees to when a `consented` domain may send
off-box. Must be plain-language and honest about a third party seeing the query.
→ Your draft / "you write it": **default / use the HANDOFF draft.**

**F2. Confirm the hard constraint.** Protection-class forms must NOT even offer an egress
consent checkbox (H1 is non-overridable; offering consent implies it could be granted).
→ Confirm (yes) or discuss: **Yes.** Protection forms render no egress-consent control.

**F3. API key handling on a seizable field device + spend caps.**
Options: a) key in an env file on the box b) key only on a server-side proxy the box calls
c) scoped/rotatable key + hard provider spend cap.
Recommended default: **(c), and (b) if any server side exists** — never an unbounded key on a
box that can be physically taken.
→ Your answer: **C and B** — scoped/rotatable key + hard spend cap; server-side
proxy where a server exists.

---

## G. Topology & hardware for v1

**G1. v1 topology.** a) single-box Pi 5 b) two-box (light serving + LAN inference)
c) + external router.
Recommended default: **(a) single-box for build/test**, design validated for (b)/(c).
→ Your answer: **default** (single-box Pi 5 for the build).

**G2. AP mode** (follows G1). `onboard_ap` (USB AP adapter) or `external_router`.
Recommended default: **onboard_ap for a single test box; external_router for any fixed site.**
→ Your answer: **default** (`onboard_ap`). WPA2-PSK on the AP (printed join password).

**G3. Serving-node storage medium.** Reminder: storage/IO is the real constraint once
inference is offloaded; avoid microSD for the serving root.
Recommended default: **NVMe/USB-SSD, not microSD.**
→ Your answer: **default**

---

## H. Governance

**H1. Medical/legal framing & accountability.** The system presents archive information, not
diagnosis. Who is the accountable operator, and what disclaimer shows on medical/legal answers?
→ Your answer / "you draft the disclaimer": **default** — use the HANDOFF medical/legal disclaimer.

**H2. Query logging & privacy.** Stored jobs contain potentially sensitive queries. What is
logged, for how long, and is it encrypted at rest on the box.
Recommended default: **minimal logs, no separate query log beyond the jobs table, TTL per B3,
consider full-disk encryption for clinic/protection contexts.**
→ Your answer: **default**

---

### After you answer
Hand this back and I'll generate `HANDOFF.md`: the resolved decisions, the ordered build
plan for the remaining code (indexing pipeline, real retriever/model, FastAPI intake+inbox,
worker loop, crash-safe reconciliation), and a **"do not violate" invariants** section so the
guardrails travel with the work — the corpus-tag contract, ground-or-refuse, H1/H2, identical
embed model at index and query time, and generation serialization.
