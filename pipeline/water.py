"""Where one cannot walk: a coarse grid of the water in the street map. Bridges count as land."""
import gzip
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .streets import _fields, _tiles, _varint

CELL = 50  # metres
MAX_CELLS = 3000  # per side, so that whole countries stay small
ZOOM = 13
SMALL = {"swimming_pool", "fountain", "ditch", "drain", "stream"}
ON_FOOT = {"path", "minor_road", "major_road"}


def _shapes(geometry):
    """Decodes the commands of a vector tile geometry into lists of points."""
    i, x, y, shape = 0, 0, 0, []
    signed = lambda n: (n >> 1) ^ -(n & 1)
    while i < len(geometry):
        command, i = _varint(geometry, i)
        if command & 7 == 7:
            continue
        for _ in range(command >> 3):
            dx, i = _varint(geometry, i)
            dy, i = _varint(geometry, i)
            x, y = x + signed(dx), y + signed(dy)
            if command & 7 == 1:
                if shape:
                    yield shape
                shape = []
            shape.append((x, y))
    if shape:
        yield shape


def _features(tile, layer_name):
    """Yields type, attributes, extent and geometry."""
    for _, layer in _fields(tile):
        parts = {}
        for number, value in _fields(layer):
            parts.setdefault(number, []).append(value)
        if parts[1][0].decode() != layer_name:
            continue
        keys, values = [k.decode() for k in parts.get(3, [])], [dict(_fields(v)) for v in parts.get(4, [])]
        for feature in parts.get(2, []):
            fields, tags, i = dict(_fields(feature)), [], 0
            while i < len(fields.get(2, b"")):
                n, i = _varint(fields[2], i)
                tags.append(n)
            yield fields[3], {keys[k]: next(iter(values[v].values()), None) for k, v in zip(tags[::2], tags[1::2])}, parts.get(5, [4096])[0], fields[4]


def grid(archive, bbox):
    """The `walk` file of a pack, or None if there is no water worth mentioning."""
    from pmtiles.reader import MemorySource, Reader
    from pmtiles.tile import tileid_to_zxy

    reader = Reader(MemorySource(Path(archive).read_bytes()))
    west, south, east, north = bbox
    width = (east - west) * 111195 * math.cos(math.radians((south + north) / 2))
    cols, rows = (min(MAX_CELLS, max(1, round(size / CELL))) for size in (width, (north - south) * 111195))
    image = Image.new("1", (cols, rows))
    draw, bridges = ImageDraw.Draw(image), []
    zoom = min(ZOOM, reader.header()["max_zoom"])
    for tile_id in _tiles(bbox, [zoom]):
        z, tx, ty = tileid_to_zxy(tile_id)
        data = reader.get(z, tx, ty)
        if not data:
            continue
        tile, n = gzip.decompress(data), 1 << z

        def place(shape, extent):
            out = []
            for x, y in shape:
                lon = (tx + x / extent) / n * 360 - 180
                lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (ty + y / extent) / n))))
                out.append(((lon - west) / (east - west) * cols - .5, (north - lat) / (north - south) * rows - .5))
            return out

        for kind, info, extent, geometry in _features(tile, "water"):
            if kind != 3 or info.get("kind", b"").decode() in SMALL:
                continue
            for ring in _shapes(geometry):
                area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
                if len(ring) > 2:  # islands follow their water and run the other way round
                    draw.polygon(place(ring, extent), fill=int(area > 0))
        for kind, info, extent, geometry in _features(tile, "roads"):
            if kind == 2 and info.get("is_bridge") and info.get("kind", b"").decode() in ON_FOOT:
                bridges += [place(line, extent) for line in _shapes(geometry)]
    for line in bridges:
        draw.line(line, fill=0, width=2)
    water = np.asarray(image)
    if not water.any():
        return None
    runs = []
    for row in water:
        edges = np.flatnonzero(np.diff(row)) + 1
        lengths = np.diff(np.r_[0, edges, cols]).tolist()
        runs.append([0, *lengths] if row[0] else lengths)
    return {"schemaVersion": 1, "bbox": list(bbox), "cols": cols, "rows": runs}
