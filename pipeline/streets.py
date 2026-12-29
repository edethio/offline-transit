"""The detailed street map of a city: vector tiles from OpenStreetMap, cut and thinned out.

The source is one PMTiles archive of the whole world. Only the tiles of the city are read from it, and
of these only what the app draws: no buildings, benches or shops, and names in few languages.
The result is again a PMTiles archive. It is published in parts, so that a download can be continued.
"""
import gzip
import io
import json
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

PART = 4_000_000
GAP = 200_000  # bytes between two tiles that are read in one go
ATTRIBUTES = {"kind", "kind_detail", "name", "name:en", "is_tunnel", "is_bridge", "population_rank"}
GREEN = {"park", "garden", "forest", "wood", "grass", "grassland", "cemetery", "nature_reserve", "national_park", "protected_area",
         "meadow", "scrub", "recreation_ground", "golf_course", "village_green", "zoo", "pitch", "playground"}
# Layer -> kinds to keep, None for all
LAYERS = {
    "earth": None, "water": None,
    "landuse": GREEN | {"beach", "sand", "pedestrian", "plaza", "aerodrome", "runway", "hospital", "university", "industrial", "pier"},
    "roads": {"highway", "major_road", "minor_road", "path", "other", "rail", "aeroway"},
    "places": {"locality", "neighbourhood", "macrohood"},
    "pois": {"subway_entrance", "elevator"},
}


# ------------------------------------------------------------- vector tiles (protocol buffers)

def _varint(data, i):
    value = shift = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, i
        shift += 7


def _fields(data):
    """(field number, value) of a message: bytes or an integer."""
    i = 0
    while i < len(data):
        tag, i = _varint(data, i)
        if tag & 7 == 0:
            value, i = _varint(data, i)
        else:
            size, i = {1: (8, i), 5: (4, i)}.get(tag & 7) or _varint(data, i)
            value, i = data[i:i + size], i + size
        yield tag >> 3, value


def _number(value):
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _message(number, value):
    if isinstance(value, int):
        return _number(number << 3) + _number(value)
    return _number(number << 3 | 2) + _number(len(value)) + value


def thin(tile):
    """Drops layers, features and attributes that the app does not use."""
    out = b""
    for _, layer in _fields(tile):
        parts = {}
        for number, value in _fields(layer):
            parts.setdefault(number, []).append(value)
        name = parts[1][0].decode()
        if name not in LAYERS:
            continue
        keys, values, wanted = [k.decode() for k in parts.get(3, [])], parts.get(4, []), LAYERS[name]
        new_keys, new_values, features = {}, {}, b""
        for feature in parts.get(2, []):
            fields = dict(_fields(feature))
            raw, tags, i = fields.get(2, b""), [], 0
            while i < len(raw):
                n, i = _varint(raw, i)
                tags.append(n)
            pairs = [(keys[k], values[v]) for k, v in zip(tags[::2], tags[1::2]) if keys[k] in ATTRIBUTES]
            kind = next((dict(_fields(v)).get(1, b"").decode() for k, v in pairs if k == "kind"), "")
            if wanted is not None and kind not in wanted:
                continue
            packed = b"".join(_number(new_keys.setdefault(k, len(new_keys))) + _number(new_values.setdefault(v, len(new_values)))
                              for k, v in pairs)
            features += _message(2, _message(2, packed) + _message(3, fields[3]) + _message(4, fields[4]))
        if features:
            out += _message(3, _message(15, 2) + _message(1, name.encode()) + features
                            + b"".join(_message(3, k.encode()) for k in new_keys)
                            + b"".join(_message(4, v) for v in new_values) + _message(5, parts.get(5, [4096])[0]))
    return out


# ------------------------------------------------------------- extract

