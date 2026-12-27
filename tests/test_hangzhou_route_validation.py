"""拒绝不能为杭州演示提供独立围栏的环线配置。"""

import copy
import json
from pathlib import Path

import pytest

from demo.routes import load_routes, validate_routes

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def loop():
    return json.loads((ROOT / "deploy/hangzhou-loop.json").read_text())


def test_released_loop_has_enough_independent_geofence_stations(loop):
    validate_routes(loop)


@pytest.mark.parametrize("stops", [[0, 1], [0, 2, 4, 6], list(range(7))])
def test_loop_must_offer_every_station_as_a_stop(loop, stops):
    loop["stops"] = stops
    with pytest.raises(ValueError, match="全部 8 个站点"):
        validate_routes(loop)


def test_four_fleets_cannot_share_a_depot(loop):
    loop["depots"]["冷链运输"] = loop["depots"]["城配一队"]
    with pytest.raises(ValueError, match="车场不得重合"):
        validate_routes(loop)


@pytest.mark.parametrize("field", ["nodes", "waypoints"])
def test_distinct_coordinates_cannot_create_overlapping_station_zones(loop, field):
    x, y = loop[field][0]
    loop[field][1] = [x + 0.001, y]
    if field == "nodes":
        for edge in loop["edges"]:
            edge[-1] = []
    with pytest.raises(ValueError, match="围栏间距"):
        validate_routes(loop)


def test_invalid_loop_is_rejected_by_the_deployment_loader(loop, tmp_path, monkeypatch):
    path = tmp_path / "timed-loop.json"
    path.write_text(json.dumps(loop))
    monkeypatch.setenv("VIOT_ROUTE_FILE", str(path))
    assert load_routes(hosted=True).data == loop
    bad = copy.deepcopy(loop)
    bad["depots"]["冷链运输"] = bad["depots"]["城配一队"]
    path.write_text(json.dumps(bad))
    with pytest.raises(SystemExit, match="车场不得重合.*未重建演示库"):
        load_routes(hosted=True)
