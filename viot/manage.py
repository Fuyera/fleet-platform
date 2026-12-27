"""管理端接口：台账、围栏、规则、报表、账号、推送和日志。"""

import asyncio
import csv
import io
import json
import re
import secrets
import sqlite3
import urllib.parse
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from . import auth, push, trips
from .db import CARS_IN, put_setting, setting
from .gateway import now_ms
from .hub import HubError
from .jt808 import CST, normalize_phone
from .locale import AlertLevel
from .locale import t as tr
from .rules import SPECS
from .stats import DAY, day_name, day_start, midnight


def _day(text: str | None) -> str | None:
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(
            tr("日期要写成 2027-03-31 这样", "Use a date in YYYY-MM-DD format, such as 2027-03-31.")
        ) from None


Day = Annotated[str | None, AfterValidator(_day)]
Fleets = list[str] | None


class Body(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class Vehicle(Body):
    plate: str = Field(min_length=2, max_length=12)
    phone: str = Field(pattern=r"^[0-9]{6,20}$")
    speed_limit: float = Field(80, ge=10, le=150)
    fleet: str = Field("", max_length=20)
    model: str = Field("", max_length=40)
    driver: str = Field("", max_length=20)
    inspect_due: Day = None
    insure_due: Day = None
    service_every: int | None = Field(None, ge=500, le=100_000)
    service_at: float | None = Field(None, ge=0, le=5_000_000)
    active: bool = True


class Driver(Body):
    name: str = Field(min_length=1, max_length=20)
    phone: str = Field("", max_length=20, pattern=r"^[0-9 +-]*$")
    licence: str = Field("", max_length=10)
    licence_due: Day = None
    fleet: str = Field("", max_length=20)


class ZoneBody(Body):
    name: str = Field(min_length=1, max_length=20)
    shape: Literal["circle", "polygon"]
    points: list[tuple[Annotated[float, Field(ge=-180, le=180)], Annotated[float, Field(ge=-85, le=85)]]] = (
        Field(min_length=1, max_length=200)
    )
    radius: float | None = Field(None, ge=20, le=50_000)
    fleets: Fleets = None
    on_enter: bool = False
    on_leave: bool = False
    speed: float | None = Field(None, ge=5, le=150)
    level: AlertLevel = tr("一般", "Warning")
    enabled: bool = True


class RuleBody(Body):
    enabled: bool
    level: AlertLevel
    params: dict[str, float]
    fleets: Fleets = None


class Account(Body):
    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{2,40}$")
    display: str = Field(min_length=1, max_length=20)
    role: Literal["admin", "dispatcher", "viewer"]
    fleets: Fleets = None
    active: bool = True
    password: str | None = Field(None, min_length=8, max_length=200)


class KeyBody(Body):
    name: str = Field(min_length=1, max_length=30)
    fleets: Fleets = None


class Hook(Body):
    name: str = Field(min_length=1, max_length=30)
    url: str = Field(pattern=r"^https?://[^\s]+$", max_length=300)
    serious_only: bool = False
    active: bool = True


class SettingsBody(Body):
    brand: str = Field(min_length=2, max_length=20)
    keep_days: int = Field(ge=7, le=1095)


def note(db: sqlite3.Connection, who: str, action: str, target: str = "", detail: str = "") -> None:
    with db:
        db.execute(
            "INSERT INTO audit (at, who, action, target, detail) VALUES (?,?,?,?,?)",
            (now_ms(), who, action, target, detail),
        )


def pack(fleets: Fleets) -> str | None:
    return None if fleets is None else json.dumps(fleets, ensure_ascii=False)


def sheet(name: str, head: list[str], rows) -> Response:
    """导出 CSV。开头带 BOM，Excel 才认得出中文；以公式符号开头的内容加单引号，打开时不会被执行。"""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(head)
    for row in rows:
        w.writerow(
            [f"'{v}" if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t")) else v for v in row]
        )
    quoted = urllib.parse.quote(f"{name}.csv")
    return Response(
        "\ufeff" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )


def when(ts: int | None) -> str:
    return datetime.fromtimestamp(ts / 1000, CST).strftime("%Y-%m-%d %H:%M:%S") if ts else ""


COLUMNS = {
    tr("车牌", "Plate"): "plate", tr("终端手机号", "Terminal phone"): "phone", tr("车队", "Fleet"): "fleet", tr("车型", "Model"): "model", tr("司机", "Driver"): "driver", tr("限速", "Speed limit"): "speed_limit",
    tr("年检到期", "Inspection due"): "inspect_due", tr("保险到期", "Insurance due"): "insure_due",
}  # fmt: skip


def read_sheet(raw: bytes) -> list[dict]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", "replace")  # Excel 直接另存的 CSV
    rows = list(csv.reader(io.StringIO(text)))
    head = [h.strip() for h in rows[0]] if rows else []
    if missing := [c for c in (tr("车牌", "Plate"), tr("终端手机号", "Terminal phone")) if c not in head]:
        raise HubError(
            422,
            tr(f"第一行要有列名，缺少：{'、'.join(missing)}", f"Missing column headers {', '.join(missing)}"),
        )
    out = []
    for r in rows[1:]:
        if any(c.strip() for c in r):
            out.append(
                {COLUMNS[h]: v.strip() for h, v in zip(head, r, strict=False) if h in COLUMNS and v.strip()}
            )
    if not 1 <= len(out) <= 2000:
        raise HubError(
            422, tr("一次可以导入 1 到 2000 辆车", "Import between 1 and 2,000 vehicles at a time.")
        )
    return out


def due_list(cars: list[dict], people: list[dict], now: int) -> list[dict]:
    """30 天内到期、已经过期和该保养的，最急的排前面。"""
    today, out = date.fromisoformat(day_name(now)), []

    def add(kind, who, day, **ref):
        if day and (left := (date.fromisoformat(day) - today).days) <= 30:
            out.append({"kind": kind, "who": who, "day": day, "left": left, "unit": tr("天", "days"), **ref})

    for c in cars:
        if not c["active"]:
            continue
        add(tr("年检", "Inspection"), c["plate"], c["inspect_due"], vehicle_id=c["id"])
        add(tr("保险", "Insurance"), c["plate"], c["insure_due"], vehicle_id=c["id"])
        if c["service_every"] and c["mileage"] is not None:
            left = round((c["service_at"] or 0) + c["service_every"] - c["mileage"])
            if left <= 500:
                out.append(
                    {
                        "kind": tr("保养", "Service"),
                        "who": c["plate"],
                        "day": None,
                        "left": left,
                        "unit": tr("公里", "km"),
                        "vehicle_id": c["id"],
                    }
                )
    for p in people:
        add(tr("驾驶证", "Driver license"), p["name"], p["licence_due"], driver_id=p["id"])
    return sorted(out, key=lambda x: x["left"] / (1 if x["unit"] == tr("天", "days") else 40))


def mount(api: APIRouter, app: FastAPI, Viewer, Dispatcher, Admin, car_of, report) -> None:
    def db() -> sqlite3.Connection:
        return app.state.hub.db

    def one(table: str, key: int, what: str) -> sqlite3.Row:
        row = db().execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
        if not row:
            raise HubError(404, tr(f"没有{what}", f"{what} not found"))
        return row

    # ---------- 车辆和司机 ----------

    def cars(user) -> list[dict]:
        out = []
        for r in db().execute(
            f"SELECT * FROM vehicles WHERE id IN {CARS_IN} ORDER BY fleet, plate", (user.scope,) * 2
        ):
            c = {k: r[k] for k in ("id", "plate", "phone", "fleet", "model", "driver", "speed_limit", "terminal",
                                   "inspect_due", "insure_due", "service_every", "service_at")}  # fmt: skip
            c["active"], c["mileage"] = bool(r["active"]), json.loads(r["latest"] or "{}").get("mileage")
            out.append(c)
        return out

    def people(user, visible_cars: list[dict]) -> list[dict]:
        plates = {}
        for car in visible_cars:
            if car["active"] and car["driver"]:
                plates.setdefault(car["driver"], []).append(car["plate"])
        return [
            dict(r) | {"plates": plates.get(r["name"], [])}
            for r in db().execute("SELECT * FROM drivers ORDER BY fleet, name")
            if user.sees(r["fleet"])
        ]

    @api.get("/ledger")
    async def ledger(user: Viewer):
        c = cars(user)
        p = people(user, c)
        return {"cars": c, "drivers": p, "due": due_list(c, p, now_ms()),
                "rejects": app.state.hub.rejects() if user.role == "admin" else []}  # fmt: skip

    def save_car(body: Vehicle, vid: int | None = None) -> int:
        hub, values = app.state.hub, body.model_dump()
        values["phone"] = normalize_phone(body.phone)
        if vid is None:
            hub.know_driver(body.driver, body.fleet)
            columns = ", ".join(values)
            return hub.db.execute(
                f"INSERT INTO vehicles ({columns}) VALUES ({','.join('?' * len(values))})",
                tuple(values.values()),
            ).lastrowid
        old = hub.vehicle(vid)
        hub.know_driver(body.driver, body.fleet)
        hub.db.execute(
            f"UPDATE vehicles SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), vid)
        )
        if values["phone"] != old["phone"] or values["plate"] != old["plate"] or not body.active:
            hub.db.execute("UPDATE vehicles SET token=NULL WHERE id=?", (vid,))  # 终端要重新注册
        now = now_ms()
        if not body.active:
            hub.db.execute(
                "UPDATE alarms SET ended_at=MAX(started_at,?) WHERE vehicle_id=? AND ended_at IS NULL",
                (now, vid),
            )
            hub.db.execute(
                "UPDATE visits SET left_at=MAX(entered_at,?) WHERE vehicle_id=? AND left_at IS NULL",
                (now, vid),
            )
        if body.fleet != old["fleet"] or body.active != old["active"]:
            hub.watch.vehicle_changed(vid, now)
        return vid

    TAKEN = tr("车牌或终端手机号已经登记过", "Plate or terminal phone number already registered")

    @api.post("/vehicles", status_code=201)
    async def add_car(user: Admin, body: Vehicle):
        try:
            with db():
                vid = save_car(body)
        except sqlite3.IntegrityError:
            raise HubError(409, TAKEN) from None
        note(db(), user.display, tr("登记车辆", "Registered vehicle"), body.plate)
        return {"id": vid}

    @api.put("/vehicles/{vid}")
    async def edit_car(user: Admin, vid: int, body: Vehicle):
        old = dict(app.state.hub.vehicle(vid))
        try:
            with db():
                save_car(body, vid)
        except sqlite3.IntegrityError:
            raise HubError(409, TAKEN) from None
        fresh = dict(app.state.hub.vehicle(vid))
        if fresh["token"] is None and old["token"]:
            app.state.gate.drop(vid)
        names = {"plate": tr("车牌", "Plate"), "phone": tr("终端号", "Terminal phone"), "fleet": tr("车队", "Fleet"), "model": tr("车型", "Model"), "driver": tr("司机", "Driver"), "speed_limit": tr("限速", "Speed limit"),
                 "inspect_due": tr("年检到期", "Inspection due"), "insure_due": tr("保险到期", "Insurance due"), "service_every": tr("保养间隔", "Service interval"), "service_at": tr("上次保养里程", "Odometer at last service"),
                 "active": tr("启用", "Enabled")}  # fmt: skip
        changed = [
            tr(
                f"{n}：{old[k] or '无'} → {fresh[k] or '无'}",
                f"{n} changed from {old[k] or 'none'} to {fresh[k] or 'none'}",
            )
            for k, n in names.items()
            if old[k] != fresh[k]
        ]
        note(db(), user.display, tr("修改车辆", "Updated vehicle"), body.plate, tr("；", ". ").join(changed))
        return {"ok": True}

    @api.post("/vehicles/{vid}/service")
    async def serviced(user: Dispatcher, vid: int):
        car = car_of(user, vid)
        at = json.loads(car["latest"] or "{}").get("mileage")
        if at is None:
            raise HubError(
                409,
                tr(
                    "终端还没报过里程，请在车辆资料里填写",
                    "No odometer reading has been received. Enter it in the vehicle details.",
                ),
            )
        with db():
            db().execute("UPDATE vehicles SET service_at=? WHERE id=?", (at, vid))
        note(
            db(),
            user.display,
            tr("登记保养", "Recorded service"),
            car["plate"],
            tr(f"里程 {at:.0f} 公里", f"Odometer {at:.0f} km"),
        )
        return {"ok": True}

    @api.post("/vehicles/import")
    async def bring_in(user: Admin, request: Request):
        """有一行不对就整批不导入，改好后重新上传，不会留下半批数据。"""
        raw = await request.body()
        if len(raw) > 2_000_000:
            raise HubError(413, tr("文件太大", "File too large"))
        wrong, good = [], []
        for n, row in enumerate(read_sheet(raw), 2):
            try:
                good.append((n, Vehicle(**row)))
            except ValidationError as e:
                field = {v: k for k, v in COLUMNS.items()}.get(e.errors()[0]["loc"][0], "")
                wrong.append(tr(f"第 {n} 行：{field}不符合要求", f"Row {n} has an invalid {field} value"))
        if not wrong:
            try:
                with db():
                    for n, body in good:
                        try:
                            save_car(body)
                        except sqlite3.IntegrityError:
                            wrong.append(
                                tr(f"第 {n} 行：{body.plate} 的{TAKEN}", f"Row {n}, {body.plate}. {TAKEN}")
                            )
                    if wrong:
                        raise HubError(422, "")
            except HubError:
                pass
        if wrong:
            more = (
                tr(f"，另有 {len(wrong) - 5} 行", f", plus {len(wrong) - 5} more rows")
                if len(wrong) > 5
                else ""
            )
            raise HubError(422, tr("没有导入。", "Import failed. ") + tr("；", ". ").join(wrong[:5]) + more)
        note(
            db(),
            user.display,
            tr("批量导入车辆", "Imported vehicles"),
            tr(f"{len(good)} 辆", f"{len(good)} vehicles"),
        )
        return {"added": len(good)}

    @api.get("/vehicles.csv")
    async def cars_csv(user: Viewer):
        rows = ([c[k] if c[k] is not None else "" for k in COLUMNS.values()] for c in cars(user))
        return sheet(tr("车辆档案", "Vehicle records"), list(COLUMNS), rows)

    @api.post("/drivers", status_code=201)
    async def add_driver(user: Admin, body: Driver):
        v = body.model_dump()
        try:
            with db():
                key = (
                    db()
                    .execute(
                        f"INSERT INTO drivers ({', '.join(v)}) VALUES ({','.join('?' * len(v))})",
                        tuple(v.values()),
                    )
                    .lastrowid
                )
        except sqlite3.IntegrityError:
            raise HubError(
                409,
                tr(
                    "已有同名司机，请在名字后加上车队或工号区分",
                    "A driver with this name already exists. Add a fleet name or employee ID to distinguish them.",
                ),
            ) from None
        note(db(), user.display, tr("登记司机", "Registered driver"), body.name)
        return {"id": key}

    @api.put("/drivers/{key}")
    async def edit_driver(user: Admin, key: int, body: Driver):
        old, v = one("drivers", key, tr("这位司机", "Driver")), body.model_dump()
        try:
            with db():
                db().execute(
                    f"UPDATE drivers SET {', '.join(f'{k}=?' for k in v)} WHERE id=?", (*v.values(), key)
                )
                db().execute("UPDATE vehicles SET driver=? WHERE driver=?", (body.name, old["name"]))
        except sqlite3.IntegrityError:
            raise HubError(
                409,
                tr(
                    "已有同名司机，请在名字后加上车队或工号区分",
                    "A driver with this name already exists. Add a fleet name or employee ID to distinguish them.",
                ),
            ) from None
        note(db(), user.display, tr("修改司机", "Updated driver"), body.name)
        return {"ok": True}

    @api.delete("/drivers/{key}")
    async def drop_driver(user: Admin, key: int):
        old = one("drivers", key, tr("这位司机", "Driver"))
        if db().execute("SELECT 1 FROM vehicles WHERE driver=?", (old["name"],)).fetchone():
            raise HubError(
                409,
                tr(
                    "这位司机还绑着车，先给车辆换司机",
                    "This driver is assigned to a vehicle. Reassign the vehicle first.",
                ),
            )
        with db():
            db().execute("DELETE FROM drivers WHERE id=?", (key,))
        note(db(), user.display, tr("删除司机", "Deleted driver"), old["name"])
        return {"ok": True}

    # ---------- 告警中心 ----------

    def events_where(user, status, level, title, fleet, start, end, q):
        parts, args = (
            [f"a.vehicle_id IN {CARS_IN}", "a.started_at>=?", "a.started_at<?"],
            [user.scope, user.scope],
        )
        args += [day_start(start), day_start(end) + DAY]
        if status:
            parts.append("a.handled_at IS NULL" if status == "todo" else "a.handled_at IS NOT NULL")
        for column, value in (("a.level", level), ("a.title", title), ("v.fleet", fleet)):
            if value:
                parts.append(f"{column}=?")
                args.append(value)
        if q:
            parts.append(
                "(instr(lower(v.plate),lower(?)) OR instr(lower(a.driver),lower(?)) "
                "OR instr(lower(COALESCE(a.road,'')),lower(?)))"
            )
            args += [q] * 3
        return " AND ".join(parts), args

    def span(start: str | None, end: str | None, most: int = 93) -> tuple[str, str]:
        today = day_name(now_ms())
        try:
            first, last = _day(start) or today, _day(end) or today
        except ValueError as e:
            raise HubError(422, str(e)) from None
        if first > last:
            raise HubError(422, tr("结束日期要排在开始日期后面", "End date must not be before start date."))
        if (day_start(last) - day_start(first)) // DAY >= most:
            raise HubError(422, tr(f"一次最多查 {most} 天", f"Select a range of at most {most} days"))
        return first, last

    EVENT = ("a.id, a.vehicle_id, a.kind, a.title, a.level, a.detail, a.started_at, a.ended_at, a.count, a.late, a.lat, a.lon, "
             "a.speed, a.road, a.result, a.note, a.handled_at, a.handler, a.driver, v.plate, v.fleet")  # fmt: skip
    FROM = "FROM alarms a JOIN vehicles v ON v.id=a.vehicle_id WHERE"

    @api.get("/events")
    async def events(user: Viewer, start: str | None = None, end: str | None = None, status: str = "", level: str = "",
                     title: str = "", fleet: str = "", q: str = "", page: int = 1):  # fmt: skip
        first, last = span(start, end)
        where, args = events_where(user, status, level, title, fleet, first, last, q.strip())

        def read(con, now):
            total, todo = con.execute(
                f"SELECT COUNT(*), SUM(a.handled_at IS NULL) {FROM} {where}", args
            ).fetchone()
            rows = con.execute(
                f"SELECT {EVENT} {FROM} {where} ORDER BY a.started_at DESC, a.id DESC LIMIT 50 OFFSET ?",
                (*args, 50 * (max(1, min(page, 10_000)) - 1)),
            )
            plain, base = events_where(user, "", "", "", "", first, last, "")
            titles = con.execute(
                f"SELECT a.title, COUNT(*) AS n {FROM} {plain} GROUP BY a.title ORDER BY n DESC", base
            )
            return {"total": total, "todo": todo or 0, "items": [dict(r) for r in rows], "titles": [r["title"] for r in titles],
                    "start": first, "end": last}  # fmt: skip

        return await report(read)

    @api.get("/events.csv")
    async def events_csv(user: Viewer, start: str | None = None, end: str | None = None, status: str = "", level: str = "",
                         title: str = "", fleet: str = "", q: str = ""):  # fmt: skip
        first, last = span(start, end)
        where, args = events_where(user, status, level, title, fleet, first, last, q.strip())

        def read(con, now):
            return [
                (when(r["started_at"]), r["title"], r["level"], r["plate"], r["driver"], r["fleet"], r["road"] or "",
                 "" if r["speed"] is None else round(r["speed"]), r["detail"], r["result"] or tr("待处理", "Pending"), r["note"] or "",
                 r["handler"] or "", when(r["handled_at"]))
                for r in con.execute(f"SELECT {EVENT} {FROM} {where} ORDER BY a.started_at DESC LIMIT 50000", args)
            ]  # fmt: skip

        head = [
            tr("时间", "Time"),
            tr("告警", "Alert"),
            tr("级别", "Severity"),
            tr("车牌", "Plate"),
            tr("司机", "Driver"),
            tr("车队", "Fleet"),
            tr("道路", "Road"),
            tr("车速", "Speed (km/h)"),
            tr("说明", "Details"),
            tr("处理结果", "Outcome"),
            tr("备注", "Notes"),
            tr("处理人", "Handled by"),
            tr("处理时间", "Handled at"),
        ]
        return sheet(tr(f"告警记录 {first} 至 {last}", f"Alerts {first} to {last}"), head, await report(read))

    # ---------- 行程报表 ----------

    async def travelled(user, start, end, fleet, vehicle_id):
        first, last = span(start, end, 31)
        if vehicle_id is not None:
            car_of(user, vehicle_id)
        scope = user.scope
        if fleet:
            if not user.sees(fleet):
                raise HubError(404, tr("没有这个车队", "Fleet not found"))
            scope = pack([fleet])
        return (
            first,
            last,
            await report(
                trips.report, scope, day_start(first), day_start(last), app.state.hub.road, vehicle_id
            ),
        )

    @api.get("/trips")
    async def trip_report(user: Viewer, start: str | None = None, end: str | None = None, fleet: str = "",
                          vehicle_id: int | None = None):  # fmt: skip
        first, last, data = await travelled(user, start, end, fleet, vehicle_id)
        return data | {
            "start": first,
            "end": last,
            "count": len(data["trips"]),
            "trips": data["trips"][:1000],
        }

    @api.get("/trips.csv")
    async def trips_csv(user: Viewer, start: str | None = None, end: str | None = None, fleet: str = "",
                        vehicle_id: int | None = None, kind: Literal["trips", "cars"] = "trips"):  # fmt: skip
        first, last, data = await travelled(user, start, end, fleet, vehicle_id)
        if kind == "cars":
            head = [
                tr("车牌", "Plate"),
                tr("车队", "Fleet"),
                tr("司机", "Driver"),
                tr("出车天数", "Active days"),
                tr("行程数", "Trips"),
                tr("里程（公里）", "Distance (km)"),
                tr("行驶（小时）", "Driving time (h)"),
                tr("最高车速", "Top speed (km/h)"),
                tr("告警", "Alert"),
            ]
            rows = ((c["plate"], c["fleet"], c["driver"], c["days"], c["trips"], c["km"], round(c["minutes"] / 60, 1),
                     round(c["top_speed"]), c["events"]) for c in data["cars"])  # fmt: skip
            return sheet(tr(f"车辆汇总 {first} 至 {last}", f"Vehicle summary {first} to {last}"), head, rows)
        head = [
            tr("车牌", "Plate"),
            tr("车队", "Fleet"),
            tr("司机", "Driver"),
            tr("出发时间", "Departure time"),
            tr("出发道路", "Departure road"),
            tr("到达时间", "Arrival time"),
            tr("到达道路", "Arrival road"),
            tr("里程（公里）", "Distance (km)"),
            tr("用时（分钟）", "Duration (min)"),
            tr("最高车速", "Top speed (km/h)"),
        ]
        rows = ((t["plate"], t["fleet"], t["driver"], when(t["start_ts"]), t["start_road"], tr("行驶中", "In progress") if t["going"] else when(t["end_ts"]), t["end_road"],
                 t["km"], round((t["end_ts"] - t["start_ts"]) / 60_000), round(t["top_speed"])) for t in data["trips"])  # fmt: skip
        return sheet(tr(f"行程明细 {first} 至 {last}", f"Trips {first} to {last}"), head, rows)

    @api.get("/route")
    async def route(user: Viewer, vehicle_id: int, start: int, end: int):
        car_of(user, vehicle_id)
        if not 0 <= end - start <= DAY:
            raise HubError(422, tr("行程时间不对", "Invalid trip time range"))
        return {"path": trips.route(db(), vehicle_id, start, end)}

    # ---------- 电子围栏 ----------

    @api.get("/zones")
    async def zones(user: Viewer):
        since, out = midnight(now_ms()), []
        for r in db().execute("SELECT * FROM zones ORDER BY id").fetchall():
            fleets = json.loads(r["fleets"]) if r["fleets"] else None
            if user.fleets is not None and fleets is not None and not set(fleets) & set(user.fleets):
                continue
            here, seen = (
                db()
                .execute(
                    "SELECT COUNT(DISTINCT CASE WHEN left_at IS NULL THEN vehicle_id END), COUNT(*) FROM visits "
                    f"WHERE zone_id=? AND (left_at IS NULL OR left_at>=?) AND vehicle_id IN {CARS_IN}",
                    (r["id"], since, user.scope, user.scope),
                )
                .fetchone()
            )
            flags = {k: bool(r[k]) for k in ("on_enter", "on_leave", "enabled")}
            out.append(
                dict(r)
                | flags
                | {"points": json.loads(r["points"]), "fleets": fleets, "here": here, "seen": seen}
            )
        return out

    @api.get("/zones/{zid}/visits")
    async def visits(user: Viewer, zid: int):
        one("zones", zid, tr("这个围栏", "Geofence"))
        rows = db().execute(
            "SELECT s.id, s.vehicle_id, s.entered_at, s.left_at, v.plate, v.driver, v.fleet FROM visits s "
            f"JOIN vehicles v ON v.id=s.vehicle_id WHERE s.zone_id=? AND s.vehicle_id IN {CARS_IN} "
            "ORDER BY s.left_at IS NULL DESC, s.entered_at DESC LIMIT 200",
            (zid, user.scope, user.scope),
        )
        return [dict(r) for r in rows]

    def check_zone(user, body: ZoneBody, old: sqlite3.Row | None = None) -> None:
        if body.shape == "circle" and (len(body.points) != 1 or not body.radius):
            raise HubError(
                422,
                tr(
                    "圆形围栏需要一个圆心和半径",
                    "A circular geofence requires one center point and a radius.",
                ),
            )
        if body.shape == "polygon" and len(body.points) < 3:
            raise HubError(
                422, tr("多边形围栏至少要 3 个点", "A polygon geofence requires at least 3 points.")
            )
        mine = user.fleets
        if mine is not None:
            before = json.loads(old["fleets"]) if old and old["fleets"] else None
            for fleets in [body.fleets] + ([before] if old else []):
                if fleets is None or not set(fleets) <= set(mine):
                    raise HubError(
                        403,
                        tr("只能管理自己车队的围栏", "You can manage geofences for your own fleets only."),
                    )

    def store_zone(body: ZoneBody, previous: sqlite3.Row | None = None) -> int:
        v = body.model_dump() | {"points": json.dumps(body.points), "fleets": pack(body.fleets)}
        v["radius"] = body.radius if body.shape == "circle" else None
        con, now = db(), now_ms()
        with con:
            if previous is None:
                zid = con.execute(
                    f"INSERT INTO zones ({', '.join(v)}) VALUES ({','.join('?' * len(v))})", tuple(v.values())
                ).lastrowid
            else:
                zid = previous["id"]
                con.execute(
                    f"UPDATE zones SET {', '.join(f'{k}=?' for k in v)} WHERE id=?", (*v.values(), zid)
                )
            app.state.hub.watch.settle(zid, now, midnight(now), previous=dict(previous) if previous else None)
        return zid

    @api.post("/zones", status_code=201)
    async def add_zone(user: Dispatcher, body: ZoneBody):
        check_zone(user, body)
        zid = store_zone(body)
        note(db(), user.display, tr("新建围栏", "Created geofence"), body.name)
        return {"id": zid}

    @api.put("/zones/{zid}")
    async def edit_zone(user: Dispatcher, zid: int, body: ZoneBody):
        previous = one("zones", zid, tr("这个围栏", "Geofence"))
        check_zone(user, body, previous)
        store_zone(body, previous)
        note(db(), user.display, tr("修改围栏", "Updated geofence"), body.name)
        return {"ok": True}

    @api.delete("/zones/{zid}")
    async def drop_zone(user: Dispatcher, zid: int):
        old = one("zones", zid, tr("这个围栏", "Geofence"))
        if user.fleets is not None and (
            not old["fleets"] or not set(json.loads(old["fleets"])) <= set(user.fleets)
        ):
            raise HubError(
                403, tr("只能管理自己车队的围栏", "You can manage geofences for your own fleets only.")
            )
        with db():
            db().execute("DELETE FROM zones WHERE id=?", (zid,))
            app.state.hub.watch.settle(zid, now_ms(), 0)
        note(db(), user.display, tr("删除围栏", "Deleted geofence"), old["name"])
        return {"ok": True}

    # ---------- 告警规则 ----------

    @api.get("/rules")
    async def rules(user: Viewer):
        return [
            r | {"limits": {k: v[1:] for k, v in SPECS[kind][3].items()}}
            for kind, r in app.state.hub.watch.rules.items()
        ]

    @api.put("/rules/{kind}")
    async def edit_rule(user: Admin, kind: str, body: RuleBody):
        if kind not in SPECS:
            raise HubError(404, tr("没有这条规则", "Rule not found"))
        spec = SPECS[kind][3]
        if set(body.params) != set(spec):
            raise HubError(422, tr("规则参数不完整", "Rule parameters are incomplete."))
        for k, value in body.params.items():
            low, high = spec[k][1:]
            if not low <= value <= high:
                raise HubError(
                    422,
                    tr(f"数值要在 {low:g} 到 {high:g} 之间", f"Enter a value between {low:g} and {high:g}"),
                )
        if kind == "cold" and body.params["low"] >= body.params["high"]:
            raise HubError(
                422,
                tr("最低温度要低于最高温度", "Minimum temperature must be lower than maximum temperature."),
            )
        now, watch = now_ms(), app.state.hub.watch
        with db():
            db().execute(
                "INSERT OR REPLACE INTO rules VALUES (?,?,?,?,?)",
                (kind, body.enabled, body.level, json.dumps(body.params), pack(body.fleets)),
            )
            watch.load()
            for a in db().execute(
                "SELECT a.vehicle_id, v.fleet FROM alarms a JOIN vehicles v ON v.id=a.vehicle_id "
                "WHERE a.kind=? AND a.ended_at IS NULL", (kind,)
            ).fetchall():  # fmt: skip
                if not watch.rule(kind, a["fleet"]):  # 规则关掉后，没人再来结束它
                    app.state.hub._close(a["vehicle_id"], kind, now)
        if kind == "tired":
            watch.stint.clear()
        note(
            db(),
            user.display,
            tr("修改告警规则", "Updated alert rule"),
            SPECS[kind][0],
            tr("启用", "Enabled") if body.enabled else tr("停用", "Disabled"),
        )
        return {"ok": True}

    # ---------- 账号 ----------

    @api.get("/users")
    async def users(user: Admin):
        rows = db().execute(
            "SELECT id, name, display, role, fleets, active, last_login FROM users ORDER BY id"
        )
        return [
            dict(r)
            | {"fleets": json.loads(r["fleets"]) if r["fleets"] else None, "active": bool(r["active"])}
            for r in rows
        ]

    def check_account(body: Account) -> Fleets:
        if body.role == "admin":
            return None
        if body.fleets == []:
            raise HubError(422, tr("至少选一个车队", "Select at least one fleet."))
        return body.fleets

    @api.post("/users", status_code=201)
    async def add_user(user: Admin, body: Account):
        fleets = check_account(body)
        if not body.password:
            raise HubError(
                422, tr("请设置初始密码，至少 8 位", "Set an initial password of at least 8 characters.")
            )
        secret = await asyncio.to_thread(auth.lock, body.password)
        uid = app.state.auth.add(body.name, body.display, secret, body.role, fleets)
        note(db(), user.display, tr("新建账号", "Created account"), body.name)
        return {"id": uid}

    @api.put("/users/{uid}")
    async def edit_user(user: Admin, uid: int, body: Account):
        fleets, old = check_account(body), one("users", uid, tr("这个账号", "Account"))
        if uid == user.id and (body.role != "admin" or not body.active):
            raise HubError(
                409,
                tr(
                    "不能停用自己，也不能取消自己的管理员身份",
                    "You cannot disable your own account or remove your own administrator role.",
                ),
            )
        secret = await asyncio.to_thread(auth.lock, body.password) if body.password else old["secret"]
        try:
            with db():
                db().execute(
                    "UPDATE users SET name=?, display=?, role=?, fleets=?, active=?, secret=? WHERE id=?",
                    (body.name, body.display, body.role, pack(fleets), body.active, secret, uid),
                )
                # 权限变了就让他重新登录，正在看的页面也会停下
                same = (old["role"], old["fleets"], bool(old["active"])) == (
                    body.role,
                    pack(fleets),
                    body.active,
                )
                if not same or body.password:
                    db().execute("DELETE FROM logins WHERE user_id=? AND hash<>?", (uid, user.login))
        except sqlite3.IntegrityError:
            raise HubError(409, tr("这个账号名已经有人用了", "This username is already in use")) from None
        note(
            db(),
            user.display,
            tr("修改账号", "Updated account"),
            body.name,
            tr("重设了密码", "Password reset") if body.password else "",
        )
        return {"ok": True}

    # ---------- 开放接口和推送 ----------

    @api.get("/keys")
    async def keys(user: Admin):
        rows = db().execute("SELECT id, name, hint, fleets, created_at, last_used FROM keys ORDER BY id")
        return [dict(r) | {"fleets": json.loads(r["fleets"]) if r["fleets"] else None} for r in rows]

    @api.post("/keys", status_code=201)
    async def add_key(user: Admin, body: KeyBody):
        key = "viot_" + secrets.token_urlsafe(27)
        with db():
            db().execute(
                "INSERT INTO keys (name, hash, hint, fleets, created_at) VALUES (?,?,?,?,?)",
                (body.name, auth.digest(key), key[:9], pack(body.fleets), now_ms()),
            )
        note(db(), user.display, tr("新建接口密钥", "Created API key"), body.name)
        return {"key": key}  # 完整密钥就给这一回，库里留的是摘要

    @api.delete("/keys/{key}")
    async def drop_key(user: Admin, key: int):
        old = one("keys", key, tr("这个密钥", "API key"))
        with db():
            db().execute("DELETE FROM keys WHERE id=?", (key,))
        note(db(), user.display, tr("作废接口密钥", "Revoked API key"), old["name"])
        return {"ok": True}

    @api.get("/hooks")
    async def hooks(user: Admin):
        rows = db().execute(
            "SELECT h.*, SUM(o.status='done') AS done, SUM(o.status='wait') AS wait, SUM(o.status='failed') AS failed "
            "FROM hooks h LEFT JOIN outbox o ON o.hook_id=h.id GROUP BY h.id ORDER BY h.id"
        )
        flags = ("serious_only", "active")
        recent = db().execute(
            "SELECT o.id, o.title, o.status, o.tries, o.answer, o.created_at, h.name FROM outbox o "
            "JOIN hooks h ON h.id=o.hook_id ORDER BY o.id DESC LIMIT 30"
        )
        return {
            "hooks": [dict(r) | {k: bool(r[k]) for k in flags} | {k: r[k] or 0 for k in ("done", "wait", "failed")} for r in rows],
            "recent": [dict(r) for r in recent],
        }  # fmt: skip

    @api.post("/hooks", status_code=201)
    async def add_hook(user: Admin, body: Hook):
        with db():
            key = (
                db()
                .execute(
                    "INSERT INTO hooks (name, url, secret, serious_only, active) VALUES (?,?,?,?,?)",
                    (body.name, body.url, secrets.token_hex(20), body.serious_only, body.active),
                )
                .lastrowid
            )
        note(db(), user.display, tr("新建推送", "Created webhook"), body.name, body.url)
        return {"id": key}

    @api.put("/hooks/{key}")
    async def edit_hook(user: Admin, key: int, body: Hook):
        old = one("hooks", key, tr("这个推送", "Webhook"))
        with db():
            # 发送中、停用期间及等待重试的消息都处于 wait，不能随地址改投。
            if (
                old["url"] != body.url
                and db()
                .execute("SELECT 1 FROM outbox WHERE hook_id=? AND status='wait' LIMIT 1", (key,))
                .fetchone()
            ):
                raise HubError(
                    409,
                    tr(
                        "还有消息待送达，不能修改接收地址。请等发送结束或新建推送。",
                        "Messages are still pending. Wait for delivery or create a new webhook before changing the URL.",
                    ),
                )
            db().execute(
                "UPDATE hooks SET name=?, url=?, serious_only=?, active=? WHERE id=?",
                (body.name, body.url, body.serious_only, body.active, key),
            )
        note(db(), user.display, tr("修改推送", "Updated webhook"), body.name, body.url)
        return {"ok": True}

    @api.delete("/hooks/{key}")
    async def drop_hook(user: Admin, key: int):
        old = one("hooks", key, tr("这个推送", "Webhook"))
        with db():
            db().execute("DELETE FROM hooks WHERE id=?", (key,))
        note(db(), user.display, tr("删除推送", "Deleted webhook"), old["name"])
        return {"ok": True}

    @api.post("/hooks/{key}/test")
    async def try_hook(user: Admin, key: int):
        h = one("hooks", key, tr("这个推送", "Webhook"))
        body = json.dumps(
            {"title": tr("连通测试", "Connection test"), "time": when(now_ms())}, ensure_ascii=False
        ).encode()
        good, answer = await asyncio.to_thread(push.send, h["url"], h["secret"], body)
        return {"ok": good, "answer": answer}

    # ---------- 日志和设置 ----------

    @api.get("/audit")
    async def audit(user: Admin, q: str = "", page: int = 1):
        where = "WHERE instr(lower(who||' '||action||' '||target||' '||detail), lower(?))"
        rows = (
            db()
            .execute(
                f"SELECT * FROM audit {where} ORDER BY id DESC LIMIT 50 OFFSET ?",
                (q.strip(), 50 * (max(1, min(page, 10_000)) - 1)),
            )
            .fetchall()
        )
        total = db().execute(f"SELECT COUNT(*) FROM audit {where}", (q.strip(),)).fetchone()[0]
        return {"items": [dict(r) for r in rows], "total": total}

    @api.get("/settings")
    async def settings(user: Admin):
        size = (
            db().execute("SELECT page_count*page_size FROM pragma_page_count, pragma_page_size").fetchone()[0]
        )
        return {
            "brand": setting(db(), "brand", tr("车联网运营平台", "Fleet Operations")),
            "keep_days": int(setting(db(), "keep_days", "90")),
            "size": size,
        }

    @api.put("/settings")
    async def save_settings(user: Admin, body: SettingsBody):
        with db():
            put_setting(db(), "brand", re.sub(r"\s+", " ", body.brand))
            put_setting(db(), "keep_days", body.keep_days)
        note(
            db(),
            user.display,
            tr("修改平台设置", "Updated platform settings"),
            "",
            tr(
                f"名称 {body.brand}，轨迹保留 {body.keep_days} 天",
                f"Name {body.brand}, track retention {body.keep_days} days",
            ),
        )
        return {"ok": True}