def _get(url, offset, length):
    request = urllib.request.Request(url, headers={"User-Agent": "offline-transit-pipeline", "Range": f"bytes={offset}-{offset + length - 1}"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read()
            if response.status == 206 and len(data) == length:
                return data
        except OSError:
            if attempt == 3:
                raise
    raise ValueError(f"{url} does not send parts of the file")


def _tiles(bbox, zooms):
    from pmtiles.tile import zxy_to_tileid

    west, south, east, north = bbox
    row = lambda lat, n: int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
    for z in zooms:
        n = 1 << z
        for x in range(int((west + 180) / 360 * n), int((east + 180) / 360 * n) + 1):
            for y in range(row(north, n), row(south, n) + 1):
                yield zxy_to_tileid(z, x, y)


def fetch(config, target):
    """Reads the city's part of the world archive and writes the thinned archive."""
    from pmtiles.tile import Compression, TileType, deserialize_directory, deserialize_header, find_tile
    from pmtiles.writer import Writer

    want, url = config["streets"], config["streets"]["url"]
    header = deserialize_header(_get(url, 0, 127))
    metadata = json.loads(gzip.decompress(_get(url, header["metadata_offset"], header["metadata_length"])))
    directories = {}

    def directory(offset, length):
        if (offset, length) not in directories:
            directories[offset, length] = deserialize_directory(_get(url, offset, length))
        return directories[offset, length]

    def locate(tile_id):
        at = header["root_offset"], header["root_length"]
        for _ in range(4):
            entry = find_tile(directory(*at), tile_id)
            if not entry:
                return None
            if entry.run_length:
                return entry.offset, entry.length
            at = header["leaf_directory_offset"] + entry.offset, entry.length
        return None

    zooms = range(0, min(want.get("maxZoom", 15), header["max_zoom"]) + 1)
    places = {i: at for i in sorted(set(_tiles(want["bbox"], zooms))) if (at := locate(i))}
    chunks = []
    for offset, length in sorted(set(places.values())):
        if chunks and offset - chunks[-1][1] < GAP:
            chunks[-1][1] = max(chunks[-1][1], offset + length)
        else:
            chunks.append([offset, offset + length])
    data = {}
    with ThreadPoolExecutor(8) as pool:
        for (start, _), raw in zip(chunks, pool.map(lambda c: _get(url, header["tile_data_offset"] + c[0], c[1] - c[0]), chunks)):
            for offset, length in set(places.values()):
                if start <= offset and offset + length <= start + len(raw):
                    data[offset] = gzip.compress(thin(gzip.decompress(raw[offset - start:offset - start + length])), 9, mtime=0)
    buffer = io.BytesIO()
    writer = Writer(buffer)
    for tile_id, (offset, _) in places.items():
        writer.write_tile(tile_id, data[offset])
    e7 = [round(v * 1e7) for v in want["bbox"]]
    writer.finalize({
        "tile_type": TileType.MVT, "tile_compression": Compression.GZIP, "min_zoom": 0, "max_zoom": zooms[-1],
        "min_lon_e7": e7[0], "min_lat_e7": e7[1], "max_lon_e7": e7[2], "max_lat_e7": e7[3], "center_zoom": 11,
        "center_lon_e7": round(config["center"][0] * 1e7), "center_lat_e7": round(config["center"][1] * 1e7),
    }, {"attribution": "© OpenStreetMap contributors", "date": metadata["planetiler:osm:osmosisreplicationtime"][:10]})
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(buffer.getvalue())
    return target


def split(archive, bbox, write):
    """Cuts the archive into parts. `write` stores one and returns its entry. Returns the entry for meta.json."""
    from pmtiles.reader import MemorySource, Reader
    data = Path(archive).read_bytes()
    reader = Reader(MemorySource(data))
    date = reader.metadata()["date"]
    datetime.strptime(date, "%Y-%m-%d")
    parts = [write(data[i:i + PART]) for i in range(0, len(data), PART)]
    return {"size": len(data), "date": date, "maxZoom": reader.header()["max_zoom"], "bbox": bbox, "parts": parts}
