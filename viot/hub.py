"""平台核心：台账、入库、报警、在线判断、诊断。不依赖网络，时间由调用方传入，便于测试。"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from . import jt808, push
from .db import CARS_IN
from .jt808 import Location
from .locale import t as tr
from .rules import Watch
from .stats import day_name, midnight

LEVELS = (tr("提示", "Info"), tr("一般", "Warning"), tr("严重", "Critical"))
RESULTS = (
    tr("属实", "Confirmed"),
    tr("误报", "False alarm"),
    tr("忽略", "Dismissed"),
    tr("已解决", "Resolved"),
)

# 终端报警标志位 -> (类型, 名称, 级别)。置位开始，清零结束。
FLAGS = {
    0: ("sos", tr("紧急求助", "Emergency assistance"), tr("严重", "Critical")),
    2: (
        "fatigue_time",
        tr("疲劳驾驶（终端计时）", "Driver fatigue (terminal timer)"),
        tr("严重", "Critical"),
    ),
    4: ("gnss_fault", tr("定位模块故障", "GNSS module fault"), tr("一般", "Warning")),
    5: ("antenna_cut", tr("定位天线断开", "GNSS antenna disconnected"), tr("一般", "Warning")),
    7: ("low_voltage", tr("主电源欠压", "Main power undervoltage"), tr("一般", "Warning")),
    8: ("power_cut", tr("主电源掉电", "Main power disconnected"), tr("严重", "Critical")),
}
EVENTS = {
    ("adas", 1): tr("前向碰撞预警", "Forward collision warning"),
    ("adas", 2): tr("车道偏离", "Lane departure"),
    ("adas", 3): tr("车距过近", "Unsafe following distance"),
    ("adas", 4): tr("行人碰撞预警", "Pedestrian collision warning"),
    ("dsm", 1): tr("疲劳驾驶", "Driver fatigue"),
    ("dsm", 2): tr("接打电话", "Phone use"),
    ("dsm", 3): tr("抽烟", "Smoking"),
    ("dsm", 4): tr("分神驾驶", "Distracted driving"),
    ("dsm", 5): tr("驾驶员异常", "Driver status abnormal"),
}


class HubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Settings:
    quiet_ms: int = 30_000  # 多久没消息算离线。试验用 30 秒，真车应放宽
    gap_ms: int = 30_000  # 两点隔得比这久，就不认为中间一直保持同一状态
    merge_ms: int = 60_000  # 同类瞬时事件合并窗口
    future_ms: int = 60_000  # 终端时间最多允许超前多少
    command_ms: int = 15_000  # 指令多久没应答算结果未知


class Hub:
    def __init__(self, db: sqlite3.Connection, now: int, settings: Settings | None = None, road=None):
        self.db = db
        self.road = road or (lambda lat, lon: "")  # 由坐标查道路名
        self.cfg = settings or Settings()
        self.started = now
        self.day0 = midnight(now)
        self.listeners: list[Callable[[str, dict], None]] = []
        with db:
            # 上次运行没等到应答的指令，结果已无从得知，不重发
            db.execute("UPDATE commands SET status='unknown', finished_at=? WHERE status='sent'", (now,))
        self.watch = Watch(self)

    def emit(self, kind: str, data: dict) -> None:
        for listener in list(self.listeners):
            listener(kind, data)

    # ---------- 台账 ----------

    def add_vehicle(self, plate, phone, speed_limit, fleet="", model="", driver="") -> int:
        try:
            with self.db:
                self.know_driver(driver, fleet)
                return self.db.execute(
                    "INSERT INTO vehicles (plate, phone, speed_limit, fleet, model, driver) VALUES (?,?,?,?,?,?)",
                    (plate, jt808.normalize_phone(phone), speed_limit, fleet, model, driver),
                ).lastrowid
        except sqlite3.IntegrityError:
            raise HubError(
                409, tr("车牌或终端手机号已登记", "Plate or terminal phone number already registered")
            ) from None

    def vehicle(self, vid: int) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM vehicles WHERE id=?", (vid,)).fetchone()
        if not row:
            raise HubError(404, tr("没有这辆车", "Vehicle not found"))
        return row

    def know_driver(self, name: str, fleet: str) -> None:
        """车辆上填了新司机的名字，就顺手建一份司机档案。"""
        if name:
            self.db.execute("INSERT OR IGNORE INTO drivers (name, fleet) VALUES (?,?)", (name, fleet))

    def by_phone(self, phone: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM vehicles WHERE phone=?", (phone,)).fetchone()

    def link(self, phone: str, kind: str, detail: str, now: int) -> None:
        """记一条接入事件，每个号码只留最近 200 条，总数也有上限。"""
        with self.db:
            self.db.execute(
                "INSERT INTO link_events (phone, kind, detail, at) VALUES (?,?,?,?)",
                (phone, kind, detail, now),
            )
            self.db.execute(
                "DELETE FROM link_events WHERE phone=? AND id NOT IN "
                "(SELECT id FROM link_events WHERE phone=? ORDER BY id DESC LIMIT 200)",
                (phone, phone),
            )
            self.db.execute("DELETE FROM link_events WHERE id <= (SELECT MAX(id) FROM link_events) - 20000")

    def register(self, phone: str, info: dict, now: int) -> tuple[int, str]:
        """终端注册。车辆必须先登记，不自动建档。返回（结果码，鉴权码）。"""
        car = self.by_phone(phone)
        if not car:
            self.link(phone, "reject", tr("终端未登记", "Terminal not registered"), now)
            return 4, ""
        if not car["active"]:
            self.link(phone, "reject", tr("车辆已停用", "Vehicle disabled"), now)
            return 2, ""
        if info["plate"] and info["plate"] != car["plate"]:
            self.link(
                phone,
                "reject",
                tr(
                    f"车牌不符：终端报的是 {info['plate']}",
                    f"Plate mismatch. Terminal reported {info['plate']}",
                ),
                now,
            )
            return 2, ""
        token = secrets.token_hex(8)
        with self.db:
            self.db.execute(
                "UPDATE vehicles SET token=?, terminal=?, logged_out=0 WHERE id=?",
                (token, f"{info['maker']} {info['model']} {info['terminal_id']}".strip(), car["id"]),
            )
        self.link(phone, "register", "", now)
        return 0, token

    def authenticate(self, phone: str, token: str, now: int) -> int | None:
        car = self.by_phone(phone)
        if (
            not car
            or not car["active"]
            or not car["token"]
            or not secrets.compare_digest(car["token"].encode(), token.encode())
        ):
            self.link(
                phone,
                "reject",
                tr("鉴权码不对", "Incorrect authentication token")
                if car
                else tr("终端未登记", "Terminal not registered"),
                now,
            )
            return None
        self.link(phone, "online", "", now)
        self.seen(car["id"], now)
        return car["id"]

    def logout(self, vid: int, now: int) -> None:
        with self.db:
            self.db.execute("UPDATE vehicles SET logged_out=1, token=NULL WHERE id=?", (vid,))
        self.link(self.vehicle(vid)["phone"], "logout", "", now)
        self.publish(vid, now)

    # ---------- 在线 ----------

    def seen(self, vid: int, now: int) -> None:
        with self.db:
            self.db.execute("UPDATE vehicles SET last_seen=?, logged_out=0 WHERE id=?", (now, vid))
            self._close(vid, "offline", now)
        self.publish(vid, now)

    def status(self, car: sqlite3.Row, now: int) -> str:
        if not car["active"] or car["logged_out"]:
            return "offline"
        if car["last_seen"] is None:
            return "never"
        if now - car["last_seen"] < self.cfg.quiet_ms:
            return "online"
        # 平台刚启动，还没给终端重连的时间，不能说它离线
        if now - self.started < self.cfg.quiet_ms:
            return "pending"
        return "offline"

    def sweep(self, now: int) -> None:
        """每秒一次：找出刚离线的车和没等到应答的指令。"""
        self.day0 = midnight(now)
        for car in self.db.execute(
            "SELECT * FROM vehicles WHERE last_seen IS NOT NULL AND active=1"
        ).fetchall():
            if self.status(car, now) != "offline" or car["logged_out"]:
                continue
            rule = self.watch.rule("offline", car["fleet"])
            if not rule or now - car["last_seen"] < self.cfg.quiet_ms + rule["params"]["minutes"] * 60_000:
                continue
            with self.db:
                opened = self._open(car["id"], "offline", rule["title"], rule["level"], car["last_seen"])
            if opened:
                self.publish(car["id"], now)
        for row in self.db.execute(
            "SELECT id FROM commands WHERE status='sent' AND created_at<=?", (now - self.cfg.command_ms,)
        ).fetchall():
            self.finish_command(row["id"], "unknown", now)

    # ---------- 位置入库 ----------

    def ingest(self, vid: int, body: bytes, now: int, late: bool = False) -> str:
        """存一条位置，返回 live（实时）、late（只进历史）或 repeat（重复）。

        重复：同一车辆、包体完全相同。包体自带终端时间，重发的才会相同；
        同一秒里内容不同的（例如紧接着按下求助键）都保留。
        """
        loc = jt808.parse_location(body)
        digest = hashlib.sha256(body)
        ts = loc.ts
        if ts is None:
            ts = now
            digest.update(str(now).encode())  # 没有可用时间，无法判断重复，宁可都留
        elif ts > now + self.cfg.future_ms:
            ts = now  # 终端时钟超前，否则之后的正常数据都会被当成旧数据
        car = self.vehicle(vid)
        late = late or (car["latest_ts"] is not None and ts < car["latest_ts"])
        with self.db:
            added = self.db.execute(
                "INSERT OR IGNORE INTO positions "
                "(vehicle_id, ts, received_at, lat, lon, speed, heading, fixed, mileage, temp, late, digest) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    vid,
                    ts,
                    now,
                    loc.lat,
                    loc.lon,
                    loc.speed,
                    loc.heading,
                    loc.fixed,
                    loc.mileage,
                    loc.temp,
                    late,
                    digest.digest(),
                ),
            ).rowcount
            if not added:
                return "repeat"
            self._events(vid, loc, ts, late, now)
            if ts < self.day0:  # 前几天的行程已经算好，记下来夜里重算
                self.db.execute("INSERT OR IGNORE INTO redo VALUES (?,?)", (vid, day_name(ts)))
            if late:
                self.watch.history_changed(vid)
                return "late"
            latest = {
                "ts": ts, "lat": loc.lat, "lon": loc.lon, "speed": loc.speed, "heading": loc.heading,
                "altitude": loc.altitude, "fixed": loc.fixed, "acc": loc.acc, "mileage": loc.mileage,
                "fuel": loc.fuel, "signal": loc.signal, "satellites": loc.satellites,
                "temp": loc.temp, "soc": loc.soc, "road": self.road(loc.lat, loc.lon) if loc.fixed else "",
                "skew": None if loc.ts is None else loc.ts - now,
            }  # fmt: skip
            if not loc.fixed:  # 只能显示上一个有效位置，不能把首次未定位的坐标当作现场。
                old = json.loads(car["latest"] or "{}")
                latest.update(lat=old.get("lat"), lon=old.get("lon"), road=old.get("road", ""))
            self.db.execute(
                "UPDATE vehicles SET latest_ts=?, latest=? WHERE id=?", (ts, json.dumps(latest), vid)
            )
            self._flags(vid, loc, ts)
            self.watch.check(car, loc, ts)
        self.publish(vid, now)
        return "live"

    # ---------- 报警 ----------

    def _open(self, vid, kind, title, level, ts, loc: Location | None = None, detail="") -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO alarms (vehicle_id, kind, title, level, detail, started_at, last_at, "
            "lat, lon, speed, road, driver) VALUES (?,?,?,?,?,?,?,?,?,?,?,(SELECT driver FROM vehicles WHERE id=?))",
            (vid, kind, title, level, detail, ts, ts, *self._where(loc), vid),
        )
        if cur.rowcount:
            push.queue(self.db, cur.lastrowid, ts)
            self.emit("alarm", {"id": cur.lastrowid, "vehicle_id": vid, "title": title, "level": level})
        return bool(cur.rowcount)

    def _where(self, loc: Location | None) -> tuple:
        if not loc or not loc.fixed:
            return (None,) * 4
        return loc.lat, loc.lon, loc.speed, self.road(loc.lat, loc.lon)

    def _close(self, vid: int, kind: str, ts: int) -> None:
        cur = self.db.execute(
            "UPDATE alarms SET ended_at=MAX(?, started_at) WHERE vehicle_id=? AND kind=? AND ended_at IS NULL",
            (ts, vid, kind),
        )
        if cur.rowcount:
            self.emit("alarm", {"vehicle_id": vid, "closed": kind})

    def _flags(self, vid: int, loc: Location, ts: int) -> None:
        for bit, (kind, title, level) in FLAGS.items():
            if loc.alarm >> bit & 1:
                self._open(vid, kind, title, level, ts, loc)
            else:
                self._close(vid, kind, ts)

    def _events(self, vid: int, loc: Location, ts: int, late: bool, now: int) -> None:
        """主动安全事件是已经发生的事实，补传来的也要留，但标明补传、不推实时提醒。"""
        for e in loc.events:
            if e.flag == 2 or e.code >= 0x10:
                continue  # 结束标志：开始时已记录。0x10 以上是自动抓拍、换驾驶员等，不是报警
            kind = f"{e.source}_{e.code}"
            title = EVENTS.get(
                (e.source, e.code),
                tr(f"主动安全事件 {e.source} {e.code}", f"Active safety event {e.source} {e.code}"),
            )
            level = tr("严重", "Critical") if e.level >= 2 else tr("一般", "Warning")
            same = self.db.execute(
                "SELECT id, level FROM alarms WHERE vehicle_id=? AND kind=? AND late=? AND handled_at IS NULL "
                "AND ? BETWEEN started_at AND last_at + ? ORDER BY id DESC LIMIT 1",
                (vid, kind, late, ts, self.cfg.merge_ms),
            ).fetchone()
            if same:
                aid = same["id"]
                if same["level"] == tr("严重", "Critical"):
                    level = tr("严重", "Critical")
                self.db.execute(
                    "UPDATE alarms SET count=count+1, last_at=MAX(last_at,?), ended_at=MAX(ended_at,?), "
                    "level=? WHERE id=?",
                    (ts, ts, level, aid),
                )
                if level != same["level"]:
                    push.queue(self.db, aid, now, escalated=True)
            else:
                aid = self.db.execute(
                    "INSERT INTO alarms (vehicle_id, kind, title, level, started_at, last_at, ended_at, late, "
                    "lat, lon, speed, road, driver) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,(SELECT driver FROM vehicles WHERE id=?))",
                    (vid, kind, title, level, ts, ts, ts, late, *self._where(loc), vid),
                ).lastrowid
                push.queue(self.db, aid, now)
            if not late:
                self.emit("alarm", {"id": aid, "vehicle_id": vid, "title": title, "level": level})

    def alarms(
        self, todo: bool, vid: int | None = None, limit: int = 200, scope: str | None = None
    ) -> list[dict]:
        where = f"WHERE a.vehicle_id IN {CARS_IN} AND (? IS NULL OR a.vehicle_id=?)"
        where += " AND a.handled_at IS NULL" if todo else ""
        return [
            dict(r)
            for r in self.db.execute(
                f"SELECT a.*, v.plate, v.fleet FROM alarms a JOIN vehicles v ON v.id=a.vehicle_id {where} "
                "ORDER BY a.last_at DESC, a.id DESC LIMIT ?",
                (scope, scope, vid, vid, limit),
            )
        ]

    def handle_alarm(self, aid: int, result: str, note: str, now: int, who: str = "") -> None:
        """人工处理只记结论，不改变报警是否仍在发生。"""
        with self.db:
            done = self.db.execute(
                "UPDATE alarms SET result=?, note=?, handled_at=?, handler=? WHERE id=? AND handled_at IS NULL",
                (result, note, now, who, aid),
            ).rowcount
        if not done:
            exists = self.db.execute("SELECT 1 FROM alarms WHERE id=?", (aid,)).fetchone()
            raise (
                HubError(409, tr("这条报警已经处理过", "This alert has already been resolved"))
                if exists
                else HubError(404, tr("没有这条报警", "Alert not found"))
            )
        vid = self.db.execute("SELECT vehicle_id FROM alarms WHERE id=?", (aid,)).fetchone()[0]
        self.emit("alarm", {"id": aid, "vehicle_id": vid, "handled": result})

    # ---------- 指令 ----------

    def new_command(self, vid: int, kind: str, text: str, now: int, who: str = "") -> int:
        with self.db:
            return self.db.execute(
                "INSERT INTO commands (vehicle_id, kind, text, status, created_at, sender) VALUES (?,?,?,'sent',?,?)",
                (vid, kind, text, now, who),
            ).lastrowid

    def finish_command(self, cid: int, status: str, now: int) -> None:
        """迟到的应答可以把“结果未知”改成确定结果，反过来不行。"""
        allowed = "('sent')" if status == "unknown" else "('sent','unknown')"
        with self.db:
            changed = self.db.execute(
                f"UPDATE commands SET status=?, finished_at=? WHERE id=? AND status IN {allowed}",
                (status, now, cid),
            ).rowcount
        if changed:
            vid = self.db.execute("SELECT vehicle_id FROM commands WHERE id=?", (cid,)).fetchone()[0]
            self.emit("command", {"id": cid, "vehicle_id": vid, "status": status})

    def commands(self, vid: int) -> list[dict]:
        rows = self.db.execute("SELECT * FROM commands WHERE vehicle_id=? ORDER BY id DESC LIMIT 20", (vid,))
        return [dict(r) for r in rows]

    # ---------- 查询 ----------

    def view(self, car: sqlite3.Row, now: int) -> dict:
        return {
            "active": bool(car["active"]),
            "id": car["id"], "plate": car["plate"], "phone": car["phone"], "speed_limit": car["speed_limit"],
            "terminal": car["terminal"], "fleet": car["fleet"], "model": car["model"], "driver": car["driver"], "last_seen": car["last_seen"], "status": self.status(car, now),
            "latest": json.loads(car["latest"]) if car["latest"] else None,
        }  # fmt: skip

    def publish(self, vid: int, now: int) -> None:
        if self.listeners:
            self.emit("vehicle", self.view(self.vehicle(vid), now))

    def vehicles(self, now: int, scope: str | None = None) -> list[dict]:
        rows = self.db.execute(
            f"SELECT * FROM vehicles WHERE active=1 AND id IN {CARS_IN} ORDER BY plate", (scope, scope)
        )
        return [self.view(r, now) for r in rows.fetchall()]

    def track(self, vid: int, start: int, end: int, limit: int = 20000) -> dict:
        self.vehicle(vid)
        rows = self.db.execute(
            "SELECT ts, lat, lon, speed, heading, temp, late FROM positions "
            "WHERE vehicle_id=? AND fixed=1 AND ts BETWEEN ? AND ? ORDER BY ts DESC, id DESC LIMIT ?",
            (vid, start, end, limit + 1),
        ).fetchall()
        return {"truncated": len(rows) > limit, "points": [dict(r) for r in reversed(rows[:limit])]}

    def rejects(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT phone, detail, COUNT(*) AS count, MAX(at) AS at FROM link_events WHERE kind='reject' "
            "AND phone NOT IN (SELECT phone FROM vehicles) GROUP BY phone ORDER BY at DESC LIMIT 50"
        )
        return [dict(r) for r in rows]

    # ---------- 诊断 ----------

    def facts(self, vid: int, now: int) -> dict:
        car = self.vehicle(vid)
        hour = now - 3_600_000
        links = self.db.execute(
            "SELECT kind, detail, at FROM link_events WHERE phone=? ORDER BY id DESC LIMIT 200",
            (car["phone"],),
        ).fetchall()
        late = self.db.execute(
            "SELECT COUNT(*) FROM positions WHERE vehicle_id=? AND late=1 AND received_at>=?", (vid, hour)
        ).fetchone()[0]
        good = max((r["at"] for r in links if r["kind"] == "online"), default=0)
        return {
            "now": now,
            "status": self.status(car, now),
            "last_seen": car["last_seen"],
            "logged_out": bool(car["logged_out"]),
            "latest": json.loads(car["latest"]) if car["latest"] else None,
            "connects": sum(r["kind"] == "online" and r["at"] >= hour for r in links),
            # 只看最近一次成功上线之后的拒收，已经恢复的不再提
            "rejects": [r["detail"] for r in links if r["kind"] in ("reject", "bad") and r["at"] > good],
            "late": late,
        }


def diagnose(f: dict) -> list[dict]:
    """把已知事实翻成现场能照着做的话。规则固定，同样的事实总得到同样的结论。"""
    out = []

    def add(level, title, basis, advice):
        out.append({"level": level, "title": title, "basis": basis, "advice": advice})

    if f["rejects"]:
        add(
            tr("严重", "Critical"),
            tr("接入被拒收", "Connection rejected"),
            tr(
                f"最近原因：{f['rejects'][0]}，共 {len(f['rejects'])} 次",
                f"Latest reason {f['rejects'][0]}, {len(f['rejects'])} rejections in total",
            ),
            tr(
                "核对车牌、终端手机号和协议版本",
                "Check the plate, terminal phone number and protocol version.",
            ),
        )
    if f["status"] == "never":
        add(
            tr("严重", "Critical"),
            tr("从未上线", "Never connected"),
            tr("平台没有收到过鉴权成功的连接", "No authenticated connection has been received."),
            tr(
                "到车上看终端是否通电，再核对 SIM 卡和平台地址",
                "Check terminal power, the SIM card and the configured server address.",
            ),
        )
    elif f["logged_out"]:
        add(
            tr("一般", "Warning"),
            tr("终端已注销", "Terminal logged out"),
            tr("终端主动发过注销消息", "The terminal sent a logout message."),
            tr("需要继续使用时让终端重新注册", "Register the terminal again to resume operation."),
        )
    elif f["status"] == "offline":
        minutes = (f["now"] - f["last_seen"]) / 60000
        add(
            tr("严重", "Critical"),
            tr("终端离线", "Terminal offline"),
            tr(f"已 {minutes:.0f} 分钟没有消息", f"No messages for {minutes:.0f} minutes"),
            tr(
                "检查供电和网络；若在隧道或地下，恢复后会补传",
                "Check power and connectivity. Buffered data will upload when coverage returns.",
            ),
        )
    elif f["status"] == "pending":
        add(
            tr("提示", "Info"),
            tr("状态待确认", "Status pending"),
            tr(
                "平台刚启动，正在等终端重连",
                "The platform has just started and is waiting for the terminal to reconnect.",
            ),
            tr("稍后再看", "Check again shortly."),
        )
    if f["connects"] >= 4:
        add(
            tr("一般", "Warning"),
            tr("反复掉线", "Repeated disconnections"),
            tr(f"一小时内上线 {f['connects']} 次", f"{f['connects']} connections in the past hour"),
            tr(
                "检查天线、供电电压和当地信号", "Check the antenna, supply voltage and local signal strength."
            ),
        )
    last = f["latest"]
    if not last and f["status"] == "online":
        add(
            tr("提示", "Info"),
            tr("等待位置上报", "Awaiting location"),
            tr("终端已上线，尚未收到位置", "The terminal is connected. No location has been received yet."),
            tr("稍后查看终端上报情况", "Check location reports again shortly."),
        )
    if last:
        if last["skew"] is None:
            add(
                tr("一般", "Warning"),
                tr("终端时间无效", "Invalid terminal time"),
                tr(
                    "位置里的时间无法解析，已改用接收时间",
                    "The reported timestamp is invalid. Reception time is being used.",
                ),
                tr("检查终端校时", "Check terminal clock synchronization."),
            )
        elif abs(last["skew"]) > 60_000:
            word = tr("快", "ahead") if last["skew"] > 0 else tr("慢", "behind")
            add(
                tr("一般", "Warning"),
                tr("终端时间有偏差", "Terminal clock offset"),
                tr(
                    f"比平台{word} {abs(last['skew']) / 60000:.0f} 分钟",
                    f"{abs(last['skew']) / 60000:.0f} minutes {word} of platform time",
                ),
                tr("检查终端校时", "Check terminal clock synchronization."),
            )
        if not last["fixed"]:
            add(
                tr("一般", "Warning"),
                tr("没有定位", "No GNSS fix"),
                tr("尚无有效位置", "No valid location is available.")
                if last["lat"] is None
                else tr("地图保留上一个有效位置", "The map shows the last valid location."),
                tr("移到露天处，检查定位天线", "Move to an open area and check the GNSS antenna."),
            )
        if last["signal"] is not None and last["signal"] < 10:
            add(
                tr("提示", "Info"),
                tr("信号弱", "Weak signal"),
                tr(f"信号强度 {last['signal']}（满格 31）", f"Signal strength {last['signal']} of 31"),
                tr("检查天线位置", "Check antenna placement."),
            )
    if f["late"]:
        add(
            tr("提示", "Info"),
            tr("有补传数据", "Buffered data received"),
            tr(
                f"一小时内补传 {f['late']} 条位置",
                f"{f['late']} buffered positions received in the past hour",
            ),
            tr(
                "说明途中断过网，数据已补齐到轨迹",
                "Connectivity was interrupted. Buffered positions have been added to the track.",
            ),
        )
    if not out:
        add(
            tr("正常", "Normal"),
            tr("未发现异常", "No issues detected"),
            tr("在线、定位、时钟和信号都正常", "Connectivity, location, clock and signal are healthy."),
            tr("无需处理", "No action required."),
        )
    order = {
        tr("严重", "Critical"): 0,
        tr("一般", "Warning"): 1,
        tr("提示", "Info"): 2,
        tr("正常", "Normal"): 3,
    }
    return sorted(out, key=lambda x: order[x["level"]])
