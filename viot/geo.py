"""把经纬度当平面来算。同城范围内差不了几米，比定位误差还小。"""

import math

LAT_M = 111_320


def metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lon2 - lon1) * LAT_M * math.cos(math.radians(lat1)), (lat2 - lat1) * LAT_M)


def in_polygon(lon: float, lat: float, ring: list) -> bool:
    """沿边界走一圈，看它绕着这个点净转了几圈，零圈就是在外面。"""
    turns = 0
    ax, ay = ring[-1]
    for bx, by in ring:
        side = (bx - ax) * (lat - ay) - (by - ay) * (lon - ax)
        if ay <= lat < by and side > 0:
            turns += 1
        elif by <= lat < ay and side < 0:
            turns -= 1
        ax, ay = bx, by
    return turns != 0


def thin(points: list, slack: float = 12) -> list:
    """抽稀路线：去掉的点离留下的折线都不超过 slack 米。points 是 [经度, 纬度]。"""
    if len(points) < 3:
        return points
    kx = LAT_M * math.cos(math.radians(points[0][1]))
    flat = [(x * kx, y * LAT_M) for x, y in points]
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    while todo:
        a, b = todo.pop()
        (ax, ay), (bx, by) = flat[a], flat[b]
        dx, dy = bx - ax, by - ay
        size = dx * dx + dy * dy
        worst, at = slack * slack, None
        for i in range(a + 1, b):
            px, py = flat[i][0] - ax, flat[i][1] - ay
            t = min(1, max(0, (px * dx + py * dy) / size)) if size else 0
            off = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if off > worst:
                worst, at = off, i
        if at is not None:
            keep.add(at)
            todo += [(a, at), (at, b)]
    return [points[i] for i in sorted(keep)]
