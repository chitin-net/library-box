#!/usr/bin/env python3
"""P-A4 measurement harness. Logs one CSV row per second.

The human runs the meters and fills power_constants.yaml. This script only
records timestamps, optional watt-input, and a labeled phase so the constants
file can be produced without editing the schema.

    python -m librarybox.measure --out /tmp/power.csv --phase compute_idle
    python -m librarybox.measure --out /tmp/power.csv --phase inference --seconds 60

MEDIA LOAD CASE (M1 / addendum A4) — needs-hardware:
Sustained Wi-Fi TX plus NVMe reads is a materially different duty cycle from
the idle-plus-occasional-inference profile the current constants assume, and in
a media-enabled deployment it will likely dominate daily Wh. Record it with:

    python -m librarybox.measure --out /tmp/power.csv --phase media_audio \
        --streams 4 --seconds 300 --watts <meter reading>
    python -m librarybox.measure --out /tmp/power.csv --phase media_video \
        --streams 2 --seconds 300 --watts <meter reading>

`--streams` is recorded on every row so a later analysis can regress watts
against concurrency. Until those rows exist with real meter readings, the
profiler must NOT present media-inclusive numbers as measured — media phases
carry no constants yet and power_constants.yaml stays `status: placeholder`
for them (A6).
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Library Box power-measurement CSV logger")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--phase", required=True,
                    help="idle|compute_idle|inference|dish_standby|dish_active|"
                         "dish_wake|charging|float|media_audio|media_video|media_mixed")
    ap.add_argument("--seconds", type=int, default=30)
    ap.add_argument("--watts", type=float, default=None,
                    help="optional meter reading to stamp on every row")
    ap.add_argument("--platform", default="pi5")
    ap.add_argument("--streams", type=int, default=0,
                    help="concurrent media streams during a media_* phase "
                         "(recorded per row so watts can be regressed on it)")
    args = ap.parse_args(argv)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    new = not args.out.exists()
    with args.out.open("a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["utc", "unix", "platform", "phase", "watts", "streams"])
        end = time.time() + args.seconds
        while time.time() < end:
            now = time.time()
            w.writerow([
                datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
                f"{now:.3f}", args.platform, args.phase,
                "" if args.watts is None else f"{args.watts:.3f}",
                args.streams,
            ])
            f.flush()
            time.sleep(1)
    print(f"wrote {args.seconds}s of {args.phase} to {args.out}", file=sys.stderr)
    print("Next: compute mean/peak from the CSV and write librarybox/fixtures/power_constants.yaml")
    print("Set status: measured and fill date, hardware_revision, firmware.")
    if args.phase.startswith("media_"):
        print("MEDIA LOAD CASE: this phase has NO constants yet. Do not let the "
              "profiler report media-inclusive autonomy as measured until these "
              "rows are collected on real hardware with a meter (A6/M1).",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
