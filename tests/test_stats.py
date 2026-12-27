from datetime import datetime

import pytest

from viot import stats
from viot.db import connect
from viot.jt808 import CST

NOW = int(datetime(2026, 12, 26, 12, tzinfo=CST).timestamp() * 1000)
MINUTE = 60_000
DAY = 24 * 60 * MINUTE


@pytest.fixture
def db():
    db = connect(":memory:")
    db.execute("INSERT INTO vehicles (plate, phone, speed_limit) VALUES ('测A1', '12605718001', 80)")
    yield db
    db.close()


def position(db, ts, mileage, speed=50, vehicle_id=1):
    db.execute(
        "INSERT INTO positions (vehicle_id, ts, received_at, lat, lon, speed, heading, fixed, mileage, late, digest) "
        "VALUES (?, ?, ?, 27.8, 114.9, ?, 90, 1, ?, 0, ?)",
        (vehicle_id, ts, ts, speed, mileage, f"{vehicle_id}:{ts}".encode()),
    )


def alarm(db, ts, handled_at=None, result=None):
    db.execute(
        "INSERT INTO alarms (vehicle_id, kind, title, level, started_at, last_at, ended_at, handled_at, result) "
        "VALUES (1, 'dsm_1', '疲劳驾驶', '严重', ?, ?, ?, ?, ?)",
        (ts, ts, ts, handled_at, result),
    )


@pytest.mark.parametrize("minutes, expected", [([2, 4], 3), ([2, 4, 9], 4)])
def test_handling_time_uses_statistical_median(db, minutes, expected):
    for index, wait in enumerate(minutes):
        ts = NOW - (60 + index) * MINUTE
        alarm(db, ts, ts + wait * MINUTE, "属实")
    assert stats.safety(db, NOW)["median_minutes"] == expected


def test_today_excludes_future_positions_and_alarm_marks(db):
    start = stats.midnight(NOW)
    position(db, start - 1, 1)
    position(db, start, 100)
    position(db, NOW, 105, speed=0)
    position(db, NOW + MINUTE, 106)
    position(db, NOW + DAY, 200)
    alarm(db, NOW)
    alarm(db, NOW + MINUTE)
    alarm(db, NOW + DAY)

    result = stats.today(db, NOW)
    assert result["cars"][1] == {"km": 5, "hours": 0.0}
    assert result["slots"][0] == 1 and result["slots"][-1] == 0
    assert [mark["ts"] for mark in result["marks"]] == [NOW]


def test_safety_excludes_events_outside_requested_period(db):
    alarm(db, stats.midnight(NOW, 6) - 1)
    alarm(db, stats.midnight(NOW, 6))
    alarm(db, NOW)
    alarm(db, NOW + MINUTE)
    alarm(db, NOW + DAY, NOW + DAY + MINUTE, "误报")

    result = stats.safety(db, NOW)
    assert result["total"] == 2
    assert result["handled"] == result["false"] == 0
    assert result["kinds"]["疲劳驾驶"] == [1, 0, 0, 0, 0, 0, 1]
    assert result["drivers"][0]["events"] == 2


def test_safety_uses_historical_positions_when_daily_is_missing(db):
    db.execute("INSERT INTO vehicles (plate, phone, speed_limit) VALUES ('测A2', '12605718002', 80)")
    db.execute("INSERT INTO daily VALUES (1, '2026-12-25', 25, 1)")
    db.execute("INSERT INTO daily VALUES (1, '2026-12-26', 999, 1)")
    # 前一天已有日汇总的车辆优先使用汇总，其他车辆从轨迹补足。
    position(db, NOW - DAY - MINUTE, 100)
    position(db, NOW - DAY, 110)
    position(db, NOW - DAY - MINUTE, 200, vehicle_id=2)
    position(db, NOW - DAY, 207, vehicle_id=2)
    # 当前日采用轨迹，避免陈旧日汇总覆盖实时里程。
    position(db, NOW - MINUTE, 110)
    position(db, NOW, 113)
    position(db, NOW + MINUTE, 999)
    # 北京时间跨日边界归属正确，窗口外的数据不参与极差。
    first = stats.midnight(NOW, 6)
    position(db, first - 1, 1)
    position(db, first, 50)
    position(db, first + MINUTE, 54)

    result = stats.safety(db, NOW)
    assert result["km"] == [4, 0, 0, 0, 0, 32, 3]
    assert {driver["id"]: driver["km"] for driver in result["drivers"]} == {1: 32, 2: 7}
