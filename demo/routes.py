"""公开演示只加载显式指定的模拟输入，不下载或保存第三方道路数据。"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import date
from itertools import combinations
from pathlib import Path

from viot.geo import metres

LOCAL_GRAPH = Path(__file__).with_name("graph.json")
FLEET_NAMES = {"城配一队", "城配二队", "冷链运输", "定制客运"}


@dataclass(frozen=True)
class RouteFile:
    path: Path
    data: dict | None = None


def load_routes(*, hosted: bool = False) -> RouteFile:
    """字段记录审核结论，不替代提供商授权；未配置时公开模式拒绝回退旧路网。"""
    setting = os.environ.get("VIOT_ROUTE_FILE", "").strip()
    if not setting:
        if hosted:
            raise SystemExit("公开演示需要 VIOT_ROUTE_FILE 指向指定的杭州模拟路线，未重建演示库。")
        return RouteFile(LOCAL_GRAPH)
    path = Path(setting).expanduser().resolve()
    if path == LOCAL_GRAPH.resolve():
        raise SystemExit("VIOT_ROUTE_FILE 不能使用原 demo/graph.json，未重建演示库。")
    try:
        if path.stat().st_size > 10_000_000:
            raise ValueError("路线文件超过 10 MB")
        data = json.loads(path.read_text(encoding="utf-8"))
        validate_routes(data)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError) as exc:
        raise SystemExit(f"VIOT_ROUTE_FILE 无效：{exc}。未重建演示库。") from exc
    return RouteFile(path, data)


def validate_routes(data: dict) -> None:
    def require(ok, message):
        if not ok:
            raise ValueError(message)

    require(isinstance(data, dict), "路线根节点必须为对象")
    require(data.get("coordinate_system") == "CGCS2000", "坐标必须明确为 CGCS2000")
    require(data.get("coordinate_order") == "lon,lat", "坐标顺序必须为 lon,lat")
    source = data.get("source")
    require(isinstance(source, dict), "缺少来源与审核记录")
    for key in ("provider", "description", "license", "reviewed_by", "reviewed_at"):
        require(isinstance(source.get(key), str) and source[key].strip(), f"来源缺少 {key}")
    date.fromisoformat(source["reviewed_at"])
    require(
        not any(word in json.dumps(source).casefold() for word in ("openstreetmap", "overpass", '"osm"')),
        "公开路线不能沿用原 OSM 来源",
    )
    nodes, names, edges = data.get("nodes"), data.get("names"), data.get("edges")
    require(isinstance(nodes, list) and 2 <= len(nodes) <= 20_000, "路线需要 2 至 20000 个节点")
    require(isinstance(names, list) and names and all(isinstance(n, str) for n in names), "道路名称格式无效")
    require(isinstance(edges, list) and 2 <= len(edges) <= 100_000, "路线边数量无效")

    def point(p):
        return (
            isinstance(p, list)
            and len(p) == 2
            and all(type(v) in (int, float) and math.isfinite(v) for v in p)
            and 120.0 <= p[0] <= 120.4
            and 30.1 <= p[1] <= 30.4
        )

    def node(i):
        return type(i) is int and 0 <= i < len(nodes)

    require(all(point(p) for p in nodes), "节点必须是杭州演示范围内的有效经纬度")
    ahead, back = [set() for _ in nodes], [set() for _ in nodes]
    for edge in edges:
        require(isinstance(edge, list) and len(edge) == 6, "路线边格式无效")
        a, b, speed, name, level, mid = edge
        require(node(a) and node(b) and a != b, "路线边必须连接不同有效节点")
        require(
            type(speed) in (int, float) and math.isfinite(speed) and 0 < speed <= 130,
            "路线速度必须在 0 至 130 km/h 之间",
        )
        require(type(name) is int and 0 <= name < len(names), "道路名称索引无效")
        require(type(level) is int and 0 <= level <= 5, "道路等级无效")
        require(isinstance(mid, list) and all(point(p) for p in mid), "路线折线坐标无效")
        require(any(p != nodes[a] for p in [*mid, nodes[b]]), "路线边不能为零长度")
        ahead[a].add(b)
        back[b].add(a)
    stops, depots = data.get("stops"), data.get("depots")
    require(
        isinstance(stops, list) and 2 <= len(stops) <= 90 and all(node(i) for i in stops),
        "需要 2 至 90 个有效停靠点",
    )
    require(len(set(stops)) == len(stops), "停靠点不得重复")
    require(
        isinstance(depots, dict) and set(depots) == FLEET_NAMES and all(node(i) for i in depots.values()),
        "需要为四支车队指定有效车场节点",
    )
    targets = set(stops) | set(depots.values())

    if "display" in data:
        require(data["display"] == "tianditu-drive-loop-v1", "不支持的路线显示方式")
        waypoints = data.get("waypoints")
        require(
            isinstance(waypoints, list)
            and len(waypoints) == 8
            and all(point(p) for p in waypoints)
            and len(set(map(tuple, waypoints))) == 8,
            "驾车环线需要 8 个不同的演示站点",
        )
        require(
            len(nodes) == len(edges) == 8
            and len(set(map(tuple, nodes))) == 8
            and all(edge[:2] == [i, (i + 1) % 8] for i, edge in enumerate(edges)),
            "仿真环线应由 8 条有序的单向边组成",
        )
        require(set(stops) == set(range(8)), "驾车环线必须开放全部 8 个站点供车队停靠")
        require(len(set(depots.values())) == 4, "驾车环线的四个车场不得重合")
        # 最大的两个不同围栏分别为 450 米限速区与 220 米车场。
        # 同时校验库内仿真坐标和地图途经点，七个围栏在两种坐标中都应独立。
        for points in (nodes, waypoints):
            centers = [[round(v, 5) for v in p] for p in points]
            require(
                all(metres(a[1], a[0], b[1], b[0]) > 450 + 220 for a, b in combinations(centers, 2)),
                "驾车环线站点需保持大于 670 米的围栏间距",
            )
        for a, b, _, _, _, mid in edges:
            x, y = nodes[a]
            dx, dy = nodes[b][0] - x, nodes[b][1] - y
            for px, py in mid:
                t = ((px - x) * dx + (py - y) * dy) / (dx**2 + dy**2)
                require(0 <= t <= 1 and math.hypot(px - x - t * dx, py - y - t * dy) < 1e-6, "进度点偏离环线")

    def reachable(graph):
        seen, pending = {stops[0]}, [stops[0]]
        while pending:
            for nxt in graph[pending.pop()]:
                if nxt not in seen:
                    seen.add(nxt)
                    pending.append(nxt)
        return seen

    require(targets <= reachable(ahead) & reachable(back), "停靠点与车场必须双向可达")
