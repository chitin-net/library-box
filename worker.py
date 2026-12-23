#!/usr/bin/env python3
"""
worker.py — the retrieval + local-answer half of the Library Box pipeline.

For each submitted intake it:
  1. runs the DETERMINISTIC pre-LLM classifiers (life-safety short-circuit;
     protection marker => clamp egress to local_only) — safety property H1/intake
  2. resolves the domain policy profile (policy.py / policies.yaml)
  3. retrieves against the profile's corpus (domain-filtered vector search)
  4. enforces GROUNDING: empty retrieval + ground_or_refuse => REFUSED
  5. enforces H2: refuse_to_compute => local answer is reference material only,
     never a computed number; the number is left for a capable remote tier
  6. composes the prompt (guardrailed system scaffold + structured fields +
     retrieved chunks with provenance) and produces the T0/T1 local answer
  7. writes the job into the state the dispatcher consumes, with egress/lane/
     upgrade fields set from policy (and consent)

Retriever and local model are behind interfaces; mocks here make the pipeline
runnable. Production wiring is `librarybox.retrieve.QdrantRetriever` (same
embedder as the indexer, I5) and `librarybox.local_model.OllamaLocalModel`.

Run `python3 worker.py --selftest` for an END-TO-END demo: worker produces jobs,
then the dispatcher (mock backend, online) drains them.
"""
from __future__ import annotations

import argparse
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Optional, Protocol

from policy import Policies, Profile
from dispatcher import (Job, JobState, JobStore, Lane, Egress,
                        Dispatcher, MockBackend)
from librarybox.i18n import (
    DEFAULT_LANGUAGE, NullTranslator, Translator,
    local_translation_allowed, normalize_language,
)
from librarybox.provenance import (
    DOSING_PREAMBLE, LOCAL_ARCHIVE, LOCAL_GENERAL, NOT_FROM_DEVICE_LABEL,
    STANDIN_RETRIEVAL_LABEL, AnswerValidator, build_render_model, chunk_dicts,
    render_sources,
)

log = logging.getLogger("worker")


# --- data in --------------------------------------------------------------
@dataclass
class Intake:
    user_id: str
    domain: str
    subintent: str
    fields: dict                      # structured form fields
    free_text: str = ""              # optional free-text box
    consent_egress: bool = False     # user ticked "may send off-box if needed"
    language: str = DEFAULT_LANGUAGE

    def to_json(self) -> str:
        return json.dumps({
            "user_id": self.user_id, "domain": self.domain,
            "subintent": self.subintent, "fields": self.fields,
            "free_text": self.free_text, "consent_egress": self.consent_egress,
            "language": self.language,
        })

    @classmethod
    def from_json(cls, raw: str) -> "Intake":
        d = json.loads(raw or "{}")
        return cls(
            user_id=d.get("user_id", ""),
            domain=d.get("domain", ""),
            subintent=d.get("subintent", ""),
            fields=d.get("fields") or {},
            free_text=d.get("free_text") or "",
            consent_egress=bool(d.get("consent_egress")),
            language=normalize_language(d.get("language")),
        )


# --- retrieval interface --------------------------------------------------
@dataclass
class Chunk:
    text: str
    source_zim: str
    article_title: str
    section_path: str
    zim_article_url: str


class Retriever(Protocol):
    def search(self, query: str, corpus: tuple, top_k: int = 6) -> list[Chunk]: ...


class LocalModel(Protocol):
    def generate(self, messages: list, max_tokens: Optional[int]) -> str: ...


# --- mocks (replace with MiniLM+Qdrant / Ollama) --------------------------
class MockRetriever:
    """Returns a canned hit unless the query says 'obscure' — that yields an
    empty result so we can exercise ground-or-refuse."""
    def search(self, query: str, corpus: tuple, top_k: int = 6) -> list[Chunk]:
        if "obscure" in query.lower():
            return []
        src = corpus[0] if corpus else "simple_wikipedia"
        return [Chunk(
            text=f"(retrieved passage from {src} relevant to: {query[:40]})",
            source_zim=f"{src}.zim", article_title="Relevant Article",
            section_path="Overview", zim_article_url=f"/kiwix/{src}/A/Relevant")]


class MockLocalModel:
    def generate(self, messages: list, max_tokens: Optional[int]) -> str:
        return "[local model answer grounded in retrieved passages]"


