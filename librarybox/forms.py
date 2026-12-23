"""v1 form catalog. Consent is derived from policy egress — never guessed in the UI.

I3: a local_only profile (protection, legal.rights) MUST NOT offer an egress
control. The API also strips consent_egress on those forms so a forged POST
cannot grant what the form refused to show.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

from policy import Policies

CONSENT_COPY = (
    "To give a fuller answer, this question can be sent over the internet to an "
    "outside AI service, which will see what you entered. You'll get an answer "
    "from this device either way."
)

MEDICAL_DISCLAIMER = (
    "This is information from offline reference materials, not a diagnosis or "
    "professional advice. If this is an emergency or you can reach a health "
    "worker or qualified person, seek in-person help."
)

LEGAL_DISCLAIMER = (
    "This is information from offline reference materials, not legal advice. "
    "If you can reach a qualified person or aid organization, do so."
)


def disclaimer_for(policy_key: str) -> Optional[str]:
    key = policy_key or ""
    if key.startswith("medical.") or key == "disaster.acute_life_safety":
        return MEDICAL_DISCLAIMER
    if key.startswith("legal.") or key == "disaster.protection":
        return LEGAL_DISCLAIMER
    return None


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    kind: str  # text | textarea | number | select
    required: bool = False
    options: tuple = ()


@dataclass(frozen=True)
class FormSpec:
    domain: str
    subintent: str
    title: str
    blurb: str
    fields: tuple
    allow_free_text: bool
    show_consent: bool
    disclaimer: Optional[str] = None

    @property
    def key(self) -> str:
        return f"{self.domain}.{self.subintent}"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        return d


def _fields(*specs: FieldSpec) -> tuple:
    return specs


# D2 starters, plus disaster.protection so I3 is testable in v1.
_CATALOG = (
    FormSpec(
        "medical", "triage", "Medical — urgent",
        "Symptoms that need a grounded answer from the offline medical archives.",
        _fields(
            FieldSpec("age", "Age", "number", True),
            FieldSpec("sex", "Sex", "select", False, ("female", "male", "other", "prefer not to say")),
            FieldSpec("symptom", "Main symptom", "text", True),
            FieldSpec("duration", "How long", "text", False),
            FieldSpec("severity", "Severity", "select", False, ("mild", "moderate", "severe")),
            FieldSpec("conditions", "Existing conditions", "text", False),
            FieldSpec("medications", "Medications", "text", False),
            # I11: presence of this field routes to the dosing path
            # deterministically — the form classifies, not free-text inference.
            FieldSpec("dose_question",
                      "Asking about a medicine amount? Name the medicine "
                      "(answered from the archive's reference table only)",
                      "text", False),
        ),
        True, True, MEDICAL_DISCLAIMER,
    ),
    FormSpec(
        "medical", "routine", "Medical — question",
        "A non-emergency medical question from the archives.",
        _fields(
            FieldSpec("age", "Age", "number", False),
            FieldSpec("topic", "Topic / question", "text", True),
            FieldSpec("history", "Relevant history", "textarea", False),
            FieldSpec("dose_question",
                      "Asking about a medicine amount? Name the medicine "
                      "(answered from the archive's reference table only)",
                      "text", False),
        ),
        True, True, MEDICAL_DISCLAIMER,
    ),
    FormSpec(
        "disaster", "acute_life_safety", "First aid now",
        "Immediate life-safety steps from the first-aid archives. Answered on this device.",
        _fields(
            FieldSpec("situation", "What is happening", "text", True),
        ),
        True, False, MEDICAL_DISCLAIMER,
    ),
    FormSpec(
        "disaster", "coordination", "Disaster — needs",
        "Water, shelter, signaling, or a route to help.",
        _fields(
            FieldSpec("need_type", "Need", "select", True,
                      ("water", "shelter", "signal", "route")),
            FieldSpec("location", "Location description", "text", True),
            FieldSpec("people_affected", "People affected", "number", False),
        ),
        True, True, None,
    ),
    FormSpec(
        "disaster", "protection", "Safety & rights (stays on this device)",
        "For people who are hiding, fleeing, or otherwise at risk. "
        "This never leaves the box — there is no option to send it out.",
        _fields(
            FieldSpec("question", "What do you need to know", "textarea", True),
        ),
        True, False, None,
    ),
    FormSpec(
        "agricultural", "general", "Farming",
        "Crops, pests, soil — general agricultural archives.",
        _fields(
            FieldSpec("crop", "Crop", "text", True),
            FieldSpec("issue", "Symptom / issue", "text", True),
            FieldSpec("growth_stage", "Growth stage", "text", False),
            FieldSpec("area_affected", "Area affected", "text", False),
        ),
        True, False, None,
    ),
    FormSpec(
        "general", "info", "Ask a question",
        "General reference from Simple English Wikipedia.",
        _fields(
            FieldSpec("question", "Question", "text", True),
            FieldSpec("topic", "Topic tag (optional)", "text", False),
        ),
        False, False, None,
    ),
)


def _with_policy_consent(spec: FormSpec, policies: Policies) -> FormSpec:
    """show_consent is allowed only when the policy egress is 'consented'."""
    egress = policies.resolve(spec.domain, spec.subintent).egress
    show = egress == "consented"
    if spec.show_consent == show:
        return spec
    return FormSpec(
        spec.domain, spec.subintent, spec.title, spec.blurb, spec.fields,
        spec.allow_free_text, show, spec.disclaimer,
    )


def all_forms(policies: Policies) -> list[FormSpec]:
    return [_with_policy_consent(s, policies) for s in _CATALOG]


def get_form(policies: Policies, domain: str, subintent: str) -> FormSpec:
    for spec in all_forms(policies):
        if spec.domain == domain and spec.subintent == subintent:
            return spec
    raise KeyError(f"no form for {domain}.{subintent}")


def consent_allowed(policies: Policies, domain: str, subintent: str) -> bool:
    return policies.resolve(domain, subintent).egress == "consented"
