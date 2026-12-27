"""演示用的车队仿真：车沿真实路网行驶，会等红灯、过弯减速、停靠装卸，驾驶事件与路况和时段有关。

所有车辆、人员和事件都是虚构的。中文版车牌含字母 I，英文版使用带连字符的演示编号。
"""

from __future__ import annotations

import heapq
import itertools
import json
import math
import random
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from viot.jt808 import CST, Event, Location
from viot.locale import EN
from viot.locale import t as tr

from .routes import RouteFile

GRAPH = Path(__file__).with_name(tr("graph.json", "graph-sg.json"))
KX = 111_320 * math.cos(math.radians(1.311 if EN else 30.25))
TICK = 2  # 仿真步长，秒

EAST, WEST = tr("城配一队", "East Delivery"), tr("城配二队", "West Delivery")
COLD, SHUTTLE = tr("冷链运输", "Cold Chain"), tr("定制客运", "Shuttle Services")
FLEETS = {
    EAST: {
        "model": tr("比亚迪 T5 纯电厢货", "BYD T5 Electric Box Truck"),
        "limit": 70,
        "count": 11,
        "stay": (240, 900),
        "soc": True,
    },
    WEST: {
        "model": tr("福田欧马可 4.2 米厢货", "Foton Aumark 4.2 m Box Truck"),
        "limit": 70,
        "count": 9,
        "stay": (300, 1000),
    },
    COLD: {
        "model": tr("江铃顺达冷藏车", "JMC Shunda Refrigerated Truck"),
        "limit": 70,
        "count": 8,
        "stay": (420, 1200),
        "cold": True,
    },
    SHUTTLE: {
        "model": tr("宇通 ZK6826 客车", "Yutong ZK6826 Coach"),
        "limit": 60,
        "count": 8,
        "stay": (40, 150),
    },
}
DRIVERS = (
    [
        "Adrian Tan",
        "Grace Lim",
        "Marcus Lee",
        "Daniel Koh",
        "Evelyn Goh",
        "Ravi Kumar",
        "Lisa Wong",
        "Eric Ng",
        "Siti Noor",
        "Peter Ong",
        "Victor Chua",
        "Jason Ho",
        "Priya Nair",
        "Wei Chen",
        "Julian Low",
        "Irene Lau",
        "Ethan Tan",
        "Arun Das",
        "Tessa Yeo",
        "Irfan Ali",
        "Robin Ang",
        "Alex Loh",
        "Ivy Chan",
        "David Foo",
        "Anna Tay",
        "Raymond Teo",
        "Owen Tan",
        "Asha Patel",
        "Jack Lau",
        "Kevin Lim",
        "Clara Sim",
        "Ken Yap",
        "Joel Lin",
        "Hana Aziz",
        "Simon Wu",
        "Wendy Soh",
    ]
    if EN
    else [
        "陈建国",
        "王海峰",
        "李志强",
        "周国平",
        "吴文斌",
        "徐立新",
        "孙大伟",
        "朱永康",
        "胡晓东",
        "郭振华",
        "林庆丰",
        "何正明",
        "高卫东",
        "罗俊杰",
        "郑少华",
        "梁家辉",
        "谢志明",
        "宋国栋",
        "唐明亮",
        "许建军",
        "韩雪松",
        "冯立群",
        "邓志勇",
        "曹国庆",
        "彭卫国",
        "曾祥林",
        "肖建平",
        "田永胜",
        "董学军",
        "潘志刚",
        "袁世杰",
        "蔡文涛",
        "余海波",
        "杜春生",
        "叶振东",
        "程国强",
    ]
)


def dist(a, b) -> float:
    return math.hypot((b[0] - a[0]) * KX, (b[1] - a[1]) * 111_320)


def bearing(a, b) -> float:
    return math.degrees(math.atan2((b[0] - a[0]) * KX, (b[1] - a[1]) * 111_320)) % 360


