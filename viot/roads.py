"""由坐标查最近的道路名。用网格索引，单次查询约几十微秒。"""

import itertools
import json
import math
from collections import defaultdict
from pathlib import Path

CELL = 0.002  # 约 200 米


class Roads:
    def __init__(self, path: Path):
        data = json.loads(path.read_text())
        self.grid = defaultdict(list)
        nodes, names = data["nodes"], data["names"]
        for a, b, _, name, _, mid in data["edges"]:
            if not names[name]:
                continue
            pts = [nodes[a], *mid, nodes[b]]
            for p, q in itertools.pairwise(pts):
                steps = max(1, math.ceil(max(abs(p[0] - q[0]), abs(p[1] - q[1])) / CELL))
                cells = {
                    (
                        int((p[0] + (q[0] - p[0]) * i / steps) / CELL),
                        int((p[1] + (q[1] - p[1]) * i / steps) / CELL),
                    )
                    for i in range(steps + 1)
                }
                for c in cells:
                    self.grid[c].append((*p, *q, names[name]))

    def name(self, lat: float, lon: float) -> str:
        k = math.cos(math.radians(lat))
        cx, cy = int(lon / CELL), int(lat / CELL)
        best, found = (150 / 111_320) ** 2, ""  # 150 米内没有路就不写
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for ax, ay, bx, by, name in self.grid.get((gx, gy), ()):
                    dx, dy = (bx - ax) * k, by - ay
                    px, py = (lon - ax) * k, lat - ay
                    size = dx * dx + dy * dy
                    t = max(0, min(1, (px * dx + py * dy) / size)) if size else 0
                    d = (px - t * dx) ** 2 + (py - t * dy) ** 2
                    if d < best:
                        best, found = d, name
        return found
