"""Existing sites use only their explicitly mounted city files."""

import asyncio
import json

import httpx
import pytest

from demo import run
from viot import app as app_module
from viot.site_map import LAYERS, load_site_data


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "site"
    city = root / "city"
    city.mkdir(parents=True)
    (root / "graph.json").write_text('{"private": "graph"}')
    for name in LAYERS:
        (city / f"{name}.json").write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    (city / "private.json").write_text('{"private": "file"}')
    monkeypatch.setenv("VIOT_SITE_DATA", str(root))
    return root


@pytest.mark.parametrize("english,host", [(False, "fleet.dexuai.com"), (True, "fleet.fuyera.com")])
def test_site_files_and_locale_are_explicit(site, monkeypatch, english, host):
    monkeypatch.setattr(app_module, "EN", english)
    monkeypatch.delenv("VIOT_TDT_BROWSER_KEY", raising=False)
    data = load_site_data(host, english=english, demo=True)
    assert data.graph == site / "graph.json"
    app = app_module.create_app(":memory:", demo=True, demo_host=host)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=f"https://{host}"
        ) as client:
            config = await client.get("/api/basemap")
            assert config.json() == {"provider": "site"}
            assert config.headers["cache-control"] == "no-store"
            home = await client.get("/")
            assert f'lang="{"en" if english else "zh-CN"}"' in home.text
            prefix, opposite = ("sg-", "") if english else ("", "sg-")
            for name in LAYERS:
                result = await client.get(f"/city/{prefix}{name}.json")
                assert result.status_code == 200
                assert result.json() == {"type": "FeatureCollection", "features": []}
                assert (await client.get(f"/city/{opposite}{name}.json")).status_code == 404
            for path in (
                "/city/private.json",
                "/city/../graph.json",
                "/city/%2e%2e/graph.json",
                "/graph.json",
                "/demo/graph.json",
                "/site/graph.json",
                "/city/roads.json/extra",
            ):
                assert (await client.get(path)).status_code == 404, path
            for path in ("/style.css", "/js/main.js", "/vendor/maplibre-gl.css"):
                assert (await client.get(path)).status_code == 200
            assert (await client.get("https://other.example.com/api/basemap")).status_code == 400

    asyncio.run(check())


@pytest.mark.parametrize(
    "host,english,demo",
    [
        (None, False, True),
        ("fleet.example.com", False, True),
        ("fleet-en.dexuai.com", True, True),
        ("fleet.fuyera.com", False, True),
        ("fleet.dexuai.com", True, True),
        ("fleet.dexuai.com", False, False),
    ],
)
def test_site_data_rejects_wrong_host_or_language(site, host, english, demo):
    with pytest.raises(ValueError, match="hostname and matching language"):
        load_site_data(host, english=english, demo=demo)


def test_site_data_is_not_implicitly_enabled(monkeypatch):
    monkeypatch.delenv("VIOT_SITE_DATA", raising=False)
    assert load_site_data("fleet.dexuai.com", english=False, demo=True) is None
    assert load_site_data("fleet.fuyera.com", english=True, demo=True) is None


@pytest.mark.parametrize("filename", ["graph.json", *(f"city/{name}.json" for name in LAYERS)])
def test_missing_site_file_fails_before_rebuilding_database(site, monkeypatch, filename):
    (site / filename).unlink()
    previous = site.parent / "demo.db"
    previous.write_bytes(b"previous demo database")
    monkeypatch.setattr(run, "DB", previous)
    monkeypatch.setattr(run, "EN", False)
    monkeypatch.setenv("VIOT_DEMO_HOST", "fleet.dexuai.com")
    with pytest.raises(ValueError, match="missing a regular data file"):
        asyncio.run(run.serve(None, None))
    assert previous.read_bytes() == b"previous demo database"


@pytest.mark.parametrize("setting", ["", "relative", "/missing-site-data"])
def test_site_directory_must_be_present_and_absolute(monkeypatch, setting):
    monkeypatch.setenv("VIOT_SITE_DATA", setting)
    with pytest.raises(ValueError, match="absolute directory"):
        load_site_data("fleet.dexuai.com", english=False, demo=True)


@pytest.mark.parametrize("kind", ["empty", "symlink", "directory"])
def test_site_file_must_be_regular_and_readable(site, kind):
    path = site / "city/roads.json"
    path.unlink()
    if kind == "empty":
        path.touch()
    elif kind == "symlink":
        path.symlink_to(site / "city/water.json")
    else:
        path.mkdir()
    with pytest.raises(ValueError, match="missing a regular data file"):
        load_site_data("fleet.dexuai.com", english=False, demo=True)


@pytest.mark.parametrize("english,host", [(False, "fleet.dexuai.com"), (True, "fleet.fuyera.com")])
def test_existing_site_uses_its_mounted_graph(site, monkeypatch, english, host):
    seen = []
    monkeypatch.setattr(run, "EN", english)
    monkeypatch.setenv("VIOT_DEMO_HOST", host)
    monkeypatch.setenv("VIOT_ROUTE_FILE", "/not-the-existing-site-route.json")

    def stop_at_roads(path):
        seen.append(path)
        raise RuntimeError("graph selected")

    monkeypatch.setattr(run, "Roads", stop_at_roads)
    with pytest.raises(RuntimeError, match="graph selected"):
        asyncio.run(run.serve(None, None))
    assert seen == [site / "graph.json"]
