"""Places to search for (restaurants, sights, shops): from Overture Maps to a small pack file.

Only name, kind and position are used. Phone numbers, e-mail addresses, websites and street
addresses are never read, because entries of small businesses can belong to a private person.
"""
import io
import json
import math
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

BUCKET = "https://overturemaps-us-west-2.s3.amazonaws.com/"
COLUMNS = ["bbox", "names", "confidence", "taxonomy", "operating_status"]
MAX_FROM_STOP = 1500  # metres. Places without public transport nearby are left out
SAME_PLACE = 150  # metres, for entries with the same name

# First match wins: (part of the category path, group shown in the app). None leaves it out.
GROUPS = [
    ("atm", None), ("cafe", "cafe"), ("coffee_shop", "cafe"), ("tea_room", "cafe"),
    ("alcoholic_beverage_venue", "bar"), ("bakery", "bakery"), ("dessert_shop", "bakery"),
    ("food_and_drink", "restaurant"), ("lodging", "hotel"),
    ("museum", "museum"), ("art_gallery", "museum"),
    ("place_of_worship", "sight"), ("cultural_and_historic", "sight"),
    ("arts_and_crafts_space", None), ("arts_and_entertainment", "culture"),
    ("park", "park"), ("beach", "park"), ("pharmacy", "pharmacy"), ("hospital", "hospital"),
    ("fashion_and_apparel_store", "shop"), ("shopping_mall", "shop"), ("department_store", "shop"),
    ("market", "shop"), ("grocery_store", "shop"), ("convenience_store", "shop"),
    ("bookstore", "shop"), ("flowers_and_gifts_store", "shop"), ("food_and_beverage_store", "shop"),
]


class Remote(io.RawIOBase):
    """A file on the web that is read in pieces, so that only the city's part is downloaded."""

    def __init__(self, url, size):
        self.url, self.length, self.at = url, size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=0):
        self.at = offset + (0, self.at, self.length)[whence]
        return self.at

    def read(self, size=-1):
        size = self.length - self.at if size is None or size < 0 else min(size, self.length - self.at)
        if size <= 0:
            return b""
        data = _get(self.url, {"Range": f"bytes={self.at}-{self.at + size - 1}"})
        self.at += len(data)
        return data


def _get(url, headers=None):
    request = urllib.request.Request(url, headers={"User-Agent": "offline-transit-pipeline", **(headers or {})})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return response.read()
        except OSError:
            if attempt == 2:
                raise


def _list(prefix, delimiter=""):
    return _get(f"{BUCKET}?list-type=2&prefix={quote(prefix)}&delimiter={quote(delimiter)}").decode()


def fetch(config, target):
    """Saves the places in the city's box as JSON: [name, category path, confidence, lat, lon]."""
    import pyarrow.parquet as pq

    release = max(re.findall(r"<Prefix>release/([^/<]+)/</Prefix>", _list("release/", "/")))
    listing = _list(f"release/{release}/theme=places/type=place/")
    files = re.findall(r"<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>", listing)
    west, south, east, north = config["bbox"]

    def groups(item):
        file = pq.ParquetFile(Remote(BUCKET + quote(item[0], safe="/=-._"), int(item[1])))
        names = [file.metadata.schema.column(i).path for i in range(file.metadata.num_columns)]
        found = []
        for g in range(file.metadata.num_row_groups):
            s = {k: file.metadata.row_group(g).column(names.index(f"bbox.{k}")).statistics for k in ("xmin", "xmax", "ymin", "ymax")}
            if s["xmin"].min <= east and s["xmax"].max >= west and s["ymin"].min <= north and s["ymax"].max >= south:
                found.append((item, g))
        return found

    def rows(job):
        (key, size), g = job
        file = pq.ParquetFile(Remote(BUCKET + quote(key, safe="/=-._"), int(size)))
        out = []
        for r in file.read_row_group(g, columns=COLUMNS).to_pylist():
            lon, lat = r["bbox"]["xmin"], r["bbox"]["ymin"]
            name, path = (r["names"] or {}).get("primary"), (r["taxonomy"] or {}).get("hierarchy")
            if west <= lon <= east and south <= lat <= north and name and path and "closed" not in (r["operating_status"] or ""):
                out.append([name, path, round(r["confidence"], 3), round(lat, 5), round(lon, 5)])
        return out

    with ThreadPoolExecutor(6) as pool:
        jobs = [job for found in pool.map(groups, files) for job in found]
        places = [row for part in pool.map(rows, jobs) for row in part]
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"release": release, "places": places}, ensure_ascii=False), encoding="utf-8")
    return target


def group_of(path):
    return next((group for part, group in GROUPS if part in path), None)


def clean(name):
    """One line without emoji and advertising brackets, or None if no name is left."""
    name = re.sub(r"[^\w\s.,&'’+/|()!:\-–]", " ", name)
    name = re.sub(r"\s*[(|].*$", "", name) or name
    name = re.sub(r"\s+", " ", name).strip(" -–,./|:")
    return name if 2 <= len(name) <= 60 and re.search(r"[^\W\d_]", name) else None


def build(source, stops, minimum=0.75):
    """source: result of fetch(). stops: [(lat, lon)]. Returns the pack document."""
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not stops or not data["places"]:
        raise ValueError("no places")
    kx, ky = 111320 * math.cos(math.radians(stops[0][0])), 110540
    near = set()
    reach = range(-1, 2)
    for lat, lon in stops:
        i, j = int(lon * kx // MAX_FROM_STOP), int(lat * ky // MAX_FROM_STOP)
        near.update((i + a, j + b) for a in reach for b in reach)
    seen, kept = {}, []
    for name, path, confidence, lat, lon in sorted(data["places"], key=lambda p: (-p[2], p[0], p[3], p[4])):
        group, x, y = group_of(path), lon * kx, lat * ky
        name = clean(name) if group and confidence >= minimum else None
        if not name or (int(x // MAX_FROM_STOP), int(y // MAX_FROM_STOP)) not in near:
            continue
        twins = seen.setdefault(name.casefold(), [])
        if any(abs(x - a) < SAME_PLACE and abs(y - b) < SAME_PLACE for a, b in twins):
            continue
        twins.append((x, y))
        kept.append((round(lat * 100), round(lon * 100), name, group, path[-1], confidence, round(lat * 1e5), round(lon * 1e5)))
    kept.sort(key=lambda p: (p[0], p[1], p[3], p[2], p[6], p[7]))  # neighbours together compress best
    kinds = sorted({(p[3], p[4]) for p in kept})
    position = {k: i for i, k in enumerate(kinds)}
    delta = lambda values: [v - w for v, w in zip(values, [0, *values])]
    return {
        "schemaVersion": 1, "release": data["release"],
        "kinds": {"group": [k[0] for k in kinds], "name": [k[1] for k in kinds]},
        "name": [p[2] for p in kept], "kind": [position[p[3], p[4]] for p in kept],
        "rank": [min(9, int((p[5] - minimum) / (1 - minimum) * 10)) for p in kept],
        "lat": delta([p[6] for p in kept]), "lon": delta([p[7] for p in kept]),
    }
