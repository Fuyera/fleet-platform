"""平台自己判断的告警：车速、连续驾驶、怠速、能源、冷链温度和电子围栏。

终端直接报上来的告警（求助、主动安全事件）在 hub.py 里处理。
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from .geo import LAT_M, in_polygon, metres
from .jt808 import Location
from .locale import t as tr

if TYPE_CHECKING:
    from .hub import Hub

MOVING = 3  # km/h，全平台都用它区分行驶和停车
MIN = 60_000

# 参数：默认值、下限、上限
SPECS = {
    "overspeed": (tr("超速", "Speeding"), tr("一般", "Warning"), True, {"seconds": (6, 0, 600), "back": (5, 0, 50)}),
    "tired": (tr("连续驾驶超时", "Driving time exceeded"), tr("严重", "Critical"), True, {"hours": (4, 0.5, 12), "rest": (20, 1, 120)}),
    "idle": (tr("停车未熄火", "Excessive idling"), tr("一般", "Warning"), True, {"minutes": (15, 1, 240)}),
    "energy": (tr("电量过低", "Low battery"), tr("一般", "Warning"), True, {"percent": (15, 1, 90)}),
    "cold": (tr("冷链温度异常", "Cargo temperature out of range"), tr("严重", "Critical"), True, {"low": (-25, -60, 60), "high": (-15, -60, 60), "minutes": (5, 0, 240)}),
    "offline": (tr("终端离线", "Terminal offline"), tr("一般", "Warning"), True, {"minutes": (0, 0, 1440)}),
}  # fmt: skip


class Zone:
    def __init__(self, row: sqlite3.Row):
        self.id, self.name, self.shape = row["id"], row["name"], row["shape"]
        self.points, self.radius = json.loads(row["points"]), row["radius"]
        self.fleets = json.loads(row["fleets"]) if row["fleets"] else None
        self.on_enter, self.on_leave = row["on_enter"], row["on_leave"]
        self.speed, self.level, self.enabled = row["speed"], row["level"], row["enabled"]
        xs, ys = [p[0] for p in self.points], [p[1] for p in self.points]
        pad = (self.radius or 0) / LAT_M
        # 经度方向放宽一倍，北纬 60 度以内都够用
        self.box = (min(xs) - pad * 2, min(ys) - pad, max(xs) + pad * 2, max(ys) + pad)

    def covers(self, fleet: str) -> bool:
        return self.fleets is None or fleet in self.fleets

    def holds(self, lat: float, lon: float) -> bool:
        x0, y0, x1, y1 = self.box
        if not (x0 <= lon <= x1 and y0 <= lat <= y1):
            return False
        if self.shape == "circle":
            return metres(self.points[0][1], self.points[0][0], lat, lon) <= self.radius
        return in_polygon(lon, lat, self.points)


def stays(zone: Zone, rows, entered_at: int | None = None) -> list[tuple[int, int | None]]:
    """从一辆车按时间排好的位置里找出到离场，返回（到达，离开）；还没走的离开时间为 None。

    和实时判断一样，连续两个点都换了一侧才算数，车停在边界上时定位抖动不会反复进出。
    """
    out = [] if entered_at is None else [(entered_at, None)]
    inside, turned = entered_at is not None, None
    for r in rows:
        if zone.holds(r["lat"], r["lon"]) == inside:
            turned = None
        elif turned is None:
            turned = r["ts"]
        else:
            if inside:
                out[-1] = (out[-1][0], turned)
            else:
                out.append((turned, None))
            inside, turned = not inside, None
    return out


class Watch:
    def __init__(self, hub: Hub):
        self.hub, self.db = hub, hub.db
        self.since: dict[tuple[int, str], tuple[int, int]] = {}  # (车, 条件) -> 起点、上一点
        self.stint: dict[int, list] = {}  # 车 -> [这一程从何时开始, 何时停下, 上一点]
        self.turned: dict[tuple[int, int], int] = {}  # (车, 围栏) -> 第一个换侧点的时间
        self.load()

    def load(self) -> None:
        saved = {r["kind"]: r for r in self.db.execute("SELECT * FROM rules")}
        self.rules = {}
        for kind, (title, level, enabled, params) in SPECS.items():
            row, values = saved.get(kind), {k: v[0] for k, v in params.items()}
            self.rules[kind] = {
                "kind": kind, "title": title,
                "level": row["level"] if row else level,
                "enabled": bool(row["enabled"]) if row else enabled,
                "params": values | (json.loads(row["params"]) if row else {}),
                "fleets": json.loads(row["fleets"]) if row and row["fleets"] else None,
            }  # fmt: skip
        self.zones = {r["id"]: Zone(r) for r in self.db.execute("SELECT * FROM zones")}
        self.within: dict[int, dict[int, int]] = {}  # 车 -> {围栏: 未结束的到场记录}
        for r in self.db.execute("SELECT id, vehicle_id, zone_id FROM visits WHERE left_at IS NULL"):
            self.within.setdefault(r["vehicle_id"], {})[r["zone_id"]] = r["id"]

    def rule(self, kind: str, fleet: str) -> dict | None:
        r = self.rules[kind]
        return r if r["enabled"] and (r["fleets"] is None or fleet in r["fleets"]) else None

    def history_changed(self, vid: int) -> None:
        """补传只更新历史；下一实时定位用完整轨迹重建连续驾驶时长。"""
        self.stint.pop(vid, None)

    def vehicle_changed(self, vid: int, now: int) -> None:
        """调队或停用后结束不再适用的状态，在车辆更新事务内调用。"""
        car = self.hub.vehicle(vid)
        self.history_changed(vid)
        self.since = {key: value for key, value in self.since.items() if key[0] != vid}
        self.turned = {key: value for key, value in self.turned.items() if key[0] != vid}
        for kind in self.rules:
            if not car["active"] or not self.rule(kind, car["fleet"]):
                self.hub._close(vid, kind, now)
        for z in self.zones.values():
            if not car["active"] or not z.enabled or not z.covers(car["fleet"]):
                self._end_zone(z.id, now, vid)
        self.load()

    def _end_zone(self, zid: int, now: int, vid: int) -> None:
        self.db.execute(
            "UPDATE visits SET left_at=MAX(entered_at,?) WHERE zone_id=? AND vehicle_id=? AND left_at IS NULL",
            (now, zid, vid),
        )
        for name in ("in", "out", "speed"):
            self.hub._close(vid, f"zone{zid}_{name}", now)
        self.within.get(vid, {}).pop(zid, None)
        self.turned.pop((vid, zid), None)
        self.since.pop((vid, f"zone{zid}_speed"), None)

    def _lasting(self, vid: int, name: str, ts: int, true: bool, need: int) -> int | None:
        """条件连续成立满 need 毫秒，返回开始时间。两点隔得太久就重新算，中间发生过什么并不知道。"""
        key = (vid, name)
        if not true:
            self.since.pop(key, None)
            return None
        start, last = self.since.get(key, (ts, ts))
        if ts - last > self.hub.cfg.gap_ms:
            start = ts
        self.since[key] = (start, ts)
        return start if ts - start >= need else None

    def check(self, car: sqlite3.Row, loc: Location, ts: int) -> None:
        """每条实时位置入库后调用一次，在同一个事务里。"""
        vid, fleet = car["id"], car["fleet"]
        hub, moving = self.hub, loc.speed > MOVING

        def judge(kind, bad, clear, need, detail, name=None, title=None, level=None):
            start = self._lasting(vid, name or kind, ts, bad, need)
            if start is not None:
                r = self.rules.get(kind)
                hub._open(vid, name or kind, title or r["title"], level or r["level"], start, loc, detail)
            elif clear:
                hub._close(vid, name or kind, ts)

        if (r := self.rule("overspeed", fleet)) and loc.fixed:
            limit, p = car["speed_limit"], r["params"]
            judge("overspeed", loc.speed > limit, loc.speed <= limit - p["back"], p["seconds"] * 1000,
                  tr(f"{loc.speed:.0f} km/h，限速 {limit:.0f}", f"{loc.speed:.0f} km/h, limit {limit:.0f} km/h"))  # fmt: skip
        elif not loc.fixed:
            self.since.pop((vid, "overspeed"), None)
        if r := self.rule("idle", fleet):
            n = r["params"]["minutes"]
            still = loc.acc and not moving
            judge(
                "idle",
                still,
                not still,
                n * MIN,
                tr(f"停车后发动机仍在运转，已超过 {n:g} 分钟", f"Engine idling for more than {n:g} minutes"),
            )
        if (r := self.rule("energy", fleet)) and loc.soc is not None:
            low = r["params"]["percent"]
            judge(
                "energy",
                loc.soc < low,
                loc.soc >= low + 5,
                0,
                tr(f"剩余电量 {loc.soc}%", f"Battery remaining {loc.soc}%"),
            )
        if (r := self.rule("cold", fleet)) and loc.temp is not None:
            p = r["params"]
            bad = not p["low"] <= loc.temp <= p["high"]
            judge(
                "cold",
                bad,
                not bad,
                p["minutes"] * MIN,
                tr(
                    f"车厢 {loc.temp} ℃，要求 {p['low']:g} 到 {p['high']:g} ℃",
                    f"Cargo temperature {loc.temp} °C, required {p['low']:g} to {p['high']:g} °C",
                ),
            )
        if (r := self.rule("tired", fleet)) and loc.fixed:
            self._tired(vid, loc, ts, moving, r)
        if loc.fixed:
            self._zones(vid, fleet, loc, ts)

    # ---------- 连续驾驶 ----------

    def _tired(self, vid: int, loc: Location, ts: int, moving: bool, rule: dict) -> None:
        rest = rule["params"]["rest"] * MIN
        if vid not in self.stint:
            # 平台重启后从已存的轨迹接着算，不让司机的驾驶时长清零
            self.stint[vid] = [None, None, ts]
            for p in self.db.execute(
                "SELECT ts, speed FROM positions WHERE vehicle_id=? AND ts BETWEEN ? AND ? AND fixed=1 ORDER BY ts",
                (vid, ts - 12 * 60 * MIN, ts - 1),
            ).fetchall():
                self._step(vid, p["ts"], p["speed"] > MOVING, rest)
        began = self._step(vid, ts, moving, rest)
        if began is None:
            self.hub._close(vid, "tired", ts)
        elif moving and ts - began >= rule["params"]["hours"] * 60 * MIN:
            h, m = divmod((ts - began) // MIN, 60)
            text = tr(
                f"已开 {h} 小时 {m} 分，中途没有休息满 {rule['params']['rest']:g} 分钟",
                f"Driving for {h} h {m} min without a break of at least {rule['params']['rest']:g} min",
            )
            self.hub._open(vid, "tired", rule["title"], rule["level"], ts, loc, text)

    def _step(self, vid: int, ts: int, moving: bool, rest: int) -> int | None:
        s = self.stint[vid]
        halted = s[1] if s[1] is not None else s[2] if ts - s[2] >= rest else None
        if halted is not None and ts - halted >= rest:
            s[0] = None
        if moving:
            s[0], s[1] = s[0] or ts, None
        elif s[1] is None:
            s[1] = ts
        s[2] = ts
        return s[0]

    # ---------- 围栏 ----------

    def _zones(self, vid: int, fleet: str, loc: Location, ts: int) -> None:
        mine = self.within.setdefault(vid, {})
        for z in self.zones.values():
            if not z.enabled or not z.covers(fleet):
                continue
            inside, key = z.holds(loc.lat, loc.lon), (vid, z.id)
            if inside == (z.id in mine):
                self.turned.pop(key, None)
            elif key not in self.turned:
                self.turned[key] = ts
            else:
                self._cross(z, vid, self.turned.pop(key), loc, inside)
            if z.speed:
                name = f"zone{z.id}_speed"
                fast = inside and loc.speed > z.speed
                need = self.rules["overspeed"]["params"]["seconds"] * 1000
                start = self._lasting(vid, name, ts, fast, need)
                if start is not None:
                    self.hub._open(vid, name, tr("区域超速", "Zone speeding"), z.level, start, loc,
                                   tr(f"{z.name}内 {loc.speed:.0f} km/h，区域限速 {z.speed:.0f}", f"{loc.speed:.0f} km/h in {z.name}, zone limit {z.speed:.0f} km/h"))  # fmt: skip
                elif not fast:
                    self.hub._close(vid, name, ts)

    def _cross(self, z: Zone, vid: int, ts: int, loc: Location, inside: bool) -> None:
        mine = self.within[vid]
        if inside:
            mine[z.id] = self.db.execute(
                "INSERT INTO visits (zone_id, vehicle_id, entered_at) VALUES (?,?,?)", (z.id, vid, ts)
            ).lastrowid
        else:
            self.db.execute("UPDATE visits SET left_at=? WHERE id=?", (ts, mine.pop(z.id)))
        if z.on_enter if inside else z.on_leave:
            name = f"zone{z.id}_{'in' if inside else 'out'}"
            if self.hub._open(
                vid,
                name,
                tr(
                    f"{'驶入' if inside else '驶出'}{z.name}", f"{'Entered' if inside else 'Exited'} {z.name}"
                ),
                z.level,
                ts,
                loc,
            ):
                self.hub._close(vid, name, ts)
        self.hub.emit("zone", {"zone_id": z.id, "vehicle_id": vid})

    def settle(self, zid: int, now: int, since: int, previous: dict | None = None) -> None:
        """新建或修改形状时重算今日到离场。其他编辑保留历史，只结束不再适用的状态。"""
        row = self.db.execute("SELECT * FROM zones WHERE id=?", (zid,)).fetchone()
        zone = Zone(row) if row else None
        geometry_changed = bool(row) and (
            previous is None
            or previous["shape"] != zone.shape
            or previous["radius"] != zone.radius
            or json.loads(previous["points"]) != zone.points
        )
        for car in self.db.execute("SELECT id, fleet, latest, active FROM vehicles").fetchall():
            vid = car["id"]
            if not zone or not zone.enabled or not car["active"] or not zone.covers(car["fleet"]):
                self._end_zone(zid, now, vid)
                continue
            if not geometry_changed:
                if previous["speed"] != row["speed"]:
                    self.hub._close(vid, f"zone{zid}_speed", now)
                    self.since.pop((vid, f"zone{zid}_speed"), None)
                continue
            carried = self.db.execute(
                "SELECT entered_at FROM visits WHERE zone_id=? AND vehicle_id=? AND entered_at<? "
                "AND (left_at IS NULL OR left_at>=?) ORDER BY entered_at DESC LIMIT 1",
                (zid, vid, since, since),
            ).fetchone()
            rows = self.db.execute(
                "SELECT ts, lat, lon FROM positions WHERE vehicle_id=? AND ts BETWEEN ? AND ? AND fixed=1 ORDER BY ts",
                (vid, since, now),
            ).fetchall()
            before = self.db.execute(
                "SELECT lat, lon FROM positions WHERE vehicle_id=? AND ts<? AND fixed=1 ORDER BY ts DESC LIMIT 1",
                (vid, since),
            ).fetchone()
            entered = None
            if carried:
                # 原始定位已清理时保留已知的跨日到场；有定位证据时按新形状判断午夜是否仍在场。
                anchor = before or (rows[0] if rows else None)
                if anchor is None or zone.holds(anchor["lat"], anchor["lon"]):
                    entered = carried["entered_at"]
            self.db.execute(
                "DELETE FROM visits WHERE zone_id=? AND vehicle_id=? AND (left_at IS NULL OR left_at>=?)",
                (zid, vid, since),
            )
            if carried and entered is None:
                self.db.execute(
                    "INSERT INTO visits (zone_id,vehicle_id,entered_at,left_at) VALUES (?,?,?,?)",
                    (zid, vid, carried["entered_at"], since),
                )
            last = json.loads(car["latest"] or "{}")
            if not rows and last.get("lat") is not None:
                rows = [last | {"ts": since}, last | {"ts": since}]
            self.db.executemany(
                "INSERT INTO visits (zone_id, vehicle_id, entered_at, left_at) VALUES (?,?,?,?)",
                [(zid, vid, a, b) for a, b in stays(zone, rows, entered)],
            )
            self.turned.pop((vid, zid), None)
            self.since.pop((vid, f"zone{zid}_speed"), None)
            for name in ("in", "out", "speed"):
                self.hub._close(vid, f"zone{zid}_{name}", now)
        self.load()
