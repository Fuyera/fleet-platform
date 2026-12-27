"""杭州环线的仓库和限速区应有各自的站点及进出记录。"""

import json
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

from demo import run
from demo.routes import RouteFile, validate_routes
from demo.world import COLD, EAST, SHUTTLE, WEST, World
from viot import jt808 as j
from viot.db import connect
from viot.geo import metres
from viot.hub import Hub
from viot.rules import stays

DAWN = 1_798_128_000_000
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def hangzhou():
    path = ROOT / "deploy/hangzhou-loop.json"
    data = json.loads(path.read_text())
    validate_routes(data)
    world = World(20, RouteFile(path, data))
    with closing(connect(":memory:")) as db:
        hub = Hub(db, DAWN)
        for car in world.cars:
            hub.add_vehicle(car.plate, car.phone, 80, car.fleet, car.spec["model"], car.driver)
        run.ledger(db, world, DAWN)
        hub.watch.load()
        yield world, hub


def test_all_seven_hangzhou_zones_have_separate_station_circles(hangzhou):
    world, hub = hangzhou
    zones = list(hub.watch.zones.values())
    assert len(zones) == 7
    centers = [tuple(z.points[0]) for z in zones]
    assert len(set(centers)) == 7
    rounded = [tuple(round(v, 5) for v in p) for p in world.net.nodes]
    indexes = [rounded.index(p) for p in centers]
    waypoints = world.route_file.data["waypoints"]
    for i, zone in enumerate(zones):
        for k in range(i):
            for points in (world.net.nodes, waypoints):
                lon, lat = points[indexes[i]]
                other_lon, other_lat = points[indexes[k]]
                assert metres(lat, lon, other_lat, other_lon) > zone.radius + zones[k].radius


def test_independent_sites_keep_fleet_scope_and_alert_settings(hangzhou):
    world, hub = hangzhou
    zones = {zone.name: zone for zone in hub.watch.zones.values()}
    for name, fleet, radius, _ in run.PLACES:
        zone = zones[name]
        assert zone.points == [[round(v, 5) for v in world.net.nodes[world.depots[fleet]]]]
        assert zone.fleets == [fleet]
        assert (zone.radius, zone.on_enter, zone.on_leave, zone.speed) == (radius, 0, 0, None)
    warehouses = [zones["恒丰仓"], zones["永泰前置仓"]]
    assert [(z.radius, z.fleets, z.on_enter, z.on_leave, z.speed) for z in warehouses] == [
        (180, None, 1, 0, None),
        (180, None, 0, 0, None),
    ]
    speed = zones["演示限速区"]
    assert (speed.radius, speed.fleets, speed.on_enter, speed.on_leave, speed.speed) == (
        450,
        [EAST, WEST, COLD],
        0,
        0,
        60,
    )
    often = Counter(s for c in world.cars if c.fleet != SHUTTLE for s in c.stops)
    free = [n for n, _ in often.most_common() if n not in world.depots.values()]
    for zone, node in zip([*warehouses, speed], free[:3], strict=True):
        assert zone.points == [[round(v, 5) for v in world.net.nodes[node]]]


def test_cold_depot_and_two_warehouses_record_only_their_own_visits(hangzhou):
    world, hub = hangzhou
    vid = next(i for i, car in enumerate(world.cars, 1) if car.fleet == COLD)
    zones = {zone.name: zone for zone in hub.watch.zones.values()}
    away = world.net.nodes[world.depots[SHUTTLE]]

    def feed(seconds, point):
        lon, lat = point
        ts = DAWN + seconds * 1000
        location = j.Location(0, 0b10, lat, lon, 8, 0, 0, ts)
        hub.ingest(vid, j.build_location(location), ts)

    targets = ["江南冷库", "恒丰仓", "永泰前置仓"]
    for index, name in enumerate(targets):
        start = index * 100
        point = zones[name].points[0]
        for seconds, at in [(0, away), (10, away), (20, point), (30, point), (40, away), (50, away)]:
            feed(start + seconds, at)
    visits = hub.db.execute(
        "SELECT zones.name, entered_at-?, left_at-? FROM visits JOIN zones ON zones.id=visits.zone_id "
        "WHERE vehicle_id=? ORDER BY entered_at",
        (DAWN, DAWN, vid),
    ).fetchall()
    assert [tuple(row) for row in visits] == [
        ("江南冷库", 20_000, 40_000),
        ("恒丰仓", 120_000, 140_000),
        ("永泰前置仓", 220_000, 240_000),
    ]
    assert [a["title"] for a in hub.alarms(False) if a["kind"].startswith("zone")] == ["驶入恒丰仓"]
    history = hub.db.execute(
        "SELECT ts, lat, lon FROM positions WHERE vehicle_id=? ORDER BY ts",
        (vid,),
    ).fetchall()
    for index, name in enumerate(targets):
        start = DAWN + index * 100_000
        assert stays(zones[name], history) == [(start + 20_000, start + 40_000)]
