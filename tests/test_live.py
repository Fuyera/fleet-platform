"""走真实 TCP 和 HTTP，从连接、注册一直到页面接口。"""

import asyncio
import threading
import time

import httpx
import pytest

from viot import jt808 as j
from viot import stats
from viot.app import create_app
from viot.auth import User
from viot.hub import Settings

PHONE = "12605718001"


class Terminal:
    def __init__(self, port, v2019=True):
        self.port, self.v2019, self.serial, self.framer, self.ready = port, v2019, 0, j.Framer(), []

    async def open(self):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", self.port)
        return self

    async def send(self, mid, body=b"", phone=PHONE):
        first = self.serial
        for p in j.split(j.Message(mid, phone, first, body, self.v2019)):
            self.w.write(j.encode(p))
            self.serial = p.serial + 1
        await self.w.drain()
        return first

    async def recv(self):
        while not self.ready:
            chunk = await asyncio.wait_for(self.r.read(4096), 3)
            if not chunk:
                return None
            self.ready += [j.decode(f) for f in self.framer.feed(chunk)]
        return self.ready.pop(0)

    async def ask(self, mid, body=b""):
        await self.send(mid, body)
        return j.parse_ack((await self.recv()).body)[2]

    async def login(self, plate="测A1"):
        await self.send(j.T_REGISTER, j.build_register(plate, self.v2019))
        reply = await self.recv()
        assert reply.id == j.P_REGISTER_ACK and reply.body[2] == 0
        self.token = reply.body[3:].decode()
        assert await self.ask(j.T_AUTH, j.build_auth(self.token, self.v2019)) == 0
        return self


def here(ago=0, **kw):
    ts = (int(time.time()) - ago) * 1000
    return j.build_location(j.Location(0, 0b11, 27.8, 114.9, 60, 50, 90, ts, **kw))


def find(routes, path):
    """接口分组后套了一层，逐层找到处理函数。"""
    for r in routes:
        if getattr(r, "path", None) == path:
            return r.endpoint
        inner = getattr(r, "original_router", None) or getattr(r, "router", None)
        if inner and (hit := find(inner.routes, path)):
            return hit
    return None


def live(test, tmp_path, settings=None):
    async def go():
        app = create_app(tmp_path / "t.db", 0, settings)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1") as web,
        ):
            assert (await web.get("/api/overview")).status_code == 401
            r = await web.post("/api/setup", json={"name": "boss", "password": "only-for-tests"})
            assert r.status_code == 200
            r = await web.post("/api/vehicles", json={"plate": "测A1", "phone": PHONE})
            assert r.status_code == 201
            await test(app.state.tcp_port, web, app)

    asyncio.run(go())


@pytest.mark.parametrize("v2019", [False, True])
def test_register_report_and_backfill(tmp_path, v2019):
    async def run(port, web, app):
        t = await Terminal(port, v2019).open()
        assert await t.ask(j.T_LOCATION, here()) == 1  # 没鉴权不收
        await t.login()
        assert await t.ask(j.T_LOCATION, here()) == 0
        old = [here(100 + i, mileage=1.0) for i in range(60)]  # 超过一包，走分包
        await t.send(j.T_BATCH, j.build_batch(old, True))
        codes = [
            j.parse_ack((await t.recv()).body)[2]
            for _ in j.split(j.Message(0, PHONE, 0, j.build_batch(old, True)))
        ]
        assert len(codes) > 1 and set(codes) == {0}
        assert await t.ask(0x0F01) == 3
        assert await t.ask(j.T_LOCATION, b"\0" * 5) == 2
        car = (await web.get("/api/overview")).json()["vehicles"][0]
        assert car["status"] == "online"
        points = (await web.get("/api/vehicles/1/track", params={"start": 0, "end": 9**15})).json()["points"]
        assert len(points) == 61 and sum(p["late"] for p in points) == 60

    live(run, tmp_path)


def test_unknown_terminal_rejected_and_listed(tmp_path):
    async def run(port, web, app):
        t = await Terminal(port).open()
        await t.send(j.T_REGISTER, j.build_register("测X9", True), "13999999999")
        assert (await t.recv()).body[2] == 4
        data = (await web.get("/api/overview")).json()
        assert len(data["vehicles"]) == 1 and data["rejects"][0]["phone"] == "13999999999"
        await t.send(j.T_AUTH, j.build_auth("x", True), PHONE)
        assert (await t.recv()).body[4] == 1
        assert await t.recv() is None  # 鉴权失败断开

    live(run, tmp_path)


