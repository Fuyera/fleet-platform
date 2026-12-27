"""日结、日期边界和换司机后的统计归属。全部使用内存数据库。"""

import asyncio
import csv
import io
import json
from contextlib import closing
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from viot import stats, trips
from viot.app import COOKIE, create_app
from viot.db import connect, put_setting, setting
from viot.gateway import Gateway

TODAY = stats.day_start("2026-12-26")
NOW = TODAY + 12 * 60 * 60_000
MINUTE = 60_000


@pytest.fixture
def db():
    with closing(connect(":memory:")) as con:
        con.execute(
            "INSERT INTO vehicles (id, plate, phone, speed_limit, fleet, driver) "
            "VALUES (1, '测A1', '13900000001', 80, '北队', '甲')"
        )
        yield con


def positions(db, vid, start, km=10):
    for i in range(3):
        ts = start + i * MINUTE
        db.execute(
            "INSERT INTO positions (vehicle_id, ts, received_at, lat, lon, speed, heading, fixed, "
            "mileage, late, digest) VALUES (?, ?, ?, 30.2, ?, 50, 0, 1, ?, 0, ?)",
            (vid, ts, ts, 120.2 + i * 0.01, 100 + i * km / 2, f"{vid}:{ts}".encode()),
        )


def alarm(db, name, ts, vid=1):
    db.execute(
        "INSERT INTO alarms (vehicle_id, kind, title, level, started_at, last_at, ended_at, driver) "
        "VALUES (?, 'dsm_1', '疲劳驾驶', '严重', ?, ?, ?, ?)",
        (vid, ts, ts, ts, name),
    )


def road(lat, lon):
    return "测试路"


def test_redo_before_nightly_still_settles_every_vehicle(db):
    db.execute(
        "INSERT INTO vehicles (id, plate, phone, speed_limit, driver) "
        "VALUES (2, '测A2', '13900000002', 80, '丙')"
    )
    yesterday = TODAY - stats.DAY
    for vid in (1, 2):
        positions(db, vid, yesterday + MINUTE)
    put_setting(db, "settled", yesterday - stats.DAY)
    db.execute("INSERT INTO redo VALUES (1, ?)", (stats.day_name(yesterday),))

    trips.Nightly(db, road).run(NOW, budget=1)

    assert [(r["vehicle_id"], r["km"]) for r in db.execute("SELECT * FROM daily ORDER BY vehicle_id")] == [
        (1, 10),
        (2, 10),
    ]
    assert {r[0] for r in db.execute("SELECT vehicle_id FROM trips")} == {1, 2}
    assert int(setting(db, "settled")) == yesterday
    assert db.execute("SELECT COUNT(*) FROM redo").fetchone()[0] == 0


def test_redo_does_not_skip_earlier_unsettled_days(db):
    two_days_ago = TODAY - 2 * stats.DAY
    for start in (two_days_ago, TODAY - stats.DAY):
        positions(db, 1, start + MINUTE)
    put_setting(db, "settled", two_days_ago - stats.DAY)
    db.execute("INSERT INTO redo VALUES (1, '2026-12-25')")

    trips.Nightly(db, road).run(NOW, budget=1)

    assert [r[0] for r in db.execute("SELECT day FROM daily ORDER BY day")] == ["2026-12-24", "2026-12-25"]


def test_nightly_only_advances_after_complete_batch(db):
    db.execute("INSERT INTO vehicles (id, plate, phone, speed_limit) VALUES (2, '测A2', '13900000002', 80)")
    yesterday = TODAY - stats.DAY
    for vid in (1, 2):
        positions(db, vid, yesterday + MINUTE)
    put_setting(db, "settled", yesterday - stats.DAY)
    nightly = trips.Nightly(db, road)
    with patch.object(trips.time, "monotonic", side_effect=[0, 0, 2]):
        nightly.run(NOW, budget=1)
    assert int(setting(db, "settled")) == yesterday - stats.DAY
    assert db.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 1

    nightly.run(NOW, budget=1)
    assert int(setting(db, "settled")) == yesterday
    assert db.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 2


def test_nightly_retries_failed_vehicle_before_advancing(db):
    yesterday = TODAY - stats.DAY
    db.execute("INSERT INTO vehicles (id, plate, phone, speed_limit) VALUES (2, '测A2', '13900000002', 80)")
    for vid in (1, 2):
        positions(db, vid, yesterday + MINUTE)
    put_setting(db, "settled", yesterday - stats.DAY)
    nightly = trips.Nightly(db, road)
    with patch.object(trips, "fix_day", side_effect=RuntimeError), pytest.raises(RuntimeError):
        nightly.run(NOW, budget=1)
    nightly.run(NOW, budget=1)
    assert int(setting(db, "settled")) == yesterday
    assert db.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 2


