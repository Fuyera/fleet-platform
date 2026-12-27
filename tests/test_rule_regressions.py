"""补传、车辆调队和围栏编辑的回归；全部使用内存库。"""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from viot import jt808 as j
from viot.app import COOKIE, create_app
from viot.db import connect
from viot.gateway import Gateway
from viot.hub import Hub

DAWN = 1_798_128_000_000
YARD = (30.2, 120.2)


@pytest.fixture
def hub():
    db = connect(":memory:")
    h = Hub(db, DAWN)
    h.add_vehicle("浙A·I0001", "12605710001", 80, "城配", "厢货", "丁一")
    yield h
    db.close()


def feed(hub, second, *, late=False, now=None, **kwargs):
    ts = DAWN + second * 1000
    loc = j.Location(0, 3, YARD[0], YARD[1], 8, 40, 0, ts)
    for key, value in kwargs.items():
        setattr(loc, key, value)
    return hub.ingest(1, j.build_location(loc), ts if now is None else now, late=late)


def rule(hub, kind, fleets=None, **params):
    hub.db.execute("INSERT OR REPLACE INTO rules VALUES (?,1,'一般',?,?)", (kind, json.dumps(params), fleets))
    hub.watch.load()


def zone(hub, fleets=None):
    zid = hub.db.execute(
        "INSERT INTO zones (name,shape,points,radius,fleets,on_enter,on_leave,speed,level) "
        "VALUES ('南仓','circle',?,200,?,0,0,30,'一般')",
        (json.dumps([[YARD[1], YARD[0]]]), fleets),
    ).lastrowid
    hub.watch.load()
    return zid


def visits(hub):
    return [dict(r) for r in hub.db.execute("SELECT * FROM visits ORDER BY entered_at")]


def edit_zone(hub, zid, second, **fields):
    previous = dict(hub.db.execute("SELECT * FROM zones WHERE id=?", (zid,)).fetchone())
    hub.db.execute(
        f"UPDATE zones SET {','.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), zid)
    )
    hub.watch.settle(zid, DAWN + second * 1000, DAWN, previous=previous)


def test_late_driving_rebuilds_stint_at_next_live_fix(hub):
    rule(hub, "tired", hours=1, rest=10)
    for second in range(0, 2701, 20):
        feed(hub, second)
    for second in range(2720, 3601, 20):
        feed(hub, second, late=True, now=DAWN + 3_620_000)
    assert hub.db.execute("SELECT COUNT(*) FROM alarms WHERE kind='tired'").fetchone()[0] == 0
    feed(hub, 3620)
    alarm = hub.db.execute("SELECT * FROM alarms WHERE kind='tired'").fetchone()
    assert alarm is not None
    assert alarm["started_at"] == DAWN + 3_620_000


def test_late_real_rest_still_resets_driving(hub):
    rule(hub, "tired", hours=1, rest=10)
    for second in range(0, 2701, 20):
        feed(hub, second)
    for second in range(2720, 3601, 20):
        feed(hub, second, speed=0, late=True, now=DAWN + 3_620_000)
    feed(hub, 3620)
    assert hub.db.execute("SELECT COUNT(*) FROM alarms WHERE kind='tired'").fetchone()[0] == 0


def test_fleet_change_ends_only_inapplicable_alarms_and_visits(hub):
    rule(hub, "energy", fleets='["城配"]', percent=15)
    zone(hub, fleets='["城配"]')
    global_zone = zone(hub)
    for second in (0, 10, 20):
        feed(hub, second, soc=5, temp=-5)
    original = visits(hub)
    assert len(original) == 2
    with hub.db:
        hub.db.execute("UPDATE vehicles SET fleet='客运' WHERE id=1")
        hub.watch.vehicle_changed(1, DAWN + 30_000)
    rows = visits(hub)
    assert rows[0]["left_at"] == DAWN + 30_000
    assert rows[1]["zone_id"] == global_zone and rows[1]["left_at"] is None
    assert hub.db.execute("SELECT ended_at FROM alarms WHERE kind='energy'").fetchone()[0] == DAWN + 30_000
    assert (
        hub.db.execute("SELECT ended_at FROM alarms WHERE kind='zone1_speed'").fetchone()[0] == DAWN + 30_000
    )
    assert hub.db.execute("SELECT ended_at FROM alarms WHERE kind='zone2_speed'").fetchone()[0] is None
    assert 1 not in hub.watch.stint
    assert not any(vid == 1 for vid, _ in hub.watch.since)
    assert not any(vid == 1 for vid, _ in hub.watch.turned)


