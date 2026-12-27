"""把 OpenStreetMap 原始数据加工成演示用的本地地图和路网。

用法：uv run python -m demo.city <原始数据目录>
目录里要有 roads、water、green、places、buildings 五个 Overpass JSON（out geom）。
产物：web/city/*.json（页面用）和 demo/graph.json（车辆寻路用）。
数据 © OpenStreetMap 贡献者，按 ODbL 使用，页面上保留署名。
"""

import itertools
import json
import math
import re
import sys
import zlib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOX = (120.08, 30.17, 120.30, 30.33)
KX = 111_320 * math.cos(math.radians(30.25))
CLASS = {"motorway": 5, "trunk": 4, "primary": 3, "secondary": 2, "tertiary": 1}
KMH = {5: 80, 4: 70, 3: 60, 2: 50, 1: 40}
CORES = [(120.212, 30.246, 1.0), (120.165, 30.270, 0.7), (120.207, 30.208, 0.75), (120.10, 30.29, 0.45)]


def ring(geom):
    return [[round(p["lon"], 5), round(p["lat"], 5)] for p in geom if p]


def thin(line, tol):
    """道格拉斯-普克抽稀，tol 单位是米。"""
    if len(line) < 3:
        return line
    keep, stack = {0, len(line) - 1}, [(0, len(line) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = line[a]
        dx, dy = (line[b][0] - ax) * KX, (line[b][1] - ay) * 111_320
        size = math.hypot(dx, dy)
        best, at = tol, None
        for i in range(a + 1, b):
            px, py = (line[i][0] - ax) * KX, (line[i][1] - ay) * 111_320
            d = abs(px * dy - py * dx) / size if size else math.hypot(px, py)
            if d > best:
                best, at = d, i
        if at:
            keep.add(at)
            stack += [(a, at), (at, b)]
    return [line[i] for i in sorted(keep)]


def area(r):
    return abs(sum((a[0] * b[1] - b[0] * a[1]) for a, b in itertools.pairwise(r))) / 2 * KX * 111_320


def join(ways):
    """把关系里首尾相接的线段拼成闭合环。"""
    ways, rings = [w for w in ways if len(w) > 1], []
    while ways:
        cur = ways.pop()
        while cur[0] != cur[-1]:
            for i, w in enumerate(ways):
                if w[0] == cur[-1]:
                    cur = cur + w[1:]
                elif w[-1] == cur[-1]:
                    cur = cur + w[-2::-1]
                else:
                    continue
                ways.pop(i)
                break
            else:
                break
        if len(cur) > 3 and cur[0] == cur[-1]:
            rings.append(cur)
    return rings


def polygons(elements, tol, least):
    for e in elements:
        if e["type"] == "way":
            outers, inners = [ring(e["geometry"])], []
        else:
            parts = defaultdict(list)
            for m in e.get("members", []):
                if m.get("geometry"):
                    parts[m.get("role") or "outer"].append(ring(m["geometry"]))
            outers, inners = join(parts["outer"]), join(parts["inner"])
        for o in outers:
            if len(o) < 4 or o[0] != o[-1] or area(o) < least:
                continue
            o = thin(o, tol)
            if len(o) < 4:
                continue
            box = (min(p[0] for p in o), min(p[1] for p in o), max(p[0] for p in o), max(p[1] for p in o))
            holes = [
                h for h in (thin(i, tol) for i in inners if area(i) > least)
                if len(h) > 3 and box[0] <= h[0][0] <= box[2] and box[1] <= h[0][1] <= box[3]
            ]  # fmt: skip
            yield e, [o, *(holes if len(outers) == 1 or holes else [])]


def number(text):
    m = re.match(r"\d+(\.\d+)?", text or "")
    return float(m[0]) if m else None


def height(tags, r):
    """有实测高度用实测，没有的按地块位置和占地估一个，只为画面效果。"""
    if h := number(tags.get("height")):
        return h
    if n := number(tags.get("building:levels")):
        return n * 3.2
    x, y = r[0]
    core = max(
        w * math.exp(-((math.hypot((x - a) * KX, (y - b) * 111_320) / 1500) ** 2)) for a, b, w in CORES
    )
    luck = zlib.crc32(f"{x}{y}".encode()) / 2**32
    size = area(r)
    if size > 6000:
        return 10 + 14 * luck
    if size < 90:
        return 4 + 5 * luck
    return 9 + 22 * luck + core * (30 + 110 * luck**2)


def feature(kind, coords, props):
    return {"type": "Feature", "properties": props, "geometry": {"type": kind, "coordinates": coords}}


def save(name, features):
    path = ROOT / "web" / "city" / f"{name}.json"
    path.write_text(
        json.dumps(
            {"type": "FeatureCollection", "features": features}, ensure_ascii=False, separators=(",", ":")
        )
    )
    print(f"{name}: {len(features)} 个，{path.stat().st_size / 1e6:.1f} MB")


def build_graph(roads):
    used, ways = defaultdict(int), []
    for e in roads:
        t = e["tags"]
        kind = t["highway"]
        level, link = CLASS[kind.removesuffix("_link")], kind.endswith("_link")
        pts = [tuple(p) for p in ring(e["geometry"])]
        pts = [p for i, p in enumerate(pts) if not i or p != pts[i - 1]]
        if len(pts) < 2:
            continue
        one = t.get("oneway")
        if one == "-1":
            pts.reverse()
        both = one in (None, "no") and level < 5 and t.get("junction") != "roundabout"
        ways.append((pts, 40 if link else KMH[level], t.get("name", ""), both, level))
        for i, p in enumerate(pts):
            used[p] += 1 if 0 < i < len(pts) - 1 else 2
    out = defaultdict(list)
    for pts, kmh, name, both, level in ways:
        start = 0
        for i in range(1, len(pts)):
            if i < len(pts) - 1 and used[pts[i]] < 2:
                continue
            seg = pts[start : i + 1]
            start = i
            out[seg[0]].append((seg[-1], seg, kmh, name, level))
            if both:
                out[seg[-1]].append((seg[0], seg[::-1], kmh, name, level))

    def reach(start, nxt):
        seen, todo = {start}, [start]
        while todo:
            for q in nxt[todo.pop()]:
                if q not in seen:
                    seen.add(q)
                    todo.append(q)
        return seen

    ahead = defaultdict(list, {a: [e[0] for e in es] for a, es in out.items()})
    back = defaultdict(list)
    for a, es in ahead.items():
        for b in es:
            back[b].append(a)
    # 只留互相都能到达的部分，否则车会开进死路
    best = max((reach(s, ahead) & reach(s, back) for s in list(out)[:: max(1, len(out) // 25)]), key=len)
    index = {p: i for i, p in enumerate(sorted(best))}
    names = sorted({e[3] for es in out.values() for e in es})
    pos = {n: i for i, n in enumerate(names)}
    edges = [
        [index[a], index[b], kmh, pos[name], level, [list(p) for p in seg[1:-1]]]
        for a, es in out.items() if a in index
        for b, seg, kmh, name, level in es if b in index
    ]  # fmt: skip
    path = ROOT / "demo" / "graph.json"
    path.write_text(
        json.dumps(
            {"nodes": sorted(best), "names": names, "edges": edges}, ensure_ascii=False, separators=(",", ":")
        )
    )
    print(f"路网: {len(index)} 个路口，{len(edges)} 段，{path.stat().st_size / 1e6:.1f} MB")


def main(raw: Path):
    load = lambda n: json.loads((raw / f"{n}.json").read_text())["elements"]
    (ROOT / "web" / "city").mkdir(parents=True, exist_ok=True)
    roads = load("roads")
    save("roads", [
        feature("LineString", thin(ring(e["geometry"]), 1.5), {
            "c": CLASS[e["tags"]["highway"].removesuffix("_link")],
            "l": int(e["tags"]["highway"].endswith("_link")),
            "n": e["tags"].get("name", ""),
            "t": int(e["tags"].get("tunnel") == "yes"),
        }) for e in roads
    ])  # fmt: skip
    save(
        "water",
        [feature("Polygon", p, {"n": e["tags"].get("name", "")}) for e, p in polygons(load("water"), 3, 300)],
    )
    save("green", [feature("Polygon", p, {}) for _, p in polygons(load("green"), 4, 1500)])
    save("buildings", [
        feature("Polygon", p[:1], {"h": round(height(e["tags"], p[0]))}) for e, p in polygons(load("buildings"), 1.2, 60)
    ])  # fmt: skip
    seen, places = set(), []
    for e in load("places"):
        t = e["tags"]
        name, kind = t.get("name", ""), t.get("place") or "station"
        if kind == "station" and (
            t.get("station") == "subway" or t.get("subway") == "yes" or not name.endswith("站")
        ):
            continue
        if kind in ("neighbourhood", "quarter", "village") and "社区" in name or not name or name in seen:
            continue
        seen.add(name)
        rank = {"town": 1, "suburb": 1, "station": 2}.get(kind, 3)
        places.append(feature("Point", [round(e["lon"], 5), round(e["lat"], 5)], {"n": name, "r": rank}))
    save("places", places)
    print([p["properties"]["n"] for p in places if p["properties"]["r"] < 3])
    build_graph(roads)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
