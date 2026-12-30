"""Names of streets to search for, read from the street map of the city.

A long street is drawn as many short lines, and many streets of a city share a name. Lines of one name
that lie close together become one entry, placed on the street near its middle, with the district.
"""
import gzip
import math
import re
from pathlib import Path

from .streets import _tiles
from .water import _features, _shapes

ZOOM = 14  # the first level with the names of small streets
ON_ROAD = {"major_road", "minor_road", "path", "other"}
AREAS = {"neighbourhood", "macrohood", "locality"}
SAME_STREET = 350  # metres between two lines of one street
AREA = 4000  # metres to the centre of the district that is named


def _clusters(points):
    """Groups of points that hang together, by a grid. points: [(x, y)]"""
    cells = {}
    for p in points:
        cells.setdefault((int(p[0] // SAME_STREET), int(p[1] // SAME_STREET)), []).append(p)
    while cells:
        todo, group = [next(iter(cells))], []
        group += cells.pop(todo[0])
        while todo:
            i, j = todo.pop()
            for key in [(i + a, j + b) for a in (-1, 0, 1) for b in (-1, 0, 1)]:
                if key in cells:
                    group += cells.pop(key)
                    todo.append(key)
        yield group


def build(archive, config):
    """archive: result of streets.fetch(). Returns the pack document."""
    from pmtiles.reader import MemorySource, Reader
    from pmtiles.tile import tileid_to_zxy

    reader = Reader(MemorySource(Path(archive).read_bytes()))
    zoom = min(ZOOM, reader.header()["max_zoom"])
    ky = 111195
    kx = ky * math.cos(math.radians(config["center"][1]))
    lines, areas = {}, set()
    for tile_id in _tiles(config["streets"]["bbox"], [zoom]):
        z, tx, ty = tileid_to_zxy(tile_id)
        data = reader.get(z, tx, ty)
        if not data:
            continue
        tile, n = gzip.decompress(data), 1 << z

        def place(x, y, extent):
            lon = (tx + x / extent) / n * 360 - 180
            return lon * kx, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (ty + y / extent) / n)))) * ky

        for kind, info, extent, geometry in _features(tile, "roads"):
            name = re.sub(r"\s+", " ", info.get("name", b"").decode()).strip()
            if kind != 2 or info.get("kind", b"").decode() not in ON_ROAD or not re.search(r"[^\W_]", name) or len(name) > 60:
                continue
            for shape in _shapes(geometry):
                inside = [p for p in shape if 0 <= p[0] <= extent and 0 <= p[1] <= extent]
                lines.setdefault(name, []).extend(place(*p, extent) for p in inside)
        for kind, info, extent, geometry in _features(tile, "places"):
            if kind == 1 and info.get("kind", b"").decode() in AREAS and info.get("name"):
                for shape in _shapes(geometry):
                    areas.add((*place(*shape[0], extent), info["name"].decode()))
    by_cell = {}  # a country has too many places to compare each street with all of them
    for a in areas:
        by_cell.setdefault((int(a[0] // AREA), int(a[1] // AREA)), []).append(a)
    found = []
    for name, points in lines.items():
        for group in _clusters(points):
            x, y = (sum(p[i] for p in group) / len(group) for i in (0, 1))
            x, y = min(group, key=lambda p: ((p[0] - x) ** 2 + (p[1] - y) ** 2, p))
            i, j = int(x // AREA), int(y // AREA)
            near = [a for u in (-1, 0, 1) for v in (-1, 0, 1) for a in by_cell.get((i + u, j + v), ())]
            far, area = min((((a[0] - x) ** 2 + (a[1] - y) ** 2, a[2]) for a in near), default=(math.inf, ""))
            found.append((round(y / ky * 100), round(x / kx * 100), name, round(y / ky * 1e5), round(x / kx * 1e5), area if far < AREA ** 2 else ""))
    if not found:
        return None
    found.sort()
    names = sorted({f[5] for f in found})
    position = {a: i for i, a in enumerate(names)}
    delta = lambda values: [v - w for v, w in zip(values, [0, *values])]
    return {"schemaVersion": 1, "name": [f[2] for f in found], "lat": delta([f[3] for f in found]), "lon": delta([f[4] for f in found]),
            "area": [position[f[5]] for f in found], "areas": names, "short": config.get("streetWords", {})}
