"""平台规则、围栏、行程和旧库升级。时间都由测试给出，不等真实时钟。"""

import json
import sqlite3

import pytest

from viot import jt808 as j
from viot import trips
from viot.db import connect, put_setting, setting
from viot.geo import in_polygon, metres, thin
from viot.hub import Hub
from viot.stats import DAY, day_name, midnight

DAWN = 1_798_128_000_000  # 北京时间 2026-12-25 零点
YARD = (30.2, 120.2)


@pytest.fixture
def hub():
    h = Hub(connect(":memory:"), DAWN, None, lambda lat, lon: f"{lat:.2f} 路")
    h.add_vehicle("浙A·I0001", "12605710001", 80, "城配", "厢货", "丁一")
    h.seen(1, DAWN)
    return h


def feed(hub, sec, speed=0.0, *, lat=YARD[0], lon=YARD[1], acc=1, now=None, late=False, **kw):
    ts = DAWN + int(sec * 1000)
    loc = j.Location(0, 0b10 | acc, lat, lon, 8, speed, 0, ts, **kw)
    return hub.ingest(1, j.build_location(loc), ts if now is None else now, late)


def found(hub, kind):
    return [
        (a["started_at"] - DAWN, a["ended_at"] and a["ended_at"] - DAWN)
        for a in hub.alarms(False)
        if a["kind"] == kind
    ]


def set_rule(hub, kind, enabled=1, level="一般", fleets=None, **params):
    hub.db.execute(
        "INSERT OR REPLACE INTO rules VALUES (?,?,?,?,?)", (kind, enabled, level, json.dumps(params), fleets)
    )
    hub.watch.load()


def add_zone(
    hub, shape="circle", points=((YARD[1], YARD[0]),), radius=200, enter=1, leave=1, speed=None, fleets=None
):
    hub.db.execute(
        "INSERT INTO zones (name, shape, points, radius, fleets, on_enter, on_leave, speed, level) VALUES ('南仓',?,?,?,?,?,?,?,'一般')",
        (shape, json.dumps(points), radius, fleets, enter, leave, speed),
    )
    hub.watch.load()


def test_idle_opens_after_limit_and_closes_when_engine_stops(hub):
    set_rule(hub, "idle", minutes=2)
    for s in range(0, 121, 20):
        feed(hub, s)
    assert found(hub, "idle") == [(0, None)]
    feed(hub, 140, acc=0)
    assert found(hub, "idle") == [(0, 140_000)]


def test_gap_in_data_does_not_count_as_idling(hub):
    set_rule(hub, "idle", minutes=2)
    feed(hub, 0)
    feed(hub, 300)  # 中间断了 5 分钟，不知道车在做什么
    assert found(hub, "idle") == []


def test_energy_needs_recovery_margin(hub):
    feed(hub, 0, soc=14)
    feed(hub, 10, soc=17)
    assert found(hub, "energy") == [(0, None)]
    feed(hub, 20, soc=20)
    assert found(hub, "energy") == [(0, 20_000)]


def test_cold_chain_range(hub):
    set_rule(hub, "cold", level="严重", low=-22, high=-16, minutes=1)
    for s in range(0, 61, 20):
        feed(hub, s, temp=-12)
    assert found(hub, "cold") == [(0, None)]
    feed(hub, 80, temp=-18)
    assert found(hub, "cold") == [(0, 80_000)]


def test_continuous_driving_resets_only_after_full_rest(hub):
    set_rule(hub, "tired", hours=1, rest=10)
    s = 0
    for _ in range(100):
        feed(hub, s, 50)
        s += 20
    for _ in range(20):  # 只歇了不到 7 分钟
        feed(hub, s, 0)
        s += 20
    while s <= 3600:
        feed(hub, s, 50)
        s += 20
    assert found(hub, "tired") == [(3_600_000, None)]
    for _ in range(32):
        feed(hub, s, 0)
        s += 20
    assert found(hub, "tired")[0][1] is not None
    feed(hub, s, 50)
    assert len(found(hub, "tired")) == 1


def test_driving_time_survives_restart(hub):
    set_rule(hub, "tired", hours=1, rest=10)
    for s in range(0, 3000, 20):
        feed(hub, s, 50)
    again = Hub(hub.db, DAWN + 3_000_000, None, hub.road)
    for s in range(3000, 3620, 20):
        feed(again, s, 50)
    assert found(again, "tired") == [(3_600_000, None)]