class Net:
    def __init__(self, path: Path, data: dict | None = None):
        d = data if data is not None else json.loads(path.read_text())
        self.nodes = d["nodes"]
        self.next = defaultdict(list)
        self.known = {}
        for a, b, kmh, name, level, mid in d["edges"]:
            pts = [self.nodes[a], *mid, self.nodes[b]]
            size = sum(dist(p, q) for p, q in itertools.pairwise(pts))
            self.next[a].append((b, size, kmh, level, pts))

    def route(self, start: int, goal: int):
        """A* 找用时最短的路。每辆车天天跑同样几个点，算过的留着用。"""
        if (start, goal) in self.known:
            return self.known[start, goal]
        end, key = self.nodes[goal], (start, goal)
        best, prev, heap = {start: 0.0}, {}, [(0.0, start)]
        while heap:
            _, n = heapq.heappop(heap)
            if n == goal:
                break
            for e in self.next[n]:
                cost = best[n] + e[1] / e[2] + 0.12  # 每过一个路口略加代价，少走碎路
                if cost < best.get(e[0], 1e18):
                    best[e[0]] = cost
                    prev[e[0]] = (n, e)
                    heapq.heappush(heap, (cost + dist(self.nodes[e[0]], end) / 80, e[0]))
        out = []
        while goal != start:
            if goal not in prev:
                raise ValueError("演示路线的起终点不可达")
            goal, e = prev[goal]
            out.append(e)
        self.known[key] = out[::-1]
        return self.known[key]


