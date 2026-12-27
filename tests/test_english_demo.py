"""Exercise the English process in isolation so Chinese fixtures keep their locale."""

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def test_english_demo(tmp_path):
    subprocess.run(
        [sys.executable, __file__],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "VIOT_LANG": "en",
            "VIOT_DEMO_DB": str(tmp_path / "demo-en.db"),
        },
        check=True,
        timeout=90,
    )


async def check_english():
    from demo import run
    from viot.app import create_app
    from viot.stats import day_name, midnight

    def english(text):
        assert not re.search(r"[\u3400-\u9fff，：；。]", text)

    world, roads = run.World(20), run.Roads(run.GRAPH)
    assert run.GRAPH.name == "graph-sg.json"
    for layer in ("roads", "places", "buildings", "water", "green"):
        assert (ROOT / "web" / "city" / f"sg-{layer}.json").is_file()
    run.seed(world, roads)
    app = create_app(run.DB, tcp_port=0, road=roads.name, demo=True)
    yesterday = day_name(midnight(run.now_ms(), 1))
    span = f"start={yesterday}&end={yesterday}"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as web,
    ):
        home = (await web.get("/")).text
        english(home)
        assert 'lang="en"' in home and "Fleet Operations" in home
        assert (await web.get("/api/session")).json()["brand"] == "Fleet Operations"
        login = await web.post("/api/demo/enter", json={"role": "admin"})
        assert "viot_login_en" in login.cookies
        for api in (
            "overview",
            "zones",
            "rules",
            "ledger",
            "safety",
            "users",
            "keys",
            "audit",
            "settings",
            "vehicles/1/diagnosis",
            "vehicles.csv",
            f"events.csv?{span}",
            f"trips.csv?{span}",
            f"trips.csv?kind=cars&{span}",
        ):
            response = await web.get("/api/" + api)
            assert response.status_code == 200, api
            english(response.text)
            if ".csv" in api:
                assert len(response.text.splitlines()) > 1
        zones = (await web.get("/api/zones")).json()
        assert len(zones) == 7 and all(103.72 < z["points"][0][0] < 103.97 for z in zones)
        events = (await web.get("/api/events?" + span)).json()["items"]
        assert events and all(a["level"] in {"Warning", "Critical"} for a in events)
        assert any(a["road"] for a in events)
        filtered = await web.get("/api/events?" + span + "&q=" + events[0]["plate"].lower())
        assert filtered.json()["items"][0]["id"] == events[0]["id"]
        await web.post("/api/logout")
        for role, count in (("dispatcher", 20), ("viewer", 36)):
            user = await web.post("/api/demo/enter", json={"role": role})
            assert user.json()["role"] == role
            assert len((await web.get("/api/overview")).json()["vehicles"]) == count
            assert (await web.get("/api/users")).status_code == 403
            await web.post("/api/logout")


if __name__ == "__main__":
    asyncio.run(check_english())
