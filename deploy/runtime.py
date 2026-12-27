"""Bound the lifetime and storage use of the public, disposable fleet demo."""

import argparse
import contextlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from viot.db import DEMO_ID

UTC8 = timezone(timedelta(hours=8))
MIN_FREE = 48 * 1024 * 1024
CHECK_INTERVAL = 5
STOP_TIMEOUT = 15
MAX_POSITION_AGE = 60


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    database: Path
    brand: str

    @classmethod
    def from_env(cls):
        english = os.environ.get("VIOT_LANG") == "en"
        host = os.environ["VIOT_DEMO_HOST"]
        database = Path(os.environ["VIOT_DEMO_DB"])
        port = int(os.environ.get("VIOT_HTTP_PORT", "8609" if english else "8608"))
        if not host or not database.is_absolute() or not 1 <= port <= 65535:
            raise ValueError("Invalid hosted demo configuration")
        return cls(host, port, database, "Fleet Operations" if english else "车联网运营平台")


def next_reset(now: float) -> float:
    """Next 04:10 in UTC+8, strictly after now so a restart cannot retrigger it."""
    current = datetime.fromtimestamp(now, UTC8)
    reset = current.replace(hour=4, minute=10, second=0, microsecond=0)
    if reset <= current:
        reset += timedelta(days=1)
    return reset.timestamp()


def free_space(config: Config) -> int:
    return shutil.disk_usage(config.database.parent).free


def health(config: Config, now: float | None = None) -> None:
    """Read HTTP state and a recent committed report without opening a user session."""
    if free_space(config) < MIN_FREE:
        raise RuntimeError("Demo data volume is below the free-space reserve")
    request = urllib.request.Request(
        f"http://127.0.0.1:{config.port}/api/session",
        headers={"Host": config.host, "X-Forwarded-Proto": "https"},
    )
    # Never send this loopback probe through a proxy supplied by the host environment.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=4) as response:
        info = json.loads(response.read(65536))
    if not (
        isinstance(info, dict)
        and info.get("demo") is True
        and info.get("viewer_only") is True
        and info.get("user") is None
        and info.get("brand") == config.brand
    ):
        raise RuntimeError("Public demo session settings do not match this instance")
    with contextlib.closing(
        sqlite3.connect(config.database.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as database:
        database.execute("PRAGMA query_only=ON")
        database.execute("BEGIN")
        if database.execute("PRAGMA application_id").fetchone()[0] != DEMO_ID:
            raise RuntimeError("Database is not marked as a disposable demo")
        latest = database.execute("SELECT received_at FROM positions ORDER BY id DESC LIMIT 1").fetchone()
    now = time.time() if now is None else now
    if (
        not latest
        or not isinstance(latest[0], (int, float))
        or not now - MAX_POSITION_AGE <= latest[0] / 1000 <= now + 5
    ):
        raise RuntimeError("No recently committed vehicle report")


def stop_child(child: subprocess.Popen, signum: int = signal.SIGTERM) -> None:
    """Stop the isolated child process group and reap the main process within a bound."""
    if child.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(child.pid, signum)
    try:
        child.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)


def supervise(config: Config) -> int:
    if free_space(config) < MIN_FREE:
        raise RuntimeError("Demo data volume is below the free-space reserve at startup")
    deadline = next_reset(time.time())
    stopping = threading.Event()
    requested_signal = None

    def request_stop(signum, _frame):
        nonlocal requested_signal
        if requested_signal is None:
            requested_signal = signum
        stopping.set()

    previous = {s: signal.signal(s, request_stop) for s in (signal.SIGTERM, signal.SIGINT)}
    child = None
    try:
        child = subprocess.Popen([sys.executable, "-m", "demo.run"], start_new_session=True)
        print(f"Demo reset scheduled for {datetime.fromtimestamp(deadline, UTC8).isoformat()}", flush=True)
        while child.poll() is None:
            if requested_signal is not None:
                return 128 + requested_signal
            if time.time() >= deadline:
                print("Scheduled demo reset", flush=True)
                return 0
            if free_space(config) < MIN_FREE:
                print("Demo reset before the data volume fills", flush=True)
                return 0
            stopping.wait(CHECK_INTERVAL)
        return child.returncode if child.returncode >= 0 else 128 - child.returncode
    finally:
        try:
            if child is not None:
                stop_child(child, requested_signal or signal.SIGTERM)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health", action="store_true", help="Check the running demo without modifying it")
    args = parser.parse_args()
    try:
        config = Config.from_env()
        if args.health:
            health(config)
            return 0
        return supervise(config)
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error) as exc:
        print(f"Demo runtime failed: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
