"""只用人工构造的测试路线验证接入，不作为可发布地图或正式路线素材。"""

import asyncio
import copy
import json
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from demo import run as demo
from demo.routes import FLEET_NAMES, LOCAL_GRAPH, load_routes
from demo.world import GRAPH, World
from viot.db import connect
from viot.roads import Roads


@pytest.fixture
def route_data():
    return {
        "coordinate_system": "CGCS2000",
        "coordinate_order": "lon,lat",
        "source": {
            "provider": "test-fixture",
            "description": "Test-only synthetic geometry, not provider route data",
            "license": "Test fixture only; not approved for publication",
            "reviewed_by": "test suite",
            "reviewed_at": "2026-12-26",
        },
        "nodes": [[120.12, 30.22], [120.18, 30.24]],
        "names": ["测试路线"],
        "edges": [[0, 1, 40, 0, 2, []], [1, 0, 40, 0, 2, []]],
        "stops": [0, 1],
        "depots": {fleet: 0 for fleet in FLEET_NAMES},
    }


@pytest.fixture
def routes(tmp_path, monkeypatch):
    path = tmp_path / "reviewed-routes.json"
    monkeypatch.setenv("VIOT_ROUTE_FILE", str(path))

    def load(data):
        path.write_text(json.dumps(data), encoding="utf-8")
        return load_routes(hosted=True)

    return load


def test_hosted_requires_explicit_routes_and_never_falls_back(monkeypatch):
    monkeypatch.delenv("VIOT_ROUTE_FILE", raising=False)
    with pytest.raises(SystemExit, match="VIOT_ROUTE_FILE"):
        load_routes(hosted=True)
    assert load_routes().path == LOCAL_GRAPH


def test_original_graph_cannot_be_used_as_hosted_route(monkeypatch):
    monkeypatch.setenv("VIOT_ROUTE_FILE", str(LOCAL_GRAPH))
    with pytest.raises(SystemExit, match="不能使用原"):
        load_routes(hosted=True)


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.pop("source"), "来源"),
        (lambda d: d["source"].pop("license"), "license"),
        (lambda d: d["source"].update(provider="OpenStreetMap"), "OSM"),
        (lambda d: d.update(coordinate_system="GCJ02"), "CGCS2000"),
        (lambda d: d.update(coordinate_order="lat,lon"), "lon,lat"),
        (lambda d: d["nodes"][0].__setitem__(0, float("nan")), "经纬度"),
        (lambda d: d["nodes"][0].__setitem__(0, 103.8), "经纬度"),
        (lambda d: d["edges"][0].__setitem__(2, 0), "速度"),
        (lambda d: d["edges"][0].__setitem__(3, 99), "名称索引"),
        (lambda d: d.update(stops=[0]), "停靠点"),
        (lambda d: d.update(stops=[0, 0]), "重复"),
        (lambda d: d["depots"].pop("城配一队"), "四支车队"),
        (lambda d: d["edges"].__setitem__(1, copy.deepcopy(d["edges"][0])), "双向可达"),
    ],
)
def test_invalid_routes_are_rejected_before_use(routes, route_data, change, message):
    change(route_data)
    with pytest.raises(SystemExit, match=message):
        routes(route_data)


def test_small_reviewed_route_supports_all_36_cars(routes, route_data):
    world = World(20, routes(route_data))
    assert len(world.cars) == 36
    assert world.places == [0, 1]
    for car in world.cars:
        assert len(set(car.stops)) >= 2
        car.working = True
        car.plan()
        assert car.goal != car.at and car.path
        before = car.mileage
        car.move(9)
        assert car.mileage > before
    assert Roads(world.route_file.path).name(30.22, 120.12) == "测试路线"


def test_same_stop_configuration_fails_instead_of_looping(routes, route_data):
    car = World(20, routes(route_data)).cars[0]
    car.stops = [car.at] * 6
    with pytest.raises(ValueError, match="不同停靠点"):
        car.plan()
    with pytest.raises(ValueError, match="不同停靠点"):
        car.next_stop(car.at, 0)


def test_reviewed_routes_seed_history_and_derive_simulated_geofence(
    routes, route_data, tmp_path, monkeypatch
):
    world = World(20, routes(route_data))
    target = tmp_path / "demo.db"
    monkeypatch.setattr(demo, "DB", target)
    monkeypatch.setattr(demo, "forward", lambda *args: None)
    demo.seed(world, Roads(world.route_file.path))
    with closing(connect(target, demo=True)) as db:
        assert db.execute("SELECT COUNT(*) FROM vehicles").fetchone()[0] == 36
        assert db.execute("SELECT COUNT(*) FROM trips").fetchone()[0] > 0
        names = [row[0] for row in db.execute("SELECT name FROM zones")]
        assert "演示限速区" in names
        assert "湖滨慢行区" not in names
        assert not db.execute(
            "SELECT 1 FROM trips WHERE start_road != '测试路线' OR end_road != '测试路线'"
        ).fetchone()


def test_hosted_start_checks_map_then_routes_before_database(tmp_path, monkeypatch):
    target = tmp_path / "previous.db"
    target.write_bytes(b"previous demo")
    called = []
    monkeypatch.setattr(demo, "DB", target)
    monkeypatch.setattr(demo, "EN", False)
    monkeypatch.setenv("VIOT_DEMO_HOST", "fleet.example.test")
    monkeypatch.delenv("VIOT_ROUTE_FILE", raising=False)
    monkeypatch.setitem(
        sys.modules, "viot.basemap", SimpleNamespace(hosted_basemap=lambda: called.append("map"))
    )
    with pytest.raises(SystemExit, match="VIOT_ROUTE_FILE"):
        asyncio.run(demo.serve(None, None))
    assert called == ["map"]
    assert target.read_bytes() == b"previous demo"


@pytest.mark.parametrize("english,host", [(True, "fleet.example.test"), (False, "")])
def test_english_or_local_mode_preserves_its_graph(english, host, monkeypatch):
    seen = []
    monkeypatch.setattr(demo, "EN", english)
    monkeypatch.setenv("VIOT_DEMO_HOST", host)
    monkeypatch.setenv("VIOT_ROUTE_FILE", "/does/not/exist")

    def stop_at_roads(path):
        seen.append(path)
        raise RuntimeError("graph selected")

    monkeypatch.setattr(demo, "Roads", stop_at_roads)
    with pytest.raises(RuntimeError, match="graph selected"):
        asyncio.run(demo.serve(None, None))
    assert seen == [GRAPH]


def test_demo_clock_requires_all_stations_and_linear_progress():
    from pathlib import Path

    from demo.routes import validate_routes

    data = json.loads((Path(__file__).parents[1] / "deploy/hangzhou-loop.json").read_text())
    validate_routes(data)
    for field in ("display", "waypoints", "edges", "mid"):
        bad = copy.deepcopy(data)
        if field == "display":
            bad[field] = "unknown"
        elif field == "mid":
            bad["edges"][0][-1][0] = [120.16, 30.31]
        elif field == "edges":
            bad[field].reverse()
        else:
            bad[field].pop()
        with pytest.raises(ValueError):
            validate_routes(bad)
