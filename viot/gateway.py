"""终端接入网关：TCP 连接、鉴权、应答、分包重组、指令下发。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import time
from collections.abc import Callable

from . import jt808 as j
from .hub import Hub, HubError
from .locale import t as tr

log = logging.getLogger("viot.gateway")
AUTH_TIMEOUT = 30
MAX_SESSIONS = 5000
BACKLOG = 1024  # 基站恢复后大批终端会同时重连，排队位置要留够
MAX_PARTS = 64


def now_ms() -> int:
    return int(time.time() * 1000)


class Session:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.vid: int | None = None
        self.phone: str | None = None
        self.v2019 = False
        self.serial = 0
        self.waiting: dict[tuple[int, int], int] = {}  # (流水号, 消息号) -> 指令编号
        self.parts: dict[tuple[int, int], tuple[int, dict[int, bytes]]] = {}

    async def send(self, mid: int, body: bytes) -> int:
        serial = self.serial
        self.serial = (serial + 1) & 0xFFFF
        self.writer.write(j.encode(j.Message(mid, self.phone, serial, body, self.v2019)))
        await asyncio.wait_for(self.writer.drain(), 5)
        return serial

    def assemble(self, msg: j.Message) -> bytes | None:
        """收齐分包才返回完整包体。"""
        if msg.total == 1:
            return msg.body
        if msg.total > MAX_PARTS:
            raise j.ProtocolError(tr("分包过多", "Too many message fragments"))
        key = (msg.id, (msg.serial - msg.index + 1) & 0xFFFF)
        total, parts = self.parts.setdefault(key, (msg.total, {}))
        if total != msg.total or (msg.index in parts and parts[msg.index] != msg.body):
            del self.parts[key]
            raise j.ProtocolError(
                tr("分包总数或重复包内容不一致", "Inconsistent fragment count or duplicate fragment content")
            )
        parts[msg.index] = msg.body
        if len(parts) == msg.total:
            del self.parts[key]
            return b"".join(parts[i] for i in range(1, msg.total + 1))
        while len(self.parts) > 4:  # 没收齐的旧包不无限攒着
            del self.parts[next(iter(self.parts))]
        return None


class Gateway:
    def __init__(self, hub: Hub, clock: Callable[[], int] = now_ms):
        self.hub = hub
        self.clock = clock
        self.sessions: dict[int, Session] = {}
        self.open: set[asyncio.StreamWriter] = set()
        self.server: asyncio.Server | None = None
        self.tasks: set[asyncio.Task] = set()
        self.stopping = False

    async def start(self, host: str, port: int | socket.socket) -> int:
        self.stopping = False
        if isinstance(port, socket.socket):
            self.server = await asyncio.start_server(self._accept, sock=port, backlog=BACKLOG)
        else:
            self.server = await asyncio.start_server(self._accept, host, port, backlog=BACKLOG)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is None:
            return
        self.stopping = True
        self.server.close()
        for writer in list(self.open):
            writer.close()
        # Server.wait_closed() 只等待传输关闭，处理任务还可能在读缓冲区或写数据库。
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.server.wait_closed()

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.stopping or len(self.open) >= MAX_SESSIONS:
            writer.close()
            return
        self.open.add(writer)
        task = asyncio.create_task(self._serve(reader, writer))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        s, framer = Session(writer), j.Framer()
        deadline = time.monotonic() + AUTH_TIMEOUT
        try:
            while True:
                # 没鉴权的连接总共只给 30 秒，不因为一直发消息而延长
                wait = self.hub.cfg.quiet_ms / 1000 * 3 if s.vid else deadline - time.monotonic()
                chunk = await asyncio.wait_for(reader.read(4096), max(wait, 0))
                if not chunk:
                    break
                for frame in framer.feed(chunk):
                    try:
                        msg = j.decode(frame)
                    except j.ProtocolError as e:
                        if s.phone:
                            self.hub.link(s.phone, "bad", str(e), self.clock())
                        continue  # 坏帧不应答，终端会按协议重发
                    if not await self._handle(s, msg):
                        return
        except (TimeoutError, ConnectionError, j.ProtocolError) as e:
            log.info(tr("连接关闭 %s: %s", "Connection closed %s - %s"), s.phone, e or type(e).__name__)
        finally:
            self.open.discard(writer)
            if s.vid and self.sessions.get(s.vid) is s:  # 已被新连接顶替的旧连接不能动新会话
                del self.sessions[s.vid]
                self.hub.link(s.phone, "disconnect", "", self.clock())
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _handle(self, s: Session, msg: j.Message) -> bool:
        """处理一条消息，返回 False 表示断开。"""
        now = self.clock()
        if s.vid is not None and self.sessions.get(s.vid) is not s:
            return False  # 新连接已接管，旧连接缓冲区里剩余的报文不能改变车辆状态
        if s.vid and msg.phone != s.phone:
            self.hub.link(
                s.phone,
                "bad",
                tr("同一连接里终端手机号变了", "Terminal phone number changed within the same connection"),
                now,
            )
            return False
        s.phone, s.v2019 = msg.phone, msg.v2019

        if s.vid is None and msg.id not in (j.T_REGISTER, j.T_AUTH):
            await s.send(j.P_ACK, j.build_ack(msg.serial, msg.id, j.FAIL))
            return True
        if s.vid:
            self.hub.seen(s.vid, now)

        try:
            body = s.assemble(msg)
            result = j.OK if body is None else await self._dispatch(s, msg, body, now)
        except j.ProtocolError as e:
            self.hub.link(s.phone, "bad", str(e), now)
            result = j.BAD
        except Exception:
            log.exception(tr("处理消息 0x%04X 出错", "Failed to process message 0x%04X"), msg.id)
            result = j.FAIL  # 没存成功就不能回成功，让终端保留数据
        if result is None:
            return True
        await s.send(j.P_ACK, j.build_ack(msg.serial, msg.id, result))
        return not (msg.id == j.T_AUTH and result != j.OK) and msg.id != j.T_LOGOUT

    async def _dispatch(self, s: Session, msg: j.Message, body: bytes, now: int) -> int | None:
        msg.body = body
        if msg.id == j.T_REGISTER:
            result, token = self.hub.register(s.phone, j.parse_register(msg), now)
            await s.send(j.P_REGISTER_ACK, j.build_register_ack(msg.serial, result, token))
            return None
        if msg.id == j.T_AUTH:
            vid = self.hub.authenticate(s.phone, j.parse_auth(msg), now)
            if vid is None:
                return j.FAIL
            old = self.sessions.get(vid)
            s.vid = vid
            self.sessions[vid] = s
            if old and old is not s:
                old.writer.close()
            return j.OK
        if msg.id == j.T_HEARTBEAT:
            return j.OK
        if msg.id == j.T_LOGOUT:
            self.hub.logout(s.vid, now)
            return j.OK
        if msg.id == j.T_LOCATION:
            if self.hub.ingest(s.vid, body, now) == "late":
                self.hub.emit("track", {"vehicle_id": s.vid})
            return j.OK
        if msg.id == j.T_BATCH:
            late, items = j.parse_batch(body)
            for item in items:
                j.parse_location(item)  # 整批格式有效后再入库，避免坏条目之前的数据已生效
            changed = False
            for item in items:
                if self.hub.ingest(s.vid, item, now, late) != "repeat":
                    changed = True
            if changed:
                self.hub.emit("track", {"vehicle_id": s.vid})
            return j.OK
        if msg.id == j.T_LOCATION_REPLY:
            if len(body) < 2:
                raise j.ProtocolError(tr("位置应答过短", "Location response is too short"))
            self.hub.ingest(s.vid, body[2:], now)
            self._settle(s, int.from_bytes(body[:2], "big"), j.P_LOCATE, "done", now)
            return j.OK
        if msg.id == j.T_ACK:
            serial, mid, code = j.parse_ack(body)
            # 0x8201 有专门的位置回包 0x0201，收到它才把指令记为完成
            if code != j.OK or mid != j.P_LOCATE:
                self._settle(s, serial, mid, "done" if code == j.OK else "rejected", now)
            return None
        return j.UNSUPPORTED

    def _settle(self, s: Session, serial: int, mid: int, status: str, now: int) -> None:
        cid = s.waiting.pop((serial, mid), None)
        if cid:
            self.hub.finish_command(cid, status, now)

    def drop(self, vid: int) -> None:
        """车辆停用或换了终端号后断开现有连接。"""
        # 先使会话失效，避免连接缓冲区里剩余的定位把停用车辆重新推到监控页。
        if s := self.sessions.pop(vid, None):
            s.writer.close()
            self.hub.link(s.phone, "disconnect", tr("车辆资料变更", "Vehicle details changed"), self.clock())

    async def command(self, vid: int, kind: str, text: str, who: str = "") -> int:
        """下发指令。不在线直接拒绝；发出后没有应答算“结果未知”，不自动重发。"""
        if not self.hub.vehicle(vid)["active"]:
            raise HubError(409, tr("车辆已停用，指令未发送", "Vehicle disabled. Command was not sent."))
        s = self.sessions.get(vid)
        if not s:
            raise HubError(
                409, tr("终端没有连接，指令未发送", "Terminal disconnected. Command was not sent.")
            )
        if kind == "text":
            try:
                mid, body = j.P_TEXT, j.build_text(text, s.v2019)
            except UnicodeEncodeError:
                raise HubError(
                    422,
                    tr(
                        "文字里有终端不支持的字符，例如表情",
                        "The message contains characters the terminal does not support, such as emoji.",
                    ),
                ) from None
        else:
            mid, body = j.P_LOCATE, b""
        cid = self.hub.new_command(vid, kind, text, self.clock(), who)
        # 流水号先占位：模拟终端就在本机，应答可能在 send 返回前就到
        s.waiting[(s.serial, mid)] = cid
        while len(s.waiting) > 100:
            del s.waiting[next(iter(s.waiting))]
        try:
            await s.send(mid, body)
        except (ConnectionError, TimeoutError):
            self.hub.finish_command(cid, "unknown", self.clock())
        return cid
