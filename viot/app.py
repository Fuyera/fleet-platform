"""HTTP 接口、实时推送和页面。启动：uv run python -m viot.app"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import auth, manage, push, stats, trips
from .auth import RANK, Auth, User
from .basemap import hosted_basemap
from .db import connect, setting
from .gateway import Gateway, now_ms
from .hub import Hub, HubError, Settings, diagnose
from .locale import EN, AlertResult
from .locale import t as tr
from .site_map import load_site_data

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("viot")
COOKIE = "viot_login_en" if EN else "viot_login"
# 仅供线上只读演示公开展示，不是 users 表中任何账号的登录凭据。
DEMO_GUEST = {"name": "guest", "password": "123456"}


class Body(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class Handle(Body):
    result: AlertResult
    note: str = Field("", max_length=200)


class HandleMany(Handle):
    ids: list[int] = Field(min_length=1, max_length=500)


class Command(Body):
    kind: Literal["text", "locate"]
    text: str = Field("", max_length=100)


class Broadcast(Body):
    ids: list[int] = Field(min_length=1, max_length=500)
    text: str = Field(min_length=1, max_length=100)


class Scene(Body):
    scene: Literal["fatigue", "phone", "collision", "tunnel"]
    vehicle_id: int | None = None


class Login(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=200)


class Setup(BaseModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{2,40}$")
    password: str = Field(min_length=8, max_length=200)


class Enter(BaseModel):
    role: Literal["admin", "dispatcher", "viewer"]
    name: str = Field("", max_length=40)
    password: str = Field("", max_length=40)


class Password(BaseModel):
    old: str = Field(max_length=200)
    new: str = Field(min_length=8, max_length=200)


async def signed_in(request: Request) -> User:
    """当前是谁。页面用登录 Cookie，外部系统用接口密钥。

    必须是 async：写成普通函数会被放进线程池，几个线程同时用一条数据库连接会读错。
    """
    app, now = request.app, now_ms()
    head = request.headers.get("authorization", "")
    keeper: Auth = app.state.auth
    user = keeper.by_key(head[7:], now) if head.startswith("Bearer ") else None
    user = user or keeper.by_cookie(request.cookies.get(COOKIE), now)
    if not user:
        raise HubError(401, tr("请先登录", "Please sign in."))
    return user


def at_least(role: str):
    async def check(user: Annotated[User, Depends(signed_in)]) -> User:
        if RANK[user.role] < RANK[role]:
            raise HubError(
                403, tr("你的账号没有这项权限", "Your account does not have permission for this action.")
            )
        return user

    return check


Viewer = Annotated[User, Depends(signed_in)]
Dispatcher = Annotated[User, Depends(at_least("dispatcher"))]
Admin = Annotated[User, Depends(at_least("admin"))]


def create_app(
    db_path: str | Path,
    tcp_port: int | socket.socket = 7608,
    settings: Settings | None = None,
    road=None,
    demo: bool = False,
    demo_host: str | None = None,
) -> FastAPI:
    if demo_host is not None:
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if not demo or len(demo_host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", demo_host):
            raise ValueError(
                tr(
                    "VIOT_DEMO_HOST 只接受单个小写域名，不含协议、通配符、端口和路径",
                    "VIOT_DEMO_HOST requires one lowercase hostname without scheme, wildcard, port or path.",
                )
            )

    site_data = load_site_data(demo_host, english=EN, demo=demo)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async def sweeping():
            while True:
                await asyncio.sleep(1)
                try:
                    hub.sweep(now_ms())
                    nightly.run(now_ms())
                except Exception:
                    log.exception(tr("巡检出错", "Scheduled check failed"))

        with closing(connect(db_path, demo=demo)) as db:
            hub = app.state.hub = Hub(db, now_ms(), settings, road)
            app.state.auth = Auth(db)
            nightly = trips.Nightly(db, hub.road)
            gate = app.state.gate = Gateway(hub)
            app.state.tcp_port = await gate.start("127.0.0.1", tcp_port)
            tasks = [asyncio.create_task(sweeping()), asyncio.create_task(push.work(db, now_ms))]
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await gate.stop()

    app = FastAPI(
        title=tr("车联网平台试验", "Fleet Operations Demo"),
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.demo = demo
    hosts = [demo_host, "127.0.0.1"] if demo_host else ["127.0.0.1", "localhost", "testserver"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts, www_redirect=False)

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        origin = request.headers.get("origin")
        if demo_host:
            # 线上实例由同机 HTTPS 反代访问。模拟推送仅在回环地址收取。
            path = request.url.path
            if path == "/api/demo/inbox" and request.url.hostname == "127.0.0.1":
                return await call_next(request)
            if request.url.hostname != demo_host or request.url.scheme != "https":
                return JSONResponse(
                    {
                        "detail": tr(
                            "请使用指定的 HTTPS 演示地址", "Please use the configured HTTPS demo address."
                        )
                    },
                    400,
                )
            if request.method not in {"GET", "HEAD"}:
                if origin and origin != f"https://{demo_host}":
                    return JSONResponse({"detail": tr("来源不允许", "Origin not allowed")}, 403)
                if path not in {"/api/demo/enter", "/api/logout"}:
                    return JSONResponse(
                        {"detail": tr("线上演示仅供查看", "The hosted demo is read-only.")}, 403
                    )
        elif request.method != "GET" and origin and origin.split("://")[-1] != request.headers.get("host"):
            return JSONResponse({"detail": tr("来源不允许", "Origin not allowed")}, 403)
        return await call_next(request)

    @app.exception_handler(HubError)
    async def hub_error(_: Request, e: HubError):
        return JSONResponse({"detail": e.message}, e.status)

    def hub() -> Hub:
        return app.state.hub

    def car_of(user: User, vid: int) -> sqlite3.Row:
        """范围外的车和不存在的车给同样的回答，不透露它存在。"""
        car = hub().vehicle(vid)
        if not user.sees(car["fleet"]):
            raise HubError(404, tr("没有这辆车", "Vehicle not found"))
        return car

    async def report(query, *args):
        now = now_ms()
        if str(db_path) == ":memory:":
            return query(hub().db, now, *args)

        def read():
            # 统计要扫很多行，放到另一条只读连接上做，终端应答不用等它
            uri = Path(db_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                return query(db, now, *args)

        return await asyncio.to_thread(read)

    # ---------- 登录 ----------

    def welcome(request: Request, response: Response, uid: int) -> dict:
        token = app.state.auth.open(uid, now_ms())
        response.set_cookie(COOKIE, token, max_age=auth.KEEP // 1000 * 14, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")  # fmt: skip
        return app.state.auth.by_cookie(token, now_ms()).public()

    @app.get("/api/basemap")
    async def basemap():
        config = {"provider": "local"}
        if site_data:
            config = {"provider": "site"}
        elif demo_host and not EN:
            try:
                config = hosted_basemap()
                if loop := getattr(app.state, "drive_loop", None):
                    config["loop"] = loop
            except ValueError:
                return JSONResponse(
                    {"detail": "地图服务暂不可用"}, 503, headers={"Cache-Control": "no-store"}
                )
        return JSONResponse(config, headers={"Cache-Control": "no-store"})

    @app.get("/api/session")
    async def session(request: Request):
        user = app.state.auth.by_cookie(request.cookies.get(COOKIE), now_ms())
        return {
            "user": user and user.public(), "demo": demo, "first": app.state.auth.empty(),
            "viewer_only": bool(demo_host),
            "demo_guest": DEMO_GUEST if demo_host and not user else None,
            "brand": setting(hub().db, "brand", tr("车联网运营平台", "Fleet Operations")),
        }  # fmt: skip

    @app.post("/api/setup")
    async def setup(body: Setup, request: Request, response: Response):
        """第一次启动时建管理员。已经有账号后这个入口就关了。"""
        if not app.state.auth.empty():
            raise HubError(
                409, tr("平台已经有管理员了，请直接登录", "An administrator already exists. Please sign in.")
            )
        secret = await asyncio.to_thread(auth.lock, body.password)
        if not app.state.auth.empty():
            raise HubError(
                409, tr("平台已经有管理员了，请直接登录", "An administrator already exists. Please sign in.")
            )
        uid = app.state.auth.add(body.name, tr("管理员", "Administrator"), secret, "admin", None)
        manage.note(
            hub().db,
            tr("管理员", "Administrator"),
            tr("建立管理员账号", "Created administrator account"),
            body.name,
        )
        return welcome(request, response, uid)

    @app.post("/api/login")
    async def login(body: Login, request: Request, response: Response):
        keeper, now = app.state.auth, now_ms()
        keeper.guard(body.name, now)
        row = keeper.find(body.name)
        # 账号不存在也照样算一遍，不让人从快慢猜出哪些账号存在
        good = await asyncio.to_thread(auth.unlock, body.password, row["secret"] if row else auth.NOBODY)
        if not row or not good:
            keeper.missed(body.name, now)
            raise HubError(401, tr("账号或密码不对", "Incorrect username or password"))
        keeper.misses.pop(body.name, None)
        manage.note(hub().db, row["display"], tr("登录", "Signed in"))
        return welcome(request, response, row["id"])

    @app.post("/api/logout")
    async def logout(user: Viewer, response: Response):
        app.state.auth.close(user.login)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.post("/api/me/password")
    async def password(user: Viewer, body: Password):
        row = app.state.auth.find(user.name)
        if not user.login or not await asyncio.to_thread(auth.unlock, body.old, row["secret"]):
            raise HubError(422, tr("原密码不对", "Incorrect current password"))
        secret = await asyncio.to_thread(auth.lock, body.new)
        with hub().db as db:
            db.execute("UPDATE users SET secret=? WHERE id=?", (secret, user.id))
            db.execute("DELETE FROM logins WHERE user_id=? AND hash<>?", (user.id, user.login))
        manage.note(hub().db, user.display, tr("修改自己的密码", "Changed own password"))
        return {"ok": True}

    @app.post("/api/demo/enter")
    async def enter(body: Enter, request: Request, response: Response):
        """本机演示可选岗位，线上演示只允许预设访客使用页面公开的演示口令。"""
        if not demo:
            raise HubError(
                404, tr("只有演示模式才能免密进入", "Password-free entry is available only in demo mode.")
            )
        if demo_host:
            if body.role != "viewer":
                raise HubError(403, tr("线上演示只开放访客账号", "The hosted demo allows guest access only."))
            if body.name != DEMO_GUEST["name"] or body.password != DEMO_GUEST["password"]:
                raise HubError(
                    401,
                    tr(
                        "演示账号或密码不正确，请刷新页面恢复预填内容",
                        "Incorrect demo credentials. Refresh the page to restore the prefilled values.",
                    ),
                )
        uid = setting(hub().db, f"demo_user_{body.role}")
        row = (
            hub()
            .db.execute("SELECT id, name FROM users WHERE id=? AND role=? AND active=1", (uid, body.role))
            .fetchone()
        )
        if demo_host and (not row or row["name"] != DEMO_GUEST["name"]):
            raise HubError(
                403,
                tr(
                    "演示账号暂时不可用，请联系管理员",
                    "The demo account is unavailable. Contact the administrator.",
                ),
            )
        if not row:
            raise HubError(
                403,
                tr(
                    "该岗位的演示账号已停用或变更，请联系管理员或使用账号密码登录",
                    "This demo role is unavailable. Contact the administrator or sign in with a username and password.",
                ),
            )
        return welcome(request, response, row["id"])

    # ---------- 监控 ----------

    api = APIRouter(prefix="/api")

    @api.get("/overview")
    async def overview(user: Viewer):
        now = now_ms()
        unknown = hub().rejects() if user.fleets is None else []
        return {"now": now, "demo": demo, "vehicles": hub().vehicles(now, user.scope), "rejects": unknown}

    @api.get("/vehicles/{vid}")
    async def vehicle(user: Viewer, vid: int):
        """历史告警可以关联停用车辆，实时监控仍只列在用车辆。"""
        return hub().view(car_of(user, vid), now_ms())

    @api.get("/vehicles/{vid}/track")
    async def track(user: Viewer, vid: int, start: int, end: int):
        car_of(user, vid)
        if start > end:
            raise HubError(
                422, tr("轨迹开始时间不能晚于结束时间", "Track start time must not be after end time.")
            )
        return hub().track(vid, start, end)

    @api.get("/vehicles/{vid}/diagnosis")
    async def diagnosis(user: Viewer, vid: int):
        car_of(user, vid)
        return diagnose(hub().facts(vid, now_ms()))

    @api.get("/vehicles/{vid}/commands")
    async def commands(user: Viewer, vid: int):
        car_of(user, vid)
        return hub().commands(vid)

    @api.post("/vehicles/{vid}/commands", status_code=202)
    async def send(user: Dispatcher, vid: int, body: Command):
        car = car_of(user, vid)
        if body.kind == "text" and not body.text:
            raise HubError(422, tr("请填写要播报的文字", "Enter a message to announce."))
        cid = await app.state.gate.command(vid, body.kind, body.text, user.display)
        manage.note(
            hub().db,
            user.display,
            tr("语音播报", "Voice announcement")
            if body.kind == "text"
            else tr("查询位置", "Location request"),
            car["plate"],
            body.text,
        )
        return {"id": cid}

    @api.post("/broadcast", status_code=202)
    async def broadcast(user: Dispatcher, body: Broadcast):
        """同一句话发给多辆车。逐辆给出结果，个别车没联网不影响其他车。"""
        cars = [car_of(user, vid) for vid in dict.fromkeys(body.ids)]
        skipped = []

        async def one(car):
            try:
                await app.state.gate.command(car["id"], "text", body.text, user.display)
            except HubError as e:
                if e.status != 409:
                    raise
                skipped.append(car["plate"])

        for i in range(0, len(cars), 50):
            await asyncio.gather(*(one(c) for c in cars[i : i + 50]))
        sent = len(cars) - len(skipped)
        manage.note(
            hub().db,
            user.display,
            tr("批量播报", "Fleet announcement"),
            tr(f"{sent} 辆车", f"{sent} vehicles"),
            body.text,
        )
        return {"sent": sent, "skipped": skipped}

    @api.get("/alarms")
    async def alarms(user: Viewer, todo: bool = True, vehicle_id: int | None = None):
        return hub().alarms(todo, vehicle_id, scope=user.scope)

    def alarm_of(user: User, aid: int) -> sqlite3.Row:
        row = hub().db.execute("SELECT * FROM alarms WHERE id=?", (aid,)).fetchone()
        if not row or not user.sees(hub().vehicle(row["vehicle_id"])["fleet"]):
            raise HubError(404, tr("没有这条报警", "Alert not found"))
        return row

    @api.post("/alarms/handle")
    async def handle_many(user: Dispatcher, body: HandleMany):
        rows = [alarm_of(user, aid) for aid in dict.fromkeys(body.ids)]
        done = 0
        for r in rows:
            if r["handled_at"] is None:
                hub().handle_alarm(r["id"], body.result, body.note, now_ms(), user.display)
                done += 1
        manage.note(
            hub().db,
            user.display,
            tr("批量处理告警", "Handled alerts in bulk"),
            tr(f"{done} 条", f"{done} alerts"),
            f"{body.result} {body.note}".strip(),
        )
        return {"done": done}

    @api.post("/alarms/{aid}/handle")
    async def handle(user: Dispatcher, aid: int, body: Handle):
        row = alarm_of(user, aid)
        hub().handle_alarm(aid, body.result, body.note, now_ms(), user.display)
        plate = hub().vehicle(row["vehicle_id"])["plate"]
        manage.note(
            hub().db,
            user.display,
            tr("处理告警", "Handled alert"),
            f"{plate} {row['title']}",
            f"{body.result} {body.note}".strip(),
        )
        return {"ok": True}

    @api.get("/today")
    async def today(user: Viewer):
        return await report(stats.today, user.scope)

    @api.get("/safety")
    async def safety(user: Viewer):
        return await report(stats.safety, user.scope)

    @api.post("/demo")
    async def scene(user: Dispatcher, body: Scene):
        director = getattr(app.state, "director", None)
        if not director:
            raise HubError(404, tr("只有演示模式才能触发场景", "Scenarios are available only in demo mode."))
        if body.vehicle_id is not None:
            car_of(user, body.vehicle_id)
        among = None if user.fleets is None else {c["id"] for c in hub().vehicles(now_ms(), user.scope)}
        return {"vehicle_id": director.play(body.scene, body.vehicle_id, among)}

    if demo:

        @app.post("/api/demo/inbox")
        async def inbox(request: Request):
            """扮演客户的接收系统，让演示里的推送有真实的往返。"""
            await request.body()
            return {"ok": True}

    @api.get("/stream")
    async def stream(user: Viewer, request: Request = None):
        queue: asyncio.Queue = asyncio.Queue(1000)
        pending = {}

        def push_event(kind: str, data: dict):
            vid = data["id"] if kind == "vehicle" else data.get("vehicle_id")
            if user.fleets is not None and (vid is None or not user.sees(hub().vehicle(vid)["fleet"])):
                return
            # 一辆车攒着几次更新时只发最新的；告警每条都发
            if kind == "vehicle":
                queued = vid in pending
                pending[vid] = data
                if queued:
                    return
                data = vid
            if queue.full():  # 页面处理不过来就断开，让它重连后整体刷新
                hub().listeners.remove(push_event)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait((kind, data))

        async def body():
            hub().listeners.append(push_event)
            checked = now_ms()
            try:
                yield ": ok\n\n"
                while True:
                    if request and now_ms() - checked > 15_000:  # 退出、停用或改了权限后，已打开的页面也要停
                        checked = now_ms()
                        try:
                            same = (await signed_in(request)).scope == user.scope
                        except HubError:
                            same = False
                        if not same:
                            yield "event: bye\ndata: {}\n\n"
                            return
                    try:
                        item = await asyncio.wait_for(queue.get(), 15)
                    except TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if item is None:
                        return
                    kind, data = item
                    if kind == "vehicle":
                        data = pending.pop(data)
                    yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            finally:
                if push_event in hub().listeners:
                    hub().listeners.remove(push_event)

        return StreamingResponse(
            body(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

    manage.mount(api, app, Viewer, Dispatcher, Admin, car_of, report)
    app.include_router(api)

    @app.get("/")
    @app.get("/index.html")
    @app.get("/en.html")
    async def homepage():
        return FileResponse(ROOT / "web" / ("en.html" if EN else "index.html"))

    if site_data:

        @app.get("/city/{filename}")
        async def city_layer(filename: str):
            path = site_data.layer(filename)
            if path is None:
                return JSONResponse({"detail": tr("未找到", "Not found")}, 404)
            return FileResponse(path, media_type="application/json")

    if site_data or (demo_host and not EN):
        # 仅公开所需静态资源。外置城市图层使用上面的精确路由。
        for folder in ("fonts", "vendor", "js"):
            app.mount(f"/{folder}", StaticFiles(directory=ROOT / "web" / folder))

        @app.get("/style.css")
        async def css():
            return FileResponse(ROOT / "web" / "style.css")
    else:
        app.mount("/", StaticFiles(directory=ROOT / "web", html=True))
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    app = create_app(
        os.environ.get("VIOT_DB", ROOT / "data" / ("viot-en.db" if EN else "viot.db")),
        int(os.environ.get("VIOT_TCP_PORT", "7608")),
    )
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("VIOT_HTTP_PORT", "8608")),
        access_log=False,
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    main()
