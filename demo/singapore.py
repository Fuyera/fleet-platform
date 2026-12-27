"""Build the English demo's offline Singapore map from an OpenStreetMap PBF.

Source https://download.bbbike.org/osm/bbbike/Singapore/Singapore.osm.pbf
Map data © OpenStreetMap contributors, ODbL 1.0.
Run with the optional build dependencies osmium and shapely installed
    python -m demo.singapore /path/to/Singapore.osm.pbf
These dependencies are only needed to rebuild the checked-in map assets.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

import osmium
from shapely import from_wkb, make_valid, set_precision
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape
from shapely.ops import polygonize, unary_union

from . import city

ROOT = Path(__file__).resolve().parent.parent
BOX = (103.72, 1.235, 103.97, 1.405)
BOUNDS = box(*BOX)
KX = 111_320 * math.cos(math.radians(1.311))
CLASS = {"motorway": 5, "trunk": 4, "primary": 3, "secondary": 2, "tertiary": 1}
KMH = {5: 80, 4: 70, 3: 60, 2: 50, 1: 40}
SOURCE = {
    "source": "https://download.bbbike.org/osm/bbbike/Singapore/",
    "attribution": "© OpenStreetMap contributors",
    "license": "https://opendatacommons.org/licenses/odbl/1-0/",
}
city.KX = KX
city.CORES = [(103.851, 1.282, 1.0), (103.834, 1.304, 0.7), (103.861, 1.309, 0.6)]


def name(tags):
    value = tags.get("name:en") or tags.get("name") or ""
    # Singapore's primary names are normally English. Never fall back to a
    # Chinese translation when an English name is missing.
    return value if not re.search(r"[\u3400-\u9fff]", value) else ""


def rounded(value, digits=5):
    if isinstance(value, (tuple, list)):
        return [rounded(x, digits) for x in value]
    return round(value, digits) if isinstance(value, float) else value


def feature(geometry, props):
    polygon = geometry.geom_type in {"Polygon", "MultiPolygon"}
    geometry = make_valid(geometry)
    if geometry.geom_type == "GeometryCollection":
        valid = [p for p in parts(geometry) if p.geom_type == ("Polygon" if polygon else "LineString")]
        geometry = unary_union(valid) if valid else Polygon() if polygon else LineString()
    geometry = set_precision(geometry, 0.00001)
    geo = mapping(geometry)
    geo["coordinates"] = rounded(geo["coordinates"])
    return {"type": "Feature", "properties": props, "geometry": geo}


def parts(geometry):
    if geometry.geom_type in {"Polygon", "LineString"}:
        yield geometry
    elif hasattr(geometry, "geoms"):
        for item in geometry.geoms:
            yield from parts(item)


def save(name_, features):
    features = [f for f in features if f["geometry"]["coordinates"]]
    dest = ROOT / "web" / "city" / f"sg-{name_}.json"
    dest.write_text(
        json.dumps(
            {"type": "FeatureCollection", **SOURCE, "bbox": BOX, "features": features}, separators=(",", ":")
        )
    )
    print(f"{dest.name} {len(features)} features, {dest.stat().st_size / 1e6:.2f} MB", flush=True)


class Extract(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.roads, self.coasts, self.places = [], [], []
        self.layers = {"water": [], "green": [], "buildings": []}
        self.wkb = osmium.geom.WKBFactory()

    def node(self, node):
        if not (BOX[0] <= node.lon <= BOX[2] and BOX[1] <= node.lat <= BOX[3]):
            return
        tags = dict(node.tags)
        kind = tags.get("place")
        if kind not in {"city", "town", "suburb", "quarter", "neighbourhood"} or not name(tags):
            return
        rank = 1 if kind in {"city", "town", "suburb"} else 3
        self.places.append(feature(Point(node.lon, node.lat), {"n": name(tags), "r": rank}))

    def way(self, way):
        tags = dict(way.tags)
        kind = tags.get("highway", "")
        coast = tags.get("natural") == "coastline"
        if not coast and kind.removesuffix("_link") not in CLASS:
            return
        if any(not n.location.valid() for n in way.nodes):
            return
        pts = [(n.lon, n.lat) for n in way.nodes]
        if len(pts) < 2:
            return
        line = LineString(pts)
        if not line.intersects(BOUNDS):
            return
        if coast:
            self.coasts.extend(p for p in parts(line.intersection(BOUNDS)) if p.geom_type == "LineString")
            return
        if tags.get("access") in {"private", "no"} or tags.get("motor_vehicle") == "no":
            return
        # Retain each original way for graph topology. Node IDs keep overpasses
        # separate even where their projected lines cross.
        self.roads.append(([(n.ref, n.lon, n.lat) for n in way.nodes], tags))

    def area(self, area):
        tags = dict(area.tags)
        layer = (
            "buildings"
            if tags.get("building") not in (None, "no")
            else "water"
            if tags.get("natural") == "water" or tags.get("waterway") == "riverbank"
            else "green"
            if tags.get("leisure") in {"park", "garden", "golf_course", "nature_reserve"}
            or tags.get("landuse") in {"forest", "grass", "recreation_ground", "meadow"}
            or tags.get("natural") in {"wood", "scrub", "grassland"}
            else None
        )
        if layer is None:
            return
        try:
            geo = from_wkb(self.wkb.create_multipolygon(area))
        except (RuntimeError, ValueError):
            return
        if not geo.intersects(BOUNDS):
            return
        geo = make_valid(geo).intersection(BOUNDS)
        least, tol = {"buildings": (60, 1.2), "water": (300, 3), "green": (1500, 4)}[layer]
        for poly in parts(geo):
            if poly.geom_type != "Polygon" or poly.area * KX * 111_320 < least:
                continue
            poly = poly.simplify(tol / 111_320, preserve_topology=True)
            props = {"n": name(tags)} if layer == "water" else {}
            if layer == "buildings":
                props = {"h": round(min(350, city.height(tags, list(poly.exterior.coords))))}
            self.layers[layer].append(feature(poly, props))


def sea(coasts):
    """Polygonize OSM's directed coastlines. Land is on each line's left."""
    segments = [(a, b) for line in coasts for a, b in itertools.pairwise(line.coords)]
    polys = list(polygonize(unary_union([BOUNDS.boundary, *coasts])))
    waters = []
    for poly in polys:
        p = poly.representative_point()
        a, b = min(segments, key=lambda ab: LineString(ab).distance(p))
        cross = (b[0] - a[0]) * (p.y - a[1]) - (b[1] - a[1]) * (p.x - a[0])
        if cross < 0:
            label = "Straits of Johor" if p.y > 1.36 else "Singapore Strait"
            waters.append(feature(poly.simplify(3 / 111_320), {"n": label}))
    print(f"Coastline formed {len(polys)} regions, {len(waters)} sea polygons", flush=True)
    return waters


def graph(roads):
    used, nodes, ways = defaultdict(int), {}, []
    for refs, tags in roads:
        kind = tags["highway"]
        level, link = CLASS[kind.removesuffix("_link")], kind.endswith("_link")
        one = tags.get("oneway")
        if one == "-1":
            refs = refs[::-1]
        both = one in (None, "no") and level < 5 and tags.get("junction") != "roundabout"
        speed = city.number(tags.get("maxspeed")) or (40 if link else KMH[level])
        ids = [r[0] for r in refs]
        for i, (nid, x, y) in enumerate(refs):
            nodes[nid] = (x, y)
            used[nid] += 1 if 0 < i < len(refs) - 1 else 2
        ways.append((ids, speed, name(tags), both, level))
    out = defaultdict(list)
    for ids, speed, title, both, level in ways:
        start = 0
        for i in range(1, len(ids)):
            if i < len(ids) - 1 and used[ids[i]] < 2:
                continue
            segment = ids[start : i + 1]
            start = i
            if not all(BOUNDS.covers(Point(nodes[n])) for n in segment):
                continue
            out[segment[0]].append((segment[-1], segment, speed, title, level))
            if both:
                out[segment[-1]].append((segment[0], segment[::-1], speed, title, level))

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
    # Sample connected components, then verify the selected component in both
    # directions. The large central road component covers the demo city.
    best = max((reach(s, ahead) & reach(s, back) for s in list(out)[:: max(1, len(out) // 40)]), key=len)
    first = next(iter(best))
    assert best <= reach(first, ahead) and best <= reach(first, back)
    ordered = sorted(best, key=lambda n: nodes[n])
    index = {nid: i for i, nid in enumerate(ordered)}
    names = sorted({e[3] for a, es in out.items() if a in best for e in es if e[0] in best})
    pos = {n: i for i, n in enumerate(names)}
    edges = [
        [index[a], index[b], speed, pos[title], level, [rounded(nodes[p], 7) for p in seg[1:-1]]]
        for a, es in out.items()
        if a in best
        for b, seg, speed, title, level in es
        if b in best
    ]
    dest = ROOT / "demo" / "graph-sg.json"
    dest.write_text(
        json.dumps(
            {
                **SOURCE,
                "bbox": BOX,
                "nodes": [rounded(nodes[n], 7) for n in ordered],
                "names": names,
                "edges": edges,
            },
            separators=(",", ":"),
        )
    )
    print(
        f"{dest.name} {len(best)} nodes, {len(edges)} edges, {dest.stat().st_size / 1e6:.2f} MB", flush=True
    )


def overview_buildings(features):
    """Keep detailed central buildings and larger footprints in outer districts."""
    result = []
    for item in features:
        geo = make_valid(shape(item["geometry"]))
        center = geo.centroid
        central = 103.825 < center.x < 103.875 and 1.265 < center.y < 1.315
        if geo.area * KX * 111_320 >= (90 if central else 400):
            result.append(feature(geo.simplify((1.2 if central else 2) / 111_320), item["properties"]))
    return result


def main(path):
    reader = osmium.io.Reader(str(path))
    SOURCE["snapshot"] = reader.header().get("osmosis_replication_timestamp")
    reader.close()
    extract = Extract()
    extract.apply_file(str(path), locations=True)
    road_features = []
    for refs, tags in extract.roads:
        kind = tags["highway"]
        props = {
            "c": CLASS[kind.removesuffix("_link")],
            "l": int(kind.endswith("_link")),
            "n": name(tags),
            "t": int(tags.get("tunnel") == "yes"),
        }
        for line in parts(LineString([(r[1], r[2]) for r in refs]).intersection(BOUNDS)):
            if line.geom_type == "LineString":
                road_features.append(feature(line.simplify(1.5 / 111_320), props))
    save("roads", road_features)
    extract.layers["water"] = [*sea(extract.coasts), *extract.layers["water"]]
    extract.layers["buildings"] = overview_buildings(extract.layers["buildings"])
    for layer, features in extract.layers.items():
        save(layer, features)
    seen = set()
    places = []
    for f in sorted(extract.places, key=lambda f: f["properties"]["r"]):
        title = f["properties"]["n"]
        if title not in seen:
            seen.add(title)
            places.append(f)
    save("places", places)
    graph(extract.roads)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
