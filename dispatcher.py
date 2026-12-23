#!/usr/bin/env python3
"""
dispatcher.py — connectivity-aware store-and-forward dispatcher for the
Library Box uplink (Tier 3).

Responsibilities (and nothing else):
  * opportunistically use an intermittent uplink when one truly appears
  * two lanes: sync (urgent) and batch (everything else) — lane is set per job
    by the worker from the domain policy
  * reconcile outstanding batch submissions BEFORE sending anything new
  * enforce the egress barrier: local_only jobs never leave the box (rule H1),
    cross-checked against policy.yaml as a third independent backstop
  * drive the answer-and-upgrade path for jobs already answered locally

NOT this file's job: retrieval, prompt composition, local generation, or
setting policy. worker.py does those and hands us jobs already in a
remote-eligible state with their policy fields populated.

Stdlib only (sqlite3 + urllib) except the optional shared policy layer.
Run `python3 dispatcher.py --selftest` to watch the state machine and the
egress barrier execute against a mock backend.

Revision note: lane routing is now uniform across PROMPT_READY and
ANSWERED_LOCAL(+upgrade) so the answer-and-upgrade path works on either lane;
jobs carry policy_key + user_id; an optional Policies object cross-checks egress.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import threading
import time
import urllib.request
import urllib.error
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Protocol

try:
    from policy import Policies            # optional; enables the H1 backstop
except Exception:                          # noqa: BLE001
    Policies = None                        # type: ignore

log = logging.getLogger("dispatcher")


class JobState(str, Enum):
    QUEUED = "queued"
    RETRIEVING = "retrieving"
    PROMPT_READY = "prompt_ready"          # remote-only (no local answer)
    ANSWERED_LOCAL = "answered_local"      # local answer delivered; may upgrade
    SUBMITTING = "submitting"              # pre-submit marker (crash safety)
    SUBMITTED_REMOTE = "submitted_remote"
    AWAITING_REMOTE = "awaiting_remote"
    ANSWERED_REMOTE = "answered_remote"
    DELIVERED = "delivered"                # terminal success
    REFUSED = "refused"                    # ground-or-refuse (worker sets)
    EGRESS_BLOCKED = "egress_blocked"      # protection-class, terminal local-only


class Lane(str, Enum):
    SYNC = "sync"
    BATCH = "batch"


class Egress(str, Enum):
    LOCAL_ONLY = "local_only"
    CONSENTED = "consented"
    OPEN = "open"


@dataclass
class Job:
    id: str
    user_id: str
    state: JobState
    lane: Lane
    egress: Egress
    urgent: bool
    upgrade_eligible: bool
    domain: str                 # human label
    policy_key: str             # e.g. "medical.triage" — indexes policies.yaml
    model: str                  # remote model to use
    max_tokens: Optional[int]   # None == no truncation
    messages_json: str
    batch_id: Optional[str] = None
    answer_local: Optional[str] = None
    answer_remote: Optional[str] = None
    intake_json: str = "{}"
    created_at: Optional[float] = None
    submitted_at: Optional[float] = None
    # I12/I13 provenance: retrieved on-box chunks this job's answers must be
    # validated against; the answer's evidentiary basis; remote-returned
    # excerpts (I13b); citation/support reports.
    chunks_json: str = "[]"
    grounding_mode: Optional[str] = None
    evidence_json: str = "[]"
    verification_json: str = "{}"
    # Display contract: {"local": {...}, "remote": {...}} render models, so the
    # portal never re-parses answer text (see librarybox.provenance).
    render_json: str = "{}"

    @property
    def messages(self) -> list:
        return json.loads(self.messages_json)

    @property
    def chunks(self) -> list:
        return json.loads(self.chunks_json or "[]")


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, state TEXT NOT NULL,
    lane TEXT NOT NULL, egress TEXT NOT NULL, urgent INTEGER NOT NULL,
    upgrade_eligible INTEGER NOT NULL, domain TEXT NOT NULL,
    policy_key TEXT NOT NULL, model TEXT NOT NULL, max_tokens INTEGER,
    messages_json TEXT NOT NULL, batch_id TEXT, answer_local TEXT,
    answer_remote TEXT, intake_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL, submitted_at REAL,
    chunks_json TEXT NOT NULL DEFAULT '[]',
    grounding_mode TEXT,
    evidence_json TEXT NOT NULL DEFAULT '[]',
    verification_json TEXT NOT NULL DEFAULT '{}',
    render_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_state ON jobs(state);
CREATE INDEX IF NOT EXISTS idx_batch ON jobs(batch_id);
"""


