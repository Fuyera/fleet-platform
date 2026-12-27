"""JT/T 808 编解码（2013 与 2019 两版报文头）。只处理字节，不碰网络和数据库。"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .locale import t as tr

CST = timezone(timedelta(hours=8))
FLAG = 0x7E
MAX_BODY = 1023  # 报文头里长度只有 10 位

T_ACK, T_HEARTBEAT, T_LOGOUT = 0x0001, 0x0002, 0x0003
T_REGISTER, T_AUTH = 0x0100, 0x0102
T_LOCATION, T_LOCATION_REPLY, T_BATCH = 0x0200, 0x0201, 0x0704
P_ACK, P_REGISTER_ACK, P_LOCATE, P_TEXT = 0x8001, 0x8100, 0x8201, 0x8300

OK, FAIL, BAD, UNSUPPORTED = 0, 1, 2, 3


class ProtocolError(ValueError):
    """这段字节不能按 808 解释。"""


@dataclass
class Message:
    id: int
    phone: str
    serial: int
    body: bytes = b""
    v2019: bool = False
    total: int = 1
    index: int = 1


@dataclass
class Event:
    """主动安全事件，来自 0x64（驾驶辅助）和 0x65（驾驶员状态）附加项。"""

    source: str
    code: int
    level: int
    flag: int  # 0 瞬时，1 开始，2 结束


@dataclass
class Location:
    alarm: int
    status: int
    lat: float
    lon: float
    altitude: int
    speed: float
    heading: int
    ts: int | None  # 毫秒；终端时间无效时为 None
    mileage: float | None = None
    fuel: float | None = None
    signal: int | None = None
    satellites: int | None = None
    temp: int | None = None  # 车厢温度，2019 版附加项 0x06
    soc: int | None = None  # 剩余电量百分比。808 没有标准项，这里用自定义区 0xE1
    events: list[Event] = field(default_factory=list)

    @property
    def fixed(self) -> bool:
        return bool(self.status & 0b10)

    @property
    def acc(self) -> bool:
        return bool(self.status & 0b1)


# ---------- 帧 ----------


def _checksum(data: bytes) -> int:
    value = 0
    for b in data:
        value ^= b
    return value


def _unescape(data: bytes) -> bytes:
    out = bytearray()
    it = iter(data)
    for b in it:
        if b != 0x7D:
            out.append(b)
            continue
        nxt = next(it, None)
        if nxt not in (1, 2):
            raise ProtocolError(tr("转义错误", "Invalid escape sequence"))
        out.append(0x7D if nxt == 1 else 0x7E)
    return bytes(out)


def bcd(text: str, size: int) -> bytes:
    return bytes.fromhex(text.zfill(size * 2))


def encode(msg: Message) -> bytes:
    """编成一帧。超长的包体由 split() 先拆开。"""
    if len(msg.body) > MAX_BODY:
        raise ProtocolError(tr("包体过长", "Message body too long"))
    props = len(msg.body) | (msg.total > 1) << 13 | msg.v2019 << 14
    head = struct.pack(">HH", msg.id, props)
    head += b"\x01" + bcd(msg.phone, 10) if msg.v2019 else bcd(msg.phone, 6)
    head += struct.pack(">H", msg.serial)
    if msg.total > 1:
        head += struct.pack(">HH", msg.total, msg.index)
    data = head + msg.body
    data += bytes([_checksum(data)])
    return b"\x7e" + data.replace(b"\x7d", b"\x7d\x01").replace(b"\x7e", b"\x7d\x02") + b"\x7e"


def split(msg: Message, size: int = MAX_BODY) -> list[Message]:
    parts = [msg.body[i : i + size] for i in range(0, len(msg.body), size)] or [b""]
    return [
        Message(msg.id, msg.phone, (msg.serial + i) & 0xFFFF, part, msg.v2019, len(parts), i + 1)
        for i, part in enumerate(parts)
    ]


def decode(frame: bytes) -> Message:
    """解一帧，frame 不含首尾的 0x7E。"""
    data = _unescape(frame)
    if len(data) < 13:
        raise ProtocolError(tr("报文过短", "Message too short"))
    if _checksum(data[:-1]) != data[-1]:
        raise ProtocolError(tr("校验码不符", "Checksum mismatch"))
    data = data[:-1]
    mid, props = struct.unpack_from(">HH", data)
    if props >> 10 & 0b111:
        raise ProtocolError(tr("报文已加密，无法解析", "Encrypted message cannot be parsed"))
    v2019 = bool(props & 1 << 14)
    pos, size = (5, 10) if v2019 else (4, 6)
    need = pos + size + 2 + (4 if props & 1 << 13 else 0)
    if len(data) < need:
        raise ProtocolError(tr("报文头不完整", "Incomplete message header"))
    phone = data[pos : pos + size].hex()
    if not phone.isdecimal():
        raise ProtocolError(tr("终端手机号不是 BCD", "Terminal phone number is not BCD"))
    pos += size
    (serial,) = struct.unpack_from(">H", data, pos)
    pos += 2
    total = index = 1
    if props & 1 << 13:
        total, index = struct.unpack_from(">HH", data, pos)
        pos += 4
        if not 1 <= index <= total:
            raise ProtocolError(tr("分包序号错误", "Invalid fragment index"))
    body = data[pos:]
    if len(body) != props & 0x3FF:
        raise ProtocolError(tr("包体长度不符", "Message body length mismatch"))
    return Message(mid, normalize_phone(phone), serial, body, v2019, total, index)


def normalize_phone(phone: str) -> str:
    """两版手机号长度不同，统一去掉前导零后比较。"""
    return phone.lstrip("0") or "0"


class Framer:
    """把 TCP 字节流切成帧。"""

    def __init__(self, limit: int = 8192):
        self.buf = bytearray()
        self.limit = limit

    def feed(self, chunk: bytes) -> list[bytes]:
        self.buf += chunk
        frames = []
        while True:
            start = self.buf.find(FLAG)
            if start < 0:
                self.buf.clear()
                break
            end = self.buf.find(FLAG, start + 1)
            if end < 0:
                del self.buf[:start]
                break
            if end == start + 1:  # 相邻两个 7E：前一帧的尾和后一帧的头
                del self.buf[:end]
                continue
            if end - start > self.limit:
                raise ProtocolError(tr("单帧过长", "Frame too long"))
            frames.append(bytes(self.buf[start + 1 : end]))
            del self.buf[:end]  # 留下结尾的 7E，有的终端拿它兼作下一帧的开头
        if len(self.buf) > self.limit:
            raise ProtocolError(tr("单帧过长", "Frame too long"))
        return frames


# ---------- 上行包体 ----------


def _text(data: bytes) -> str:
    return data.split(b"\0", 1)[0].decode("gbk", "replace").strip()


def parse_register(msg: Message) -> dict:
    maker, model, tid = (11, 30, 30) if msg.v2019 else (5, 20, 7)
    b, p = msg.body, 4
    if len(b) < p + maker + model + tid + 1:
        raise ProtocolError(tr("注册包体过短", "Registration body too short"))
    out = {"maker": _text(b[p : p + maker])}
    p += maker
    out["model"] = _text(b[p : p + model])
    p += model
    out["terminal_id"] = _text(b[p : p + tid])
    p += tid
    out["plate"] = _text(b[p + 1 :])
    return out


def parse_auth(msg: Message) -> str:
    if not msg.v2019:
        return _text(msg.body)
    if not msg.body or len(msg.body) < 1 + msg.body[0]:
        raise ProtocolError(tr("鉴权包体过短", "Authentication body too short"))
    return _text(msg.body[1 : 1 + msg.body[0]])


def _time(data: bytes) -> int | None:
    try:
        return int(datetime.strptime(data.hex(), "%y%m%d%H%M%S").replace(tzinfo=CST).timestamp() * 1000)
    except ValueError:
        return None


def parse_location(b: bytes) -> Location:
    if len(b) < 28:
        raise ProtocolError(tr("位置包体过短", "Location body too short"))
    alarm, status, lat, lon, alt, speed, heading = struct.unpack_from(">IIIIHHH", b)
    if lat > 90_000_000 or lon > 180_000_000:
        raise ProtocolError(tr("经纬度越界", "Coordinates out of range"))
    loc = Location(
        alarm,
        status,
        lat / 1e6 * (-1 if status & 0b100 else 1),
        lon / 1e6 * (-1 if status & 0b1000 else 1),
        alt,
        speed / 10,
        heading,
        _time(b[22:28]),
    )
    p = 28
    while p < len(b):
        if p + 2 > len(b) or p + 2 + b[p + 1] > len(b):
            raise ProtocolError(tr("位置附加项长度错误", "Invalid location extension length"))
        kind, value = b[p], b[p + 2 : p + 2 + b[p + 1]]
        p += 2 + len(value)
        number = int.from_bytes(value, "big")
        if kind == 0x01 and len(value) == 4:
            loc.mileage = number / 10
        elif kind == 0x02 and len(value) == 2:
            loc.fuel = number / 10
        elif kind == 0x30 and len(value) == 1:
            loc.signal = number
        elif kind == 0x31 and len(value) == 1:
            loc.satellites = number
        elif kind == 0x06 and len(value) == 2:
            loc.temp = -(number & 0x7FFF) if number >> 15 else number
        elif kind == 0xE1 and len(value) == 1:
            loc.soc = number
        elif kind in (0x64, 0x65) and len(value) >= 7:
            loc.events.append(Event("adas" if kind == 0x64 else "dsm", value[5], value[6], value[4]))
    return loc


def parse_batch(b: bytes) -> tuple[bool, list[bytes]]:
    """返回（是否盲区补传，各条位置包体）。"""
    if len(b) < 3:
        raise ProtocolError(tr("批量包体过短", "Batch body too short"))
    count, kind = struct.unpack_from(">HB", b)
    if kind not in (0, 1):
        raise ProtocolError(tr("批量位置类型错误", "Invalid batch location type"))
    items, p = [], 3
    for _ in range(count):
        if p + 2 > len(b):
            raise ProtocolError(tr("批量条数不符", "Batch count mismatch"))
        (size,) = struct.unpack_from(">H", b, p)
        if p + 2 + size > len(b):
            raise ProtocolError(tr("批量条目长度错误", "Invalid batch item length"))
        items.append(b[p + 2 : p + 2 + size])
        p += 2 + size
    if p != len(b):
        raise ProtocolError(tr("批量条数与包体长度不符", "Batch count and body length mismatch"))
    return kind == 1, items


def parse_ack(b: bytes) -> tuple[int, int, int]:
    if len(b) != 5:
        raise ProtocolError(tr("应答包体长度错误", "Invalid acknowledgment body length"))
    return struct.unpack(">HHB", b)


# ---------- 下行包体 ----------


def build_ack(serial: int, mid: int, result: int) -> bytes:
    return struct.pack(">HHB", serial, mid, result)


def build_register_ack(serial: int, result: int, token: str = "") -> bytes:
    return struct.pack(">HB", serial, result) + token.encode("gbk")


def build_text(text: str, v2019: bool) -> bytes:
    # 标志 bit3：终端 TTS 播读；2019 版多一个消息类型字节，1 表示通知
    return b"\x08" + (b"\x01" if v2019 else b"") + text.encode("gbk")


# ---------- 终端侧编码，供演示车队和测试使用 ----------


def build_register(plate: str, v2019: bool, maker="VIOT", model="SIM", tid="SIM0001") -> bytes:
    sizes = (11, 30, 30) if v2019 else (5, 20, 7)
    fields = b"".join(s.encode("gbk")[:n].ljust(n, b"\0") for s, n in zip((maker, model, tid), sizes))
    return struct.pack(">HH", 36, 500) + fields + b"\x02" + plate.encode("gbk")


def build_auth(token: str, v2019: bool) -> bytes:
    code = token.encode("gbk")
    return bytes([len(code)]) + code + b"0" * 15 + b"sim".ljust(20, b"\0") if v2019 else code


def build_location(loc: Location) -> bytes:
    when = datetime.fromtimestamp((loc.ts or 0) / 1000, CST).strftime("%y%m%d%H%M%S")
    status = loc.status | (0b100 if loc.lat < 0 else 0) | (0b1000 if loc.lon < 0 else 0)
    head = struct.pack(
        ">IIIIHHH",
        loc.alarm,
        status,
        round(abs(loc.lat) * 1e6),
        round(abs(loc.lon) * 1e6),
        loc.altitude,
        round(loc.speed * 10),
        loc.heading,
    )
    out = head + bytes.fromhex(when)
    for kind, size, value in (
        (0x01, 4, None if loc.mileage is None else round(loc.mileage * 10)),
        (0x02, 2, None if loc.fuel is None else round(loc.fuel * 10)),
        (0x30, 1, loc.signal),
        (0x31, 1, loc.satellites),
        (0x06, 2, None if loc.temp is None else abs(loc.temp) | (0x8000 if loc.temp < 0 else 0)),
        (0xE1, 1, loc.soc),
    ):
        if value is not None:
            out += bytes([kind, size]) + value.to_bytes(size, "big")
    for e in loc.events:
        # 苏标附加项共 47 字节：前 7 字节是编号、标志、类型、级别，其余试验中不用，填 0
        out += bytes([0x64 if e.source == "adas" else 0x65, 47])
        out += (b"\0\0\0\x01" + bytes([e.flag, e.code, e.level])).ljust(47, b"\0")
    return out


def build_batch(items: list[bytes], late: bool) -> bytes:
    return struct.pack(">HB", len(items), late) + b"".join(struct.pack(">H", len(i)) + i for i in items)
