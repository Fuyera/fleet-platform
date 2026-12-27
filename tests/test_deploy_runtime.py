"""The container wrapper must bound storage and stop the demo cleanly."""

import contextlib
import io
import json
import signal
import sqlite3
import subprocess
import sys
from datetime import datetime
from types import SimpleNamespace

import pytest

from deploy import runtime
from viot.db import DEMO_ID


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


@pytest.mark.parametrize(
    "now, expected",
    [
        ("2026-12-26T04:09:59+08:00", "2026-12-26T04:10:00+08:00"),
        ("2026-12-26T04:10:00+08:00", "2026-12-27T04:10:00+08:00"),
        ("2026-12-26T04:10:01+08:00", "2026-12-27T04:10:00+08:00"),
        ("2026-12-31T23:59:59+08:00", "2027-01-01T04:10:00+08:00"),
        ("2026-12-25T20:09:59+00:00", "2026-12-25T20:10:00+00:00"),
    ],
)
def test_reset_time_is_unambiguous_and_does_not_retrigger(now, expected):
    assert runtime.next_reset(timestamp(now)) == timestamp(expected)


@pytest.fixture
def health_setup(tmp_path, monkeypatch):
    config = runtime.Config("fleet.example.com", 8609, tmp_path / "demo.db", "Fleet Operations")
    now = timestamp("2026-12-26T12:00:00+08:00")
    with contextlib.closing(sqlite3.connect(config.database)) as database, database:
        database.execute(f"PRAGMA application_id={DEMO_ID}")
        database.execute("CREATE TABLE positions (id INTEGER PRIMARY KEY, received_at INTEGER)")
        database.execute("INSERT INTO positions VALUES (1, ?)", (int(now * 1000),))
    info = {"demo": True, "viewer_only": True, "user": None, "brand": config.brand}
    requests = []

    def open_session(request, timeout):
        requests.append((request, timeout))
        return io.BytesIO(json.dumps(info).encode())

    def build_opener(handler):
        assert handler.proxies == {}
        return SimpleNamespace(open=open_session)

    monkeypatch.setattr(runtime.urllib.request, "build_opener", build_opener)
    monkeypatch.setattr(runtime, "free_space", lambda _: runtime.MIN_FREE)
    return config, now, info, requests


def test_health_reads_committed_reports_without_writes_or_user_session(health_setup, monkeypatch):
    config, now, _, requests = health_setup
    original = config.database.read_bytes()
    original_connect = sqlite3.connect
    probes = []

    def readonly_connect(database_uri, **kwargs):
        assert database_uri.endswith("?mode=ro") and kwargs["uri"] is True
        probes.append(database_uri)
        return original_connect(database_uri, **kwargs)

    monkeypatch.setattr(runtime.sqlite3, "connect", readonly_connect)
    runtime.health(config, now)
    assert config.database.read_bytes() == original
    assert len(probes) == 1
    request, timeout = requests[0]
    assert request.full_url == "http://127.0.0.1:8609/api/session"
    assert request.get_method() == "GET" and timeout == 4
    assert request.get_header("Host") == config.host
    assert request.get_header("X-forwarded-proto") == "https"
    assert not request.has_header("Cookie")


@pytest.mark.parametrize("age", [61, -6])
def test_health_rejects_stale_or_future_received_time(health_setup, age):
    config, now, _, _ = health_setup
    with contextlib.closing(sqlite3.connect(config.database)) as database, database:
        database.execute("UPDATE positions SET received_at=?", (int((now - age) * 1000),))
    with pytest.raises(RuntimeError, match="recently committed"):
        runtime.health(config, now)


@pytest.mark.parametrize(
    "change",
    [{"viewer_only": False}, {"demo": False}, {"brand": "Other demo"}, {"user": {"role": "viewer"}}],
)
def test_health_rejects_wrong_session_settings(health_setup, change):
    config, now, info, _ = health_setup
    info.update(change)
    with pytest.raises(RuntimeError, match="settings"):
        runtime.health(config, now)


