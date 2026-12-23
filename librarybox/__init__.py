"""Library Box — offline-first clinic/field appliance."""

__version__ = "0.1.0"

# Frozen I1 contract. Indexer payload `domain` tags, policies.yaml `corpus`
# values, and the observed Qdrant (or fixture) tag set must all equal this.
CANONICAL_CORPUS_TAGS = frozenset({
    "simple_wikipedia",
    "hesperian",
    "wikimed",
    "first_aid",
    "wash",
    "agriculture",
    "engineering",
    "rights",
    "legal_aid",
    "disaster_response",
})

from librarybox.models import (  # noqa: E402,F401
    DEFAULT_NUM_CTX,
    HEARTBEAT_MODEL,
    PINNED_16GB,
    PINNED_8GB,
    TIGHT_FAST,
)

# Library default for the Ollama HTTP client and tests ONLY. Deployment
# selection is per-tier in policies.yaml (I14); nothing in the service path
# picks a model from this constant.
PINNED_LOCAL_MODEL = PINNED_8GB
FALLBACK_LOCAL_MODEL = TIGHT_FAST
PINNED_EMBED_MODEL = "intfloat/multilingual-e5-small"
