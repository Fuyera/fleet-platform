"""登录、权限和管理接口，全部走 HTTP。"""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx

from viot import jt808 as j
from viot import push
from viot.app import create_app
from viot.gateway import now_ms
from viot.stats import day_name

PASS = "only-for-tests"


def browser(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://127.0.0.1")


def platform(test, tmp_path):
    """两个车队各一辆车，三种账号都登录好。"""

    async def go():
        app = create_app(tmp_path / "t.db", 0)
        async with (
            app.router.lifespan_context(app),
            browser(app) as boss,
            browser(app) as north,
            browser(app) as guest,
        ):
            assert (await boss.post("/api/setup", json={"name": "boss", "password": PASS})).status_code == 200
            for plate, phone, fleet, driver in [
                ("浙A·I0101", "12605710101", "北队", "丁北"),
                ("浙A·I0202", "12605710202", "南队", "丁南"),
            ]:
                body = {"plate": plate, "phone": phone, "fleet": fleet, "driver": driver}
                assert (await boss.post("/api/vehicles", json=body)).status_code == 201
            for name, role, fleets, web in [
                ("north", "dispatcher", ["北队"], north),
                ("guest", "viewer", None, guest),
            ]:
                body = {"name": name, "display": name, "role": role, "fleets": fleets, "password": PASS}
                assert (await boss.post("/api/users", json=body)).status_code == 201
                assert (
                    await web.post("/api/login", json={"name": name, "password": PASS})
                ).status_code == 200
            await test(app, boss, north, guest)

    asyncio.run(go())


def report(app, vid, speed=50.0, ago=0, **kw):
    now = now_ms()
    loc = j.Location(0, 0b11, 30.2, 120.2, 8, speed, 0, now - ago * 1000, **kw)
    app.state.hub.seen(vid, now)
    app.state.hub.ingest(vid, j.build_location(loc), now)


def test_every_endpoint_needs_login(tmp_path):
    async def run(app, boss, north, guest):
        async with browser(app) as stranger:
            for path in ["overview", "today", "safety", "alarms", "events", "events.csv", "trips", "trips.csv", "zones", "ledger",
                         "rules", "users", "keys", "hooks", "audit", "settings", "vehicles.csv", "stream", "vehicles/1/track?start=0&end=1",
                         "vehicles/1", "route?vehicle_id=1&start=0&end=1"]:  # fmt: skip
                assert (await stranger.get(f"/api/{path}")).status_code == 401, path
            assert (await stranger.post("/api/demo/enter", json={"role": "admin"})).status_code == 404
            assert (
                await stranger.post("/api/setup", json={"name": "evil", "password": PASS})
            ).status_code == 409

    platform(run, tmp_path)


def test_demo_enter_is_bound_to_enabled_seed_account(tmp_path):
    from demo import run as demo

    async def go():
        app = create_app(tmp_path / "show.db", 0, demo=True)
        async with app.router.lifespan_context(app), browser(app) as boss, browser(app) as visitor:
            with app.state.hub.db as db:
                demo.ledger(db, demo.World(20), now_ms())
            assert (await visitor.get("/api/session")).json()["demo_guest"] is None
            url = "/api/demo/enter"
            assert (await boss.post(url, json={"role": "admin"})).json()["name"] == "root"
            role = {"role": "dispatcher"}
            original = (await visitor.post(url, json=role)).json()
            assert original["name"] == "shenlan" and original["fleets"] == ["城配一队", "城配二队"]
            account = f"/api/users/{original['id']}"
            for change in ({"active": False}, {"active": True, "role": "viewer"}):
                assert (await boss.put(account, json=original | change)).status_code == 200
                # 另有一名不限车队的调度员，不能自动切到该账号。
                denied = await visitor.post(url, json=role)
                assert denied.status_code == 403 and "演示账号" in denied.json()["detail"]
                assert (await visitor.get("/api/session")).json()["user"] is None
            assert (await boss.put(account, json=original)).status_code == 200
            assert (await visitor.post(url, json=role)).json() == original

    asyncio.run(go())


def test_ledger_driver_plates_follow_vehicle_scope(tmp_path):
    async def run(app, boss, north, guest):
        car = (await north.get("/api/ledger")).json()["cars"][0]
        assert (await boss.put("/api/vehicles/1", json=car | {"fleet": "南队"})).status_code == 200
        ledger = (await north.get("/api/ledger")).json()
        assert ledger["cars"] == [] and ledger["drivers"][0]["plates"] == []
        drivers = (await boss.get("/api/ledger")).json()["drivers"]
        assert next(d for d in drivers if d["name"] == "丁北")["plates"] == [car["plate"]]

    platform(run, tmp_path)


def test_inactive_vehicle_allows_scoped_history_but_no_commands(tmp_path):
    async def run(app, boss, north, guest):
        report(app, 1, events=[j.Event("dsm", 2, 2, 0)])
        car = (await north.get("/api/ledger")).json()["cars"][0]
        assert (await boss.put("/api/vehicles/1", json=car | {"active": False})).status_code == 200
        assert (await north.get("/api/overview")).json()["vehicles"] == []
        assert (await north.get("/api/vehicles/2")).status_code == 404
        detail = (await north.get("/api/vehicles/1")).json()
        assert detail["plate"] == car["plate"] and detail["active"] is False
        assert (await north.get("/api/vehicles/1/track?start=0&end=9000000000000")).json()["points"]
        alarm = (await north.get("/api/alarms")).json()[0]
        handle = f"/api/alarms/{alarm['id']}/handle"
        assert (await guest.post(handle, json={"result": "属实"})).status_code == 403
        assert (await north.post(handle, json={"result": "属实"})).status_code == 200
        r = await north.post("/api/vehicles/1/commands", json={"kind": "locate"})
        assert r.status_code == 409 and "停用" in r.json()["detail"]
        r = await north.post("/api/broadcast", json={"ids": [1], "text": "测试"})
        assert r.json() == {"sent": 0, "skipped": [car["plate"]]}
        assert (await north.get("/api/vehicles/1/commands")).json() == []

    platform(run, tmp_path)


def test_roles_limit_what_can_be_changed(tmp_path):
    async def run(app, boss, north, guest):
        car = {"plate": "浙A·I0303", "phone": "12605710303"}
        for web in (north, guest):
            assert (await web.post("/api/vehicles", json=car)).status_code == 403
            assert (await web.get("/api/users")).status_code == 403
            assert (
                await web.put(
                    "/api/rules/idle", json={"enabled": False, "level": "一般", "params": {"minutes": 5}}
                )
            ).status_code == 403
        zone = {"name": "仓", "shape": "circle", "points": [[120.2, 30.2]], "radius": 100, "fleets": ["北队"]}
        assert (await guest.post("/api/zones", json=zone)).status_code == 403
        assert (await guest.post("/api/broadcast", json={"ids": [1], "text": "你好"})).status_code == 403
        assert (await north.post("/api/zones", json=zone | {"fleets": None})).status_code == 403
        assert (await north.post("/api/zones", json=zone)).status_code == 201
        assert (await boss.post("/api/zones", json=zone | {"fleets": ["南队"]})).status_code == 201
        assert (await north.delete("/api/zones/2")).status_code == 403

    platform(run, tmp_path)


def test_fleet_scope_hides_other_fleets_everywhere(tmp_path):
    async def run(app, boss, north, guest):
        for vid in (1, 2):
            report(app, vid, soc=5)
            report(app, vid, soc=5)
        today = day_name(now_ms())
        assert [c["id"] for c in (await north.get("/api/overview")).json()["vehicles"]] == [1]
        assert {a["vehicle_id"] for a in (await north.get("/api/alarms")).json()} == {1}
        assert {a["vehicle_id"] for a in (await guest.get("/api/alarms")).json()} == {1, 2}
        assert [e["plate"] for e in (await north.get("/api/events")).json()["items"]] == ["浙A·I0101"]
        assert "I0202" not in (await north.get("/api/events.csv")).text
        assert "I0202" not in (await north.get("/api/vehicles.csv")).text
        assert [c["plate"] for c in (await north.get("/api/trips")).json()["cars"]] == ["浙A·I0101"]
        assert [d["name"] for d in (await north.get("/api/ledger")).json()["drivers"]] == ["丁北"]
        assert list((await north.get("/api/today")).json()["cars"]) == ["1"]
        for path in ["vehicles/2/track?start=0&end=1", "vehicles/2/diagnosis", "vehicles/2/commands", "trips?vehicle_id=2",
                     f"trips?start={today}&end={today}&fleet=南队", "route?vehicle_id=2&start=0&end=1"]:  # fmt: skip
            assert (await north.get(f"/api/{path}")).status_code == 404, path
        theirs = next(a["id"] for a in (await boss.get("/api/alarms")).json() if a["vehicle_id"] == 2)
        assert (await north.post(f"/api/alarms/{theirs}/handle", json={"result": "忽略"})).status_code == 404
        assert (
            await north.post("/api/alarms/handle", json={"ids": [theirs], "result": "忽略"})
        ).status_code == 404
        assert (await north.post("/api/vehicles/2/commands", json={"kind": "locate"})).status_code == 404
        assert (await north.post("/api/broadcast", json={"ids": [1, 2], "text": "你好"})).status_code == 404

    platform(run, tmp_path)


def test_wrong_password_locks_account(tmp_path):
    async def run(app, boss, north, guest):
        async with browser(app) as web:
            codes = [
                (await web.post("/api/login", json={"name": "north", "password": f"bad{i}"})).status_code
                for i in range(6)
            ]
            assert codes == [401] * 5 + [429]
            assert (await web.post("/api/login", json={"name": "north", "password": PASS})).status_code == 429
            assert (
                await web.post("/api/login", json={"name": "nobody", "password": PASS})
            ).status_code == 401

    platform(run, tmp_path)


def test_logout_disable_and_password_change_end_sessions(tmp_path):
    async def run(app, boss, north, guest):
        body = {
            "name": "north",
            "display": "北队调度",
            "role": "dispatcher",
            "fleets": ["北队"],
            "active": False,
        }
        assert (await boss.put("/api/users/2", json=body)).status_code == 200
        assert (await north.get("/api/overview")).status_code == 401
        assert (
            await boss.put("/api/users/1", json=body | {"name": "boss", "active": True})
        ).status_code == 409
        async with browser(app) as second:
            await second.post("/api/login", json={"name": "guest", "password": PASS})
            assert (
                await guest.post("/api/me/password", json={"old": "x", "new": "another-one"})
            ).status_code == 422
            assert (
                await guest.post("/api/me/password", json={"old": PASS, "new": "another-one"})
            ).status_code == 200
            assert (await guest.get("/api/overview")).status_code == 200
            assert (await second.get("/api/overview")).status_code == 401
        await guest.post("/api/logout")
        assert (await guest.get("/api/overview")).status_code == 401
        saved = (
            app.state.hub.db.execute("SELECT secret FROM users").fetchall()
            + app.state.hub.db.execute("SELECT hash FROM logins").fetchall()
        )
        assert not any(PASS in r[0] or guest.cookies.get("viot_login", "-") == r[0] for r in saved)

    platform(run, tmp_path)


def test_api_key_reads_only_its_fleet(tmp_path):
    async def run(app, boss, north, guest):
        key = (await boss.post("/api/keys", json={"name": "仓储", "fleets": ["南队"]})).json()["key"]
        assert key not in json.dumps((await boss.get("/api/keys")).json())
        async with browser(app) as system:
            system.headers["Authorization"] = f"Bearer {key}"
            assert [c["id"] for c in (await system.get("/api/overview")).json()["vehicles"]] == [2]
            assert (await system.post("/api/broadcast", json={"ids": [2], "text": "你好"})).status_code == 403
            assert (await system.get("/api/users")).status_code == 403
            await boss.delete("/api/keys/1")
            assert (await system.get("/api/overview")).status_code == 401

    platform(run, tmp_path)


def test_ledger_edit_and_due_list(tmp_path):
    async def run(app, boss, north, guest):
        report(app, 1, mileage=9800.0)
        soon = day_name(now_ms() + 5 * 86_400_000)
        car = {"plate": "浙A·I0101", "phone": "12605710101", "fleet": "北队", "driver": "丁北", "inspect_due": soon,
               "service_every": 5000, "service_at": 5000}  # fmt: skip
        assert (await boss.put("/api/vehicles/1", json=car)).status_code == 200
        due = (await north.get("/api/ledger")).json()["due"]
        assert [(d["kind"], d["left"]) for d in due] == [("年检", 5), ("保养", 200)] or [
            (d["kind"], d["left"]) for d in due
        ] == [("保养", 200), ("年检", 5)]
        assert (await north.post("/api/vehicles/1/service")).status_code == 200
        assert [d["kind"] for d in (await north.get("/api/ledger")).json()["due"]] == ["年检"]
        assert (await boss.put("/api/vehicles/1", json=car | {"plate": "浙A·I0202"})).status_code == 409
        assert (await boss.put("/api/vehicles/1", json=car | {"inspect_due": "2027/1/1"})).status_code == 422
        assert (await boss.put("/api/drivers/1", json={"name": "丁北北", "fleet": "北队"})).status_code == 200
        assert (await boss.get("/api/ledger")).json()["cars"][0]["driver"] == "丁北北"
        assert (await boss.delete("/api/drivers/1")).status_code == 409
        assert (await boss.put("/api/vehicles/1", json=car | {"active": False})).status_code == 200
        assert [c["id"] for c in (await boss.get("/api/overview")).json()["vehicles"]] == [2]
        assert (
            "停用"
            not in (await boss.get("/api/audit", params={"q": "修改车辆"})).json()["items"][0]["target"]
        )

    platform(run, tmp_path)


def test_import_is_all_or_nothing(tmp_path):
    async def run(app, boss, north, guest):
        good = "车牌,终端手机号,车队,限速\n浙A·I0401,12605710401,北队,70\n浙A·I0402,12605710402,北队,\n"
        for bad in ["浙A·I0403,12ab,北队,70\n", "浙A·I0101,12605710999,北队,70\n"]:
            r = await boss.post("/api/vehicles/import", content=(good + bad).encode("gb18030"))
            assert r.status_code == 422 and "第 4 行" in r.json()["detail"]
        assert len((await boss.get("/api/ledger")).json()["cars"]) == 2
        assert (await boss.post("/api/vehicles/import", content="名称\n甲\n".encode())).status_code == 422
        assert (await boss.post("/api/vehicles/import", content=good.encode())).json() == {"added": 2}
        car = (await boss.get("/api/ledger")).json()["cars"][-3:]
        assert {c["speed_limit"] for c in car} == {70, 80}

    platform(run, tmp_path)


def test_csv_does_not_carry_formulas(tmp_path):
    async def run(app, boss, north, guest):
        body = {"plate": "浙A·I0505", "phone": "12605710505", "model": "=1+1"}
        await boss.post("/api/vehicles", json=body)
        text = (await boss.get("/api/vehicles.csv")).content.decode("utf-8-sig")
        assert "'=1+1" in text and ",=1+1" not in text

    platform(run, tmp_path)


def test_event_filters_batch_handling_and_audit(tmp_path):
    async def run(app, boss, north, guest):
        for vid in (1, 2):
            report(app, vid, soc=5)
        events = (await boss.get("/api/events", params={"status": "todo"})).json()
        assert (events["total"], events["todo"]) == (2, 2)
        assert (await boss.get("/api/events", params={"q": "丁北"})).json()["total"] == 1
        assert (
            await boss.get("/api/events", params={"fleet": "南队", "title": "电量过低", "level": "一般"})
        ).json()["total"] == 1
        assert (await boss.get("/api/events", params={"start": "2026-01-01"})).status_code == 422
        ids = [e["id"] for e in events["items"]]
        r = await boss.post(
            "/api/alarms/handle", json={"ids": ids + ids, "result": "已解决", "note": "已安排充电"}
        )
        assert r.json() == {"done": 2}
        assert (await boss.get("/api/events", params={"status": "done"})).json()["items"][0][
            "handler"
        ] == "管理员"
        log = (await boss.get("/api/audit", params={"q": "批量处理"})).json()
        assert log["total"] == 1 and log["items"][0]["detail"] == "已解决 已安排充电"

    platform(run, tmp_path)


def test_rule_change_closes_running_alarm(tmp_path):
    async def run(app, boss, north, guest):
        report(app, 1, soc=5)
        off = {"enabled": False, "level": "一般", "params": {"percent": 15}}
        assert (
            await boss.put("/api/rules/energy", json=off | {"params": {"percent": 500}})
        ).status_code == 422
        assert (await boss.put("/api/rules/energy", json=off | {"params": {}})).status_code == 422
        assert (await boss.put("/api/rules/energy", json=off)).status_code == 200
        assert (await boss.get("/api/alarms")).json()[0]["ended_at"] is not None

    platform(run, tmp_path)


def test_zone_validation_and_visits(tmp_path):
    async def run(app, boss, north, guest):
        report(app, 1, ago=20)
        report(app, 1, ago=10)
        zone = {"name": "仓", "shape": "polygon", "points": [[120.1, 30.1], [120.3, 30.1]], "fleets": None}
        assert (await boss.post("/api/zones", json=zone)).status_code == 422
        zone["points"] += [[120.3, 30.3], [120.1, 30.3]]
        assert (await boss.post("/api/zones", json=zone)).status_code == 201
        z = (await north.get("/api/zones")).json()[0]
        assert (z["here"], z["seen"]) == (1, 1)
        assert [v["plate"] for v in (await north.get("/api/zones/1/visits")).json()] == ["浙A·I0101"]
        assert (await boss.put("/api/zones/1", json=zone | {"enabled": False})).status_code == 200
        assert (await boss.get("/api/zones")).json()[0]["here"] == 0
        assert (await boss.delete("/api/zones/1")).status_code == 200
        assert (await boss.get("/api/zones")).json() == []

    platform(run, tmp_path)


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.got.append((dict(self.headers), body))
        self.send_response(500 if len(self.server.got) == 1 else 200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_push_is_signed_and_retried(tmp_path):
    server = HTTPServer(("127.0.0.1", 0), Receiver)
    server.got = []
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def run(app, boss, north, guest):
        url = f"http://127.0.0.1:{server.server_port}/in"
        assert (await boss.post("/api/hooks", json={"name": "运输系统", "url": "ftp://x"})).status_code == 422
        assert (await boss.post("/api/hooks", json={"name": "运输系统", "url": url})).status_code == 201
        assert (
            await boss.post("/api/hooks", json={"name": "只收严重", "url": url, "serious_only": True})
        ).status_code == 201
        report(app, 1, soc=5)
        db = app.state.hub.db
        stop = time.monotonic() + 5
        while (
            not (row := db.execute("SELECT * FROM outbox WHERE tries=1").fetchone())
            and time.monotonic() < stop
        ):
            await asyncio.sleep(0.05)
        assert (row["status"], row["answer"]) == ("wait", "HTTP 500")
        with db:
            db.execute("UPDATE outbox SET next_at=0")  # 不等 10 秒的重试间隔
        while db.execute("SELECT status FROM outbox").fetchone()[0] != "done" and time.monotonic() < stop:
            await asyncio.sleep(0.05)
        assert len(server.got) == 2
        head, body = server.got[-1]
        secret = db.execute("SELECT secret FROM hooks WHERE id=1").fetchone()[0]
        assert head["X-Viot-Sign"] == push.sign(secret, head["X-Viot-Time"], body)
        assert json.loads(body)["plate"] == "浙A·I0101"
        assert (await boss.get("/api/hooks")).json()["hooks"][0]["done"] == 1
        assert (await boss.post("/api/hooks/1/test")).json() == {"ok": True, "answer": "HTTP 200"}

    try:
        platform(run, tmp_path)
    finally:
        server.shutdown()


def test_pending_push_cannot_be_redirected(tmp_path):
    async def run(app, boss, north, guest):
        hook = {"name": "旧接收方", "url": "https://a.invalid"}
        new = {"name": "新接收方", "url": "https://b.invalid"}
        assert (await boss.post("/api/hooks", json=hook)).status_code == 201
        db = app.state.hub.db
        with db:
            push.put(db, 1, "旧消息", {"plate": "测A1"}, now_ms() + 60_000)
        assert (await boss.put("/api/hooks/1", json=new)).status_code == 409
        assert (await boss.put("/api/hooks/1", json=hook | {"active": False})).status_code == 200
        with db:
            db.execute("UPDATE outbox SET tries=1")
        assert (await boss.put("/api/hooks/1", json=new)).status_code == 409
        assert (await boss.get("/api/hooks")).json()["hooks"][0]["url"] == hook["url"]
        with db:
            db.execute("UPDATE outbox SET status='done'")
        assert (await boss.put("/api/hooks/1", json=new)).status_code == 200

    platform(run, tmp_path)


def test_push_refuses_metadata_address():
    assert push.send("http://169.254.169.254/latest", "k", b"{}") == (False, "地址不允许")


def test_settings_and_brand(tmp_path):
    async def run(app, boss, north, guest):
        assert (
            await boss.put("/api/settings", json={"brand": "江南车队", "keep_days": 3})
        ).status_code == 422
        assert (
            await boss.put("/api/settings", json={"brand": "江南车队", "keep_days": 60})
        ).status_code == 200
        assert (await guest.get("/api/session")).json()["brand"] == "江南车队"
        assert (await boss.get("/api/settings")).json()["keep_days"] == 60

    platform(run, tmp_path)


def test_many_requests_at_once_stay_signed_in(tmp_path):
    """校验登录要和其他读写在同一个线程里，否则并发时会读错，把人误踢出去。"""

    async def run(app, boss, north, guest):
        for _ in range(5):
            codes = await asyncio.gather(
                *(
                    web.get(f"/api/{p}")
                    for web in (boss, north, guest)
                    for p in ("overview", "alarms", "zones", "today") * 8
                )
            )
            assert {r.status_code for r in codes} == {200}

    platform(run, tmp_path)