def test_health_rejects_low_space_before_contacting_service(health_setup, monkeypatch):
    config, now, _, requests = health_setup
    monkeypatch.setattr(runtime, "free_space", lambda _: runtime.MIN_FREE - 1)
    with pytest.raises(RuntimeError, match="free-space"):
        runtime.health(config, now)
    assert requests == []


@pytest.mark.parametrize("bad_database", ["empty", "unmarked", "missing"])
def test_health_rejects_missing_reports_and_non_demo_databases(health_setup, bad_database):
    config, now, _, _ = health_setup
    if bad_database == "missing":
        config.database.unlink()
    else:
        with contextlib.closing(sqlite3.connect(config.database)) as database, database:
            database.execute(
                "DELETE FROM positions" if bad_database == "empty" else "PRAGMA application_id=0"
            )
    with pytest.raises((RuntimeError, sqlite3.OperationalError)):
        runtime.health(config, now)
    if bad_database == "missing":
        assert not config.database.exists()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_stop_child_forwards_signals_and_waits_for_exit(signum):
    code = (
        "import signal,time,sys; "
        "signal.signal(signal.SIGTERM,lambda *_:sys.exit(23)); "
        "signal.signal(signal.SIGINT,lambda *_:sys.exit(24)); "
        "print('ready',flush=True); time.sleep(60)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", code], start_new_session=True, stdout=subprocess.PIPE, text=True
    ) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            runtime.stop_child(child, signum)
            assert child.returncode == (23 if signum == signal.SIGTERM else 24)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def test_unresponsive_child_is_killed_within_bound(monkeypatch):
    monkeypatch.setattr(runtime, "STOP_TIMEOUT", 0.05)
    code = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('ready',flush=True); time.sleep(60)"
    with subprocess.Popen(
        [sys.executable, "-c", code], start_new_session=True, stdout=subprocess.PIPE, text=True
    ) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            runtime.stop_child(child)
            assert child.returncode == -signal.SIGKILL
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.parametrize("reason", ["schedule", "space", "signal", "child_failed", "probe_failed"])
def test_supervisor_stops_once_and_restores_signal_handlers(health_setup, monkeypatch, reason):
    config, _, _, _ = health_setup
    now = timestamp("2026-12-26T04:09:59+08:00")
    clock, available = [now], [runtime.MIN_FREE]
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    child = SimpleNamespace(returncode=None)
    child.poll = lambda: child.returncode
    spawned, stopped = [], []
    monkeypatch.setattr(runtime.time, "time", lambda: clock[0])
    monkeypatch.setattr(runtime, "free_space", lambda _: available[0])
    monkeypatch.setattr(
        runtime.subprocess, "Popen", lambda *args, **kwargs: spawned.append((args, kwargs)) or child
    )
    monkeypatch.setattr(runtime, "stop_child", lambda process, sig: stopped.append((process, sig)))

    class Event:
        def set(self):
            pass

        def wait(self, seconds):
            assert seconds == runtime.CHECK_INTERVAL
            if reason == "schedule":
                clock[0] += 2
            elif reason == "space":
                available[0] -= 1
            elif reason == "signal":
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            elif reason == "child_failed":
                child.returncode = 3
            else:
                raise OSError("stat failure")

    monkeypatch.setattr(runtime.threading, "Event", Event)
    if reason == "probe_failed":
        with pytest.raises(OSError, match="stat failure"):
            runtime.supervise(config)
    else:
        assert runtime.supervise(config) == {"signal": 143, "child_failed": 3}.get(reason, 0)
    assert len(spawned) == 1 and spawned[0][1]["start_new_session"] is True
    assert stopped == [(child, signal.SIGTERM)]
    assert all(signal.getsignal(s) is handler for s, handler in handlers.items())


def test_low_space_at_start_never_starts_demo(health_setup, monkeypatch):
    config, _, _, _ = health_setup
    monkeypatch.setattr(runtime, "free_space", lambda _: runtime.MIN_FREE - 1)
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("Must not start"))
    with pytest.raises(RuntimeError, match="startup"):
        runtime.supervise(config)
