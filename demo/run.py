"""一条命令启动客户演示：uv run python -m demo.run

先生成今天和前 6 天的运营数据，再启动平台，最后让 36 台模拟终端经真实 TCP 接入。
每次启动都重建带有演示标记的 data/demo-v2.db，保留旧版未标记的库。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import os
import random
import secrets
import socket
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import ClassVar

import uvicorn

from viot import jt808 as j
from viot.app import create_app
from viot.auth import NOBODY
from viot.db import DEMO_ID, connect, put_setting
from viot.geo import thin
from viot.hub import EVENTS, LEVELS, RESULTS, Hub, HubError, Settings
from viot.jt808 import CST
from viot.locale import EN
from viot.locale import t as tr
from viot.roads import Roads
from viot.site_map import load_site_data
from viot.stats import DAY, midnight

from .routes import RouteFile, load_routes
from .world import COLD, EAST, GRAPH, SHUTTLE, TICK, WEST, Car, World

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get("VIOT_DEMO_DB", ROOT / "data" / tr("demo-v2.db", "demo-en.db")))
_, WARNING, CRITICAL = LEVELS
CONFIRMED, FALSE_ALARM, DISMISSED, RESOLVED = RESULTS
HANDLERS = [tr("沈岚", "Sarah Lim"), tr("贺一鸣", "Ben Ho")]
NOTES = {
    CONFIRMED: [
        tr("已电话提醒司机", "Called the driver with a reminder."),
        tr("已通知车队长跟进", "Notified the fleet supervisor."),
        tr("和司机核对过，情况属实", "Confirmed with the driver."),
    ],
    RESOLVED: [
        tr("司机已靠边休息", "Driver pulled over for a break."),
        tr("到站后已处理", "Resolved on arrival."),
        tr("已换班", "Relief driver took over."),
    ],
    FALSE_ALARM: [
        tr("逆光，画面正常", "Camera glare. No incident."),
        tr("司机在看后视镜", "Driver was checking the mirror."),
        tr("旁车短暂并线", "Another vehicle briefly merged into the lane."),
    ],
    DISMISSED: [""],
}
PLACES = [
    (tr("城东配送中心", "East Delivery Hub"), EAST, 220, WARNING),
    (tr("城西分拨点", "West Sorting Hub"), WEST, 220, WARNING),
    (tr("江南冷库", "Cold Storage Depot"), COLD, 200, WARNING),
    (tr("客运发车点", "Shuttle Terminal"), SHUTTLE, 160, WARNING),
]


def now_ms() -> int:
    return int(time.time() * 1000)


def verdict(rnd, level, ts, now) -> tuple:
    """告警的处理结果。两小时前的都处理过，最近的留一部分待处理。"""
    if ts >= now - 7_200_000 and rnd.random() > 0.6 * (now - ts) / 7_200_000:
        return None, None, None, None
    at = ts + int(rnd.lognormvariate(1.5 if level == CRITICAL else 2.0, 0.7) * 60_000)
    if at >= now:
        return None, None, None, None
    result = rnd.choices(list(NOTES), [6, 3, 1.2, 0.8])[0]
    return result, rnd.choice(NOTES[result]), at, rnd.choice(HANDLERS)


def alarm_row(rnd, vid, driver, event, ts, lat, lon, speed, road, now):
    level = CRITICAL if event.level >= 2 else WARNING
    return (vid, f"{event.source}_{event.code}", EVENTS[event.source, event.code], level, ts, ts, ts, lat, lon, speed,
            road, driver, *verdict(rnd, level, ts, now))  # fmt: skip


ALARM_SQL = (
    "INSERT INTO alarms (vehicle_id,kind,title,level,started_at,last_at,ended_at,lat,lon,speed,road,driver,"
    "result,note,handled_at,handler) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


def past_days(db: sqlite3.Connection, world: World, roads: Roads, now: int) -> None:
    """前 6 天：每辆车照自己的班次和站点一段段跑，行程、日里程和事件都从这些路线里来。"""
    rnd, alarms, trips, days, legs = random.Random(world.seed + 1), [], [], [], {}

    def leg(a, b):
        if (a, b) not in legs:
            edges = world.net.route(a, b)
            line = [p for e in edges for p in e[4]]
            ends = [roads.name(y, x) for x, y in (line[0], line[-1])]
            path = thin([[round(x, 5), round(y, 5)] for x, y in line])
            legs[a, b] = edges, line, ends, json.dumps(path, separators=(",", ":"))
        return legs[a, b]

    for back in range(6, 0, -1):
        start = midnight(now, back)
        day = datetime.fromtimestamp(start / 1000, CST)
        rest_day = day.weekday() >= 5
        for vid, car in enumerate(world.cars, 1):
            hour, end = car.shift + rnd.uniform(-0.3, 0.4), car.end - (rnd.uniform(2, 4) if rest_day else 0)
            at, step, eaten, km_sum, hours = world.depots[car.fleet], back, False, 0.0, 0.0
            while hour < end:
                goal, step = car.next_stop(at, step)
                edges, line, (road_a, road_b), path = leg(at, goal)
                world.hour = hour
                km = sum(e[1] for e in edges) / 1000
                took = sum(
                    e[1] / 1000 / (min(e[2], car.spec["limit"]) * car.pace * world.jam(e[3])) for e in edges
                )
                took = took * 1.18 + rnd.uniform(0.5, 1.6) * km / 180  # 起步、转弯和红灯
                t0, t1 = start + int(hour * 3_600_000), start + int((hour + took) * 3_600_000)
                if km >= 0.3:
                    top = min(car.spec["limit"] * car.pace, max(e[2] for e in edges)) * rnd.uniform(
                        0.96, 1.05
                    )
                    trips.append(
                        (
                            vid,
                            f"{day:%Y-%m-%d}",
                            t0,
                            t1,
                            road_a,
                            road_b,
                            round(km, 1),
                            round(top, 1),
                            car.driver,
                            path,
                        )
                    )
                km_sum, hours = km_sum + km, hours + took
                for _ in range(int(took * 12)):  # 每 5 分钟看一次
                    if rnd.random() > car.risk * 0.038:
                        continue
                    f, event = rnd.uniform(0.08, 0.92), None
                    car.speed, keep, car.rnd = rnd.uniform(18, 64) / 3.6, car.rnd, random.Random(rnd.random())
                    while not event:
                        event = car.risky(hour)
                    car.rnd = keep
                    x, y = line[int(f * (len(line) - 1))]
                    alarms.append(alarm_row(rnd, vid, car.driver, event, int(t0 + (t1 - t0) * f), y, x,
                                            round(car.speed * 3.6, 1), roads.name(y, x), now))  # fmt: skip
                at, hour = goal, hour + took + rnd.uniform(*car.spec["stay"]) / 3600
                if step % car.legs == 0:
                    hour += rnd.uniform(1260, 2100) / 3600
                if not eaten and car.noon < hour < car.noon + 2:
                    eaten, hour = True, hour + rnd.uniform(0.5, 0.9)
            car.speed = 0.0
            days.append((vid, f"{day:%Y-%m-%d}", round(km_sum, 1), round(hours, 1)))
    db.executemany("INSERT INTO daily VALUES (?,?,?,?)", days)
    db.executemany(
        "INSERT INTO trips (vehicle_id, day, start_ts, end_ts, start_road, end_road, km, top_speed, driver, path) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        trips,
    )
    db.executemany(ALARM_SQL, alarms)
    put_setting(db, "settled", midnight(now, 1))


def ledger(db: sqlite3.Connection, world: World, now: int) -> None:
    """证照日期、保养里程、围栏、账号和日志。日期都相对今天生成，哪天演示都有快到期的。"""
    rnd = random.Random(world.seed + 3)
    today = datetime.fromtimestamp(now / 1000, CST).date()

    def ahead(low, high):
        return (today + timedelta(days=rnd.randint(low, high))).isoformat()

    urgent = rnd.sample(range(len(world.cars)), 7)
    for i, car in enumerate(world.cars):
        every = 10_000 if car.spec.get("soc") else 8_000
        used = every - rnd.uniform(120, 420) if i in urgent[:3] else rnd.uniform(600, every - 1500)
        db.execute(
            "UPDATE vehicles SET inspect_due=?, insure_due=?, service_every=?, service_at=? WHERE id=?",
            (ahead(-4, 24) if i in urgent[3:5] else ahead(40, 350), ahead(5, 28) if i == urgent[5] else ahead(45, 340),
             every, round(car.mileage - used), i + 1),
        )  # fmt: skip
        licence = "A1" if car.fleet == SHUTTLE else "B2"
        db.execute(
            "UPDATE drivers SET phone=?, licence=?, licence_due=?, fleet=? WHERE name=?",
            (
                f"1260571{6000 + i * 53:04d}",
                licence,
                ahead(6, 26) if i == urgent[6] else ahead(60, 2100),
                car.fleet,
                car.driver,
            ),
        )
    for name, fleet, radius, level in PLACES:
        x, y = world.net.nodes[world.depots[fleet]]
        add_zone(db, name, "circle", [[round(x, 5), round(y, 5)]], radius, [fleet], 0, 0, None, level)
    db.execute(
        "INSERT INTO rules VALUES ('cold',1,?,?,?)",
        (CRITICAL, '{"low":-25,"high":-15,"minutes":10}', json.dumps([COLD], ensure_ascii=False)),
    )
    # 杭州环线的仓库与限速区使用独立站点，避免同一停车产生两份到场记录。
    often = Counter(s for c in world.cars for s in c.stops if c.fleet != SHUTTLE)
    ranked_stops = often.most_common()
    drive_loop = (
        world.route_file.data is not None and world.route_file.data.get("display") == "tianditu-drive-loop-v1"
    )
    if drive_loop:
        ranked_stops = [(node, count) for node, count in ranked_stops if node not in world.depots.values()]
        if len(ranked_stops) < 3:
            raise ValueError("杭州环线需要为两个仓库和限速区保留三个独立停靠点")
    warehouses = [tr("恒丰仓", "Pioneer Warehouse"), tr("永泰前置仓", "Summit Hub")]
    for name, (node, _) in zip(warehouses, ranked_stops[:2], strict=True):
        x, y = world.net.nodes[node]
        add_zone(
            db,
            name,
            "circle",
            [[round(x, 5), round(y, 5)]],
            180,
            None,
            int(name == warehouses[0]),
            0,
            None,
            WARNING,
        )
    speed_zone = (
        [
            [103.848, 1.296],
            [103.864, 1.292],
            [103.867, 1.277],
            [103.852, 1.274],
            [103.844, 1.286],
        ]
        if EN
        else [
            [120.1518, 30.2632],
            [120.1668, 30.2640],
            [120.1672, 30.2408],
            [120.1585, 30.2402],
            [120.1560, 30.2520],
        ]
    )
    zone_name = tr("湖滨慢行区", "Marina Bay")
    if world.route_file.data is not None:
        zone_name = "演示限速区"
        node = ranked_stops[2][0] if drive_loop else world.depots[EAST]
        point = world.net.nodes[node]
        if drive_loop:
            point = [round(v, 5) for v in point]
        add_zone(db, zone_name, "circle", [point], 450, [EAST, WEST, COLD], 0, 0, 60, WARNING)
    else:
        add_zone(db, zone_name, "polygon", speed_zone, None, [EAST, WEST, COLD], 0, 0, 60, WARNING)
    admin = tr("平台管理员", "Administrator")
    dispatcher = tr("shenlan", "sarah")
    people = [
        ("root", admin, "admin", None),
        (dispatcher, HANDLERS[0], "dispatcher", [EAST, WEST]),
        (tr("hym", "ben"), HANDLERS[1], "dispatcher", None),
        ("guest", tr("客户访客", "Guest"), "viewer", None),
    ]
    for name, display, role, fleets in people:
        # 演示账号没有可用的密码，只能从登录页的岗位按钮进入
        uid = db.execute(
            "INSERT INTO users (name, display, secret, role, fleets, last_login) VALUES (?,?,?,?,?,?)",
            (name, display, NOBODY, role, json.dumps(fleets, ensure_ascii=False) if fleets else None,
             now - rnd.randint(1, 40) * 3_600_000),
        ).lastrowid  # fmt: skip
        if name in {"root", dispatcher, "guest"}:
            put_setting(db, f"demo_user_{role}", uid)
    db.execute("INSERT INTO keys (name, hash, hint, fleets, created_at) VALUES (?,?,?,?,?)",
               (tr("仓储系统", "Warehouse system"), secrets.token_hex(32), "viot_k7Qe", json.dumps([EAST], ensure_ascii=False), now - 40 * DAY))  # fmt: skip
    service_km = world.cars[4].mileage - 900
    late = [
        (4, admin, tr("新建围栏", "Created geofence"), zone_name, ""),
        (
            4,
            admin,
            tr("修改告警规则", "Updated alert rule"),
            tr("冷链温度异常", "Cargo temperature out of range"),
            tr("启用", "Enabled"),
        ),
        (
            3,
            HANDLERS[1],
            tr("登记保养", "Recorded service"),
            world.cars[4].plate,
            tr(f"里程 {service_km:.0f} 公里", f"Odometer {service_km:.0f} km"),
        ),
        (2, admin, tr("新建账号", "Created account"), "guest", ""),
        (
            1,
            HANDLERS[0],
            tr("批量播报", "Broadcast message"),
            tr("11 辆车", "11 vehicles"),
            tr(
                "今日降温，早班请检查胎压和制动",
                "Morning shift, check tire pressure and brakes before departure.",
            ),
        ),
    ]
    for back, who, action, target, detail in late:
        at = midnight(now, back) + int(rnd.uniform(8.5, 17.5) * 3_600_000)
        db.execute(
            "INSERT INTO audit (at, who, action, target, detail) VALUES (?,?,?,?,?)",
            (at, who, action, target, detail),
        )


def add_zone(db, name, shape, points, radius, fleets, enter, leave, speed, level) -> None:
    db.execute(
        "INSERT INTO zones (name, shape, points, radius, fleets, on_enter, on_leave, speed, level) VALUES (?,?,?,?,?,?,?,?,?)",
        (name, shape, json.dumps(points), radius, json.dumps(fleets, ensure_ascii=False) if fleets else None,
         enter, leave, speed, level),
    )  # fmt: skip


def save_demo(db: sqlite3.Connection) -> None:
    """只允许写新文件或本程序创建的演示库，不根据文件名猜测旧库用途。"""
    standalone = ROOT / "data" / "viot.db"
    for path in {
        standalone,
        ROOT / "data" / "viot-en.db",
        Path(os.environ.get("VIOT_DB", standalone)),
    }:
        if DB.resolve() == path.resolve() or (DB.exists() and path.exists() and DB.samefile(path)):
            raise SystemExit(
                tr(
                    "演示库和平台数据库指向同一文件，未重建。请检查 VIOT_DEMO_DB。",
                    "The demo and platform databases refer to the same file. Check VIOT_DEMO_DB.",
                )
            )
    DB.parent.mkdir(parents=True, exist_ok=True)
    db.execute(f"PRAGMA application_id={DEMO_ID}")
    with contextlib.closing(sqlite3.connect(DB)) as target:
        try:
            marked = target.execute("PRAGMA application_id").fetchone()[0] == DEMO_ID
        except sqlite3.DatabaseError as exc:
            raise SystemExit(
                tr(
                    "无法确认目标文件是演示库，未重建。",
                    "Could not verify the demo database. No changes made.",
                )
            ) from exc
        if not marked and DB.stat().st_size:
            raise SystemExit(
                tr(
                    "已有文件缺少演示库标记，未重建。请把 VIOT_DEMO_DB 指向一个新文件。",
                    "This file is not marked as a demo database. Set VIOT_DEMO_DB to a new file.",
                )
            )
        db.backup(target)


def seed(world: World, roads: Roads) -> None:
    # 整套数据先在内存里做好，再一次替换演示库，中途失败不影响上一份
    with contextlib.closing(connect(":memory:")) as db:
        now = now_ms()
        # 停着的车两分钟一个点，判断持续时间时要放宽间隔
        hub = Hub(db, now, Settings(gap_ms=150_000), roads.name)
        for car in world.cars:
            hub.add_vehicle(car.plate, car.phone, 80, car.fleet, car.spec["model"], car.driver)
        with db:
            past_days(db, world, roads, now)
            ledger(db, world, now)
            hub.watch.load()
            world.ts, world.count, world.alarm_rnd = midnight(now), 0, random.Random(world.seed + 2)
            forward(hub, world, roads, now)
        save_demo(db)


@contextlib.contextmanager
def reserve_demo(http_port: int, tcp_port: int, http_bind: str = "127.0.0.1"):
    """重建前持有演示库独占锁和两个端口，直到整个服务退出。"""
    DB.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        lock = stack.enter_context(contextlib.closing(sqlite3.connect(f"{DB}.lock", timeout=0)))
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            raise SystemExit(
                tr(
                    "该演示库正在使用，请先退出已运行的演示。",
                    "This database is in use. Stop the running demo first.",
                )
            ) from exc

        def reserve(port, address):
            try:
                return stack.enter_context(socket.create_server((address, port)))
            except OSError as exc:
                raise SystemExit(
                    tr(
                        f"无法监听本机端口 {port}，未重建演示数据。{exc}",
                        f"Cannot listen on port {port}. Demo data unchanged. {exc}",
                    )
                ) from exc

        yield reserve(http_port, http_bind), reserve(tcp_port, "127.0.0.1")


def forward(hub: Hub, world: World, roads: Roads, until: int) -> None:
    """从零点快进到指定时刻，沿途写轨迹和事件。围栏、冷链等平台规则用正式的判断代码跑一遍。"""
    db, rows, alarms = hub.db, [], []
    first = db.execute("SELECT COALESCE(MAX(id),0) FROM alarms").fetchone()[0]
    cars = {i: {"id": i, "fleet": c.fleet, "speed_limit": 80} for i, c in enumerate(world.cars, 1)}
    while world.ts + TICK * 1000 <= until:
        world.ts += TICK * 1000
        world.count += 1
        if world.count % 30 == 1:
            world.clock(world.ts)
        for vid, car in enumerate(world.cars, 1):
            car.working = car.shift <= world.hour < car.end
            before = car.speed > 0
            car.move(world.hour)
            event = car.risky(world.hour)
            every = 60 if car.parked else 5
            # 起步和停下时各补一个点，车速曲线才不会把停车画成缓慢减速
            if not event and before == (car.speed > 0) and (world.count + vid) % every:
                continue
            loc = car.location(world.ts, [event] if event else [])
            rows.append((vid, world.ts, world.ts, round(loc.lat, 6), round(loc.lon, 6), round(loc.speed, 1), loc.heading,
                         1, round(loc.mileage, 1), loc.temp, 0, hashlib.sha256(f"{vid},{world.ts}".encode()).digest()))  # fmt: skip
            hub.watch.check(cars[vid], loc, world.ts)
            if event:
                alarms.append(alarm_row(world.alarm_rnd, vid, car.driver, event, world.ts, loc.lat, loc.lon, loc.speed,
                                        roads.name(loc.lat, loc.lon), until))  # fmt: skip
    db.executemany(
        "INSERT INTO positions (vehicle_id,ts,received_at,lat,lon,speed,heading,fixed,mileage,temp,late,digest) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    for a in db.execute(
        "SELECT id, level, started_at FROM alarms WHERE id>? AND ended_at IS NOT NULL", (first,)
    ).fetchall():
        db.execute(
            "UPDATE alarms SET result=?, note=?, handled_at=?, handler=? WHERE id=?",
            (*verdict(world.alarm_rnd, a["level"], a["started_at"], until), a["id"]),
        )
    db.executemany(ALARM_SQL, alarms)


class Terminal:
    """一台模拟车载终端：注册、鉴权、上报、断网缓存、补传、应答指令。"""

    def __init__(self, car: Car, world: World, port: int):
        self.car, self.world, self.port = car, world, port
        self.serial, self.token, self.cache = 0, "", []
        self.forced: list[j.Event] = []
        self.dark_until = 0.0
        self.writer = None
        self.online = False
        self.pending = asyncio.Event()

    async def send(self, mid: int, body: bytes) -> int:
        for part in j.split(j.Message(mid, self.car.phone, self.serial, body, True)):
            self.writer.write(j.encode(part))
            self.serial = (part.serial + 1) & 0xFFFF
        serial = (self.serial - 1) & 0xFFFF
        await self.writer.drain()
        return serial

    async def expect(self, mid: int) -> j.Message:
        while True:
            msg = await asyncio.wait_for(self.inbox.get(), 10)
            if msg is None:
                raise ConnectionError
            if msg.id == mid:
                return msg

    async def confirm(self, serial: int) -> None:
        async with asyncio.timeout(10):
            while True:
                got, _, result = j.parse_ack((await self.expect(j.P_ACK)).body)
                if got == serial:
                    if result:
                        raise ConnectionError
                    return

    async def listen(self, reader) -> None:
        framer = j.Framer()
        try:
            while chunk := await reader.read(4096):
                for msg in map(j.decode, framer.feed(chunk)):
                    if msg.id == j.P_TEXT:
                        await asyncio.sleep(random.uniform(0.6, 1.6))  # 真终端播报完才应答
                        await self.send(j.T_ACK, j.build_ack(msg.serial, msg.id, 0))
                    elif msg.id == j.P_LOCATE:
                        body = j.build_location(self.car.location(self.stamp()))
                        await self.send(j.T_LOCATION_REPLY, msg.serial.to_bytes(2, "big") + body)
                    else:
                        self.inbox.put_nowait(msg)
        except (OSError, j.ProtocolError):
            pass
        finally:
            self.online = False
            self.inbox.put_nowait(None)
            self.pending.set()

    @staticmethod
    def stamp() -> int:
        return int(time.time()) * 1000

    def sample(self) -> bytes:
        self.car.working = True
        self.car.move(self.world.hour)
        event = self.forced.pop(0) if self.forced else self.car.risky(self.world.hour)
        return j.build_location(self.car.location(self.stamp(), [event] if event else []))

    async def beat(self) -> None:
        """按固定节拍走，调度延迟后不在同一时刻补跑多个采样。"""
        self.next += TICK
        now = time.monotonic()
        if self.next <= now:
            self.next = now + TICK
        await asyncio.sleep(self.next - now)

    async def collect(self) -> None:
        """采样不等待连接和应答，未确认的数据一直留在缓存里。"""
        self.next = time.monotonic()
        while True:
            self.cache.append(self.sample())
            self.pending.set()
            if time.time() < self.dark_until and self.writer:
                self.writer.close()
            await self.beat()

    async def communicate(self) -> None:
        recovering = False
        while True:
            task = self.writer = None
            try:
                while time.time() < self.dark_until:
                    recovering = True
                    await asyncio.sleep(min(TICK, self.dark_until - time.time()))
                reader, self.writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", self.port), 10
                )
                self.inbox: asyncio.Queue = asyncio.Queue()
                task = asyncio.create_task(self.listen(reader))
                if not self.token:
                    body = j.build_register(self.car.plate, True, "VIOT", "T808-DEMO", self.car.phone[-7:])
                    await self.send(j.T_REGISTER, body)
                    reply = (await self.expect(j.P_REGISTER_ACK)).body
                    if len(reply) < 4 or reply[2]:
                        raise ConnectionError(tr("终端注册失败", "Terminal registration failed"))
                    self.token = reply[3:].decode()
                try:
                    await self.confirm(await self.send(j.T_AUTH, j.build_auth(self.token, True)))
                except ConnectionError:
                    self.token = ""  # 平台重建后旧鉴权码可能失效，重新注册
                    raise
                self.online = True
                while self.cache:
                    count = min(len(self.cache), 20)
                    mid = j.T_LOCATION if not recovering and count == 1 else j.T_BATCH
                    body = self.cache[0] if mid == j.T_LOCATION else j.build_batch(self.cache[:count], True)
                    await self.confirm(await self.send(mid, body))
                    del self.cache[:count]
                while time.time() >= self.dark_until and self.online:
                    if not self.cache:
                        self.pending.clear()
                        await self.pending.wait()
                        continue
                    count = min(len(self.cache), 20)
                    mid = j.T_LOCATION if count == 1 else j.T_BATCH
                    body = self.cache[0] if count == 1 else j.build_batch(self.cache[:count], True)
                    await self.confirm(await self.send(mid, body))
                    del self.cache[:count]
            except (OSError, TimeoutError, j.ProtocolError, UnicodeError):
                await asyncio.sleep(TICK)
            finally:
                recovering = True
                self.online = False
                if task:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                if self.writer:
                    self.writer.close()
                    with contextlib.suppress(OSError, TimeoutError):
                        await asyncio.wait_for(self.writer.wait_closed(), 2)
                    self.writer = None

    async def run(self) -> None:
        await asyncio.sleep(random.random() * TICK)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.collect())
            tasks.create_task(self.communicate())


class Director:
    """演示控制台：讲解时按需触发场景，数据仍走终端上报的真实链路。"""

    SCENES: ClassVar = {
        "fatigue": j.Event("dsm", 1, 2, 0),
        "phone": j.Event("dsm", 2, 1, 0),
        "collision": j.Event("adas", 1, 2, 0),
    }

    def __init__(self, terminals: list[Terminal]):
        self.terminals = terminals

    def play(self, scene: str, vid: int | None, among: set[int] | None = None) -> int | None:
        now = time.time()

        def available(t):
            return t.online and now >= t.dark_until

        if vid is not None:
            if not 1 <= vid <= len(self.terminals):
                raise HubError(
                    409,
                    tr(
                        "所选车辆不是模拟终端，无法触发演示场景",
                        "Select a simulated vehicle to run a scenario.",
                    ),
                )
            index = vid - 1
            terminal = self.terminals[index]
            if not available(terminal):
                raise HubError(
                    409,
                    tr(
                        "所选车辆尚未联网或正在断网，请恢复联网后再试",
                        "Wait for this vehicle to reconnect and try again.",
                    ),
                )
            if scene != "tunnel" and terminal.car.speed * 3.6 <= 3:
                raise HubError(
                    409,
                    tr(
                        "所选车辆车速未超过 3 km/h，请等待车辆行驶后再试",
                        "Wait until this vehicle is moving above 3 km/h and try again.",
                    ),
                )
        else:
            ready = [
                i
                for i, t in enumerate(self.terminals)
                if available(t) and t.car.speed * 3.6 > 3 and (among is None or i + 1 in among)
            ]
            if not ready:
                raise HubError(
                    409,
                    tr(
                        "现在没有已联网且车速超过 3 km/h 的模拟车辆，请稍后再试",
                        "No connected vehicles are moving above 3 km/h. Try again in a moment.",
                    ),
                )
            index = random.choice(ready)
        terminal = self.terminals[index]
        if scene == "tunnel":
            terminal.dark_until = now + 45
            terminal.online = False
            if terminal.writer:
                terminal.writer.close()
            terminal.pending.set()
        else:
            terminal.forced.append(self.SCENES[scene])
        return index + 1


async def drive(app, world: World, roads: Roads) -> None:
    while not hasattr(app.state, "tcp_port"):
        await asyncio.sleep(0.05)
    hub = app.state.hub
    with hub.db:
        forward(hub, world, roads, now_ms())  # 补上启动花掉的几秒
        if port := getattr(app.state, "http_port", None):
            hub.db.execute("INSERT INTO hooks (name, url, secret, serious_only) VALUES (?,?,?,1)",
                           (tr("客户运输系统（演示接收端）", "Transport system (demo)"), f"http://127.0.0.1:{port}/api/demo/inbox", secrets.token_hex(20)))  # fmt: skip
    world.stay = 0.3  # 演示时缩短停靠，路上的车多一些
    for car in world.cars:
        car.working = True
        if car.parked:
            car.wait = min(car.wait, car.rnd.uniform(0, 150))
    terminals = [Terminal(c, world, app.state.tcp_port) for c in world.cars]
    app.state.director = Director(terminals)

    async def clock():
        while True:
            world.clock(now_ms())
            await asyncio.sleep(30)

    await asyncio.gather(clock(), *(t.run() for t in terminals))


def main() -> None:
    port = int(os.environ.get("VIOT_HTTP_PORT", tr("8608", "8609")))
    tcp_port = int(os.environ.get("VIOT_TCP_PORT", tr("7608", "7609")))
    # Docker 私有网桥只转发 HTTP，模拟终端始终留在容器回环。
    gateway = os.environ.get("VIOT_DEMO_GATEWAY")
    bind, trusted = "127.0.0.1", "127.0.0.1"
    if gateway is not None:
        ip = ipaddress.IPv4Address(gateway)
        if not os.environ.get("VIOT_DEMO_HOST") or not ip.is_private or ip.is_loopback or ip.is_unspecified:
            raise SystemExit(
                tr(
                    "网桥需要只读演示域名和明确的私网代理地址",
                    "The bridge requires a read-only demo hostname and a private proxy address.",
                )
            )
        bind, trusted = "0.0.0.0", f"127.0.0.1,{ip}"
    with contextlib.suppress(KeyboardInterrupt), reserve_demo(port, tcp_port, bind) as (http, tcp):
        asyncio.run(serve(http, tcp, trusted))


async def serve(http: socket.socket, tcp: socket.socket, trusted: str = "127.0.0.1") -> None:
    began = time.monotonic()
    host = os.environ.get("VIOT_DEMO_HOST")
    site_data = load_site_data(host, english=EN, demo=True)
    if site_data:
        route_file = RouteFile(site_data.graph)
    elif host and not EN:
        from viot.basemap import hosted_basemap

        hosted_basemap()
        route_file = load_routes(hosted=True)
    else:
        route_file = RouteFile(GRAPH)
    print(tr("正在生成演示数据…", "Generating simulated fleet data…"), flush=True)
    roads = Roads(route_file.path)
    app = create_app(DB, tcp, Settings(), roads.name, demo=True, demo_host=host)
    if route_file.data and route_file.data.get("display") == "tianditu-drive-loop-v1":
        app.state.drive_loop = {k: route_file.data[k] for k in ("nodes", "waypoints")}
    world = World(seed=20, route_file=route_file)
    seed(world, roads)
    port = http.getsockname()[1]
    address = f"https://{host}" if host else f"http://127.0.0.1:{port}"
    elapsed = round(time.monotonic() - began)
    print(
        tr(f"已就绪，用时 {elapsed} 秒。打开 {address}", f"Ready in {elapsed} seconds. Open {address}"),
        flush=True,
    )
    app.state.http_port = port
    config = uvicorn.Config(app, host="127.0.0.1", port=port, access_log=False, log_level="warning",
                            proxy_headers=True, forwarded_allow_ips=trusted, timeout_graceful_shutdown=2)  # fmt: skip
    fleet = asyncio.create_task(drive(app, world, roads))
    fleet.add_done_callback(
        lambda t: (
            t.cancelled()
            or t.exception()
            and print(tr("仿真中断：", "Simulation interrupted."), repr(t.exception()))
        )
    )
    try:
        await uvicorn.Server(config).serve(sockets=[http])
    finally:
        fleet.cancel()
        await asyncio.gather(fleet, return_exceptions=True)


if __name__ == "__main__":
    main()
