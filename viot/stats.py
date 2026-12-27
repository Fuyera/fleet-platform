"""运营和安全统计。只读查询，全部由入库数据算出。"""

import sqlite3
from datetime import datetime, timedelta
from statistics import median

from .db import CARS_IN
from .jt808 import CST
from .locale import t as tr

SAFETY = "(kind LIKE 'dsm%' OR kind LIKE 'adas%' OR kind='overspeed')"
SLOT = 600_000
DAY = 86_400_000


def midnight(now: int, back: int = 0) -> int:
    day = datetime.fromtimestamp(now / 1000, CST).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((day - timedelta(days=back)).timestamp() * 1000)


def day_name(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, CST).strftime("%Y-%m-%d")


def day_start(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=CST).timestamp() * 1000)


def today(db: sqlite3.Connection, now: int, scope: str | None = None) -> dict:
    """今天的里程、行驶时长，以及每 10 分钟有多少辆车在跑。"""
    start = midnight(now)
    cars = {}
    for r in db.execute(
        "SELECT vehicle_id AS id, MAX(mileage)-MIN(mileage) AS km, "
        "COUNT(DISTINCT CASE WHEN fixed=1 AND speed>3 THEN ts/60000 END) "
        f"AS minutes FROM positions WHERE ts BETWEEN ? AND ? AND vehicle_id IN {CARS_IN} GROUP BY vehicle_id",
        (start, now, scope, scope),
    ):
        cars[r["id"]] = {"km": round(r["km"] or 0, 1), "hours": round(r["minutes"] / 60, 1)}
    slots = [0] * 144
    for r in db.execute(
        "SELECT (ts-?)/? AS slot, COUNT(DISTINCT vehicle_id) AS n FROM positions "
        f"WHERE ts BETWEEN ? AND ? AND fixed=1 AND speed>3 AND vehicle_id IN {CARS_IN} GROUP BY slot",
        (start, SLOT, start, now, scope, scope),
    ):
        if 0 <= r["slot"] < 144:
            slots[r["slot"]] = r["n"]
    marks = [
        dict(r)
        for r in db.execute(
            "SELECT id, vehicle_id, started_at AS ts, level, title FROM alarms "
            f"WHERE started_at BETWEEN ? AND ? AND {SAFETY} AND vehicle_id IN {CARS_IN} "
            "ORDER BY started_at",
            (start, now, scope, scope),
        )
    ]
    return {"start": start, "slots": slots[: (now - start) // SLOT + 1], "marks": marks, "cars": cars}


def safety(db: sqlite3.Connection, now: int, scope: str | None = None) -> dict:
    """近 7 天（含今天）的安全分析。"""
    first = midnight(now, 6)
    days = [
        datetime.fromtimestamp(midnight(now, b) / 1000, CST).strftime("%Y-%m-%d") for b in range(6, -1, -1)
    ]
    day_indices = {day: index for index, day in enumerate(days)}
    rows = db.execute(
        "SELECT vehicle_id, driver, title, level, started_at, handled_at, result "
        f"FROM alarms WHERE started_at BETWEEN ? AND ? AND {SAFETY} AND vehicle_id IN {CARS_IN}",
        (first, now, scope, scope),
    ).fetchall()
    kinds, heat = {}, [[0] * 24 for _ in range(7)]
    cars = {
        r["id"]: dict(r)
        for r in db.execute(
            f"SELECT id, driver, plate, fleet FROM vehicles WHERE id IN {CARS_IN}", (scope, scope)
        )
    }
    drivers, owners, legs = {}, {}, {}

    def driver(vid, name):
        return drivers.setdefault(
            (vid, name), cars[vid] | {"driver": name, "km": 0.0, "serious": 0, "events": 0}
        )

    for vid, car in cars.items():
        driver(vid, car["driver"])
    for r in db.execute(
        "SELECT vehicle_id, day, driver, SUM(km) AS km FROM trips "
        f"WHERE day BETWEEN ? AND ? AND end_ts<=? AND vehicle_id IN {CARS_IN} "
        "GROUP BY vehicle_id, day, driver",
        (days[0], days[-1], now, scope, scope),
    ):
        key = (r["vehicle_id"], r["day"])
        owners.setdefault(key, set()).add(r["driver"])
        legs.setdefault(key, {})[r["driver"]] = r["km"]
    for r in rows:
        when = datetime.fromtimestamp(r["started_at"] / 1000, CST)
        date = when.strftime("%Y-%m-%d")
        day = day_indices[date]
        owners.setdefault((r["vehicle_id"], date), set()).add(r["driver"])
        if r["result"] == tr("误报", "False alarm"):
            continue
        kinds.setdefault(r["title"], [0] * 7)[day] += 1
        heat[day][when.hour] += 1
        score = driver(r["vehicle_id"], r["driver"])
        score["events"] += 1
        score["serious"] += r["level"] == tr("严重", "Critical")
    km = [0.0] * 7
    mileage = {
        (r["vehicle_id"], r["day"]): r["km"]
        for r in db.execute(
            f"SELECT vehicle_id, day, km FROM daily WHERE day>=? AND day<? AND vehicle_id IN {CARS_IN}",
            (days[0], days[-1], scope, scope),
        )
    }
    # 历史日优先用日汇总，持续运行跨日或单独接入时由轨迹补足。当天始终取实时轨迹。
    for r in db.execute(
        "SELECT vehicle_id, (ts-?)/86400000 AS day_index, COALESCE(MAX(mileage)-MIN(mileage), 0) AS km "
        f"FROM positions WHERE ts BETWEEN ? AND ? AND vehicle_id IN {CARS_IN} GROUP BY vehicle_id, day_index",
        (first, first, now, scope, scope),
    ):
        mileage.setdefault((r["vehicle_id"], days[r["day_index"]]), round(r["km"], 1))
    for (vid, day), distance in mileage.items():
        km[day_indices[day]] += distance
        names = owners.get((vid, day), set()).copy()
        if day == days[-1]:
            names.add(cars[vid]["driver"])
        if len(names) <= 1:
            driver(vid, next(iter(names), cars[vid]["driver"]))["km"] += distance
        else:
            # 同日换司机时，只分配带历史姓名的行程里程。无法归属的轨迹里程仍计入车队总数，
            # 但不拿来冲淡任一司机的事件率。轨迹本身没有保存当时的司机。
            known = legs.get((vid, day), {})
            total = sum(known.values())
            scale = min(1, distance / total) if total else 0
            for name, travelled in known.items():
                driver(vid, name)["km"] += travelled * scale
    for d in drivers.values():
        # 安全分：每百公里普通事件扣 4 分、严重事件扣 10 分，最低 40；里程太少时按 100 公里算
        d["score"] = round(max(40, 100 - (d["events"] * 4 + d["serious"] * 6) / max(1, d["km"] / 100)))
        d["km"] = round(d["km"])
    done = [r for r in rows if r["handled_at"]]
    waits = [(r["handled_at"] - r["started_at"]) / 60000 for r in done]
    return {
        "days": days,
        "km": [round(x) for x in km],
        "kinds": dict(sorted(kinds.items(), key=lambda kv: -sum(kv[1]))),
        "heat": heat,
        "drivers": sorted(drivers.values(), key=lambda d: d["score"]),
        "total": len(rows),
        "handled": len(done),
        "false": sum(r["result"] == tr("误报", "False alarm") for r in done),
        "median_minutes": round(median(waits)) if waits else None,
    }
