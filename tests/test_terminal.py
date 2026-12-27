"""模拟终端的选车、独立采样和断线恢复。全部使用内存传输。"""

import asyncio
import contextlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from demo import run as demo
from viot import jt808 as j
from viot.hub import HubError


def terminal(speed=0):
    car = SimpleNamespace(speed=speed, phone="12605718001", plate="测A1")
    result = demo.Terminal(car, SimpleNamespace(hour=12), 7608)
    result.online = True
    return result


@pytest.mark.parametrize("vid", [0, -1, 3])
def test_explicit_unknown_vehicle_is_not_replaced(vid):
    fleet = [terminal(10), terminal(10)]
    with pytest.raises(HubError, match="不是模拟终端") as exc:
        demo.Director(fleet).play("fatigue", vid)
    assert exc.value.status == 409
    assert all(not t.forced for t in fleet)


def test_explicit_parked_vehicle_can_disconnect_without_switching():
    fleet = [terminal(), terminal(10)]
    assert demo.Director(fleet).play("tunnel", 1) == 1
    assert fleet[0].dark_until > time.time() and not fleet[0].online
    assert fleet[1].dark_until == 0 and fleet[1].online


@pytest.mark.parametrize("offline", ["disconnected", "tunnel"])
def test_explicit_offline_vehicle_is_not_replaced(offline):
    fleet = [terminal(10), terminal(10)]
    if offline == "disconnected":
        fleet[0].online = False
    else:
        fleet[0].dark_until = time.time() + 45
    with pytest.raises(HubError, match="尚未联网或正在断网"):
        demo.Director(fleet).play("fatigue", 1)
    assert all(not t.forced for t in fleet)


def test_safety_scene_matches_displayed_moving_threshold():
    fleet = [terminal(3 / 3.6), terminal(10)]
    director = demo.Director(fleet)
    with pytest.raises(HubError, match="车速未超过 3 km/h"):
        director.play("fatigue", 1)
    fleet[0].car.speed = 4 / 3.6
    assert director.play("fatigue", 1) == 1
    assert fleet[0].forced and not fleet[1].forced


def test_unselected_scene_chooses_an_eligible_terminal():
    fleet = [terminal(), terminal(10)]
    assert demo.Director(fleet).play("fatigue", None) == 2
    assert demo.Director(fleet).play("tunnel", None) == 2


def test_delayed_sampling_does_not_catch_up_in_a_burst(monkeypatch):
    async def go():
        t = terminal()
        t.next = 1
        monkeypatch.setattr(demo.time, "monotonic", lambda: 100)
        sleep = AsyncMock()
        monkeypatch.setattr(demo.asyncio, "sleep", sleep)
        await t.beat()
        sleep.assert_awaited_once_with(demo.TICK)

    asyncio.run(go())


def test_send_keeps_its_serial_while_another_message_is_sent():
    async def go():
        t = terminal()
        sent = []

        async def drain():
            t.serial += 1  # 监听协程可在 drain 等待期间发送指令应答

        t.writer = SimpleNamespace(write=sent.append, drain=drain)
        assert await t.send(j.T_HEARTBEAT, b"") == 0
        assert j.decode(sent[0][1:-1]).serial == 0

    asyncio.run(go())


class Peer:
    """仅在确认后允许客户端释放缓存的内存平台。"""

    def __init__(self, wire):
        self.wire, self.inbox = wire, asyncio.Queue()
        self.closed = False
        self.serial = 0

    async def read(self, _):
        return await self.inbox.get()

    def write(self, frame):
        if self.closed:
            raise ConnectionError
        msg = j.decode(frame[1:-1])
        self.wire.messages.append(msg)
        if msg.id == j.T_REGISTER:
            mid, body = j.P_REGISTER_ACK, j.build_register_ack(msg.serial, 0, "fresh-token")
        else:
            result = j.FAIL if msg.id == j.T_AUTH and j.parse_auth(msg) != "fresh-token" else j.OK
            mid, body = j.P_ACK, j.build_ack(msg.serial, msg.id, result)
            if msg.id == j.T_LOCATION and self.wire.block_live:
                self.wire.blocked = self
                return
        reply = j.Message(mid, msg.phone, self.serial, body, True)
        self.serial += 1
        self.inbox.put_nowait(j.encode(reply))

    async def drain(self):
        if self.closed:
            raise ConnectionError

    def close(self):
        if not self.closed:
            self.closed = True
            self.inbox.put_nowait(b"")

    async def wait_closed(self):
        pass