def test_future_report_has_no_today_trips_or_totals(db):
    positions(db, 1, TODAY + MINUTE)
    alarm(db, "甲", TODAY + MINUTE)

    future = trips.report(db, NOW, None, TODAY + stats.DAY, TODAY + stats.DAY, road)
    assert future["trips"] == []
    assert {k: future["cars"][0][k] for k in ("km", "minutes", "trips", "top_speed", "days", "events")} == {
        "km": 0,
        "minutes": 0,
        "trips": 0,
        "top_speed": 0,
        "days": 0,
        "events": 0,
    }
    current = trips.report(db, NOW, None, TODAY, TODAY + stats.DAY, road)
    assert len(current["trips"]) == 1
    assert current["cars"][0]["km"] == 10


def test_future_report_api_and_both_csv_exports_exclude_today():
    async def run():
        app = create_app(":memory:", 0)
        with (
            patch.object(Gateway, "start", new=AsyncMock(return_value=0)),
            patch("viot.app.now_ms", return_value=NOW),
        ):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as client,
            ):
                db = app.state.hub.db
                vid = app.state.hub.add_vehicle("测A1", "13900000001", 80, driver="甲")
                positions(db, vid, TODAY + MINUTE)
                uid = app.state.auth.add("test", "测试", "unused", "viewer", None)
                client.cookies.set(COOKIE, app.state.auth.open(uid, NOW))
                query = {"start": "2026-12-27", "end": "2026-12-27"}
                response = await client.get("/api/trips", params=query)
                assert response.status_code == 200
                assert response.json()["trips"] == [] and response.json()["count"] == 0
                detail = await client.get("/api/trips.csv", params=query)
                assert detail.status_code == 200
                assert len(list(csv.reader(io.StringIO(detail.text.lstrip("\ufeff"))))) == 1
                totals = await client.get("/api/trips.csv", params=query | {"kind": "cars"})
                assert totals.status_code == 200
                rows = list(csv.DictReader(io.StringIO(totals.text.lstrip("\ufeff"))))
                assert len(rows) == 1
                assert all(float(rows[0][key]) == 0 for key in ("出车天数", "行程数", "里程（公里）", "告警"))

    asyncio.run(run())


def test_previous_driver_keeps_events_and_archived_mileage(db):
    yesterday = TODAY - stats.DAY
    positions(db, 1, yesterday + MINUTE, km=300)
    alarm(db, "甲", yesterday + MINUTE)
    trips.fix_day(db, 1, yesterday, road)
    db.execute("UPDATE vehicles SET driver='乙' WHERE id=1")
    positions(db, 1, TODAY + MINUTE, km=20)

    result = stats.safety(db, NOW)
    by_name = {d["driver"]: d for d in result["drivers"]}
    assert (by_name["甲"]["events"], by_name["甲"]["serious"], by_name["甲"]["km"]) == (1, 1, 300)
    assert by_name["甲"]["score"] == 97
    assert (by_name["乙"]["events"], by_name["乙"]["km"], by_name["乙"]["score"]) == (0, 20, 100)
    assert result["km"][-2:] == [300, 20]
    assert all(d["id"] == 1 and d["plate"] == "测A1" for d in result["drivers"])


def test_same_day_change_does_not_credit_uncertain_mileage_to_new_driver(db):
    positions(db, 1, TODAY + MINUTE, km=300)
    alarm(db, "甲", TODAY + MINUTE)
    db.execute("UPDATE vehicles SET driver='乙' WHERE id=1")
    alarm(db, "乙", TODAY + 3 * MINUTE)

    result = stats.safety(db, NOW)
    by_name = {d["driver"]: d for d in result["drivers"]}
    assert set(by_name) == {"甲", "乙"}
    assert [(by_name[n]["events"], by_name[n]["km"], by_name[n]["score"]) for n in ("甲", "乙")] == [
        (1, 0, 90),
        (1, 0, 90),
    ]
    assert result["km"][-1] == 300


def test_shared_day_uses_archived_driver_mileage(db):
    yesterday = TODAY - stats.DAY
    positions(db, 1, yesterday + MINUTE, km=300)
    alarm(db, "甲", yesterday + MINUTE)
    alarm(db, "乙", yesterday + 3 * MINUTE)
    for name, travelled in (("甲", 100), ("乙", 200)):
        db.execute(
            "INSERT INTO trips (vehicle_id, day, start_ts, end_ts, start_road, end_road, km, top_speed, driver, path) "
            "VALUES (1, '2026-12-25', ?, ?, '测试路', '测试路', ?, 50, ?, '[]')",
            (yesterday + MINUTE, yesterday + 3 * MINUTE, travelled, name),
        )
    db.execute("UPDATE vehicles SET driver='乙' WHERE id=1")

    result = stats.safety(db, NOW)
    by_name = {d["driver"]: d for d in result["drivers"]}
    assert (by_name["甲"]["km"], by_name["甲"]["score"]) == (100, 90)
    assert (by_name["乙"]["km"], by_name["乙"]["score"]) == (200, 95)


def test_historical_driver_rows_respect_vehicle_scope(db):
    alarm(db, "甲", NOW)
    db.execute("UPDATE vehicles SET driver='乙' WHERE id=1")
    assert stats.safety(db, NOW, json.dumps(["南队"]))["drivers"] == []
    visible = stats.safety(db, NOW, json.dumps(["北队"]))
    assert {d["driver"] for d in visible["drivers"]} == {"甲", "乙"}
