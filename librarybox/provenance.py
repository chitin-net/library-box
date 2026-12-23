"""I11/I12/I13 answer provenance: dose guard, citations, support, labels.

A small model cannot be trusted to self-cite, and a remote model's citations
may point at things the offline user cannot reach. So provenance is enforced
STRUCTURALLY, on the answer text, deterministically:

  * I11 output guard — a dose-like pattern (number adjacent to a clinical
    unit) in a medical answer is redacted unless that exact dose text appears
    verbatim in a retrieved chunk (then it is the archive's own dosing
    reference, which is permitted — I11 forbids computed numbers, not quoted
    source tables).
  * I12(b) source envelope — every answer with retrieval carries the retrieved
    chunks' title/section + on-box Kiwix link, numbered to match [n] markers.
  * I12(c) citation validation — [n] markers that do not map to a retrieved
    chunk are stripped and reported.
  * I12(d) sentence support — for verify_support profiles, each sentence is
    scored (e5 cosine) against its cited chunk (or the best chunk when
    uncited); below-threshold sentences are flagged inline, not silently
    deleted — deleting mid-answer can invert meaning ("do not give X").
  * I12(e)/I13(c,d) labels — answers with no on-box basis are labeled, never
    presented as archive-backed; every answer carries a grounding mode.

Provenance makes answers checkable, not correct: the flags and links exist so
a human can confirm against the primary source, and the wording here must
never imply that a citation validates the claim.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional, Sequence

log = logging.getLogger("librarybox.provenance")

# --- grounding modes (I13c; local_general covers the local parametric case,
# which the four remote-facing modes do not) --------------------------------
LOCAL_ARCHIVE = "local_archive"
LOCAL_GENERAL = "local_general"
REMOTE_ON_LOCAL_SOURCES = "remote_on_local_sources"
REMOTE_WEB_SOURCED = "remote_web_sourced"
REMOTE_GENERAL = "remote_general"

GROUNDING_MODES = (
    LOCAL_ARCHIVE, LOCAL_GENERAL,
    REMOTE_ON_LOCAL_SOURCES, REMOTE_WEB_SOURCED, REMOTE_GENERAL,
)

# --- display tiers + segment support states (render-model contract) ---------
# The portal renders these; it never re-splits or re-parses answer text, so the
# display can never drift from what the verifier actually decided.
BASIS_GROUNDED = "grounded"
BASIS_WEAK_SOURCED = "weak_sourced"
BASIS_WEAKEST = "weakest"

BASIS_BY_MODE = {
    LOCAL_ARCHIVE: BASIS_GROUNDED,
    REMOTE_ON_LOCAL_SOURCES: BASIS_GROUNDED,
    REMOTE_WEB_SOURCED: BASIS_WEAK_SOURCED,
    REMOTE_GENERAL: BASIS_WEAKEST,
    LOCAL_GENERAL: BASIS_WEAKEST,
}

SUPPORT_OK = "ok"                  # neutral — the visual form of staying silent
SUPPORT_ADVISORY = "advisory"      # cosine says: may not be supported, go check
# Part of the contract from today so the front end needs no change when the
# entailment verifier lands. NOTHING emits this yet — cosine similarity cannot
# distinguish "unsupported" from "contradicted", and claiming otherwise would
# be a safety lie. Sentence support stays ADVISORY (a hint to go check the
# source), never a gate that suppresses an answer.
SUPPORT_CONTRADICTED = "contradicted"

SUPPORT_STATES = (SUPPORT_OK, SUPPORT_ADVISORY, SUPPORT_CONTRADICTED)

# --- fixed labels (checkability wording: never "verified correct") ----------
SOURCES_HEADER = "Sources on this device:"
EXCERPTS_HEADER = "Supporting excerpts returned with this answer:"
NOT_FROM_DEVICE_LABEL = (
    "[Not from a source on this device — this comes from the AI model's "
    "general knowledge, not the offline archives.]"
)
# A portal-only box still answers the domains it is allowed to answer, and
# those answers are searched with a STAND-IN embedder. Refusing the unsafe
# domains is not enough on its own: without this, everything the box does
# answer looks identical to an answer from a properly indexed box.
STANDIN_RETRIEVAL_LABEL = (
    "[Limited search on this device — this box is set up without its full "
    "search model, so it may have missed material in the archives that a "
    "complete box would have found. What is quoted below is really in the "
    "sources; what is missing may not be.]"
)
UNVERIFIED_REMOTE_LABEL = (
    "[Unverified — this online answer returned no source that can be checked "
    "from this device. Treat it as opinion, not reference.]"
)
UNVERIFIED_REMOTE_MEDICAL_LABEL = (
    "[Unverified — this online answer returned no source that can be checked "
    "from this device. It does NOT carry the authority of the offline medical "
    "archives. Confirm with a health worker before acting on it.]"
)
CROSSCHECK_FLAG = (
    "[Note: parts of this online answer could not be matched to the offline "
    "medical archives on this device (e.g. Hesperian/WikiMed). Where they "
    "differ, trust the archives and confirm with a health worker.]"
)
DOSE_WITHHELD = "[amount withheld — see the cited source and confirm with a health worker]"
UNSUPPORTED_FLAG = " [⚠ not verified against the cited source]"

DOSING_PREAMBLE = (
    "Medicine amounts are not calculated on this device or by the online "
    "service. Below is the archive's own dosing reference — match it to the "
    "patient's weight/age yourself and confirm with a health worker."
)

# Keys the I11 output guard covers: all medical content, incl. first aid.
_MEDICAL_KEY_RE = re.compile(r"^medical\.|^disaster\.acute_life_safety$")

# Number (or range) adjacent to a clinical unit. Deliberately clinical-only:
# "3 days", "30 compressions", "100 per minute" must not match.
_DOSE_UNITS = (
    r"(?:mg|mcg|µg|ug|iu|ml|mL|cc|g|kg|units?|tablets?|pills?|capsules?|"
    r"drops?|tsp|teaspoons?|tbsp|tablespoons?|ampoules?|vials?|sachets?)"
)
DOSE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?(?:\s*(?:-|–|to)\s*\d+(?:[.,]\d+)?)?\s*"
    + _DOSE_UNITS + r"(?:\s*/\s*(?:kg|day|dose|hour|hr))?\b",
    re.IGNORECASE,
)

CITATION_RE = re.compile(r"\[(\d{1,3})\]")

_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def medical_guard_applies(policy_key: str) -> bool:
    return bool(_MEDICAL_KEY_RE.match(policy_key or ""))


def _chunk_get(chunk, key: str) -> str:
    if isinstance(chunk, dict):
        return str(chunk.get(key) or "")
    return str(getattr(chunk, key, "") or "")


def chunk_dicts(chunks: Sequence) -> list[dict]:
    """Normalize worker Chunks / dicts into the persisted chunks_json shape."""
    return [{
        "text": _chunk_get(c, "text"),
        "source_zim": _chunk_get(c, "source_zim"),
        "article_title": _chunk_get(c, "article_title"),
        "section_path": _chunk_get(c, "section_path"),
        "zim_article_url": _chunk_get(c, "zim_article_url"),
    } for c in chunks]


# --- I11 output guard -------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower())


def redact_doses(text: str, chunks: Sequence) -> tuple[str, list[str]]:
    """Redact dose-like patterns not present verbatim in a retrieved chunk.

    Returns (guarded_text, redacted_matches). A dose string that appears in
    the retrieved archive text is the source's own reference and is kept.
    """
    if not text:
        return text, []
    corpus = _norm(" \n ".join(_chunk_get(c, "text") for c in chunks))
    redacted: list[str] = []

    def _sub(m: re.Match) -> str:
        if _norm(m.group(0)) in corpus:
            return m.group(0)
        redacted.append(m.group(0))
        return DOSE_WITHHELD

    guarded = DOSE_RE.sub(_sub, text)
    if redacted:
        guarded += (
            "\n\n[One or more medicine amounts were withheld: this device does "
            "not compute doses (I11). Use the cited source's own table and "
            "confirm with a health worker.]"
        )
        log.warning("I11 output guard redacted %d dose pattern(s): %s",
                    len(redacted), redacted)
    return guarded, redacted


# --- I12(b) source envelope -------------------------------------------------

def sources_list(chunks: Sequence) -> list[dict]:
    out = []
    for i, c in enumerate(chunk_dicts(chunks), start=1):
        out.append({
            "n": i,
            "article_title": c["article_title"],
            "section_path": c["section_path"],
            "source_zim": c["source_zim"],
            "zim_article_url": c["zim_article_url"],
        })
    return out


def render_sources(chunks: Sequence) -> str:
    lines = [SOURCES_HEADER]
    for s in sources_list(chunks):
        title = s["article_title"] or "(untitled)"
        section = f" › {s['section_path']}" if s["section_path"] else ""
        link = s["zim_article_url"] or ""
        lines.append(f"[{s['n']}] {title}{section} — {link}")
    return "\n".join(lines)


def render_excerpts(excerpts: Sequence[dict]) -> str:
    lines = [EXCERPTS_HEADER]
    for i, e in enumerate(excerpts, start=1):
        title = str(e.get("title") or e.get("url") or "(source)")
        quote = str(e.get("text") or "").strip()
        lines.append(f"(w{i}) {title}: “{quote}”")
    return "\n".join(lines)


# --- I12(c) citation validation ---------------------------------------------

def validate_citations(text: str, n_chunks: int) -> tuple[str, dict]:
    """Strip [n] markers that do not map to a retrieved chunk (1..n_chunks)."""
    valid: set[int] = set()
    invalid: set[int] = set()

    def _sub(m: re.Match) -> str:
        n = int(m.group(1))
        if 1 <= n <= n_chunks:
            valid.add(n)
            return m.group(0)
        invalid.add(n)
        return ""

    cleaned = CITATION_RE.sub(_sub, text or "")
    if invalid:
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
        log.warning("I12: stripped invalid citation markers %s (have %d chunks)",
                    sorted(invalid), n_chunks)
    report = {
        "valid": sorted(valid),
        "invalid_stripped": sorted(invalid),
    }
    return cleaned, report


# --- I12(d) sentence support ------------------------------------------------

def split_sentences(text: str) -> list[str]:
    out = []
    for para in (text or "").splitlines():
        para = para.strip()
        if not para:
            continue
        if para.startswith("[") or para.startswith(SOURCES_HEADER):
            continue  # labels/envelope, not model claims
        out.extend(s.strip() for s in _SENT_SPLIT_RE.split(para) if s.strip())
    return [s for s in out if len(s.split()) >= 4]


@dataclass(frozen=True)
class SupportThreshold:
    threshold: float
    status: str  # provisional_fixture | calibrated_real

    @property
    def calibrated_real(self) -> bool:
        return self.status == "calibrated_real"


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def support_check(
    text: str,
    chunks: Sequence,
    embedder,
    support: SupportThreshold,
) -> tuple[str, dict]:
    """Score each sentence against its cited chunk (uncited: best chunk).

    Below-threshold sentences are flagged INLINE (not deleted — removing a
    sentence like "do not give aspirin" would invert meaning). Returns the
    annotated text and a raw report.
    """
    cdicts = chunk_dicts(chunks)
    if not text or not cdicts:
        return text, {"checked": False, "reason": "no chunks"}
    chunk_vecs = embedder.embed_passages([c["text"] for c in cdicts])
    sentences = split_sentences(text)
    if not sentences:
        return text, {"checked": False, "reason": "no sentences"}
    sent_vecs = embedder.embed_queries(sentences)
    flagged: list[dict] = []
    annotated = text
    for sent, vec in zip(sentences, sent_vecs):
        cited = [int(m) - 1 for m in CITATION_RE.findall(sent)
                 if 1 <= int(m) <= len(cdicts)]
        idxs = cited or range(len(cdicts))
        score = max(_dot(vec, chunk_vecs[i]) for i in idxs)
        if score < support.threshold:
            flagged.append({"sentence": sent, "score": round(score, 4),
                            "cited": [i + 1 for i in cited]})
            if sent in annotated and UNSUPPORTED_FLAG not in sent:
                annotated = annotated.replace(sent, sent + UNSUPPORTED_FLAG, 1)
    report = {
        "checked": True,
        "threshold": support.threshold,
        "status": support.status,
        "sentences": len(sentences),
        "flagged": flagged,
    }
    if flagged:
        log.warning("I12(d): %d/%d sentence(s) below support threshold %.3f",
                    len(flagged), len(sentences), support.threshold)
    return annotated, report


# --- validator: bundles what the worker/dispatcher need ---------------------

# --- render model (portal display contract) ---------------------------------
#
# The portal must not re-split sentences or re-parse the answer: a second
# parser could disagree with the verifier about which sentence was flagged,
# and parsing model output in the browser invites markup injection. So the
# pipeline emits an ordered render model and the portal renders it
# structurally. Segment text is plain text — never HTML.

def _paragraphs(text: str) -> tuple[list[list[str]], bool]:
    """Body prose only, grouped into paragraphs. Structural lines (labels, the
    source envelope, excerpt entries) are dropped — the portal renders those
    from `sources`/`excerpts`/`basis` instead of from prose."""
    paras: list[list[str]] = []
    current: list[str] = []
    crosscheck = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            if current:
                paras.append(current)
                current = []
            continue
        if line.startswith(SOURCES_HEADER) or line.startswith(EXCERPTS_HEADER):
            break                      # everything below is envelope
        if line.startswith("["):       # labels, [n] source entries, dose note
            if line.startswith(CROSSCHECK_FLAG[:24]):
                crosscheck = True
            continue
        current.append(line)
    if current:
        paras.append(current)
    return paras, crosscheck


def _sentences_with_flags(paragraph: str) -> list[tuple[str, bool]]:
    """(sentence, advisory) in order.

    support_check appends UNSUPPORTED_FLAG immediately after the sentence it
    flagged, so splitting on the marker attributes each flag to the sentence
    that precedes it — no text matching against the report, which would be
    ambiguous when a sentence repeats.
    """
    out: list[tuple[str, bool]] = []
    chunks = paragraph.split(UNSUPPORTED_FLAG)
    for i, chunk in enumerate(chunks):
        sents = [s.strip() for s in _SENT_SPLIT_RE.split(chunk.strip()) if s.strip()]
        flag_follows = i < len(chunks) - 1
        for j, sent in enumerate(sents):
            out.append((sent, flag_follows and j == len(sents) - 1))
    return out


def build_render_model(
    answer_text: str,
    *,
    chunks: Sequence = (),
    report: Optional[dict] = None,
    grounding_mode: Optional[str] = None,
    excerpts: Sequence[dict] = (),
    verify_support: bool = False,
    degraded_retrieval: bool = False,
) -> dict:
    """Ordered, escape-safe display model for one answer.

    Derived from the STORED answer text, so what the portal shows is provably
    what was persisted — not a parallel re-generation of it.
    """
    report = report or {}
    srcs = sources_list(chunks)
    # Unknown/absent mode fails toward the weakest tier: never claim grounding
    # the pipeline did not record.
    basis = BASIS_BY_MODE.get(grounding_mode or "", BASIS_WEAKEST)

    paras, crosscheck = _paragraphs(answer_text)
    segments: list[dict] = []
    dose_ref: Optional[int] = None
    dose_removed_inline = False
    sent_i = 0
    for pi, lines in enumerate(paras):
        for sent, advisory in _sentences_with_flags(" ".join(lines)):
            cites = sorted({int(n) for n in CITATION_RE.findall(sent)})
            state = SUPPORT_ADVISORY if advisory else SUPPORT_OK
            # `sent` groups the fragments a redaction split apart, so the portal
            # can mark the sentence once instead of once per fragment.
            for k, piece in enumerate(sent.split(DOSE_WITHHELD)):
                if k:
                    dose_removed_inline = True
                    ref = cites[0] if cites else (srcs[0]["n"] if srcs else None)
                    dose_ref = dose_ref or ref
                    segments.append({"type": "dose_removed", "ref": ref,
                                     "sent": sent_i, "para": pi})
                piece = piece.strip()
                if piece:
                    segments.append({
                        "type": "prose", "text": piece,
                        "support": state, "cites": cites, "para": pi,
                        "sent": sent_i,
                    })
            sent_i += 1

    # I11 reference-only path: nothing was redacted from model text because no
    # model ran, but the answer still points at the archive's dosing table.
    if report.get("dosing_path") and dose_ref is None and srcs:
        dose_ref = srcs[0]["n"]
    dose_notice = None
    if dose_removed_inline or report.get("doses_redacted") or report.get("dosing_path"):
        dose_notice = {"ref": dose_ref}

    # I12(d): never a silent pass — say so when support was expected but the
    # checker was not wired. None = the profile does not ask for the check.
    support = report.get("support") or {}
    if support:
        checked = bool(support.get("checked"))
    else:
        checked = False if verify_support else None

    return {
        "basis": basis,
        "grounding_mode": grounding_mode,
        "segments": segments,
        "sources": srcs,
        "excerpts": [{
            "title": str(e.get("title") or ""),
            "url": str(e.get("url") or ""),
            "text": str(e.get("text") or ""),
            "offline_unreachable": True,   # a URL is not evidence on this box
        } for e in (excerpts or [])],
        "checked": checked,
        "dose_notice": dose_notice,
        "crosscheck_flagged": crosscheck,
        # Whole-box condition, not a property of this answer: the retrieval that
        # produced it ran on a stand-in embedder.
        "retrieval_quality": "standin" if degraded_retrieval else "full",
    }


class AnswerValidator:
    """Structural provenance always; sentence support only when an embedder
    and threshold are wired (production runtime wires both; mocks may not)."""

    def __init__(self, embedder=None, support: Optional[SupportThreshold] = None,
                 retriever=None):
        self.embedder = embedder
        self.support = support
        self.retriever = retriever  # optional: I13(d) cross-check re-retrieval
        self._warned_provisional = False

    def can_check_support(self) -> bool:
        return self.embedder is not None and self.support is not None

    def _warn_provisional(self, policy_key: str) -> None:
        if self.support and not self.support.calibrated_real \
                and medical_guard_applies(policy_key) \
                and not self._warned_provisional:
            self._warned_provisional = True
            log.warning(
                "I12(d): sentence-support threshold is %s — real-corpus "
                "calibration is a remaining gate before medical deployment.",
                self.support.status,
            )

    def process(
        self,
        text: str,
        chunks: Sequence,
        *,
        policy_key: str,
        verify_support: bool,
    ) -> tuple[str, dict]:
        """Shared pipeline for a generated answer vs its on-box chunks:
        I11 guard (medical) -> I12(c) citations -> I12(d) support."""
        report: dict = {}
        if medical_guard_applies(policy_key):
            text, redacted = redact_doses(text, chunks)
            report["doses_redacted"] = redacted
        n = len(list(chunks))
        if n:
            text, cite_report = validate_citations(text, n)
            report["citations"] = cite_report
        if verify_support and n:
            if self.can_check_support():
                self._warn_provisional(policy_key)
                text, sup = support_check(text, chunks, self.embedder, self.support)
                report["support"] = sup
            else:
                report["support"] = {
                    "checked": False,
                    "reason": "no embedder/threshold wired (dev build)",
                }
                log.warning(
                    "I12(d): verify_support profile %s served without a "
                    "support checker — sentences NOT verified.", policy_key,
                )
        return text, report
