#!/usr/bin/env python3
"""
policy.py — shared policy layer read by BOTH the worker and the dispatcher.

The worker uses it to resolve a (domain, subintent) into a Profile and to run
the deterministic pre-LLM classifiers. The dispatcher uses it to cross-check a
job's egress against the policy for its domain — a third, independent backstop
for hard rule H1, so even a corrupted/tampered job row cannot cause egress.

One dependency: PyYAML (python3-yaml via apt — no pip needed on an appliance).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import yaml


@dataclass(frozen=True)
class Profile:
    lane: str
    urgent: bool
    egress: str                 # local_only | consented | open
    grounding: str              # ground_or_refuse | grounded_preferred | parametric_ok
    error_severity: str
    truncate: bool
    max_tokens: Optional[int]   # None when truncate is False (no truncation)
    local_sufficiency: str      # preliminary_only | sufficient | escalate
    upgrade_eligible: bool
    refuse_to_compute: bool
    short_circuit: Optional[str]
    corpus: tuple
    remote_model: str
    urgent_escalation: bool     # hybrid: may wake the dish outside a window
    citation: str = "labeled"   # I12: required | labeled (derived when yaml is null)
    verify_support: bool = False  # I12(d): sentence-support check


@dataclass
class Classifiers:
    protection_markers: tuple = field(default_factory=tuple)
    life_safety_markers: tuple = field(default_factory=tuple)
    dosing_markers: tuple = field(default_factory=tuple)      # I11
    dosing_drug_names: tuple = field(default_factory=tuple)   # I11


class Policies:
    def __init__(self, data: dict):
        self._defaults = data["defaults"]
        self._domains = data["domains"]
        self.uplink = data.get("uplink") or {}
        self.tiers = data.get("tiers") or {}
        self.serving = data.get("serving") or {"role": "ap", "kiosk_also_ap": False}
        # Media (M1–M5) is a separate capability class: it never enters the
        # generation queue and never touches retrieval. Absent block == off.
        self.media = data.get("media") or {}
        # I14: tier boundaries and per-tier postures. The ONLY place in the
        # project where a memory capacity may be written down.
        self.hardware = data.get("hardware") or {}
        c = data.get("classifiers", {})
        self.classifiers = Classifiers(
            protection_markers=tuple(m.lower() for m in c.get("protection_markers", [])),
            life_safety_markers=tuple(m.lower() for m in c.get("life_safety_markers", [])),
            dosing_markers=tuple(m.lower() for m in c.get("dosing_markers", [])),
            dosing_drug_names=tuple(m.lower() for m in c.get("dosing_drug_names", [])),
        )

    # --- construction ------------------------------------------------------
    @classmethod
    def load(cls, path: str = "policies.yaml") -> "Policies":
        with open(path, "r", encoding="utf-8") as f:
            return cls(yaml.safe_load(f))

    # --- resolution --------------------------------------------------------
    def resolve(self, domain: str, subintent: str) -> Profile:
        try:
            overrides = self._domains[domain][subintent]
        except KeyError as e:
            raise KeyError(f"unknown policy '{domain}.{subintent}'") from e
        merged = {**self._defaults, **(overrides or {})}
        # truncate=False means "no cap" -> max_tokens None regardless of default.
        max_tokens = merged["max_tokens"] if merged["truncate"] else None
        return Profile(
            lane=merged["lane"], urgent=merged["urgent"], egress=merged["egress"],
            grounding=merged["grounding"], error_severity=merged["error_severity"],
            truncate=merged["truncate"], max_tokens=max_tokens,
            local_sufficiency=merged["local_sufficiency"],
            upgrade_eligible=merged["upgrade_eligible"],
            refuse_to_compute=merged["refuse_to_compute"],
            short_circuit=merged["short_circuit"], corpus=tuple(merged["corpus"]),
            remote_model=merged["remote_model"],
            urgent_escalation=bool(merged.get("urgent_escalation", False)),
            # I12: null citation derives from grounding — ground_or_refuse must
            # cite or refuse; everything else labels sourceless answers.
            citation=(merged.get("citation")
                      or ("required" if merged["grounding"] == "ground_or_refuse"
                          else "labeled")),
            verify_support=bool(merged.get("verify_support", False)),
        )

    def resolve_key(self, policy_key: str) -> Profile:
        domain, _, subintent = policy_key.partition(".")
        return self.resolve(domain, subintent)

    def active_tier(self) -> str:
        name = (self.tiers.get("active") or "standard").strip()
        profiles = self.tiers.get("profiles") or {}
        if name not in profiles:
            return "standard"
        return name

    def remote_for(self, policy_key: str) -> str:
        """Model to send, after the active tier remap. High-stakes use the
        high_stakes slot; everything else uses default. Standard tier keeps
        the per-domain remote_model from the profile when present."""
        prof = self.resolve_key(policy_key)
        tier = self.active_tier()
        profiles = self.tiers.get("profiles") or {}
        slot = profiles.get(tier) or {}
        high = prof.error_severity in ("high", "catastrophic")
        if tier == "standard":
            return prof.remote_model
        key = "high_stakes" if high else "default"
        return slot.get(key) or prof.remote_model

    @staticmethod
    def suggest_tier(monthly_budget_usd: float) -> str:
        if monthly_budget_usd < 15:
            return "budget"
        if monthly_budget_usd < 80:
            return "standard"
        return "frontier"

    # --- deterministic pre-LLM classification (safety property) ------------
    def match_protection(self, text: str) -> Optional[str]:
        t = (text or "").lower()
        for m in self.classifiers.protection_markers:
            if m in t:
                return m
        return None

    def match_life_safety(self, text: str) -> Optional[str]:
        t = (text or "").lower()
        for m in self.classifiers.life_safety_markers:
            if m in t:
                return m
        return None

    def match_dosing(self, text: str) -> Optional[str]:
        """I11: deterministic dosing-intent detection for medical jobs.

        Substring markers plus 'drug name adjacent to a number'. Tuned to
        over-catch: a false positive returns the cited dosing reference (safe);
        a false negative would emit a computed dose to a layperson.
        """
        t = " " + (text or "").lower() + " "
        for m in self.classifiers.dosing_markers:
            if m in t:
                return m
        import re as _re
        for name in self.classifiers.dosing_drug_names:
            if name not in t:
                continue
            # a number within a few tokens either side of the drug name
            pat = (r"\d[\d.,]*\s*(?:\w+\s+){0,2}" + _re.escape(name)
                   + r"|" + _re.escape(name) + r"\s*(?:\w+\s+){0,2}[\d.,]*\d")
            if _re.search(pat, t):
                return f"{name}+number"
        return None

    # --- H1 backstop for the dispatcher ------------------------------------
    def egress_allows_remote(self, policy_key: str, job_egress: str) -> bool:
        """True only if BOTH the policy for this key AND the job's own field
        permit egress. Policy is authoritative: if the policy says local_only,
        no job may leave regardless of what its stored field claims."""
        try:
            policy_egress = self.resolve_key(policy_key).egress
        except KeyError:
            return False  # unknown policy => fail closed
        if policy_egress == "local_only" or job_egress == "local_only":
            return False
        return True


if __name__ == "__main__":
    p = Policies.load()
    for key in ("medical.triage", "disaster.protection", "engineering.safety_critical",
                "agricultural.dosing", "general.info"):
        prof = p.resolve_key(key)
        print(f"{key:28} egress={prof.egress:10} ground={prof.grounding:18} "
              f"H2={prof.refuse_to_compute} lane={prof.lane}")
    print("protection match:", p.match_protection("she is hiding from soldiers"))
    print("life-safety match:", p.match_life_safety("he is not breathing"))
