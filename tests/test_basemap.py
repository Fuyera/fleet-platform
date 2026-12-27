"""公开演示的地图配置、旧静态资源隔离和打包边界。"""

import asyncio
import tarfile
from unittest.mock import patch

import httpx
import pytest

from deploy import build
from viot.app import create_app
from viot.basemap import hosted_basemap

HOST = "fleet.example.com"


def get(app, url, host=HOST):
    async def request():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=f"https://{host}"
        ) as client:
            return await client.get(url)

    return asyncio.run(request())


def test_hosted_map_requires_both_public_settings(monkeypatch):
    monkeypatch.delenv("VIOT_TDT_BROWSER_KEY", raising=False)
    monkeypatch.delenv("VIOT_TDT_REVIEW_NO", raising=False)
    client = create_app(":memory:", demo=True, demo_host=HOST)
    assert get(client, "/api/basemap").status_code == 503
    monkeypatch.setenv("VIOT_TDT_BROWSER_KEY", "a" * 32)
    with pytest.raises(ValueError, match="REVIEW_NO"):
        hosted_basemap()
    monkeypatch.setenv("VIOT_TDT_REVIEW_NO", "GS(2000)0000号")
    monkeypatch.setenv("VIOT_ROUTE_FILE", "/private/route.json")
    r = get(client, "/api/basemap")
    assert r.headers["cache-control"] == "no-store"
    assert r.json() == {"provider": "tianditu", "key": "a" * 32, "review": "GS(2000)0000号"}
    monkeypatch.setenv("VIOT_TDT_BROWSER_KEY", "x" * 20 + "&token=value")
    assert get(client, "/api/basemap").status_code == 503
    assert "token" not in get(client, "/api/basemap").text


def test_hosted_app_excludes_local_geodata_even_from_source():
    public = create_app(":memory:", demo=True, demo_host=HOST)
    for url in ("/", "/index.html", "/style.css", "/js/basemap.js", "/js/map.js", "/vendor/maplibre-gl.css"):
        assert get(public, url).status_code == 200
    for url in ("/city/roads.json", "/city/places.json", "/js/%2e%2e/city/roads.json", "/demo/graph.json"):
        assert get(public, url).status_code == 404
    local = create_app(":memory:", demo=True)
    assert get(local, "/api/basemap", "localhost").json() == {"provider": "local"}
    assert get(local, "/city/roads.json", "localhost").status_code == 200


def test_release_omits_offline_data(tmp_path, monkeypatch):
    # 不执行 uv、不覆盖本机已有的部署包。
    for pattern in build.RUNTIME + build.HOSTED:
        for original in build.ROOT.glob(pattern):
            dest = tmp_path / original.relative_to(build.ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.touch()
    for path in ("demo/graph.json", "web/city/roads.json", "deploy/.env"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    monkeypatch.setattr(build, "ROOT", tmp_path)
    with patch.object(build.subprocess, "check_output", return_value=b""):
        build.build()
    with tarfile.open(tmp_path / "dist/vehicle-iot-demo.tar.gz") as archive:
        paths = set(archive.getnames())
    assert {"demo/routes.py", "viot/basemap.py", "web/js/basemap.js"} <= paths
    assert not any(p.startswith("web/city/") or p.endswith(("graph.json", ".env")) for p in paths)


def test_drive_loop_is_only_attached_to_public_tianditu(monkeypatch):
    monkeypatch.setenv("VIOT_TDT_BROWSER_KEY", "a" * 32)
    monkeypatch.setenv("VIOT_TDT_REVIEW_NO", "GS(2000)0000号")
    client = create_app(":memory:", demo=True, demo_host=HOST)
    client.state.drive_loop = {"nodes": [[120.1, 30.2]], "waypoints": [[120.2, 30.3]]}
    assert get(client, "/api/basemap").json()["loop"] == client.state.drive_loop
    local = create_app(":memory:", demo=True)
    local.state.drive_loop = client.state.drive_loop
    assert "loop" not in get(local, "/api/basemap", "localhost").json()