def test_commands_ack_locate_and_disconnected(tmp_path):
    async def run(port, web, app):
        url = "/api/vehicles/1/commands"
        assert (await web.post(url, json={"kind": "locate"})).status_code == 409
        t = await (await Terminal(port).open()).login()
        assert (await web.post(url, json={"kind": "text", "text": "前方施工"})).status_code == 202
        down = await t.recv()
        assert down.id == j.P_TEXT and down.body[2:].decode("gbk") == "前方施工"
        await t.send(j.T_ACK, j.build_ack(down.serial, down.id, 0))
        await web.post(url, json={"kind": "locate"})
        down = await t.recv()
        await t.send(j.T_ACK, j.build_ack(down.serial, down.id, 0))
        assert await t.ask(j.T_HEARTBEAT) == 0
        states = [c["status"] for c in (await web.get(url)).json()]
        assert states == ["sent", "done"]  # 只收到通用应答，位置还没回来
        assert await t.ask(j.T_LOCATION_REPLY, down.serial.to_bytes(2, "big") + here()) == 0
        assert (await web.get(url)).json()[0]["status"] == "done"
        assert (await web.post(url, json={"kind": "text", "text": "😀"})).status_code == 422

    live(run, tmp_path)


def test_new_connection_replaces_old(tmp_path):
    async def run(port, web, app):
        a = await (await Terminal(port).open()).login()
        b = await Terminal(port).open()
        assert await b.ask(j.T_AUTH, j.build_auth(a.token, True)) == 0
        assert await a.recv() is None
        await asyncio.sleep(0.05)
        assert 1 in app.state.gate.sessions  # 旧连接收尾不能删掉新会话
        assert await b.ask(j.T_HEARTBEAT) == 0

    live(run, tmp_path)


def test_phone_cannot_change_within_connection(tmp_path):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        await t.send(j.T_LOCATION, here(), "12605718002")
        assert await t.recv() is None

    live(run, tmp_path)


def test_failed_store_is_not_acknowledged(tmp_path):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        real, app.state.hub.ingest = app.state.hub.ingest, lambda *a: 1 / 0
        body = here()
        assert await t.ask(j.T_LOCATION, body) == 1
        app.state.hub.ingest = real
        assert await t.ask(j.T_LOCATION, body) == 0

    live(run, tmp_path)


def test_offline_alarm_after_disconnect(tmp_path):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        t.w.close()
        await asyncio.sleep(2.2)
        alarms = (await web.get("/api/alarms")).json()
        assert [a["kind"] for a in alarms] == ["offline"]
        r = await web.post(f"/api/alarms/{alarms[0]['id']}/handle", json={"result": "忽略"})
        assert r.status_code == 200 and (await web.get("/api/alarms")).json() == []

    live(run, tmp_path, Settings(quiet_ms=1000))


def test_foreign_origin_and_host_blocked(tmp_path):
    async def run(port, web, app):
        body = {"plate": "测A2", "phone": "12605718002"}
        assert (
            await web.post("/api/vehicles", json=body, headers={"Origin": "http://evil.example"})
        ).status_code == 403
        assert (await web.get("/api/overview", headers={"Host": "evil.example"})).status_code == 400
        assert (
            await web.post("/api/vehicles", json=body, headers={"Origin": "http://127.0.0.1"})
        ).status_code == 201

    live(run, tmp_path)


