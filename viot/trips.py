"""把连续的位置切成一段段行程，并在夜里把前一天的结果固定下来。"""

from __future__ import annotations

import itertools
import json
import sqlite3
import time

from .db import CARS_IN, put_setting, setting
from .geo import metres, thin
from .locale import t as tr
from .rules import MOVING
from .stats import DAY, day_name, day_start, midnight

STAY = 5 * 60_000  # 停够 5 分钟算到了一站，等红灯和堵车不切断行程
BLANK = 10 * 60_000  # 这么久没有数据，前后不能算同一段
TINY = 0.3  # 公里。场内挪车不算行程


def cut(rows) -> list[tuple[int, int]]:
    """返回每段行程在 rows 里的首尾下标。"""
    out, first, last, prev = [], None, None, None
    for i, r in enumerate(rows):
        ts = r["ts"]
        if first is not None and (ts - rows[last]["ts"] >= STAY or ts - prev >= BLANK):
            out.append((first, last))
            first = None
        if r["speed"] > MOVING:
            first, last = i if first is None else first, i
        prev = ts
    if first is not None:
        out.append((first, last))
    return out


def length(rows) -> float:
    if rows[0]["mileage"] is not None and rows[-1]["mileage"] is not None:
        return max(0.0, rows[-1]["mileage"] - rows[0]["mileage"])
    return sum(metres(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in itertools.pairwise(rows)) / 1000


def build(db: sqlite3.Connection, vid: int, start: int, end: int, road, path=True) -> list[dict]:
    rows = db.execute(
        "SELECT ts, lat, lon, speed, mileage FROM positions WHERE vehicle_id=? AND ts>=? AND ts<? AND fixed=1 ORDER BY ts, id",
        (vid, start, end),
    ).fetchall()
    out = []
    for a, b in cut(rows):
        # 含进停下的那个点，终点才落在停车的位置
        part = rows[a : b + 2]
        if part[-1]["ts"] - rows[b]["ts"] >= STAY:
            part = part[:-1]
        km = length(part)
        if km < TINY:
            continue
        out.append({
            "vehicle_id": vid, "start_ts": part[0]["ts"], "end_ts": rows[b]["ts"],
            "start_road": road(part[0]["lat"], part[0]["lon"]), "end_road": road(part[-1]["lat"], part[-1]["lon"]),
            "km": round(km, 1), "top_speed": max(r["speed"] for r in part),
            "path": thin([[round(r["lon"], 5), round(r["lat"], 5)] for r in part]) if path else None,
        })  # fmt: skip
    return out


def day_total(db: sqlite3.Connection, vid: int, start: int, end: int) -> tuple[float, float]:
    r = db.execute(
        "SELECT MAX(mileage)-MIN(mileage) AS km, COUNT(DISTINCT CASE WHEN fixed=1 AND speed>3 THEN ts/60000 END) AS m "
        "FROM positions WHERE vehicle_id=? AND ts>=? AND ts<?",
        (vid, start, end),
    ).fetchone()
    return round(r["km"] or 0, 1), round(r["m"] / 60, 1)


def fix_day(db: sqlite3.Connection, vid: int, start: int, road) -> None:
    """算好一辆车某一天的行程和日汇总。补传到了可以重算，结果只取决于库里的位置。"""
    day = day_name(start)
    driver = db.execute("SELECT driver FROM vehicles WHERE id=?", (vid,)).fetchone()["driver"]
    trips = build(db, vid, start, start + DAY, road)
    old = db.execute("SELECT driver FROM trips WHERE vehicle_id=? AND day=? LIMIT 1", (vid, day)).fetchone()
    driver = old["driver"] if old else driver
    with db:
        db.execute("DELETE FROM trips WHERE vehicle_id=? AND day=?", (vid, day))
        db.executemany(
            "INSERT INTO trips (vehicle_id, day, start_ts, end_ts, start_road, end_road, km, top_speed, driver, path) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(vid, day, t["start_ts"], t["end_ts"], t["start_road"], t["end_road"], t["km"], t["top_speed"], driver,
              json.dumps(t["path"], separators=(",", ":"))) for t in trips],
        )  # fmt: skip
        if db.execute(
            "SELECT 1 FROM positions WHERE vehicle_id=? AND ts>=? AND ts<? LIMIT 1", (vid, start, start + DAY)
        ).fetchone():
            db.execute(
                "INSERT OR REPLACE INTO daily VALUES (?,?,?,?)",
                (vid, day, *day_total(db, vid, start, start + DAY)),
            )
        db.execute("DELETE FROM redo WHERE vehicle_id=? AND day=?", (vid, day))