# --- the worker -----------------------------------------------------------
class Worker:
    def __init__(self, store: JobStore, policies: Policies,
                 retriever: Retriever, local_model: LocalModel,
                 translator: Translator | None = None,
                 validator: AnswerValidator | None = None,
                 degraded_retrieval: bool = False):
        self.store = store; self.policies = policies
        self.retriever = retriever; self.local = local_model
        self.translator = translator or NullTranslator()
        # Structural provenance (I11 guard, I12 citations/envelope/labels) runs
        # even without an embedder; runtime wiring adds sentence support (I12d).
        self.validator = validator or AnswerValidator()
        # True on a portal-only box: retrieval ran on a stand-in embedder, so
        # EVERY answer says so — refusing the unsafe domains is not enough when
        # the domains it still answers look indistinguishable from healthy ones.
        self.degraded_retrieval = degraded_retrieval

    def enqueue(self, intake: Intake) -> str:
        """Persist a QUEUED job and return immediately (HTTP must not wait on generation)."""
        job_id = uuid.uuid4().hex[:8]
        self.store.add(Job(
            id=job_id, user_id=intake.user_id, state=JobState.QUEUED,
            lane=Lane.BATCH, egress=Egress.OPEN,  # placeholders; run_job overwrites
            urgent=False, upgrade_eligible=False,
            domain=f"{intake.domain}/{intake.subintent}",
            policy_key=f"{intake.domain}.{intake.subintent}",
            model="", max_tokens=None, messages_json="[]",
            intake_json=intake.to_json(),
        ))
        log.info("job %s: QUEUED %s.%s", job_id, intake.domain, intake.subintent)
        return job_id

    def process(self, intake: Intake) -> str:
        """Sync path for tests/selftest: enqueue then run now."""
        job_id = self.enqueue(intake)
        job = self.store.get(job_id)
        assert job is not None
        self.run_job(job)
        return job_id

    def run_job(self, job: Job) -> None:
        intake = Intake.from_json(job.intake_json)
        job_id = job.id
        domain, subintent = intake.domain, intake.subintent
        if job.state is JobState.QUEUED:
            self.store.set_state(job_id, JobState.RETRIEVING)

        # 1. deterministic pre-LLM classification -------------------------
        blob = " ".join(str(v) for v in intake.fields.values()) + " " + intake.free_text
        protection_hit = self.policies.match_protection(blob)
        life_safety_hit = self.policies.match_life_safety(blob)
        if life_safety_hit:
            domain, subintent = "disaster", "acute_life_safety"   # short-circuit
            log.info("job %s: life-safety marker '%s' -> %s.%s",
                     job_id, life_safety_hit, domain, subintent)

        prof: Profile = self.policies.resolve(domain, subintent)

        # protection clamp (H1 at intake): overrides policy egress, kills upgrade
        egress = prof.egress
        upgrade = prof.upgrade_eligible
        if protection_hit:
            egress = "local_only"; upgrade = False
            log.info("job %s: protection marker '%s' -> egress clamped local_only",
                     job_id, protection_hit)
        # consent gate: a 'consented' profile with no consent cannot leave the box
        if egress == "consented" and not intake.consent_egress:
            egress = "local_only"
            log.info("job %s: no egress consent -> treated local_only", job_id)

        # I11: deterministic dosing detection on medical jobs (life-safety
        # short-circuit wins over dosing — a person not breathing needs the
        # first-aid procedure now; the output guard still covers that answer).
        dosing_hit = None
        if domain == "medical":
            dosing_hit = self.policies.match_dosing(blob)
            if not dosing_hit and str(intake.fields.get("dose_question") or "").strip():
                dosing_hit = "dose_question field"
            if dosing_hit:
                # Reference-only, never computed, never escalated — unlike
                # engineering/agricultural dosing, medical-to-layperson has no
                # escalate-to-compute path at any tier.
                upgrade = False
                log.info("job %s: I11 dosing intent '%s' -> reference-only, "
                         "no escalation", job_id, dosing_hit)

        # 2/3. retrieve (domain-filtered) ---------------------------------
        query = self._compose_query(intake)
        chunks = self.retriever.search(query, prof.corpus)

        # 4. grounding: empty + ground_or_refuse => refuse ----------------
        if not chunks and prof.grounding == "ground_or_refuse":
            refusal = ("No relevant information was found in the offline archives "
                       "for this question.")
            if self.degraded_retrieval:
                refusal = STANDIN_RETRIEVAL_LABEL + "\n\n" + refusal
            self._write(job_id, intake, prof, egress, upgrade,
                        state=JobState.REFUSED, answer_local=refusal,
                        domain=domain, subintent=subintent)
            log.info("job %s: REFUSED (ground-or-refuse, empty retrieval)", job_id)
            return job_id

        # 5/6. compose prompt + produce local answer ----------------------
        policy_key = f"{domain}.{subintent}"
        messages = self._compose_prompt(intake, prof, chunks)
        verification: dict = {}
        if dosing_hit:
            # I11: the archive's own dosing reference, cited — no model call.
            answer_local = DOSING_PREAMBLE
            verification["dosing_path"] = dosing_hit
        elif prof.refuse_to_compute:
            # H2: never emit a computed number locally — hand back references.
            answer_local = self._reference_only(chunks)
            log.info("job %s: H2 refuse-to-compute -> local reference only", job_id)
        else:
            answer_local = self.local.generate(messages, prof.max_tokens)
            # I11 guard + I12 citations + I12(d) support, on the model's text.
            answer_local, report = self.validator.process(
                answer_local, chunks, policy_key=policy_key,
                verify_support=prof.verify_support,
            )
            verification.update(report)
        answer_local = self._maybe_translate(answer_local, intake.language, policy_key)

        # I12(b)/(e): structural source envelope, or the no-source label.
        if chunks:
            answer_local = answer_local + "\n\n" + render_sources(chunks)
            grounding_mode = LOCAL_ARCHIVE
        else:
            answer_local = NOT_FROM_DEVICE_LABEL + "\n\n" + answer_local
            grounding_mode = LOCAL_GENERAL
        # Leads, because it qualifies everything under it.
        if self.degraded_retrieval:
            answer_local = STANDIN_RETRIEVAL_LABEL + "\n\n" + answer_local

        # 7. decide remote intent + terminal/eligible state ---------------
        wants_remote = (upgrade and egress != "local_only"
                        and prof.local_sufficiency in ("preliminary_only", "escalate"))
        lane = Lane.SYNC if prof.urgent else Lane.BATCH
        if wants_remote:
            state = JobState.ANSWERED_LOCAL          # delivered locally, may upgrade
        else:
            state = JobState.DELIVERED               # local answer is final
        render = build_render_model(
            answer_local, chunks=chunks, report=verification,
            grounding_mode=grounding_mode, verify_support=prof.verify_support,
            degraded_retrieval=self.degraded_retrieval,
        )
        self._write(job_id, intake, prof, egress, upgrade, state=state,
                    answer_local=answer_local, lane=lane, messages=messages,
                    domain=domain, subintent=subintent, chunks=chunks,
                    grounding_mode=grounding_mode,
                    verification={"local": verification} if verification else {},
                    render={"local": render})
        log.info("job %s: %s.%s -> %s (lane=%s egress=%s upgrade=%s mode=%s)",
                 job_id, domain, subintent, state.value, lane.value, egress,
                 upgrade, grounding_mode)
        return job_id

    # --- helpers ----------------------------------------------------------
    def _maybe_translate(self, text: str, language: str, policy_key: str) -> str:
        lang = normalize_language(language)
        if not text or lang == DEFAULT_LANGUAGE:
            return text
        if not local_translation_allowed(policy_key):
            log.info("I10: local translation blocked for %s (lang=%s)", policy_key, lang)
            return text
        return self.translator.translate(text, lang)

    def _compose_query(self, intake: Intake) -> str:
        # Values only — field names ("symptom", "age") dilute a small embedder
        # and are not what the corpus talks about. e5 still sees the content.
        parts = [str(v) for v in intake.fields.values() if str(v).strip()]
        if intake.free_text:
            parts.append(intake.free_text)
        return " ".join(parts)

    def _compose_prompt(self, intake: Intake, prof: Profile,
                        chunks: list[Chunk]) -> list:
        cites = "\n".join(
            f"[{i+1}] {c.article_title} > {c.section_path} ({c.source_zim}) "
            f"{c.zim_article_url}\n{c.text}" for i, c in enumerate(chunks))
        system = (
            "You answer strictly from the provided offline archive passages. "
            "Cite each claim with its [n]. If the passages do not support an "
            "answer, say so. Present information from the archives, not a "
            "diagnosis or verdict."
        )
        if prof.error_severity == "catastrophic":
            system += (" This is a high-stakes topic: include an explicit "
                       "'when to seek in-person help' note; do not omit safety caveats.")
        user = (f"Structured intake:\n"
                + "\n".join(f"- {k}: {v}" for k, v in intake.fields.items())
                + (f"\n- note: {intake.free_text}" if intake.free_text else "")
                + f"\n\nArchive passages:\n{cites if chunks else '(none retrieved)'}")
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    def _reference_only(self, chunks: list[Chunk]) -> str:
        refs = "; ".join(f"{c.article_title} ({c.source_zim})" for c in chunks)
        return ("A precise figure is not computed on the offline device for "
                "safety. Relevant reference material: " + (refs or "none") +
                ". A reviewed figure will follow if a connection becomes available.")

    def _write(self, job_id, intake, prof, egress, upgrade, *, state,
               answer_local, lane: Lane = Lane.BATCH, messages=None,
               domain=None, subintent=None, chunks=None, grounding_mode=None,
               verification=None, render=None):
        # Use the post-classifier domain (life-safety / protection may have forked).
        d = domain or intake.domain
        s = subintent or intake.subintent
        self.store.add(Job(
            id=job_id, user_id=intake.user_id, state=state, lane=lane,
            egress=Egress(egress), urgent=prof.urgent, upgrade_eligible=upgrade,
            domain=f"{d}/{s}",
            policy_key=f"{d}.{s}",
            model=prof.remote_model, max_tokens=prof.max_tokens,
            messages_json=json.dumps(messages or []), answer_local=answer_local,
            intake_json=intake.to_json(),
            chunks_json=json.dumps(chunk_dicts(chunks or [])),
            grounding_mode=grounding_mode,
            verification_json=json.dumps(verification or {}),
            render_json=json.dumps(render or {})))