def test_disabled_or_other_fleet_rule_stays_silent(hub):
    set_rule(hub, "energy", enabled=0, percent=15)
    feed(hub, 0, soc=5)
    set_rule(hub, "energy", fleets='["客运"]', percent=15)
    feed(hub, 10, soc=5)
    assert found(hub, "energy") == []


def test_zone_enter_leave_and_dwell(hub):
    add_zone(hub)
    away = YARD[0] + 0.01
    for s, lat in [
        (0, away),
        (10, away),
        (20, YARD[0]),
        (30, YARD[0]),
        (900, YARD[0]),
        (910, away),
        (920, away),
    ]:
        feed(hub, s, 30, lat=lat)
    row = hub.db.execute("SELECT entered_at-?, left_at-? FROM visits", (DAWN, DAWN)).fetchall()
    assert [tuple(r) for r in row] == [(20_000, 910_000)]
    titles = [(a["title"], a["started_at"] - DAWN, a["ended_at"] is not None) for a in hub.alarms(False)]
    assert sorted(titles) == [("驶入南仓", 20_000, True), ("驶出南仓", 910_000, True)]


def test_single_stray_point_is_not_a_visit(hub):
    add_zone(hub)
    away = YARD[0] + 0.01
    for s, lat in [(0, away), (10, YARD[0]), (20, away), (30, away)]:
        feed(hub, s, 30, lat=lat)
    assert hub.db.execute("SELECT COUNT(*) FROM visits").fetchone()[0] == 0


def test_zone_speed_limit_and_fleet_scope(hub):
    add_zone(hub, speed=30, enter=0, leave=0)
    for s in range(0, 20, 5):
        feed(hub, s, 45)
    assert [a["title"] for a in hub.alarms(False)] == ["区域超速"]
    feed(hub, 25, 20)
    assert hub.alarms(False)[0]["ended_at"] is not None
    add_zone(hub, speed=10, enter=0, leave=0, fleets='["客运"]')
    for s in range(30, 50, 5):
        feed(hub, s, 25)
    assert len(hub.alarms(False)) == 1


def test_new_zone_rebuilds_today_from_tracks(hub):
    away = YARD[0] + 0.01
    for s, lat in [
        (0, away),
        (10, YARD[0]),
        (20, YARD[0]),
        (500, away),
        (510, away),
        (800, YARD[0]),
        (810, YARD[0]),
    ]:
        feed(hub, s, 30, lat=lat)
    add_zone(hub)
    hub.watch.settle(1, DAWN + 900_000, DAWN)
    rows = hub.db.execute(
        "SELECT entered_at-?, left_at-? FROM visits ORDER BY entered_at", (DAWN, DAWN)
    ).fetchall()
    assert [tuple(r) for r in rows] == [(10_000, 500_000), (800_000, None)]
    assert hub.alarms(False) == []  # 只补记录，不对过去的到离场告警
    feed(hub, 820, 30, lat=away)
    feed(hub, 830, 30, lat=away)
    assert hub.db.execute("SELECT COUNT(*) FROM visits WHERE left_at IS NULL").fetchone()[0] == 0


def test_geometry():
    dent = [[0, 0], [4, 0], [4, 4], [2, 1], [0, 4]]  # 上边有个凹口
    assert in_polygon(1, 1, dent) and in_polygon(3, 1, dent)
    assert not in_polygon(2, 3, dent) and not in_polygon(5, 1, dent)
    assert 11_000 < metres(30.0, 120.0, 30.1, 120.0) < 11_200
    path = [[120 + i / 1000, 30 + (0.00001 if i % 2 else 0)] for i in range(50)] + [[120.05, 30.05]]
    slim = thin(path)
    assert slim[0] == path[0] and slim[-1] == path[-1] and len(slim) <= 4


def drive(hub, start, minutes, lat=30.0, km=0.0, day=0):
    for m in range(minutes):
        feed(hub, day * 86400 + start + m * 60, 60, lat=lat + m * 0.009, mileage=km + m)
    end = start + minutes * 60
    feed(hub, day * 86400 + end, 0, lat=lat + minutes * 0.009, mileage=km + minutes)
    return end


def test_trips_split_on_stops_but_not_on_traffic_lights(hub):
    end = drive(hub, 0, 10)
    end = drive(hub, end + 120, 10, 30.09, 10)  # 等了 2 分钟，还是同一段
    for s in range(end, end + 1200, 60):
        feed(hub, s, 0, lat=30.18, mileage=20)
    drive(hub, end + 1200, 6, 30.18, 20)
    out = trips.build(hub.db, 1, DAWN, DAWN + DAY, hub.road)
    assert [(t["km"], t["start_road"], t["end_road"]) for t in out] == [
        (20, "30.00 路", "30.18 路"),
        (6, "30.18 路", "30.23 路"),
    ]