class Nightly:
    """跨天后的收尾：把昨天的行程定下来，删掉超过保留天数的轨迹。每次只做一小会儿，不耽误终端应答。"""

    def __init__(self, db: sqlite3.Connection, road):
        self.db, self.road, self.todo = db, road, []
        self.settling = None
        self.cleaned = 0

    def run(self, now: int, budget: float = 0.04) -> None:
        today, stop = midnight(now), time.monotonic() + budget
        while time.monotonic() < stop:
            if not self.todo and not self._plan(today):
                if now - self.cleaned > 60_000:
                    self.cleaned = now
                    self._clean(now)
                return
            vid, start = self.todo[-1]
            fix_day(self.db, vid, start, self.road)
            self.todo.pop()  # 仅在落库成功后移除，失败时留给下一轮重试
            if not self.todo and self.settling is not None:
                with self.db:
                    put_setting(self.db, "settled", max(self.settling, int(setting(self.db, "settled", "0"))))
                self.settling = None

    def _plan(self, today: int) -> bool:
        # 那天的原始轨迹已经清理的不能重算，否则会把算好的行程冲掉
        with self.db:
            self.db.execute("DELETE FROM redo WHERE day<?", (day_name(self._edge(today)),))
        redo = self.db.execute("SELECT vehicle_id, day FROM redo LIMIT 50").fetchall()
        if redo:
            # 补传只重算队列中的车辆，不能代表当天所有车辆已经结算。
            self.settling = None
            for r in redo:
                self.todo.append((r["vehicle_id"], day_start(r["day"])))
            return True
        done = int(setting(self.db, "settled", "0"))
        if done >= today - DAY:
            return False
        if not done:
            first = self.db.execute("SELECT MIN(ts) AS t FROM positions").fetchone()["t"]
            done = midnight(first) - DAY if first else today - DAY
            if done >= today - DAY:
                return False
        self.todo = [(r["id"], done + DAY) for r in self.db.execute("SELECT id FROM vehicles")]
        self.settling = done + DAY
        return bool(self.todo)

    def _edge(self, now: int) -> int:
        return midnight(now, int(setting(self.db, "keep_days", "90")))

    def _clean(self, now: int) -> None:
        edge = min(self._edge(now), int(setting(self.db, "settled", "0")))
        with self.db:
            self.db.execute(
                "DELETE FROM positions WHERE id IN (SELECT id FROM positions WHERE ts<? ORDER BY ts LIMIT 2000)",
                (edge,),
            )
            self.db.execute("DELETE FROM outbox WHERE status<>'wait' AND created_at<?", (now - 7 * DAY,))
            self.db.execute("DELETE FROM logins WHERE expires_at<?", (now,))


def report(
    db: sqlite3.Connection, now: int, scope: str | None, first: int, last: int, road, vid: int | None = None
) -> dict:
    """时间段内的行程明细和按车汇总。first、last 是首尾两天的零点。"""
    cars = {
        r["id"]: dict(r) | {"km": 0.0, "minutes": 0, "trips": 0, "top_speed": 0, "days": set(), "events": 0}
        for r in db.execute(
            f"SELECT id, plate, fleet, driver FROM vehicles WHERE id IN {CARS_IN} AND (? IS NULL OR id=?)",
            (scope, scope, vid, vid),
        )
    }
    trips = [
        dict(r)
        for r in db.execute(
            "SELECT id, vehicle_id, start_ts, end_ts, start_road, end_road, km, top_speed, driver FROM trips "
            f"WHERE day BETWEEN ? AND ? AND vehicle_id IN {CARS_IN} AND (? IS NULL OR vehicle_id=?)",
            (day_name(first), day_name(last), scope, scope, vid, vid),
        )
    ]
    today = midnight(now)
    if first <= today <= last:  # 查询包含今天时，补上尚未日结的实时行程
        for i, c in cars.items():
            for t in build(db, i, today, now + 1, road, path=False):
                trips.append(t | {"id": None, "driver": c["driver"]})
    for t in trips:
        c = cars[t["vehicle_id"]]
        t["plate"], t["fleet"] = c["plate"], c["fleet"]
        t["going"] = now - t["end_ts"] < STAY  # 还没停够，不能算到了
        c["km"] += t["km"]
        c["minutes"] += (t["end_ts"] - t["start_ts"]) / 60_000
        c["trips"] += 1
        c["top_speed"] = max(c["top_speed"], t["top_speed"])
        c["days"].add(midnight(t["start_ts"]))
    for r in db.execute(
        tr(
            "SELECT vehicle_id, COUNT(*) AS n FROM alarms WHERE started_at>=? AND started_at<? AND (result IS NULL OR result<>'误报') "
            "AND kind<>'offline' GROUP BY vehicle_id",
            "SELECT vehicle_id, COUNT(*) AS n FROM alarms WHERE started_at>=? AND started_at<? AND (result IS NULL OR result<>'False alarm') AND kind<>'offline' GROUP BY vehicle_id",
        ),
        (first, last + DAY),
    ):
        if r["vehicle_id"] in cars:
            cars[r["vehicle_id"]]["events"] = r["n"]
    trips.sort(key=lambda t: -t["start_ts"])
    return {
        "trips": trips,
        "cars": sorted(
            (
                c | {"km": round(c["km"], 1), "minutes": round(c["minutes"]), "days": len(c["days"])}
                for c in cars.values()
            ),
            key=lambda c: -c["km"],
        ),
    }


def route(db: sqlite3.Connection, vid: int, start: int, end: int) -> list:
    row = db.execute("SELECT path FROM trips WHERE vehicle_id=? AND start_ts=?", (vid, start)).fetchone()
    if row:
        return json.loads(row["path"])
    rows = db.execute(
        "SELECT lon, lat FROM positions WHERE vehicle_id=? AND ts BETWEEN ? AND ? AND fixed=1 ORDER BY ts, id",
        (vid, start, end),
    )
    return [[r["lon"], r["lat"]] for r in rows]
