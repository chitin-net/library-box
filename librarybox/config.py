"""Deployment config. Env vars win; defaults match the installer and HANDOFF."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from librarybox import PINNED_EMBED_MODEL
from librarybox.models import DEFAULT_NUM_CTX

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent  # also imported by app.py for the portal
DEFAULT_POLICIES = REPO_ROOT / "policies.yaml"
DEFAULT_TAG_FIXTURE = PACKAGE_DIR / "fixtures" / "qdrant_tags.json"


def _env_path(name: str, default: Path | None) -> Path | None:
    raw = os.environ.get(name)
    if raw:
        return Path(raw)
    return default


@dataclass(frozen=True)
class Config:
    policies_path: Path
    jobs_db_path: Path
    tag_fixture_path: Path
    qdrant_url: str
    qdrant_path: Path | None
    qdrant_collection: str
    inference_endpoint: str
    # None => resolved from the deployment profile's tier posture at
    # runtime (I14). An explicit OLLAMA_MODEL still overrides.
    ollama_model: Optional[str]
    embed_model: str
    embedder_kind: str
    retrieve_min_score: float
    inbox_ttl_days: float
    inbox_protection_ttl_days: float
    num_ctx: int
    spend_cap_usd: float
    anthropic_api_key: Optional[str]
    operator_mode: str
    # Explicitly degraded node: serves the portal, the archives and media, but
    # refuses the domains whose safety depends on real retrieval. Set when an
    # operator declines the real embedder's dependencies (see the installer).
    portal_only: bool = False

    @classmethod
    def load(cls) -> "Config":
        raw_score = os.environ.get("LIBRARYBOX_MIN_SCORE", "0.20")
        raw_path = os.environ.get("LIBRARYBOX_QDRANT_PATH")
        return cls(
            policies_path=_env_path("LIBRARYBOX_POLICIES", DEFAULT_POLICIES),
            jobs_db_path=_env_path(
                "LIBRARYBOX_JOBS_DB", REPO_ROOT / "librarybox_jobs.db"
            ),
            tag_fixture_path=_env_path(
                "LIBRARYBOX_TAG_FIXTURE", DEFAULT_TAG_FIXTURE
            ),
            qdrant_url=os.environ.get("QDRANT_URL", "http://127.0.0.1:6333"),
            qdrant_path=Path(raw_path) if raw_path else None,
            qdrant_collection=os.environ.get(
                "LIBRARYBOX_COLLECTION", "librarybox"
            ),
            inference_endpoint=os.environ.get(
                "INFERENCE_ENDPOINT", "http://localhost:11434/v1"
            ),
            ollama_model=os.environ.get("OLLAMA_MODEL") or None,
            embed_model=os.environ.get("LIBRARYBOX_EMBED_MODEL", PINNED_EMBED_MODEL),
            embedder_kind=os.environ.get("LIBRARYBOX_EMBEDDER", "hash"),
            retrieve_min_score=float(raw_score),
            inbox_ttl_days=float(os.environ.get("LIBRARYBOX_TTL_DAYS", "30")),
            inbox_protection_ttl_days=float(
                os.environ.get("LIBRARYBOX_TTL_PROTECTION_DAYS", "7")
            ),
            num_ctx=int(os.environ.get("LIBRARYBOX_NUM_CTX", str(DEFAULT_NUM_CTX))),
            spend_cap_usd=float(os.environ.get("LIBRARYBOX_SPEND_CAP_USD", "0")),
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY") or None,
            operator_mode=os.environ.get("LIBRARYBOX_OPERATOR_MODE", "first_user"),
            portal_only=os.environ.get("LIBRARYBOX_PORTAL_ONLY") == "1",
        )
