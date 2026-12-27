"""连接切换、关停与异常分包的回归检查。"""

import asyncio
import socket
from unittest.mock import AsyncMock, Mock

import pytest

from viot import jt808 as j
from viot.db import connect
from viot.gateway import Gateway, Session
from viot.hub import Hub

PHONE = "12605718001"


def test_dropped_vehicle_cannot_publish_buffered_frames():
    hub = Mock()
    gate = Gateway(hub, lambda: 1000)
    old = Session(Mock())
    old.vid, old.phone = 1, PHONE
    old.send = AsyncMock()
    gate.sessions[1] = old
    gate.drop(1)
    old.writer.close.assert_called_once()
    assert not asyncio.run(gate._handle(old, j.Message(j.T_LOGOUT, PHONE, 5)))
    hub.seen.assert_not_called()
    hub.logout.assert_not_called()


def test_replaced_session_cannot_log_out_current_connection():
    async def run():
        hub = Mock()
        gate = Gateway(hub, lambda: 1000)
        old, current = Session(Mock()), Session(Mock())
        old.vid = current.vid = 1
        old.phone = current.phone = PHONE
        old.send = AsyncMock()
        gate.sessions[1] = current

        assert not await gate._handle(old, j.Message(j.T_LOGOUT, PHONE, 5))
        hub.logout.assert_not_called()
        hub.seen.assert_not_called()
        old.send.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("prebound", [False, True])
def test_stop_waits_for_connection_handlers(tmp_path, prebound):
    async def run():
        db = connect(tmp_path / "gateway.db")
        gate = Gateway(Hub(db, 1000))
        handling, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def handle(session, message):
            handling.set()
            await release.wait()
            finished.set()
            return False

        gate._handle = handle
        bound = socket.socket() if prebound else None
        if bound is not None:
            bound.bind(("127.0.0.1", 0))
        port = await gate.start("127.0.0.1", bound if prebound else 0)
        if bound is not None:
            assert port == bound.getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(j.encode(j.Message(j.T_HEARTBEAT, PHONE, 0)))
            await writer.drain()
            await asyncio.wait_for(handling.wait(), 1)
            stopping = asyncio.create_task(gate.stop())
            # EOF confirms that stop has closed the transport while the handler is active.
            assert await asyncio.wait_for(reader.read(), 1) == b""
            await asyncio.sleep(0)
            assert not stopping.done()
            release.set()
            await asyncio.wait_for(stopping, 1)
            assert finished.is_set()
            assert not gate.open and not gate.sessions
            if bound is not None:
                assert bound.fileno() == -1
            await gate.stop()  # 清理可重复调用
        finally:
            release.set()
            writer.close()
            await writer.wait_closed()
            await gate.stop()
            db.close()

    asyncio.run(run())


def test_fragment_count_cannot_change_mid_message():
    session = Session(Mock())
    assert session.assemble(j.Message(j.T_BATCH, PHONE, 10, b"a", total=3, index=1)) is None
    with pytest.raises(j.ProtocolError, match="分包"):
        session.assemble(j.Message(j.T_BATCH, PHONE, 11, b"b", total=2, index=2))


def test_conflicting_duplicate_fragment_is_rejected():
    session = Session(Mock())
    part = j.Message(j.T_BATCH, PHONE, 10, b"a", total=2, index=1)
    assert session.assemble(part) is None
    assert session.assemble(part) is None
    with pytest.raises(j.ProtocolError, match="分包"):
        session.assemble(j.Message(j.T_BATCH, PHONE, 10, b"different", total=2, index=1))


def test_malformed_batch_does_not_store_earlier_items():
    async def run():
        hub = Mock()
        gate = Gateway(hub, lambda: 1000)
        session = Session(Mock())
        session.vid, session.phone = 1, PHONE
        session.send = AsyncMock()
        gate.sessions[1] = session
        valid = j.build_location(j.Location(0, 3, 27.8, 114.9, 60, 50, 90, 1792456205000))
        message = j.Message(j.T_BATCH, PHONE, 1, j.build_batch([valid, b"bad"], True))
        assert await gate._handle(session, message)
        hub.ingest.assert_not_called()
        assert j.parse_ack(session.send.call_args.args[1])[2] == j.BAD

    asyncio.run(run())