def test_zone_metadata_edit_preserves_cross_midnight_visit(hub):
    zid = zone(hub)
    for second in (-60, -40, 20, 40):
        feed(hub, second)
    before = visits(hub)
    assert before[0]["entered_at"] == DAWN - 60_000
    # 新旧版本写入的 JSON 空格可能不同，不代表修改了边界。
    edit_zone(hub, zid, 50, name="南仓改名", level="严重", on_enter=1, on_leave=1, points="[[120.2,30.2]]")
    assert visits(hub) == before


def test_disabling_zone_preserves_completed_visits_and_closes_open_one(hub):
    zid = zone(hub)
    for second in (-60, -40):
        feed(hub, second)
    for second in (10, 20):
        feed(hub, second, lat=YARD[0] + 0.01)
    for second in (30, 40):
        feed(hub, second)
    before = visits(hub)
    assert len(before) == 2
    edit_zone(hub, zid, 50, enabled=0)
    after = visits(hub)
    assert after[0] == before[0]
    assert after[1] == before[1] | {"left_at": DAWN + 50_000}
    edit_zone(hub, zid, 60, enabled=1)
    assert visits(hub) == after


def test_zone_geometry_rebuild_preserves_cross_midnight_arrival(hub):
    zid = zone(hub)
    for second in (-60, -40, 20, 40):
        feed(hub, second)
    edit_zone(hub, zid, 50, radius=250)
    rows = visits(hub)
    assert len(rows) == 1
    assert rows[0]["entered_at"] == DAWN - 60_000
    assert rows[0]["left_at"] is None
    for second in (60, 70):
        feed(hub, second, lat=YARD[0] + 0.01)
    assert visits(hub)[0]["left_at"] == DAWN + 60_000


def test_zone_scope_change_keeps_history_of_excluded_fleet(hub):
    zid = zone(hub)
    for second in (-60, -40, 20, 40):
        feed(hub, second)
    before = visits(hub)
    edit_zone(hub, zid, 50, fleets='["客运"]')
    assert visits(hub) == [before[0] | {"left_at": DAWN + 50_000}]


def test_geometry_moved_away_keeps_pre_midnight_history(hub):
    zid = zone(hub)
    for second in (-60, -40, 20, 40):
        feed(hub, second)
    edit_zone(hub, zid, 50, points=json.dumps([[121.0, 31.0]]))
    rows = visits(hub)
    assert len(rows) == 1
    assert rows[0]["entered_at"] == DAWN - 60_000
    assert rows[0]["left_at"] == DAWN


def test_vehicle_and_zone_edit_routes_preserve_and_close_history():
    async def check():
        clock = [DAWN + 60_000]
        app = create_app(":memory:", 0)
        with (
            patch.object(Gateway, "start", new=AsyncMock(return_value=0)),
            patch("viot.app.now_ms", side_effect=lambda: clock[0]),
            patch("viot.manage.now_ms", side_effect=lambda: clock[0]),
        ):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as web,
            ):
                auth, hub = app.state.auth, app.state.hub
                uid = auth.add("boss", "管理员", "unused", "admin", None)
                web.cookies.set(COOKIE, auth.open(uid, clock[0]))
                car = {"plate": "浙A·I0001", "phone": "12605710001", "fleet": "城配", "driver": "丁一"}
                assert (await web.post("/api/vehicles", json=car)).status_code == 201
                rule(hub, "energy", fleets='["城配"]', percent=15)
                body = {
                    "name": "南仓",
                    "shape": "circle",
                    "points": [[YARD[1], YARD[0]]],
                    "radius": 200,
                    "fleets": ["城配"],
                }
                assert (await web.post("/api/zones", json=body)).status_code == 201
                for second in (-60, -40, 20, 40):
                    feed(hub, second, soc=5)
                original = visits(hub)
                body["name"] = "南仓改名"
                assert (await web.put("/api/zones/1", json=body)).status_code == 200
                assert visits(hub) == original
                clock[0] = DAWN + 70_000
                assert (await web.put("/api/zones/1", json=body | {"enabled": False})).status_code == 200
                closed = visits(hub)
                assert closed == [original[0] | {"left_at": clock[0]}]
                clock[0] = DAWN + 80_000
                assert (await web.put("/api/zones/1", json=body)).status_code == 200
                assert visits(hub) == closed
                for second in (90, 100):
                    feed(hub, second, soc=5)
                clock[0] = DAWN + 110_000
                assert (await web.put("/api/vehicles/1", json=car | {"fleet": "客运"})).status_code == 200
                rows = visits(hub)
                assert rows[0] == closed[0]
                assert rows[1]["entered_at"] == DAWN + 90_000
                assert rows[1]["left_at"] == clock[0]
                assert (
                    hub.db.execute("SELECT ended_at FROM alarms WHERE kind='energy'").fetchone()[0]
                    == clock[0]
                )

    asyncio.run(check())
