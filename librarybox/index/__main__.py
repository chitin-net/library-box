"""Build the Qdrant collection on a capable machine, then copy it to the box.

    python -m librarybox.index --manifest librarybox/fixtures/corpus/manifest.yaml \\
        --qdrant-path ./qdrant-data --embedder hash

    # Real ZIM ingest (requires `pip install -r requirements-index.txt`, which
    # pulls in the `libzim` package):
    python -m librarybox.index \\
        --zim /data/zims/wikimed_en.zim --domain wikimed \\
        --qdrant-path ./qdrant-data --embedder e5

    # Multiple ZIMs sharing one domain tag:
    python -m librarybox.index \\
        --zim /data/zims/hesperian_en.zim --zim /data/zims/hesperian_es.zim \\
        --domain hesperian --chunking procedure --embedder e5

    # Per-ZIM domains with PATH:TAG syntax (omit --domain):
    python -m librarybox.index \\
        --zim /data/zims/wikimed_en.zim:wikimed \\
        --zim /data/zims/hesperian_en.zim:hesperian --embedder e5

    # Smoke test against one big archive without indexing the whole thing.
    # A single ZIM only stamps one I1 tag, so the ten-tag contract check
    # must be explicitly skipped (and the CLI will say so, loudly):
    python -m librarybox.index --zim /data/zims/wikimed_en.zim --domain wikimed \\
        --limit 200 --qdrant-path ./smoke-qdrant --embedder hash --no-tag-contract
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from librarybox import CANONICAL_CORPUS_TAGS
from librarybox.config import REPO_ROOT
from librarybox.index.embed import load_embedder
from librarybox.index.pipeline import build_from_manifest, build_index
from librarybox.index.sources import Article, iter_zim, load_manifest
from librarybox.kiwix_library import BOOKS_SIDECAR, record_book
from librarybox.index.store import COLLECTION
from policy import Policies

log = logging.getLogger("librarybox.index")


def _parse_zim_spec(raw: str, default_domain: str | None) -> tuple[Path, str]:
    """Parse a `--zim` value, which is either a bare path (domain comes from
    `--domain`) or `PATH:TAG` (per-ZIM domain, `--domain` omitted)."""
    if ":" in raw:
        path_part, _, domain_part = raw.rpartition(":")
        # Guard against Windows-style drive letters (`C:\...`) being split.
        if path_part and domain_part and len(path_part) > 1:
            return Path(path_part), domain_part
    if default_domain is None:
        raise SystemExit(
            f"--zim {raw!r} has no PATH:TAG domain and --domain was not given"
        )
    return Path(raw), default_domain


def _collect_zim_articles(
    zim_args: list[str], domain: str | None, chunking: str, limit: int | None
) -> list[Article]:
    articles: list[Article] = []
    for raw in zim_args:
        path, art_domain = _parse_zim_spec(raw, domain)
        if art_domain not in CANONICAL_CORPUS_TAGS:
            valid = ", ".join(sorted(CANONICAL_CORPUS_TAGS))
            raise SystemExit(
                f"--domain {art_domain!r} is not a canonical I1 corpus tag. "
                f"Valid tags: {valid}"
            )
        remaining = None if limit is None else max(0, limit - len(articles))
        if remaining == 0:
            break
        articles.extend(iter_zim(path, art_domain, chunking, limit=remaining))
        # Record archive -> corpus tag beside the archive, so the installer can
        # name the book in library.xml the same way the links do. Without this
        # the mapping only exists in this command's argv, and the box has to
        # guess (see librarybox.kiwix_library).
        try:
            sidecar = record_book(path, art_domain)
            log.info("recorded %s -> %s in %s", path.name, art_domain, sidecar)
        except OSError as e:                       # read-only source dir, etc.
            log.warning(
                "could not record the book mapping next to %s (%s). Copy the "
                "tag into %s by hand, or source links to this archive may 404.",
                path, e, BOOKS_SIDECAR,
            )
    if limit is not None:
        articles = articles[:limit]
    return articles


def _target_posture(target_tier, policies_path) -> tuple:
    """Qdrant residency/quantization for the tier this index will SERVE on.

    The build usually happens on a laptop, so the build cannot detect the
    target — it has to be told, or read a profile recorded on the box. Refusing
    when neither exists is the point: silently building for the wrong tier is
    how a constrained box ends up mmapping a collection it cannot hold (I14).
    """
    from librarybox.preflight import profile as prof

    tier = target_tier
    if tier is None:
        recorded = prof.load_profile()
        if recorded is not None:
            tier = recorded.tier
            log.info("I14: building for the recorded tier %s (%s)",
                     tier, prof.default_profile_path())
    if tier is None:
        # Unknown target: build the posture that cannot OOM anywhere. On-disk
        # vectors are slower on a roomy box but correct on every tier, so the
        # conservative default is safe rather than merely convenient — and it
        # is announced, because a `tier-16g` box deserves the faster posture.
        log.warning(
            "I14: no --target-tier and no recorded deployment profile, so this "
            "collection is being built with the CONSERVATIVE posture "
            "(on_disk=True, int8). It will work on any tier and be slower than "
            "necessary on a roomy one. Pass --target-tier <tier> to build for a "
            "specific box."
        )
        return True, "int8"
    hardware = Policies.load(str(policies_path)).hardware
    from librarybox.preflight.memtier import MemoryTierError, posture_for

    try:
        posture = posture_for(tier, hardware)
    except MemoryTierError as e:
        raise SystemExit(f"I14: {e}") from e
    log.info("I14: target %s -> qdrant on_disk=%s quantization=%s",
             tier, posture.get("qdrant_on_disk"), posture.get("qdrant_quantization"))
    return bool(posture.get("qdrant_on_disk")), str(posture.get("qdrant_quantization") or "none")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description="Library Box indexer (M2 / laptop / any little-endian host)")
    ap.add_argument("--manifest", type=Path, default=None,
                    help="fixture-style YAML manifest (default when --zim is not given)")
    ap.add_argument("--zim", action="append", default=[], metavar="PATH[:TAG]",
                    help="index a real .zim file; repeatable. Mutually exclusive with --manifest.")
    ap.add_argument("--domain", default=None,
                    help="I1 corpus tag to stamp on --zim articles (required unless every "
                         "--zim uses PATH:TAG). Must be one of librarybox.CANONICAL_CORPUS_TAGS.")
    ap.add_argument("--chunking", choices=["wiki", "procedure"], default="wiki",
                    help="chunking strategy for --zim articles (default: wiki)")
    ap.add_argument("--limit", type=int, default=None,
                    help="index only the first N articles from --zim sources (smoke test)")
    ap.add_argument("--qdrant-path", type=Path, default=REPO_ROOT / "qdrant-data")
    ap.add_argument("--policies", type=Path, default=REPO_ROOT / "policies.yaml")
    ap.add_argument("--collection", default=COLLECTION)
    ap.add_argument("--embedder", default="hash",
                    help="hash (tests/dry-run) or e5 (real multilingual-e5-small)")
    ap.add_argument("--target-tier", default=None,
                    help="memory tier this collection is being built FOR (I14). "
                         "Defaults to the tier in this machine's recorded "
                         "deployment profile; required when neither exists.")
    ap.add_argument("--no-tag-contract", action="store_true",
                    help="skip the I1 ten-tag contract check (default: enforced). Only use "
                         "this for a single-domain smoke test — the resulting collection is "
                         "NOT servable as a real index.")
    args = ap.parse_args(argv)

    if args.manifest and args.zim:
        raise SystemExit("--manifest and --zim are mutually exclusive")

    embedder = load_embedder(args.embedder)
    enforce_tag_contract = not args.no_tag_contract
    on_disk, quantization = _target_posture(args.target_tier, args.policies)

    if args.zim:
        articles = _collect_zim_articles(args.zim, args.domain, args.chunking, args.limit)
        if not enforce_tag_contract:
            log.warning(
                "!! --no-tag-contract: the I1 ten-tag contract is NOT being checked. "
                "This collection stamps only %s and is NOT servable as a real index "
                "(ground-or-refuse will silently refuse every other domain's queries).",
                sorted({a.domain for a in articles}) or "(no domains)",
            )
        result = build_index(
            articles,
            qdrant_path=args.qdrant_path,
            policies=Policies.load(str(args.policies)),
            embedder=embedder,
            collection=args.collection,
            enforce_tag_contract=enforce_tag_contract,
            on_disk=on_disk, quantization=quantization,
        )
    else:
        manifest = args.manifest or REPO_ROOT / "librarybox" / "fixtures" / "corpus" / "manifest.yaml"
        if enforce_tag_contract:
            result = build_from_manifest(
                manifest, args.qdrant_path, args.policies,
                embedder=embedder,
                collection=args.collection,
            )
        else:
            log.warning(
                "!! --no-tag-contract: the I1 ten-tag contract is NOT being checked. "
                "This collection is NOT servable as a real index."
            )
            result = build_index(
                load_manifest(manifest),
                qdrant_path=args.qdrant_path,
                policies=Policies.load(str(args.policies)),
                embedder=embedder,
                collection=args.collection,
                enforce_tag_contract=False,
            )
    print(
        f"ok  chunks={result.indexed_chunks} articles={result.indexed_articles} "
        f"pruned={result.pruned} tags={len(result.tags)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
