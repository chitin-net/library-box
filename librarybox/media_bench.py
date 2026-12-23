"""M1 contention harness: does media serving degrade the knowledge path?

M1(d) says answering may degrade media and never the reverse. This measures
that claim instead of asserting it: it times portal page loads and a full
local answer with the media path idle, then again while N concurrent readers
saturate media, and prints both.

SCOPE OF THE MEASUREMENT — read before quoting a number from it:
  * It measures the APPLICATION tier only: a uvicorn process serving the dev
    byte path. In production nginx serves media with sendfile and media sits
    in a lower tc priority class (M1b) — neither is exercised here.
  * It therefore cannot measure radio airtime contention, which is the
    dominant effect on a real AP with real phones.
  * The portal timing goes through the SAME server process as media, so it is
    a direct interference measurement. The answer timing runs in the bench
    process (the bench server has no worker wired), so it measures CPU/disk
    contention from media I/O, not HTTP-path contention.
  * The numbers it prints are a REGRESSION FLOOR ("the app tier does not
    collapse"), not the field evidence for M1. That needs the Pi, real
    clients, and the tc classes applied.

Usage:
    python -m librarybox.media_bench [--streams 4] [--samples 15] [--json]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HOST = "127.0.0.1"


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return ordered[k]


def _summary(values: list[float]) -> dict:
    return {
        "n": len(values),
        "median_ms": round(statistics.median(values) * 1000, 1) if values else 0.0,
        "p95_ms": round(_pct(values, 95) * 1000, 1),
        "max_ms": round(max(values) * 1000, 1) if values else 0.0,
    }


def _make_library(root: Path, *, mb: int = 24) -> None:
    """A few big files of incompressible bytes. No content is downloaded (M2)."""
    (root / "audio" / "music").mkdir(parents=True, exist_ok=True)
    for i in range(3):
        (root / "audio" / "music" / f"bench{i}.mp3").write_bytes(os.urandom(mb * 1024 * 1024))


def _write_manifest(root: Path) -> None:
    from librarybox.media import AUDIO, DIRECT_PLAY, MediaItem, Manifest
    from librarybox.media_api import manifest_path_for

    items = []
    for p in sorted((root / "audio" / "music").glob("*.mp3")):
        items.append(MediaItem(
            rel_path=str(p.relative_to(root)), kind=AUDIO, tier=DIRECT_PLAY,
            duration_s=600.0, title=p.stem, size_bytes=p.stat().st_size,
            mtime=p.stat().st_mtime,
        ))
    m = Manifest(library_path=str(root), generated_at=time.time(), items=items)
    mp = manifest_path_for(root)
    mp.parent.mkdir(parents=True, exist_ok=True)
    m.save(mp)


def _wait_up(base: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/api/health", timeout=1).read()
            return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    return False


def _timed_get(url: str, headers: dict | None = None, read: bool = True) -> float:
    req = urllib.request.Request(url, headers=headers or {})
    start = time.perf_counter()
    with urllib.request.urlopen(req, timeout=30) as r:
        if read:
            r.read()
    return time.perf_counter() - start


def _saturate(base: str, rel: str, stop: threading.Event, counter: list) -> None:
    """Continuous ranged reads — what a player actually does."""
    offset = 0
    while not stop.is_set():
        try:
            hdrs = {"Range": f"bytes={offset}-{offset + 512 * 1024 - 1}"}
            _timed_get(f"{base}/media/{rel}", headers=hdrs)
            counter[0] += 1
            offset = (offset + 512 * 1024) % (16 * 1024 * 1024)
        except (urllib.error.URLError, OSError):
            time.sleep(0.05)


def _answer_latency(samples: int) -> list[float]:
    """A full local answer through the real Worker (mock retriever + model), in
    this process. This is the knowledge path M1 protects."""
    from dispatcher import JobStore
    from policy import Policies
    from worker import Chunk, Intake, Worker

    class _R:
        def search(self, q, corpus, top_k=6):
            time.sleep(0.002)      # stand in for a Qdrant hop
            return [Chunk("passage", "h.zim", "T", "S", "/kiwix/h/A/T")]

    class _M:
        def generate(self, messages, max_tokens):
            time.sleep(0.02)       # stand in for local generation
            return "answer [1]"

    store = JobStore(":memory:")
    w = Worker(store, Policies.load(), _R(), _M())
    out = []
    for i in range(samples):
        start = time.perf_counter()
        w.process(Intake(f"bench{i}", "medical", "triage",
                         {"symptom": "fever"}, consent_egress=True))
        out.append(time.perf_counter() - start)
    return out


def run(streams: int = 4, samples: int = 15, size_mb: int = 24) -> dict:
    repo = Path(__file__).resolve().parent.parent
    tmp = Path(tempfile.mkdtemp(prefix="lb-media-bench-"))
    lib = tmp / "media"
    _make_library(lib, mb=size_mb)
    _write_manifest(lib)

    policies = tmp / "policies.yaml"
    src = (repo / "policies.yaml").read_text(encoding="utf-8")
    src = src.replace("  enabled: false                # ships off",
                      "  enabled: true                 # bench")
    src = src.replace("  library_path: /srv/media", f"  library_path: {lib}")
    policies.write_text(src, encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "LIBRARYBOX_POLICIES": str(policies),
        "LIBRARYBOX_JOBS_DB": str(tmp / "jobs.db"),
        "LIBRARYBOX_WORKER": "0",
        "PYTHONPATH": str(repo),
    })
    port = 8971
    base = f"http://{HOST}:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app:app", "--host", HOST,
         "--port", str(port), "--log-level", "warning"],
        cwd=str(repo), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        if not _wait_up(base):
            raise RuntimeError("bench server did not come up")
        rel = "audio/music/bench0.mp3"

        idle_portal = [_timed_get(base + "/") for _ in range(samples)]
        idle_answer = _answer_latency(samples)

        stop = threading.Event()
        counter = [0]
        threads = [
            threading.Thread(target=_saturate, args=(base, rel, stop, counter), daemon=True)
            for _ in range(streams)
        ]
        for t in threads:
            t.start()
        time.sleep(1.5)                      # let the readers ramp

        load_portal = [_timed_get(base + "/") for _ in range(samples)]
        load_answer = _answer_latency(samples)

        stop.set()
        for t in threads:
            t.join(timeout=2)

        # A range request must still be correct under load (Task B1).
        req = urllib.request.Request(f"{base}/media/{rel}",
                                     headers={"Range": "bytes=100-199"})
        with urllib.request.urlopen(req, timeout=10) as r:
            range_status = r.status
            range_len = len(r.read())
            content_range = r.headers.get("content-range")

        return {
            "streams": streams, "samples": samples,
            "media_requests_served": counter[0],
            "range_check": {"status": range_status, "bytes": range_len,
                            "content_range": content_range},
            "portal_idle": _summary(idle_portal),
            "portal_under_media_load": _summary(load_portal),
            "answer_idle": _summary(idle_answer),
            "answer_under_media_load": _summary(load_answer),
            "scope": "application tier only (uvicorn dev byte path); "
                     "nginx sendfile + tc priority + radio airtime NOT exercised",
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--streams", type=int, default=4)
    ap.add_argument("--samples", type=int, default=15)
    ap.add_argument("--size-mb", type=int, default=24)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    result = run(streams=args.streams, samples=args.samples, size_mb=args.size_mb)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    print(f"M1 contention bench — {result['streams']} media streams, "
          f"{result['media_requests_served']} media requests served\n")
    for label in ("portal", "answer"):
        idle = result[f"{label}_idle"]
        load = result[f"{label}_under_media_load"]
        print(f"  {label:7} idle       median {idle['median_ms']:8.1f} ms  "
              f"p95 {idle['p95_ms']:8.1f} ms")
        print(f"  {label:7} under load median {load['median_ms']:8.1f} ms  "
              f"p95 {load['p95_ms']:8.1f} ms")
    print(f"\n  range check: {result['range_check']}")
    print(f"  scope: {result['scope']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
