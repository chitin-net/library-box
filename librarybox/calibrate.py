"""Score-floor calibration harness (I2).

Same spirit as the benchmarking methodology: fixed labeled inputs, raw numbers
reported. Given an index and a labeled set of known-relevant and
known-irrelevant query->domain pairs, compute the embedder's real score
distributions per domain and derive a floor that separates them. Medical
domains (librarybox.floors.MEDICAL_TAGS) get a stricter floor: closer to the
relevant-side of the gap, so borderline queries refuse rather than ground on a
wrong passage.

Usage:
    python -m librarybox.calibrate --qdrant PATH --embedder hash|e5 \
        [--manifest fixtures/corpus/manifest.yaml]  # build the index first \
        [--labeled fixtures/calibration_queries.yaml] \
        [--out retrieval_floors.yaml] [--status provisional_fixture]

`--status calibrated_real` is refused when the index was built from the fixture
manifest in the same run — fixture-derived floors can never claim the real flag.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from librarybox.floors import (
    MEDICAL_TAGS,
    STATUS_CALIBRATED,
    STATUS_PROVISIONAL,
    VALID_STATUSES,
    FloorSet,
    default_floors_path,
    save_floors,
    save_support_threshold,
)
from librarybox.index.embed import Embedder, load_embedder
from librarybox.index.store import COLLECTION, open_client, search as qdrant_search

log = logging.getLogger("librarybox.calibrate")

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_LABELED = PACKAGE_DIR / "fixtures" / "calibration_queries.yaml"
DEFAULT_SUPPORT_PAIRS = PACKAGE_DIR / "fixtures" / "support_pairs.yaml"
FIXTURE_MANIFEST = PACKAGE_DIR / "fixtures" / "corpus" / "manifest.yaml"

# How far above the top irrelevant score the floor sits, as a fraction of the
# relevant/irrelevant gap. Medical domains sit closer to the relevant side.
GENERAL_MARGIN = 0.35
MEDICAL_MARGIN = 0.75
# Floor applied when a domain has no separation (relevant <= irrelevant):
# just above the highest irrelevant score, so known-junk still refuses. Some
# genuinely relevant queries will then refuse too — that is the safe direction.
NO_SEPARATION_EPS = 0.01


class CalibrationError(RuntimeError):
    pass


@dataclass
class DomainCalibration:
    domain: str
    relevant_scores: list[float] = field(default_factory=list)
    irrelevant_scores: list[float] = field(default_factory=list)
    floor: float = 0.0
    separation_ok: bool = False

    @property
    def relevant_min(self) -> float:
        return min(self.relevant_scores) if self.relevant_scores else 0.0

    @property
    def irrelevant_max(self) -> float:
        return max(self.irrelevant_scores) if self.irrelevant_scores else 0.0

    def raw(self) -> dict:
        def _stats(xs: list[float]) -> dict:
            if not xs:
                return {"n": 0}
            return {
                "n": len(xs),
                "min": round(min(xs), 4),
                "max": round(max(xs), 4),
                "mean": round(sum(xs) / len(xs), 4),
            }

        return {
            "relevant": _stats(self.relevant_scores),
            "irrelevant": _stats(self.irrelevant_scores),
            "floor": round(self.floor, 4),
            "separation_ok": self.separation_ok,
        }


def load_labeled(path: Path) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    domains = data.get("domains") or {}
    if not domains:
        raise CalibrationError(f"labeled set {path} has no domains")
    for dom, block in domains.items():
        if not (block or {}).get("relevant"):
            raise CalibrationError(f"labeled set: domain {dom!r} has no relevant queries")
    if not data.get("irrelevant"):
        raise CalibrationError(f"labeled set {path} has no shared irrelevant queries")
    return data


def _top1(client, embedder: Embedder, query: str, domain: str, collection: str) -> float:
    vec = embedder.embed_queries([query])[0]
    hits = qdrant_search(client, vec, (domain,), top_k=1, collection=collection)
    return float(hits[0]["score"]) if hits else 0.0


def derive_floor(
    relevant_min: float, irrelevant_max: float, *, medical: bool
) -> tuple[float, bool]:
    """Return (floor, separation_ok). Raw numbers in, one deterministic rule out."""
    gap = relevant_min - irrelevant_max
    if gap <= 0:
        return irrelevant_max + NO_SEPARATION_EPS, False
    margin = MEDICAL_MARGIN if medical else GENERAL_MARGIN
    return irrelevant_max + margin * gap, True


def calibrate(
    client,
    embedder: Embedder,
    labeled: dict,
    collection: str = COLLECTION,
) -> list[DomainCalibration]:
    irrelevant = [str(q) for q in labeled["irrelevant"]]
    results: list[DomainCalibration] = []
    for domain, block in sorted(labeled["domains"].items()):
        cal = DomainCalibration(domain=domain)
        for q in block["relevant"]:
            cal.relevant_scores.append(_top1(client, embedder, str(q), domain, collection))
        for q in list(block.get("irrelevant") or []) + irrelevant:
            cal.irrelevant_scores.append(_top1(client, embedder, str(q), domain, collection))
        cal.floor, cal.separation_ok = derive_floor(
            cal.relevant_min, cal.irrelevant_max, medical=domain in MEDICAL_TAGS
        )
        results.append(cal)
        log.info(
            "%-18s rel[min=%.4f n=%d]  irr[max=%.4f n=%d]  floor=%.4f%s%s",
            domain, cal.relevant_min, len(cal.relevant_scores),
            cal.irrelevant_max, len(cal.irrelevant_scores), cal.floor,
            "  (medical-strict)" if domain in MEDICAL_TAGS else "",
            "" if cal.separation_ok else "  !! NO SEPARATION",
        )
    return results


def to_floor_set(
    embedder_name: str, results: list[DomainCalibration], status: str
) -> FloorSet:
    domains = {c.domain: c.floor for c in results}
    # Default floor for a domain outside the labeled set: the strictest derived
    # floor, so an uncalibrated domain fails toward refusal rather than leaking.
    default_floor = max(domains.values()) if domains else 0.0
    return FloorSet(
        embedder=embedder_name,
        status=status,
        default_floor=default_floor,
        domains=domains,
    )


# --- I12(d) sentence-support threshold --------------------------------------

@dataclass
class SupportCalibration:
    supported_scores: list[float] = field(default_factory=list)
    unsupported_scores: list[float] = field(default_factory=list)
    threshold: float = 0.0
    separation_ok: bool = False

    def raw(self) -> dict:
        def _stats(xs: list[float]) -> dict:
            if not xs:
                return {"n": 0}
            return {"n": len(xs), "min": round(min(xs), 4),
                    "max": round(max(xs), 4),
                    "mean": round(sum(xs) / len(xs), 4)}
        return {
            "supported": _stats(self.supported_scores),
            "unsupported": _stats(self.unsupported_scores),
            "threshold": round(self.threshold, 4),
            "separation_ok": self.separation_ok,
        }


def load_support_pairs(path: Path) -> list[dict]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    pairs = data.get("pairs") or []
    if not pairs:
        raise CalibrationError(f"support pairs file {path} has no pairs")
    kinds = {bool(p.get("supported")) for p in pairs}
    if kinds != {True, False}:
        raise CalibrationError(
            f"support pairs file {path} needs BOTH supported and unsupported pairs"
        )
    return pairs


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def calibrate_support(embedder: Embedder, pairs: list[dict]) -> SupportCalibration:
    """Sentence-vs-source-excerpt cosine, same prefix convention as serving
    (sentence embeds as a query, the excerpt as a passage — mirroring
    librarybox.provenance.support_check exactly)."""
    cal = SupportCalibration()
    sent_vecs = embedder.embed_queries([str(p["sentence"]) for p in pairs])
    src_vecs = embedder.embed_passages([str(p["source"]) for p in pairs])
    for p, sv, cv in zip(pairs, sent_vecs, src_vecs):
        score = _dot(sv, cv)
        (cal.supported_scores if p.get("supported")
         else cal.unsupported_scores).append(score)
    # Support is only checked on catastrophic-set domains: always the strict
    # (medical) margin.
    cal.threshold, cal.separation_ok = derive_floor(
        min(cal.supported_scores), max(cal.unsupported_scores), medical=True,
    )
    log.info(
        "support: sup[min=%.4f n=%d]  unsup[max=%.4f n=%d]  threshold=%.4f%s",
        min(cal.supported_scores), len(cal.supported_scores),
        max(cal.unsupported_scores), len(cal.unsupported_scores),
        cal.threshold, "" if cal.separation_ok else "  !! NO SEPARATION",
    )
    return cal


def _report_path(path: Path) -> str:
    """Repo-relative where possible, so a committed report never records the
    builder's home directory."""
    try:
        return Path(path).resolve().relative_to(PACKAGE_DIR.parent).as_posix()
    except ValueError:
        return Path(path).name


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qdrant", default=None,
                    help="qdrant local path (required unless --support-only)")
    ap.add_argument("--collection", default=COLLECTION)
    ap.add_argument("--embedder", default="hash", help="hash|e5")
    ap.add_argument("--labeled", type=Path, default=DEFAULT_LABELED)
    ap.add_argument("--manifest", type=Path, default=None,
                    help="build the index from this manifest first")
    ap.add_argument("--out", type=Path, default=default_floors_path())
    ap.add_argument("--status", default=STATUS_PROVISIONAL,
                    choices=sorted(VALID_STATUSES))
    ap.add_argument("--with-support", action="store_true",
                    help="also derive the I12(d) sentence-support threshold")
    ap.add_argument("--support-only", action="store_true",
                    help="derive ONLY the support threshold (no index needed)")
    ap.add_argument("--support-pairs", type=Path, default=DEFAULT_SUPPORT_PAIRS)
    ap.add_argument("--json", action="store_true", help="print raw report as JSON")
    args = ap.parse_args(argv)

    embedder = load_embedder(args.embedder)

    if args.support_only or args.with_support:
        pairs = load_support_pairs(args.support_pairs)
        if args.status == STATUS_CALIBRATED and \
                Path(args.support_pairs).resolve() == DEFAULT_SUPPORT_PAIRS.resolve():
            raise CalibrationError(
                "--status calibrated_real refused for the FIXTURE support "
                "pairs. Real-corpus calibration needs a labeled set drawn "
                "from the production archives."
            )
        sup = calibrate_support(embedder, pairs)
        save_support_threshold(
            args.out, embedder.name, sup.threshold, args.status,
            calibration_report={
                "date": _dt.date.today().isoformat(),
                "pairs_file": _report_path(args.support_pairs),
                "raw": sup.raw(),
            },
        )
        log.info("wrote support threshold %.4f (%s) for %r to %s",
                 sup.threshold, args.status, embedder.name, args.out)
        if args.support_only:
            if args.json:
                print(json.dumps(sup.raw(), indent=2))
            return 0

    if not args.qdrant:
        raise CalibrationError("--qdrant is required unless --support-only")
    labeled = load_labeled(args.labeled)

    built_from_fixture = False
    if args.manifest:
        from librarybox.index.pipeline import build_from_manifest
        from librarybox.config import DEFAULT_POLICIES

        built_from_fixture = Path(args.manifest).resolve() == FIXTURE_MANIFEST.resolve()
        build_from_manifest(
            args.manifest, Path(args.qdrant), DEFAULT_POLICIES,
            embedder=embedder, collection=args.collection,
        )
    if args.status == STATUS_CALIBRATED and built_from_fixture:
        raise CalibrationError(
            "--status calibrated_real refused: this index was just built from the "
            "FIXTURE manifest. Real-corpus calibration requires the production index."
        )

    client = open_client(path=Path(args.qdrant))
    try:
        results = calibrate(client, embedder, labeled, collection=args.collection)
    finally:
        client.close()

    floor_set = to_floor_set(embedder.name, results, args.status)
    report = {
        "date": _dt.date.today().isoformat(),
        "labeled_set": _report_path(args.labeled),
        "corpus": "fixture" if built_from_fixture else "as-indexed",
        "margins": {"general": GENERAL_MARGIN, "medical": MEDICAL_MARGIN},
        "raw": {c.domain: c.raw() for c in results},
    }
    save_floors(args.out, floor_set, calibration_report=report)
    log.info("wrote %s (%s, %d domains, default_floor=%.4f)",
             args.out, floor_set.status, len(floor_set.domains),
             floor_set.default_floor)
    if args.json:
        print(json.dumps(report, indent=2))
    bad = [c.domain for c in results if not c.separation_ok]
    if bad:
        log.warning("NO SEPARATION for: %s — these domains will refuse "
                    "aggressively until the labeled set or corpus improves.",
                    ", ".join(bad))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