class Wire:
    def __init__(self, refused=0, block_live=False):
        self.refused, self.block_live, self.blocked = refused, block_live, None
        self.messages, self.peers = [], []

    async def connect(self, *_):
        if self.refused:
            self.refused -= 1
            raise ConnectionRefusedError
        peer = Peer(self)
        self.peers.append(peer)
        return peer, peer


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.001)


def sampled_terminal(monkeypatch, wire):
    t, sampled = terminal(), []
    t.online = False
    start = int(time.time()) * 1000

    def sample():
        body = j.build_location(j.Location(0, 3, 30.2, 120.1, 10, 30, 90, start + len(sampled) * 2000))
        sampled.append(body)
        return body

    t.sample = sample
    monkeypatch.setattr(demo, "TICK", 0.01)
    monkeypatch.setattr(demo.random, "random", lambda: 0)
    monkeypatch.setattr(demo.asyncio, "open_connection", wire.connect)
    return t, sampled


def backfilled(wire):
    return [body for msg in wire.messages if msg.id == j.T_BATCH for body in j.parse_batch(msg.body)[1]]


def test_connection_failures_keep_sampling_and_backfill_after_reconnect(monkeypatch):
    async def go():
        wire = Wire(refused=4)
        t, sampled = sampled_terminal(monkeypatch, wire)
        task = asyncio.create_task(t.run())
        try:
            await until(lambda: len(sampled) >= 3)
            offline = sampled[:]
            assert not wire.peers
            assert t.cache == sampled
            await until(lambda: any(m.id == j.T_LOCATION for m in wire.messages))
            assert all(body in backfilled(wire) for body in offline)
            assert t.online
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert all(p.closed for p in wire.peers)

    asyncio.run(go())


def test_waiting_for_ack_keeps_sampling_and_failed_report_is_backfilled(monkeypatch):
    async def go():
        wire = Wire(block_live=True)
        t, sampled = sampled_terminal(monkeypatch, wire)
        task = asyncio.create_task(t.run())
        try:
            await until(lambda: wire.blocked is not None)
            blocked_body = next(m.body for m in wire.messages if m.id == j.T_LOCATION)
            before = len(sampled)
            await until(lambda: len(sampled) >= before + 3)
            pending = t.cache[:]
            assert blocked_body in pending and len(pending) >= 4
            wire.block_live = False
            wire.blocked.close()
            await until(lambda: len(wire.peers) >= 2 and all(body in backfilled(wire) for body in pending))
            assert blocked_body in backfilled(wire)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())


def test_rejected_old_token_registers_again(monkeypatch):
    async def go():
        wire = Wire()
        t, _ = sampled_terminal(monkeypatch, wire)
        t.token = "old-token"
        task = asyncio.create_task(t.run())
        try:
            await until(lambda: t.online)
            assert len(wire.peers) == 2
            assert sum(m.id == j.T_REGISTER for m in wire.messages) == 1
            assert t.token == "fresh-token"
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())


def test_first_connection_reports_live_without_false_backfill(monkeypatch):
    async def go():
        wire = Wire()
        t, _ = sampled_terminal(monkeypatch, wire)
        task = asyncio.create_task(t.run())
        try:
            await until(lambda: sum(m.id == j.T_LOCATION for m in wire.messages) >= 2)
            assert not backfilled(wire)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    asyncio.run(go())