def test_parking_lot_shuffle_is_not_a_trip(hub):
    for s, speed in [(0, 5), (10, 5), (20, 0), (400, 0)]:
        feed(hub, s, speed, mileage=1.0)
    assert trips.build(hub.db, 1, DAWN, DAWN + DAY, hub.road) == []


def test_nightly_settles_yesterday_and_redoes_late_data(hub):
    drive(hub, 3600, 10)
    now = DAWN + DAY + 60_000
    job = trips.Nightly(hub.db, hub.road)
    for _ in range(5):
        job.run(now, 5)
    day = day_name(DAWN)
    assert setting(hub.db, "settled") == str(DAWN)
    assert [r["km"] for r in hub.db.execute("SELECT km FROM trips WHERE day=?", (day,))] == [10]
    assert hub.db.execute("SELECT km FROM daily WHERE day=?", (day,)).fetchone()["km"] == 10
    hub.day0 = midnight(now)
    for m in range(6):  # 第二天才补传上来的一段
        feed(hub, 7200 + m * 60, 60, lat=30.09 + m * 0.009, mileage=10 + m, now=now, late=True)
    for _ in range(5):
        job.run(now + 1000, 5)
    rows = hub.db.execute("SELECT km FROM trips WHERE day=? ORDER BY start_ts", (day,)).fetchall()
    assert [r["km"] for r in rows] == [10, 5]
    assert hub.db.execute("SELECT COUNT(*) FROM redo").fetchone()[0] == 0


def test_cleanup_keeps_settled_trips(hub):
    drive(hub, 3600, 10)
    put_setting(hub.db, "keep_days", 7)
    job = trips.Nightly(hub.db, hub.road)
    for i in range(30):
        job.run(DAWN + 10 * DAY + i * 61_000, 5)
    assert hub.db.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0
    assert hub.db.execute("SELECT km FROM trips").fetchone()["km"] == 10
    # 原始轨迹没了以后又来一条很晚的补传，不能把算好的行程冲掉
    hub.day0 = DAWN + 10 * DAY
    feed(hub, 9000, 50, now=DAWN + 10 * DAY, late=True, mileage=30)
    for i in range(5):
        job.run(DAWN + 10 * DAY + 3_000_000 + i * 61_000, 5)
    assert hub.db.execute("SELECT km FROM trips").fetchone()["km"] == 10


def test_first_version_database_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as old:
        old.executescript("""
            CREATE TABLE vehicles (id INTEGER PRIMARY KEY, plate TEXT NOT NULL UNIQUE, phone TEXT NOT NULL UNIQUE,
              speed_limit REAL NOT NULL, fleet TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
              driver TEXT NOT NULL DEFAULT '', token TEXT, terminal TEXT, last_seen INTEGER,
              logged_out INTEGER NOT NULL DEFAULT 0, latest_ts INTEGER, latest TEXT);
            CREATE TABLE alarms (id INTEGER PRIMARY KEY, vehicle_id INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
              level TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', started_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
              ended_at INTEGER, count INTEGER NOT NULL DEFAULT 1, late INTEGER NOT NULL DEFAULT 0, lat REAL, lon REAL,
              speed REAL, road TEXT, result TEXT, note TEXT, handled_at INTEGER);
            CREATE TABLE commands (id INTEGER PRIMARY KEY, vehicle_id INTEGER NOT NULL, kind TEXT NOT NULL,
              text TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, created_at INTEGER NOT NULL, finished_at INTEGER);
            INSERT INTO vehicles (plate, phone, speed_limit, fleet, driver) VALUES ('浙A·I0009','12605710009',80,'城配','丁九');
            INSERT INTO alarms (vehicle_id, kind, title, level, started_at, last_at) VALUES (1,'offline','终端离线','一般',1,1);
        """)
    old.close()
    for _ in range(2):  # 再打开一次也不出错
        db = connect(path)
        hub = Hub(db, DAWN)
        assert hub.vehicles(DAWN)[0]["plate"] == "浙A·I0009"
        assert hub.alarms(False)[0]["driver"] == "丁九"
        assert [r["name"] for r in db.execute("SELECT name FROM drivers")] == ["丁九"]
        db.close()