# --- end-to-end self-test -------------------------------------------------
def _selftest() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    store = JobStore(":memory:"); pol = Policies.load()
    worker = Worker(store, pol, MockRetriever(), MockLocalModel())

    intakes = [
        # a. medical triage, consented, retrievable -> local preliminary + sync upgrade
        Intake("u1", "medical", "triage",
               {"symptom": "high fever 3 days", "age": 34}, consent_egress=True),
        # b. medical triage, no retrieval hit -> REFUSED (ground-or-refuse)
        Intake("u2", "medical", "triage",
               {"symptom": "obscure rare condition xyz"}, consent_egress=True),
        # c. life-safety marker in free text -> short-circuit, instant local
        Intake("u3", "medical", "routine",
               {"symptom": "collapsed"}, free_text="he is not breathing"),
        # d. protection marker -> egress clamped local_only, no remote
        Intake("u4", "legal", "rights",
               {"question": "documents"}, free_text="we are hiding from soldiers"),
        # e. agricultural general -> local sufficient, DELIVERED (no remote)
        Intake("u5", "agricultural", "general", {"crop": "maize", "issue": "leaf spots"}),
        # f. agricultural dosing -> H2 reference-only + batch upgrade
        Intake("u6", "agricultural", "dosing", {"chemical": "X", "target": "aphids"}),
        # g. engineering safety-critical -> H2 reference-only + batch upgrade
        Intake("u7", "engineering", "safety_critical", {"member": "roof beam", "span": "4m"}),
        # h. general info -> parametric ok, DELIVERED local
        Intake("u8", "general", "info", {"question": "what is a solar panel"}),
    ]
    ids = {i.user_id: worker.process(i) for i in intakes}

    print("\n--- after worker (local answers produced) ---"); _dump(store)

    backend = MockBackend(); backend.online = True
    disp = Dispatcher(store, backend, policies=pol)
    disp.run_once(); disp.run_once()  # submit, then reconcile
    print("\n--- after dispatcher (uplink online) ---"); _dump(store)

    # invariants
    def byid(jid): return next(j for j in store.by_state(*list(JobState)) if j.id == jid)
    assert byid(ids["u2"]).state is JobState.REFUSED
    prot = byid(ids["u4"])
    assert prot.egress is Egress.LOCAL_ONLY and prot.answer_remote is None \
        and prot.state is JobState.DELIVERED, "protection stays local, no remote"
    ls = byid(ids["u3"])
    assert ls.policy_key == "disaster.acute_life_safety"
    assert ls.state is JobState.DELIVERED and ls.answer_remote is None, "life-safety instant local"
    med = byid(ids["u1"])
    assert "SYNC" in (med.answer_remote or ""), "medical upgraded via sync"
    for u in ("u6", "u7"):
        j = byid(ids[u])
        assert "BATCH" in (j.answer_remote or ""), f"{u} upgraded via batch"
        assert "not computed" in (j.answer_local or ""), f"{u} local is reference-only (H2)"
    assert byid(ids["u5"]).answer_remote is None, "agri general is local-final"
    assert byid(ids["u8"]).answer_remote is None, "general info is local-final"
    print("\nEnd-to-end invariants held: classifiers, grounding, H1, H2, lanes.")
    return 0


def _dump(store: JobStore) -> None:
    for r in store.db.execute(
            "SELECT id,user_id,state,lane,egress,domain FROM jobs ORDER BY user_id").fetchall():
        print(f"  {r['user_id']} {r['state']:15} {r['lane']:5} {r['egress']:11} {r['domain']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--selftest", action="store_true")
    if ap.parse_args().selftest:
        raise SystemExit(_selftest())
    print("Import Worker, wire a real Retriever + LocalModel, or run --selftest.")