class Car:
    def __init__(self, world: World, i: int, fleet: str, plate: str, driver: str):
        self.world, self.fleet, self.plate, self.driver = world, fleet, plate, driver
        self.spec = FLEETS[fleet]
        self.phone = f"1260571{1000 + i * 37:04d}"  # 126 号段没有启用，不会是谁的真号码
        rnd = self.rnd = random.Random(i * 7919 + world.seed)
        self.pace, self.punch = rnd.uniform(0.86, 1.02), rnd.uniform(0.75, 1.05)
        self.risk = rnd.choice([0.3, 0.5, 0.7, 1, 1, 1.4, 2.6])  # 驾驶习惯，长期不变
        self.shift = rnd.uniform(5.3, 8.3) if fleet != COLD else rnd.uniform(3.5, 7)
        self.noon = rnd.uniform(11.1, 13)
        self.end = self.shift + rnd.uniform(11.5, 14)
        self.mileage = rnd.uniform(18_000, 96_000)
        self.energy = rnd.uniform(82, 98) if self.spec.get("soc") else rnd.uniform(45, 75)
        self.floor = rnd.uniform(34, 88)
        self.temp = rnd.uniform(-19.5, -17.5)
        self.at = world.depots[fleet]
        self.stops = [world.rnd.choice(world.places) for _ in range(rnd.randint(5, 8))]
        if len(set(self.stops)) == 1:
            self.stops[-1] = rnd.choice([p for p in world.places if p != self.stops[0]])
        self.step_no, self.legs = 0, 4 if fleet == SHUTTLE else 6
        self.speed, self.wait, self.parked = 0.0, 0.0, True
        self.path, self.cum, self.caps, self.along, self.k, self.c = [], [], [], 0.0, 0, 0
        self.pos, self.heading = world.net.nodes[self.at], 90.0
        self.signal, self.queue = 27, []
        self.working = self.lunch = False

    def next_stop(self, at: int, step: int) -> tuple[int, int]:
        for _ in self.stops:
            goal, step = self.stops[step % len(self.stops)], step + 1
            if goal != at:
                return goal, step
        raise ValueError("演示车辆至少需要两个不同停靠点")

    def plan(self):
        goal, self.step_no = self.next_stop(self.at, self.step_no)
        rnd = self.rnd
        edges = self.world.net.route(self.at, goal)
        self.path, self.cum, self.caps = [edges[0][4][0]], [0.0], []
        limits = []
        for n, (_, _, kmh, level, pts) in enumerate(edges):
            jam = self.world.jam(level)
            for q in pts[1:]:
                self.cum.append(self.cum[-1] + dist(self.path[-1], q))
                self.path.append(q)
                limits.append(min(kmh, self.spec["limit"]) * self.pace * jam / 3.6)
            # 高架和快速路没有红绿灯
            if level <= 3 and n < len(edges) - 1 and rnd.random() < (0.055 if level < 3 else 0.075):
                self.caps.append((self.cum[-1], 0.0, rnd.uniform(8, 55)))
        self.limits = limits
        for i in range(1, len(self.path) - 1):
            turn = abs(
                (bearing(self.path[i], self.path[i + 1]) - bearing(self.path[i - 1], self.path[i]) + 180)
                % 360
                - 180
            )
            if turn > 25:
                self.caps.append((self.cum[i], max(3.5, 14 - turn / 9), 0))
        self.caps.sort()
        self.caps.append((self.cum[-1], 0.0, -1))
        self.along, self.k, self.c = 0.0, 0, 0
        self.goal = goal
        self.parked = False

    def move(self, hour: float) -> None:
        """前进一个步长。"""
        rnd = self.rnd
        if self.spec.get("cold"):
            target = -13.5 if self.parked and self.working else -18.6  # 装卸开门会回温
            self.temp += (target - self.temp) * (0.004 if self.parked else 0.012) + rnd.gauss(0, 0.02)
        if self.wait > 0:
            self.wait -= TICK
            self.speed = 0.0
            if self.parked and self.spec.get("soc") and self.energy < self.floor:
                self.energy += 0.022 * TICK  # 停靠时补电
            return
        if self.parked:
            if not self.working:
                return
            self.plan()
        cruise = self.limits[self.k] * (1 + 0.06 * math.sin(self.along / 170 + self.risk))
        for at, v, _ in self.caps[self.c : self.c + 4]:
            gap = at - self.along
            if gap > 260:
                break
            cruise = min(cruise, math.sqrt(v * v + 2 * 1.3 * max(0.0, gap - 1)))
        self.speed += max(
            -2.6 * TICK, min((1.25 - self.speed * 0.04) * self.punch * TICK, cruise - self.speed)
        )
        self.speed = max(self.speed, 0.8)
        gone = self.speed * TICK
        self.along = min(self.along + gone, self.cum[-1])
        self.mileage += gone / 1000
        self.energy -= gone / 1000 * (0.28 if self.spec.get("soc") else 0.13)
        if self.energy < 12:
            self.energy = 88.0 if self.spec.get("soc") else 70.0  # 补能
        while self.k < len(self.limits) - 1 and self.cum[self.k + 1] < self.along:
            self.k += 1
        a, b = self.path[self.k], self.path[self.k + 1]
        t = (self.along - self.cum[self.k]) / max(0.1, self.cum[self.k + 1] - self.cum[self.k])
        self.pos = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        self.heading = bearing(a, b)
        while self.c < len(self.caps) and self.caps[self.c][0] - self.along < 1.6:
            _, v, hold = self.caps[self.c]
            self.c += 1
            if hold < 0:
                self.at, self.parked, self.speed = self.goal, True, 0.0
                low, high = self.spec["stay"]
                self.wait = rnd.uniform(low, high) * self.world.stay
                if self.step_no % self.legs == 0:  # 跑几趟就回一次长停：客车换班次，货车等装车
                    self.wait += rnd.uniform(1260, 2100)
                if self.noon < hour < self.noon + 1.5 and not self.lunch:
                    self.lunch, self.wait = True, self.wait + rnd.uniform(1500, 3000)
            elif hold:
                self.speed, self.wait = 0.0, hold

    def risky(self, hour: float) -> Event | None:
        """按时段、车速和驾驶习惯决定此刻有没有触发主动安全事件。"""
        kmh = self.speed * 3.6
        if kmh < 15 or self.rnd.random() > self.risk * TICK / 3600 * 0.55:
            return None
        tired = 1.6 if 12.5 < hour < 15 or hour > 19 or hour < 6 else 0.35
        pool = {("dsm", 1): tired, ("dsm", 2): 1.1, ("dsm", 3): 0.6, ("dsm", 4): 1.2}
        if kmh > 28:
            pool |= {("adas", 1): 0.6, ("adas", 3): 1.3}
        if kmh > 48:
            pool |= {("adas", 2): 1.2}
        source, code = self.rnd.choices(list(pool), list(pool.values()))[0]
        serious = (source, code) in {("dsm", 1), ("adas", 1)} or self.rnd.random() < 0.12
        return Event(source, code, 2 if serious else 1, 0)

    def running(self) -> bool:
        """发动机开没开。客车快发车时先打火，个别司机停车从不熄火。"""
        waiting = self.fleet == SHUTTLE and self.wait < 300 or self.risk > 2
        return not self.parked or self.working and waiting

    def location(self, ts: int, events=()) -> Location:
        rnd = self.rnd
        self.signal = max(17, min(31, self.signal + rnd.choice([-1, 0, 0, 1])))
        soc = round(self.energy) if self.spec.get("soc") else None
        # 定位误差约 1 到 2 米
        jitter = 0 if self.parked else 1.2
        return Location(
            0, 0b10 | self.running(),
            self.pos[1] + rnd.gauss(0, jitter) / 111_320, self.pos[0] + rnd.gauss(0, jitter) / KX,
            12, self.speed * 3.6, int(self.heading), ts, self.mileage,
            None if soc is not None else round(self.energy, 1), self.signal, rnd.randint(14, 22),
            round(self.temp) if self.spec.get("cold") else None, soc, list(events),
        )  # fmt: skip