def test_today_and_safety_statistics(tmp_path):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        event = [j.Event("dsm", 1, 2, 0)]
        for i, km in ((3, 100.0), (2, 100.5), (1, 101.2)):
            assert await t.ask(j.T_LOCATION, here(i, mileage=km, events=event if i == 1 else [])) == 0
        today = (await web.get("/api/today")).json()
        assert today["cars"]["1"]["km"] == 1.2 and len(today["marks"]) == 1 and today["slots"][-1] <= 1
        safety = (await web.get("/api/safety")).json()
        assert safety["kinds"] == {"疲劳驾驶": [0] * 6 + [1]} and safety["drivers"][0]["serious"] == 1
        aid = (await web.get("/api/alarms", params={"vehicle_id": 1})).json()[0]["id"]
        assert (await web.get("/api/alarms", params={"vehicle_id": 2})).json() == []
        await web.post(f"/api/alarms/{aid}/handle", json={"result": "误报"})
        safety = (await web.get("/api/safety")).json()
        assert safety["kinds"] == {} and safety["false"] == 1 and safety["drivers"][0]["score"] == 100
        assert (await web.post("/api/demo", json={"scene": "fatigue"})).status_code == 404  # 非演示模式不开放

    live(run, tmp_path)


def test_demo_fleet_connects_over_tcp_and_backfills(tmp_path, monkeypatch):
    """演示车队走真实接入链路：生成历史、注册、上报、断网补传。"""
    from demo import run as demo
    from demo.world import World

    monkeypatch.setattr(demo, "DB", tmp_path / "demo.db")
    world = World(20)
    demo.seed(world, demo.Roads(demo.ROOT / "demo" / "graph.json"))

    async def go():
        app = create_app(demo.DB, 0, None, lambda lat, lon: "路", demo=True)
        async with app.router.lifespan_context(app):
            fleet = asyncio.create_task(demo.drive(app, world, demo.Roads(demo.ROOT / "demo" / "graph.json")))
            await asyncio.sleep(4)
            assert len(app.state.gate.sessions) == 36
            assert all(v["status"] == "online" for v in app.state.hub.vehicles(demo.now_ms()))
            before = app.state.hub.db.execute("SELECT COUNT(*) FROM positions WHERE late=1").fetchone()[0]
            app.state.director.terminals[0].dark_until = time.time() + 5
            await asyncio.sleep(10)
            after = app.state.hub.db.execute("SELECT COUNT(*) FROM positions WHERE late=1").fetchone()[0]
            assert before == 0 and after >= 2
            assert not fleet.done()
            fleet.cancel()

    asyncio.run(go())


def test_vehicle_fields_and_track_order(tmp_path):
    async def run(port, web, app):
        body = {"phone": "12605718002", "plate": "  "}
        assert (await web.post("/api/vehicles", json=body)).status_code == 422
        body["plate"] = " 测A2 "
        assert (await web.post("/api/vehicles", json=body | {"phone": "１２３４５６"})).status_code == 422
        assert (await web.post("/api/vehicles", json=body)).status_code == 201
        assert app.state.hub.vehicle(2)["plate"] == "测A2"
        assert (await web.get("/api/vehicles/1/track?start=10&end=9")).status_code == 422

    live(run, tmp_path)


def test_sse_coalesces_vehicle_snapshots_and_announces_backfill(tmp_path):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        endpoint = find(app.routes, "/api/stream")
        stream = (await endpoint(User(None, "t", "t", "viewer", None))).body_iterator
        try:
            assert await anext(stream) == ": ok\n\n"
            assert await t.ask(j.T_LOCATION, here(1)) == j.OK
            assert await t.ask(j.T_BATCH, j.build_batch([here(5), here(4)], True)) == j.OK
            car = await asyncio.wait_for(anext(stream), 1)
            assert car.startswith("event: vehicle") and '"speed": 50.0' in car
            assert (await asyncio.wait_for(anext(stream), 1)).startswith("event: track")
        finally:
            await stream.aclose()
        assert not app.state.hub.listeners

    live(run, tmp_path)


def test_report_does_not_block_tcp_or_mix_snapshots(tmp_path, monkeypatch):
    async def run(port, web, app):
        t = await (await Terminal(port).open()).login()
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()

        def slow_report(db, now, scope):
            def count():
                return db.execute("SELECT COUNT(*) FROM positions").fetchone()[0]

            before = count()
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3), "统计占用了接入线程"
            return [before, count()]

        monkeypatch.setattr(stats, "today", slow_report)
        report = asyncio.create_task(web.get("/api/today"))
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert await asyncio.wait_for(t.ask(j.T_LOCATION, here()), 1) == j.OK
        finally:
            release.set()
        assert (await report).json() == [0, 0]
        assert app.state.hub.db.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 1

    live(run, tmp_path)