class JobStore:
    def __init__(self, path: str = "librarybox_jobs.db"):
        # check_same_thread=False: HTTP threads enqueue while the worker drains.
        # All access goes through self._lock.
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # I7: WAL so jobs survive reboot/crash without blocking readers.
        # :memory: cannot use WAL; keep the default journal there (selftests).
        if path != ":memory:":
            mode = self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise RuntimeError(f"failed to enable SQLite WAL (got {mode!r})")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.commit()

    def _migrate(self) -> None:
        cols = {row[1] for row in self.db.execute("PRAGMA table_info(jobs)")}
        if "intake_json" not in cols:
            self.db.execute(
                "ALTER TABLE jobs ADD COLUMN intake_json TEXT NOT NULL DEFAULT '{}'"
            )
        for name, ddl in (
            ("chunks_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("grounding_mode", "TEXT"),
            ("evidence_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("verification_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("render_json", "TEXT NOT NULL DEFAULT '{}'"),
        ):
            if name not in cols:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")

    def add(self, j: Job) -> None:
        with self._lock:
            prev = self.db.execute(
                "SELECT created_at FROM jobs WHERE id=?", (j.id,)
            ).fetchone()
            if j.created_at is not None:
                created = j.created_at
            elif prev is not None:
                created = prev["created_at"]
            else:
                created = time.time()
            self.db.execute(
                """INSERT OR REPLACE INTO jobs
                   (id,user_id,state,lane,egress,urgent,upgrade_eligible,domain,
                    policy_key,model,max_tokens,messages_json,batch_id,answer_local,
                    answer_remote,intake_json,created_at,submitted_at,
                    chunks_json,grounding_mode,evidence_json,verification_json,
                    render_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (j.id, j.user_id, j.state.value, j.lane.value, j.egress.value,
                 int(j.urgent), int(j.upgrade_eligible), j.domain, j.policy_key,
                 j.model, j.max_tokens, j.messages_json, j.batch_id, j.answer_local,
                 j.answer_remote, j.intake_json, created, None,
                 j.chunks_json, j.grounding_mode, j.evidence_json,
                 j.verification_json, j.render_json))
            self.db.commit()

    def _row_to_job(self, r: sqlite3.Row) -> Job:
        keys = r.keys()
        return Job(
            id=r["id"], user_id=r["user_id"], state=JobState(r["state"]),
            lane=Lane(r["lane"]), egress=Egress(r["egress"]),
            urgent=bool(r["urgent"]), upgrade_eligible=bool(r["upgrade_eligible"]),
            domain=r["domain"], policy_key=r["policy_key"], model=r["model"],
            max_tokens=r["max_tokens"], messages_json=r["messages_json"],
            batch_id=r["batch_id"], answer_local=r["answer_local"],
            answer_remote=r["answer_remote"],
            intake_json=r["intake_json"] if "intake_json" in keys else "{}",
            created_at=r["created_at"] if "created_at" in keys else None,
            submitted_at=r["submitted_at"] if "submitted_at" in keys else None,
            chunks_json=(r["chunks_json"] if "chunks_json" in keys else "[]") or "[]",
            grounding_mode=r["grounding_mode"] if "grounding_mode" in keys else None,
            evidence_json=(r["evidence_json"] if "evidence_json" in keys else "[]") or "[]",
            verification_json=(r["verification_json"]
                               if "verification_json" in keys else "{}") or "{}",
            render_json=(r["render_json"] if "render_json" in keys else "{}") or "{}")

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            r = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._row_to_job(r) if r else None

    def by_state(self, *states: JobState) -> list[Job]:
        q = ",".join("?" for _ in states)
        with self._lock:
            rows = self.db.execute(
                f"SELECT * FROM jobs WHERE state IN ({q}) ORDER BY created_at",
                [s.value for s in states]).fetchall()
            return [self._row_to_job(r) for r in rows]

    def count_medical_queued(self) -> int:
        with self._lock:
            return int(self.db.execute(
                """SELECT COUNT(*) FROM jobs WHERE state=? AND
                   (policy_key LIKE 'medical.%' OR policy_key=?)""",
                (JobState.QUEUED.value, "disaster.acute_life_safety"),
            ).fetchone()[0])

    def count(self, *states: JobState) -> int:
        if not states:
            with self._lock:
                return int(self.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])
        q = ",".join("?" for _ in states)
        with self._lock:
            return int(self.db.execute(
                f"SELECT COUNT(*) FROM jobs WHERE state IN ({q})",
                [s.value for s in states]).fetchone()[0])

    def claim_queued(self, limit: int = 4, medical_only: bool = False) -> list[Job]:
        """Oldest first, medical/life-safety first. P8: never drop medical to shed."""
        claimed: list[Job] = []
        with self._lock:
            rows = self.db.execute(
                """SELECT * FROM jobs WHERE state=?
                   ORDER BY CASE
                     WHEN policy_key LIKE 'medical.%' THEN 0
                     WHEN policy_key = 'disaster.acute_life_safety' THEN 0
                     ELSE 1 END, created_at
                   LIMIT 256""",
                (JobState.QUEUED.value,),
            ).fetchall()
            for r in rows:
                if len(claimed) >= limit:
                    break
                key = r["policy_key"] or ""
                is_med = key.startswith("medical.") or key == "disaster.acute_life_safety"
                if medical_only and not is_med:
                    continue
                cur = self.db.execute(
                    "UPDATE jobs SET state=? WHERE id=? AND state=?",
                    (JobState.RETRIEVING.value, r["id"], JobState.QUEUED.value),
                )
                if cur.rowcount:
                    job = self._row_to_job(r)
                    job.state = JobState.RETRIEVING
                    claimed.append(job)
            self.db.commit()
        return claimed

    def set_state(self, job_id: str, state: JobState, **fields) -> None:
        sets, vals = ["state=?"], [state.value]
        for k, v in fields.items():
            sets.append(f"{k}=?"); vals.append(v)
        if state in (JobState.SUBMITTED_REMOTE, JobState.SUBMITTING):
            sets.append("submitted_at=?"); vals.append(time.time())
        vals.append(job_id)
        with self._lock:
            self.db.execute(f"UPDATE jobs SET {','.join(sets)} WHERE id=?", vals)
            self.db.commit()

    def for_user(self, user_id: str) -> list[Job]:
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM jobs WHERE user_id=? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def wipe_user(self, user_id: str) -> int:
        with self._lock:
            cur = self.db.execute("DELETE FROM jobs WHERE user_id=?", (user_id,))
            self.db.commit()
            return int(cur.rowcount)

    def expire_answers(
        self,
        *,
        now: Optional[float] = None,
        ttl_days: float = 30,
        protection_ttl_days: float = 7,
        protection_keys: tuple[str, ...] = ("disaster.protection", "legal.rights"),
    ) -> int:
        """Null out answers past TTL. Jobs remain so the state machine is intact."""
        now = time.time() if now is None else now
        prot = set(protection_keys)
        n = 0
        with self._lock:
            rows = self.db.execute(
                "SELECT id, policy_key, created_at, answer_local FROM jobs"
            ).fetchall()
            for r in rows:
                days = protection_ttl_days if r["policy_key"] in prot else ttl_days
                if r["created_at"] is None:
                    continue
                if r["created_at"] + days * 86400 >= now:
                    continue
                self.db.execute(
                    """UPDATE jobs SET answer_local=NULL, answer_remote=NULL,
                       messages_json='[]' WHERE id=?""",
                    (r["id"],),
                )
                n += 1
            self.db.commit()
        return n


class Backend(Protocol):
    def probe(self) -> bool: ...
    # submit_sync / fetch_results values may be plain text or
    # {"text": str, "excerpts": [{"title","url","text"}, ...]} (I13b).
    def submit_sync(self, job: Job) -> "str | dict": ...
    def submit_batch(self, jobs: list[Job]) -> str: ...
    def poll_batch(self, batch_id: str) -> str: ...
    def fetch_results(self, batch_id: str) -> dict: ...
    def list_assignments(self) -> dict[str, str]: ...   # custom_id -> batch_id


class AnthropicBackend:
    """Real backend: Messages API (sync) + Message Batches API (batch).
    Batch results persist 29 days, so submit and retrieve can be different
    connectivity windows — exactly what an intermittent uplink needs."""

    BASE = "https://api.anthropic.com"

    def __init__(self, api_key: str, version: str = "2023-06-01",
                 probe_model: str = "claude-haiku-4-5-20251001", timeout: float = 20.0):
        self.api_key = api_key; self.version = version
        self.probe_model = probe_model; self.timeout = timeout

    def _headers(self) -> dict:
        return {"x-api-key": self.api_key, "anthropic-version": self.version,
                "content-type": "application/json"}

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(self.BASE + path, data=json.dumps(body).encode(),
                                     headers=self._headers(), method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read())

    def _get(self, path: str) -> bytes:
        req = urllib.request.Request(self.BASE + path, headers=self._headers(), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read()

    def probe(self) -> bool:
        try:
            self._post("/v1/messages", {"model": self.probe_model, "max_tokens": 1,
                                        "messages": [{"role": "user", "content": "ping"}]})
            return True
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            log.info("uplink probe failed: %s", e); return False

    @staticmethod
    def _params_for(job: Job) -> dict:
        """I13: a job WITH on-box chunks runs RAG-over-remote (the chunks are
        already in its messages; no web search — the remote model must answer
        from and cite them). A job with NO on-box source gets web search so
        its evidence can travel back as excerpts."""
        params = {"model": job.model, "messages": job.messages,
                  "max_tokens": job.max_tokens or 4096}
        if not job.chunks:
            params["tools"] = [{"type": "web_search_20250305",
                                "name": "web_search", "max_uses": 3}]
        return params

    @staticmethod
    def _parse_message(resp: dict) -> "str | dict":
        """Text plus I13(b) excerpts: web-search citations carry `cited_text`,
        which is the quoted passage the offline user can actually read."""
        text_parts: list[str] = []
        excerpts: list[dict] = []
        for b in resp.get("content", []):
            if b.get("type") == "text" or "text" in b:
                text_parts.append(b.get("text", ""))
                for c in b.get("citations") or []:
                    quoted = (c.get("cited_text") or "").strip()
                    if quoted:
                        excerpts.append({
                            "title": c.get("title") or "",
                            "url": c.get("url") or "",
                            "text": quoted[:500],
                        })
        text = "".join(text_parts)
        if excerpts:
            return {"text": text, "excerpts": excerpts}
        return text

    def submit_sync(self, job: Job) -> "str | dict":
        resp = self._post("/v1/messages", self._params_for(job))
        return self._parse_message(resp)

    def submit_batch(self, jobs: list[Job]) -> str:
        reqs = [{"custom_id": j.id, "params": self._params_for(j)} for j in jobs]
        return self._post("/v1/messages/batches", {"requests": reqs})["id"]

    def poll_batch(self, batch_id: str) -> str:
        return json.loads(self._get(f"/v1/messages/batches/{batch_id}")).get(
            "processing_status", "unknown")

    def fetch_results(self, batch_id: str) -> dict:
        out: dict = {}
        for line in self._get(f"/v1/messages/batches/{batch_id}/results").decode().splitlines():
            if not line.strip():
                continue
            row = json.loads(line); res = row.get("result", {})
            if res.get("type") == "succeeded":
                out[row["custom_id"]] = self._parse_message(res["message"])
        return out

    def list_assignments(self) -> dict[str, str]:
        """custom_id -> batch_id by listing batches and reading result lines."""
        out: dict[str, str] = {}
        try:
            listing = json.loads(self._get("/v1/messages/batches"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            log.info("list batches failed: %s", e)
            return out
        for batch in listing.get("data") or []:
            bid = batch.get("id")
            if not bid:
                continue
            try:
                raw = self._get(f"/v1/messages/batches/{bid}/results").decode()
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                log.info("batch %s results not readable yet: %s", bid, e)
                continue
            for line in raw.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                cid = row.get("custom_id")
                if cid:
                    out[cid] = bid
        return out


class MockBackend:
    def __init__(self):
        self.online = False
        self._batches = {}
        self._polls = {}
        self._n = 0
        self.submit_calls = 0
        self.sync_calls = 0
        self.crash_after_accept = False
        # I13(b) tests: when set, chunk-less jobs return these excerpts the
        # way a web-search-enabled call would. None keeps legacy plain text.
        self.excerpts_for_chunkless: "list[dict] | None" = None
        # Optional per-job canned answer texts (tests): custom_id -> text.
        self.canned: dict[str, str] = {}

    def probe(self) -> bool:
        return self.online

    def _result(self, job: Job, text: str) -> "str | dict":
        if self.excerpts_for_chunkless is not None and not job.chunks:
            return {"text": text, "excerpts": list(self.excerpts_for_chunkless)}
        return text

    def submit_sync(self, job: Job) -> "str | dict":
        assert self.online
        self.sync_calls += 1
        text = self.canned.get(job.id, f"[SYNC cloud answer for {job.id} / {job.domain}]")
        return self._result(job, text)

    def submit_batch(self, jobs: list[Job]) -> str:
        assert self.online
        self.submit_calls += 1
        self._n += 1
        bid = f"batch_{self._n}"
        self._batches[bid] = list(jobs)
        self._polls[bid] = 0
        if self.crash_after_accept:
            raise ConnectionError("killed mid-submit after provider accepted")
        return bid

    def poll_batch(self, batch_id: str) -> str:
        self._polls[batch_id] = self._polls.get(batch_id, 0) + 1
        return "ended" if self._polls[batch_id] >= 1 else "in_progress"

    def fetch_results(self, batch_id: str) -> dict:
        return {j.id: self._result(
                    j, self.canned.get(j.id, f"[BATCH cloud answer for {j.id} / {j.domain}]"))
                for j in self._batches.get(batch_id, [])}

    def list_assignments(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for bid, jobs in self._batches.items():
            for j in jobs:
                out[j.id] = bid
        return out


REMOTE_ELIGIBLE = (JobState.PROMPT_READY, JobState.ANSWERED_LOCAL)


SUBMITTING_GRACE_S = 120.0


class Dispatcher:
    def __init__(self, store: JobStore, backend: Backend,
                 policies: "Policies | None" = None, max_batch: int = 100_000,
                 spend=None, uplink=None, validator=None):
        self.store = store; self.backend = backend
        self.policies = policies; self.max_batch = max_batch
        self.spend = spend
        self.uplink = uplink
        # I13: remote answers run the same provenance pipeline as local ones,
        # locally, against the job's on-box chunks. Structural checks always;
        # sentence support / cross-check only when a validator with an
        # embedder+retriever is wired (production runtime does).
        self.validator = validator

    def _model_for(self, job: Job) -> str:
        if self.policies is not None:
            try:
                return self.policies.remote_for(job.policy_key)
            except KeyError:
                return job.model
        return job.model

    def _can_afford(self, job: Job) -> bool:
        if self.spend is None:
            return True
        if self.spend.already_recorded(job.id):
            return True
        return self.spend.allow(self._model_for(job))

    def _note_spend(self, job: Job) -> None:
        if self.spend is None or self.spend.already_recorded(job.id):
            return
        self.spend.record(job.id, self._model_for(job))

    # --- egress barrier (H1), consulting policy when available -------------
    def _egress_ok(self, job: Job) -> bool:
        if job.egress is Egress.LOCAL_ONLY:
            return False
        if self.policies is not None:
            return self.policies.egress_allows_remote(job.policy_key, job.egress.value)
        return True

    def _seal_protection_jobs(self) -> None:
        for job in self.store.by_state(*REMOTE_ELIGIBLE):
            if not self._egress_ok(job):
                if job.state is JobState.ANSWERED_LOCAL:
                    self.store.set_state(job.id, JobState.DELIVERED)   # local stands
                else:
                    self.store.set_state(job.id, JobState.EGRESS_BLOCKED)
                log.info("H1 egress barrier: job %s (%s) sealed local-only",
                         job.id, job.domain)

    # --- remote-eligible candidates for a given lane -----------------------
    def _candidates(self, lane: Lane) -> list[Job]:
        out = []
        for j in self.store.by_state(*REMOTE_ELIGIBLE):
            if not self._egress_ok(j):
                continue
            if j.lane is not lane:
                continue
            if j.state is JobState.ANSWERED_LOCAL and not j.upgrade_eligible:
                continue                      # local answer is final; no upgrade
            out.append(j)
        return out

    # --- I7: list-and-match SUBMITTING jobs before sending anything new ----
    def reconcile_submitting(self) -> None:
        stuck = self.store.by_state(JobState.SUBMITTING)
        if not stuck:
            return
        try:
            assignments = self.backend.list_assignments()
        except Exception as e:  # noqa: BLE001
            log.info("list-and-match deferred: %s", e)
            return
        now = time.time()
        for job in stuck:
            bid = assignments.get(job.id)
            if bid:
                self.store.set_state(job.id, JobState.SUBMITTED_REMOTE, batch_id=bid)
                log.info("reconciled SUBMITTING %s -> batch %s (no re-send)", job.id, bid)
                continue
            age = None
            if job.submitted_at:
                age = now - job.submitted_at
            if age is not None and age < SUBMITTING_GRACE_S:
                log.info("job %s still SUBMITTING (%.0fs); waiting to list", job.id, age)
                continue
            revert = (JobState.ANSWERED_LOCAL if job.answer_local
                      else JobState.PROMPT_READY)
            self.store.set_state(job.id, revert)
            log.info("job %s SUBMITTING with no provider match; reverted to %s",
                     job.id, revert.value)

    # --- idempotency: reconcile before sending anything new ----------------
    def reconcile_outstanding_batches(self) -> None:
        outstanding = self.store.by_state(JobState.SUBMITTED_REMOTE, JobState.AWAITING_REMOTE)
        seen: set[str] = set()
        for job in outstanding:
            if not job.batch_id or job.batch_id in seen:
                continue
            seen.add(job.batch_id)
            try:
                status = self.backend.poll_batch(job.batch_id)
            except Exception as e:            # noqa: BLE001
                log.info("poll deferred (%s): %s", job.batch_id, e); continue
            if status != "ended":
                self.store.set_state(job.id, JobState.AWAITING_REMOTE); continue
            for jid, text in self.backend.fetch_results(job.batch_id).items():
                self._deliver_remote(jid, text)

    # --- I13: remote answers carry reachable evidence ----------------------
    @staticmethod
    def _normalize_remote(result) -> tuple[str, list[dict]]:
        """Backends may return plain text or {'text':…, 'excerpts':[…]}."""
        if isinstance(result, dict):
            return str(result.get("text") or ""), list(result.get("excerpts") or [])
        return str(result or ""), []

    def _verify_support_for(self, policy_key: str) -> bool:
        if self.policies is None:
            return False
        try:
            return bool(self.policies.resolve_key(policy_key).verify_support)
        except KeyError:
            return False

    def _crosscheck_medical(self, job: Job, text: str) -> tuple[str, dict]:
        """I13(d): where the box holds related content, score the remote answer
        against it; unmatched sentences get the trust-the-archives flag. This
        is an unverified-against flag, not proven contradiction — wording must
        not overclaim."""
        from librarybox import provenance as prov

        v = self.validator
        if v is None or v.retriever is None or not v.can_check_support():
            return text, {"checked": False, "reason": "no retriever/embedder wired"}
        try:
            intake = json.loads(job.intake_json or "{}")
            parts = [str(x) for x in (intake.get("fields") or {}).values()
                     if str(x).strip()]
            if intake.get("free_text"):
                parts.append(str(intake["free_text"]))
            query = " ".join(parts)
            corpus = tuple(self.policies.resolve_key(job.policy_key).corpus) \
                if self.policies else ()
            related = v.retriever.search(query, corpus) if query and corpus else []
        except Exception as e:  # noqa: BLE001 — cross-check must never block delivery
            log.warning("I13 cross-check errored for %s: %s", job.id, e)
            return text, {"checked": False, "reason": f"error: {e}"}
        if not related:
            return text, {"checked": True, "related": 0, "flagged": []}
        checked, report = prov.support_check(text, related, v.embedder, v.support)
        if report.get("flagged"):
            checked = prov.CROSSCHECK_FLAG + "\n\n" + checked
        report["related"] = len(related)
        return checked, report

    def _postprocess_remote(self, job: Job, text: str,
                            excerpts: list[dict]) -> tuple[str, str, dict, list]:
        """Returns (final_text, grounding_mode, verification, evidence)."""
        from librarybox import provenance as prov

        validator = self.validator or prov.AnswerValidator()
        verify = self._verify_support_for(job.policy_key)
        medical = prov.medical_guard_applies(job.policy_key)
        verification: dict = {}
        chunks = job.chunks
        if chunks:
            # I13(a) RAG-over-remote: same pipeline as a local answer, run
            # locally against the on-box chunks; citations stay on-box.
            mode = prov.REMOTE_ON_LOCAL_SOURCES
            text, verification = validator.process(
                text, chunks, policy_key=job.policy_key, verify_support=verify,
            )
            text = text + "\n\n" + prov.render_sources(chunks)
            return text, mode, verification, []
        if excerpts:
            # I13(b): evidence travels back as quoted excerpts, readable offline.
            mode = prov.REMOTE_WEB_SOURCED
            if medical:
                # I11 at the remote tier: a dose is kept only if quoted
                # verbatim from a returned excerpt; nothing computed survives.
                text, redacted = prov.redact_doses(
                    text, [{"text": str(e.get("text") or "")} for e in excerpts],
                )
                verification["doses_redacted"] = redacted
                text, verification["crosscheck"] = self._crosscheck_medical(job, text)
            text = text + "\n\n" + prov.render_excerpts(excerpts)
            return text, mode, verification, list(excerpts)
        # I13(d): no returnable source — unverified opinion, weakest tier.
        mode = prov.REMOTE_GENERAL
        if medical:
            text, redacted = prov.redact_doses(text, [])
            verification["doses_redacted"] = redacted
            text, verification["crosscheck"] = self._crosscheck_medical(job, text)
            text = prov.UNVERIFIED_REMOTE_MEDICAL_LABEL + "\n\n" + text
        else:
            text = prov.UNVERIFIED_REMOTE_LABEL + "\n\n" + text
        return text, mode, verification, []

    def _deliver_remote(self, job_id: str, result) -> None:
        from librarybox import provenance as prov

        text, excerpts = self._normalize_remote(result)
        job = self.store.get(job_id)
        if job is None:
            log.warning("remote result for unknown job %s dropped", job_id)
            return
        text, mode, verification, evidence = self._postprocess_remote(
            job, text, excerpts,
        )
        merged = json.loads(job.verification_json or "{}")
        if verification:
            merged["remote"] = verification
        # The local render model keeps its own basis, so an upgrade never
        # restates the preliminary answer's evidentiary basis as the remote
        # one's (I13e: both answers stay independently readable).
        renders = json.loads(job.render_json or "{}")
        renders["remote"] = prov.build_render_model(
            text, chunks=job.chunks, report=verification, grounding_mode=mode,
            excerpts=evidence, verify_support=self._verify_support_for(job.policy_key),
        )
        self.store.set_state(
            job_id, JobState.ANSWERED_REMOTE, answer_remote=text,
            grounding_mode=mode, evidence_json=json.dumps(evidence),
            verification_json=json.dumps(merged),
            render_json=json.dumps(renders),
        )
        # I13(e): answer_local is deliberately untouched — the inbox shows the
        # upgrade next to the preliminary answer with both sets of sources.
        self.store.set_state(job_id, JobState.DELIVERED)
        log.info("delivered remote answer for %s (%s)", job_id, mode)

    # --- sync lane ---------------------------------------------------------
    def _uplink_ok(self, job: Job) -> bool:
        if self.uplink is None:
            return True
        urgent = False
        if self.policies is not None:
            try:
                urgent = bool(self.policies.resolve_key(job.policy_key).urgent_escalation)
            except KeyError:
                urgent = bool(job.urgent)
        self.uplink.tick()
        return self.uplink.can_send(urgent_escalation=urgent)

    def drain_sync_lane(self) -> None:
        for job in self._candidates(Lane.SYNC):
            if not self._uplink_ok(job):
                log.info("uplink: deferring sync %s", job.id)
                continue
            if not self._can_afford(job):
                log.info("spend cap: skipping sync %s (local answer stands)", job.id)
                continue
            try:
                text = self.backend.submit_sync(job)
            except Exception as e:            # noqa: BLE001
                log.info("sync submit failed for %s, will retry: %s", job.id, e); continue
            self._note_spend(job)
            if self.uplink is not None:
                self.uplink.note_remote()
            self._deliver_remote(job.id, text)

    # --- batch lane --------------------------------------------------------
    def submit_batch_lane(self) -> None:
        candidates = self._candidates(Lane.BATCH)
        if not candidates:
            return
        assert all(c.egress is not Egress.LOCAL_ONLY for c in candidates), \
            "H1 VIOLATION: local_only job in batch candidates"
        from librarybox.spend import estimate_usd
        payable = []
        pending = 0.0
        for j in candidates:
            if not self._uplink_ok(j):
                log.info("uplink: deferring batch %s", j.id)
                continue
            model = self._model_for(j)
            if self.spend is not None and not self.spend.already_recorded(j.id):
                if not self.spend.allow(model, pending=pending):
                    log.info("spend cap: skipping batch %s (local answer stands)", j.id)
                    continue
                pending += estimate_usd(model)
            payable.append(j)
        if not payable:
            return
        for chunk in _chunks(payable, self.max_batch):
            for j in chunk:
                self.store.set_state(j.id, JobState.SUBMITTING)
            try:
                batch_id = self.backend.submit_batch(chunk)
            except Exception as e:            # noqa: BLE001
                # Do NOT revert. Provider may have accepted. Next pass list-and-matches.
                log.info("batch submit failed; leaving SUBMITTING for reconcile: %s", e)
                continue
            for j in chunk:
                self._note_spend(j)
                self.store.set_state(j.id, JobState.SUBMITTED_REMOTE, batch_id=batch_id)
            if self.uplink is not None:
                self.uplink.note_remote()
            log.info("submitted batch %s with %d jobs", batch_id, len(chunk))

    def expire_stale_upgrades(self) -> None:
        """A3: queued remote upgrades older than queue_max_age_h become local-final."""
        if self.uplink is None:
            return
        max_age = self.uplink.queue_max_age_h * 3600
        now = time.time()
        for job in self.store.by_state(JobState.ANSWERED_LOCAL, JobState.PROMPT_READY):
            created = job.created_at or now
            if now - created <= max_age:
                continue
            if job.state is JobState.ANSWERED_LOCAL:
                self.store.set_state(job.id, JobState.DELIVERED)
            else:
                self.store.set_state(job.id, JobState.REFUSED)
            log.info("A3: job %s expired from uplink queue (age)", job.id)

    def run_once(self) -> None:
        self._seal_protection_jobs()
        self.expire_stale_upgrades()
        self.reconcile_submitting()
        self.reconcile_outstanding_batches()
        if not self.backend.probe():
            log.info("uplink not reachable; local answers already stand"); return
        self.drain_sync_lane()
        self.submit_batch_lane()

    def run_forever(self, interval: float = 30.0, backoff_max: float = 900.0):
        delay = interval
        while True:
            try:
                before = self._pending_remote(); self.run_once(); after = self._pending_remote()
                delay = interval if after < before else min(delay * 1.5, backoff_max)
            except Exception:                 # noqa: BLE001
                log.exception("dispatcher pass errored; backing off")
                delay = min(delay * 1.5, backoff_max)
            time.sleep(delay)

    def _pending_remote(self) -> int:
        return len(self.store.by_state(JobState.SUBMITTED_REMOTE, JobState.AWAITING_REMOTE))


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# --- self-test ---------------------------------------------------------------
def _seed(store: JobStore) -> None:
    m = json.dumps([{"role": "user", "content": "..."}])
    def J(**k):  # noqa: E306
        return Job(messages_json=m, **k)
    for j in [
        J(id="med-1", user_id="u1", state=JobState.PROMPT_READY, lane=Lane.SYNC,
          egress=Egress.CONSENTED, urgent=True, upgrade_eligible=False,
          domain="medical/triage", policy_key="medical.triage",
          model="claude-opus-4-8", max_tokens=None),
        J(id="prot-1", user_id="u2", state=JobState.PROMPT_READY, lane=Lane.SYNC,
          egress=Egress.LOCAL_ONLY, urgent=True, upgrade_eligible=False,
          domain="disaster/protection", policy_key="disaster.protection",
          model="local", max_tokens=None),
        J(id="prot-2", user_id="u3", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
          egress=Egress.LOCAL_ONLY, urgent=False, upgrade_eligible=True,
          domain="legal/rights", policy_key="legal.rights", model="local",
          max_tokens=None, answer_local="[local rights info]"),
        J(id="agri-1", user_id="u4", state=JobState.PROMPT_READY, lane=Lane.BATCH,
          egress=Egress.OPEN, urgent=False, upgrade_eligible=False,
          domain="agricultural/general", policy_key="agricultural.general",
          model="claude-sonnet-5", max_tokens=1024),
        J(id="eng-1", user_id="u5", state=JobState.ANSWERED_LOCAL, lane=Lane.BATCH,
          egress=Egress.OPEN, urgent=False, upgrade_eligible=True,
          domain="engineering/safety_critical", policy_key="engineering.safety_critical",
          model="claude-opus-4-8", max_tokens=None,
          answer_local="[local: formula + reference, no computed number]"),
    ]:
        store.add(j)


def _dump(store: JobStore) -> None:
    for r in store.db.execute(
            "SELECT id,state,lane,egress,domain FROM jobs ORDER BY id").fetchall():
        print(f"  {r['id']:8} {r['state']:16} {r['lane']:5} {r['egress']:11} {r['domain']}")


def _selftest() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    store = JobStore(":memory:"); backend = MockBackend()
    pol = Policies.load() if Policies else None
    disp = Dispatcher(store, backend, policies=pol)
    _seed(store)
    print("\n--- pass 1: uplink OFFLINE ---"); backend.online = False
    disp.run_once(); _dump(store)
    print("\n--- pass 2: uplink ONLINE (submit) ---"); backend.online = True
    disp.run_once(); _dump(store)
    print("\n--- pass 3: uplink ONLINE (reconcile) ---")
    disp.run_once(); _dump(store)
    assert any(j.id == "prot-1" for j in store.by_state(JobState.EGRESS_BLOCKED))
    p2 = [j for j in store.by_state(JobState.DELIVERED) if j.id == "prot-2"]
    assert p2 and p2[0].answer_remote is None, "prot-2 must keep local answer only"
    med = [j for j in store.by_state(JobState.DELIVERED) if j.id == "med-1"]
    assert med and "SYNC" in (med[0].answer_remote or "")
    for jid in ("agri-1", "eng-1"):
        j = [x for x in store.by_state(JobState.DELIVERED) if x.id == jid]
        assert j and "BATCH" in (j[0].answer_remote or "")
    print("\nAll invariants held: H1 egress barrier + lane routing correct.")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        raise SystemExit(_selftest())
    print("Import this module and wire a real Backend, or run --selftest.")
