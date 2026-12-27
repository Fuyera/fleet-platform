#!/usr/bin/env python3
"""Small offline Vehicle IoT benchmark. Run from the repository root.

    python tools/benchmark.py > benchmark-result.json

Requires only Python's standard library and this repository's viot package.
Creates its own temporary SQLite databases and deletes them on completion.
Never opens an application database, connects to a server, or sends telemetry.
This is a single-process functional-path benchmark, not a network load test.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def percentile(values: list[float], proportion: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * proportion) - 1)]


def run(args: argparse.Namespace) -> dict:
    from viot import jt808
    from viot.db import connect
    from viot.hub import Hub

    start_ms = 1_798_128_000_000
    reports = []
    # Prepare a synthetic loop, not a road-network route; no map service is used.
    for sample in range(args.points):
        timestamp = start_ms + sample * 2000
        for vehicle in range(args.vehicles):
            angle = 2 * math.pi * (sample / args.points + vehicle / args.vehicles)
            location = jt808.Location(
                alarm=0,
                status=3,
                lat=1.30 + 0.002 * math.sin(angle),
                lon=103.84 + 0.003 * math.cos(angle),
                altitude=8,
                speed=35,
                heading=int(math.degrees(angle)) % 360,
                ts=timestamp,
                mileage=100 + sample * 0.02,
                signal=28,
                satellites=12,
                soc=80,
            )
            body = jt808.build_location(location)
            frame = jt808.encode(
                jt808.Message(
                    jt808.T_LOCATION,
                    f"{vehicle + 1:012d}",
                    sample % 65536,
                    body,
                )
            )
            reports.append((vehicle, frame[1:-1], timestamp))

    runs = []
    all_track_ms = []
    for repetition in range(args.repeat):
        with tempfile.TemporaryDirectory(prefix="viot-benchmark-") as directory:
            db = connect(Path(directory) / "benchmark.db")
            try:
                hub = Hub(db, start_ms)
                ids = [
                    hub.add_vehicle(f"BENCH-{i + 1:03d}", f"{i + 1:012d}", 80) for i in range(args.vehicles)
                ]
                for vid in ids:
                    hub.seen(vid, start_ms)
                for zone in range(7):
                    angle = 2 * math.pi * zone / 7
                    points = [[103.84 + 0.003 * math.cos(angle), 1.30 + 0.002 * math.sin(angle)]]
                    db.execute(
                        "INSERT INTO zones (name, shape, points, radius, on_enter, "
                        "on_leave, level) VALUES (?, 'circle', ?, 80, 1, 1, ?)",
                        (f"Benchmark zone {zone + 1}", json.dumps(points), "Warning"),
                    )
                db.commit()
                hub.watch.load()
                pragmas = {
                    name: db.execute(f"PRAGMA {name}").fetchone()[0]
                    for name in ("journal_mode", "synchronous", "page_size")
                }
                started = time.perf_counter()
                for vehicle, frame, timestamp in reports:
                    message = jt808.decode(frame)
                    outcome = hub.ingest(ids[vehicle], message.body, timestamp)
                    if outcome != "live":
                        raise RuntimeError(f"Unexpected ingest result: {outcome}")
                elapsed = time.perf_counter() - started
                count = db.execute("SELECT count(*) FROM positions").fetchone()[0]
                if count != len(reports):
                    raise RuntimeError(f"Expected {len(reports)} positions; got {count}")
                track_ms = []
                end_ms = start_ms + (args.points - 1) * 2000
                # One untimed warm-up. The database and OS cache are warm.
                hub.track(ids[0], start_ms, end_ms, limit=args.points)
                for _ in range(args.queries):
                    began = time.perf_counter()
                    track = hub.track(ids[0], start_ms, end_ms, limit=args.points)
                    track_ms.append((time.perf_counter() - began) * 1000)
                    if track["truncated"] or len(track["points"]) != args.points:
                        raise RuntimeError("Replay query did not return the full track")
                all_track_ms.extend(track_ms)
                runs.append(
                    {
                        "run": repetition + 1,
                        "ingest_seconds": round(elapsed, 6),
                        "ingest_reports_per_second": round(len(reports) / elapsed, 2),
                        "persisted_positions": count,
                        "generated_alarms": db.execute("SELECT count(*) FROM alarms").fetchone()[0],
                        "track_median_ms": round(statistics.median(track_ms), 4),
                        "track_p95_ms": round(percentile(track_ms, 0.95), 4),
                    }
                )
            finally:
                db.close()
    return {
        "measured_at_utc": datetime.now(UTC).isoformat(),
        "environment": {
            "os": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "sqlite_pragmas": pragmas,
        },
        "workload": {
            "vehicles": args.vehicles,
            "points_per_vehicle": args.points,
            "reports_per_run": len(reports),
            "geofences": 7,
            "repetitions": args.repeat,
            "track_queries_per_run": args.queries,
            "track_points_per_query": args.points,
            "ingest_path": "JT/T 808 frame decode -> Hub.ingest -> SQLite commit per report",
            "included": [
                "location parsing",
                "position deduplication",
                "current location update",
                "default alarm rules",
                "seven geofences with entry/exit events",
            ],
            "excluded": [
                "frame generation",
                "TCP stream framing and sockets",
                "terminal authentication",
                "Hub.seen per report",
                "SSE delivery",
                "HTTP/JSON serialization",
                "map API/network",
                "browser rendering",
                "scheduled background jobs",
            ],
            "storage": "fresh temporary on-disk SQLite database per run; WAL, synchronous=NORMAL",
            "execution": "sequential, single process, no clients or listeners",
            "track_cache": "warm database/OS cache; one vehicle, full track; dict conversion included",
        },
        "results": {
            "median_ingest_reports_per_second": round(
                statistics.median(run["ingest_reports_per_second"] for run in runs), 2
            ),
            "track_median_ms": round(statistics.median(all_track_ms), 4),
            "track_p95_ms": round(percentile(all_track_ms, 0.95), 4),
            "runs": runs,
        },
        "limitations": (
            "Local offline measurement only. It is not server capacity, concurrent-device capacity, "
            "TCP/HTTP throughput, browser FPS, or a durability benchmark. Filesystem/OS caching, "
            "hardware, Python/SQLite versions, dataset size and background load affect results. "
            "The synthetic loop is a benchmark input and is not evidence of real-road routing."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vehicles", type=positive_int, default=36)
    parser.add_argument("--points", type=positive_int, default=500)
    parser.add_argument("--repeat", type=positive_int, default=3)
    parser.add_argument("--queries", type=positive_int, default=100)
    args = parser.parse_args()
    root = next(
        (
            p
            for p in (Path.cwd(), Path(__file__).resolve().parent.parent)
            if (p / "viot" / "hub.py").is_file()
        ),
        None,
    )
    if root is None:
        parser.error("Run from the repository root, or place this script in tools/.")
    sys.path.insert(0, str(root))
    print(json.dumps(run(args), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
