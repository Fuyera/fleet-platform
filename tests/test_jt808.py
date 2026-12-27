import pytest

from viot import jt808 as j

# 报文按 JT/T 808 的字段表逐项写出，校验码和转义由下面的 wire() 另算，不经过被测的编码器。
# 车辆、号码和位置都是为本项目编的。流水号取 0x007E，顺带检查转义。
LOCATION = [
    "02 00", "00 25", "01 39 57 10 00 42", "00 7E",  # 消息号、包体 37 字节、手机号、流水号
    "00 00 00 00", "00 00 00 03",  # 无报警；ACC 开、已定位
    "01 CD 87 9D", "07 29 78 86",  # 30.246813，120.158342
    "00 0C", "01 D1", "00 80",  # 海拔 12 米、46.5 km/h、航向 128
    "26 12 26 09 41 07",
    "01 04 00 03 A4 7A", "31 01 11",  # 里程 23871.4 公里、17 颗卫星
]  # fmt: skip
REGISTER = [
    "01 00", "40 56", "01", "00 00 00 00 01 39 57 10 00 42", "00 01",  # 2019 版，包体 86 字节
    "00 21", "00 6A",  # 省 33、市 106
    "48 5A 4C 41 42" + " 00" * 6, "56 54 2D 32 30" + " 00" * 25, "4E 30 30 34 32" + " 00" * 25,
    "02", "D5 E3 41 A1 A4 49 32 38 34 36",  # 黄牌，浙A·I2846
]  # fmt: skip


def wire(fields, spoil=0):
    data = bytes.fromhex(" ".join(fields))
    check = spoil
    for b in data:
        check ^= b
    out = []
    for b in [*data, check]:
        out += {0x7E: [0x7D, 0x02], 0x7D: [0x7D, 0x01]}.get(b, [b])
    return bytes([0x7E, *out, 0x7E])


def frame(raw: bytes) -> bytes:
    return j.Framer().feed(raw)[0]


def test_location_fields():
    msg = j.decode(frame(wire(LOCATION)))
    assert (msg.id, msg.phone, msg.serial, msg.v2019) == (0x0200, "13957100042", 0x7E, False)
    loc = j.parse_location(msg.body)
    assert (loc.lat, loc.lon, loc.altitude, loc.speed, loc.heading) == (30.246813, 120.158342, 12, 46.5, 128)
    assert (loc.acc, loc.fixed, loc.mileage, loc.satellites) == (True, True, 23871.4, 17)
    assert loc.ts == 1798249267000  # 北京时间 2026-12-26 09:41:07
    assert j.build_location(loc) == msg.body
    assert j.encode(msg) == wire(LOCATION)


def test_register_fields():
    msg = j.decode(frame(wire(REGISTER)))
    assert msg.v2019 and msg.phone == "13957100042"
    assert j.parse_register(msg) == {
        "maker": "HZLAB", "model": "VT-20", "terminal_id": "N0042", "plate": "浙A·I2846"
    }  # fmt: skip
    assert j.encode(msg) == wire(REGISTER)


def test_ack_escapes_both_marks():
    msg = j.Message(j.P_ACK, "13957100042", 9, j.build_ack(0x7E7D, j.T_HEARTBEAT, 0))
    assert j.encode(msg) == wire(["80 01", "00 05", "01 39 57 10 00 42", "00 09", "7E 7D", "00 02", "00"])


@pytest.mark.parametrize(
    "raw",
    [
        wire(LOCATION, spoil=1),  # 校验码错
        wire(["02 00", "00 26", *LOCATION[2:]]),  # 声明的包体长度比实际多 1
        b"\x7e\x02\x7d\x09\x7e",  # 0x7D 后面不是 1 或 2
        b"\x7e\x02\x00\x7e",  # 连报文头都不够
    ],
)
def test_bad_frames_rejected(raw):
    with pytest.raises(j.ProtocolError):
        j.decode(frame(raw))


def test_framer_handles_sticky_half_and_noise():
    raw = wire(LOCATION)
    framer, got = j.Framer(), []
    for b in b"\x01\x02" + raw + raw[:-1] + raw + raw[1:]:  # 噪声、粘包、共用一个 7E
        got += framer.feed(bytes([b]))
    assert [j.decode(f).serial for f in got] == [0x7E] * 4


def test_framer_limits_unterminated_frame():
    with pytest.raises(j.ProtocolError):
        j.Framer(100).feed(b"\x7e" + b"\x01" * 200)


@pytest.mark.parametrize("v2019", [False, True])
def test_split_round_trip(v2019):
    body = bytes(range(256)) * 10
    parts = [
        j.decode(j.encode(p)[1:-1]) for p in j.split(j.Message(j.T_BATCH, "12605718001", 0xFFFF, body, v2019))
    ]
    assert [(p.total, p.index, p.serial) for p in parts] == [(3, 1, 0xFFFF), (3, 2, 0), (3, 3, 1)]
    assert b"".join(p.body for p in parts) == body


def test_events_and_southwest_round_trip():
    loc = j.Location(1, 0b11, -21.204518, -47.810233, 5, 12.3, 270, 1798249267000,
                     events=[j.Event("dsm", 1, 2, 0), j.Event("adas", 2, 1, 1)])  # fmt: skip
    got = j.parse_location(j.build_location(loc))
    assert (got.lat, got.lon, got.events) == (-21.204518, -47.810233, loc.events)


def test_truncated_extra_item_rejected():
    body = j.parse_location(j.decode(frame(wire(LOCATION))).body)
    with pytest.raises(j.ProtocolError):
        j.parse_location(j.build_location(body)[:-1])


def test_complete_oversized_frame_is_rejected():
    with pytest.raises(j.ProtocolError, match="单帧过长"):
        j.Framer(100).feed(b"\x7e" + b"\x01" * 200 + b"\x7e")


@pytest.mark.parametrize("body", [b"\x00\x00\x02", b"\x00\x00\x01trailing"])
def test_invalid_batch_header_or_trailing_bytes_rejected(body):
    with pytest.raises(j.ProtocolError):
        j.parse_batch(body)