class World:
    def __init__(self, seed: int, route_file: RouteFile | None = None):
        self.seed, self.rnd = seed, random.Random(seed)
        self.route_file = route_file or RouteFile(GRAPH)
        self.net = Net(self.route_file.path, self.route_file.data)
        self.hour, self.stay = 0.0, 1.0
        if self.route_file.data is not None:
            self.places = list(self.route_file.data["stops"])
            self.depots = dict(self.route_file.data["depots"])
        else:
            self._local_stations()
        self.cars, names = [], iter(DRIVERS)
        prefix = {EAST: "EV", WEST: "VN", COLD: "CC", SHUTTLE: "SH"}
        for fleet, spec in FLEETS.items():
            for _ in range(spec["count"]):
                i = len(self.cars)
                n = 1000 + (i * 2713 + 846) % 9000
                if EN:
                    plate = f"{prefix[fleet]}-{n}"
                else:
                    plate = f"浙A·DI{n}" if spec.get("soc") else f"浙A·I{n}"
                self.cars.append(Car(self, i, fleet, plate, next(names)))

    def _local_stations(self):
        west, south, east, north = (103.77, 1.272, 103.922, 1.36) if EN else (120.105, 30.19, 120.275, 30.315)
        inner = [
            i for i, (x, y) in enumerate(self.net.nodes)
            if west < x < east and south < y < north and len(self.net.next[i]) >= 2
        ]  # fmt: skip
        self.places = self.rnd.sample(inner, 90)

        def near(x, y):
            return min(inner, key=lambda i: dist(self.net.nodes[i], (x, y)))

        self.depots = {
            EAST: near(103.902, 1.332), WEST: near(103.786, 1.309),
            COLD: near(103.864, 1.346), SHUTTLE: near(103.848, 1.293),
        } if EN else {
            EAST: near(120.245, 30.292), WEST: near(120.125, 30.305),
            COLD: near(120.225, 30.198), SHUTTLE: near(120.205, 30.250),
        }  # fmt: skip

    def jam(self, level: int) -> float:
        """早晚高峰车速下降，主干道更明显。"""
        peak = max(math.exp(-(((self.hour - 8.2) / 0.9) ** 2)), math.exp(-(((self.hour - 17.8) / 1.1) ** 2)))
        return 1 - peak * (0.42 if level >= 3 else 0.28) * self.rnd.uniform(0.6, 1)

    def clock(self, ts: int) -> None:
        t = datetime.fromtimestamp(ts / 1000, CST)
        self.hour = t.hour + t.minute / 60
