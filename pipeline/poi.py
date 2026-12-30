"""Places to search for (restaurants, sights, shops, districts): from Overture Maps to a pack file.

Overture offers two kinds of data. Its places cover shops and restaurants, with a confidence value.
Its map layers come from OpenStreetMap and hold sights, squares, parks and districts at exact
positions and with names in other languages, such as Hagia Sophia for Ayasofya.

Opening hours come from OpenStreetMap, see hours.py.

Only name, kind, position and opening hours are used. Phone numbers, e-mail addresses, websites and street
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

from . import hours as opening

BUCKET = "https://overturemaps-us-west-2.s3.amazonaws.com/"
COLUMNS = ["bbox", "names", "confidence", "taxonomy", "operating_status"]
MAX_FROM_STOP = 1500  # metres. Places without public transport nearby are left out
SAME_PLACE = 150  # metres, for entries with the same name
MINIMUM = 0.5  # confidence from which an entry is worth showing
LANGUAGES = ("en", "de")  # names in other languages that can be searched for
RECIPE = 3  # raise this when the selection changes, so that the daily run builds the file again

# First match wins: (part of the category path, group shown in the app). None leaves it out.
GROUPS = [
    # Of no use on a trip, and often the name of a private person
    ("b2b_service", None), ("real_estate_service", None), ("building_or_construction_service", None),
    ("professional_service", None), ("legal_service", None), ("housing_or_property_service", None),
    ("cafe", "cafe"), ("coffee_shop", "cafe"), ("tea_room", "cafe"),
    ("alcoholic_beverage_venue", "bar"), ("bakery", "bakery"), ("dessert_shop", "bakery"),
    ("food_and_drink", "restaurant"), ("lodging", "hotel"),
    ("museum", "museum"), ("art_gallery", "museum"),
    ("place_of_worship", "sight"), ("cultural_and_historic", "sight"),
    ("arts_and_entertainment", "culture"), ("park", "park"), ("beach", "park"),
    ("pharmacy", "pharmacy"), ("health_care", "health"), ("shopping", "shop"),
    ("financial_service", "money"), ("wellness_service", "wellness"), ("personal_or_beauty_service", "wellness"),
    ("sports_and_recreation", "sport"), ("community_and_government", "public"),
    ("geographic_entities", "sight"), ("", "other"),
]

# Map layers: path and, per class (or subtype), the group. "*" stands for all other named objects.
WORSHIP = {c: "sight" for c in ("mosque", "church", "cathedral", "chapel", "synagogue", "temple", "shrine", "monastery", "religious")}
LAYERS = {
    "theme=divisions/type=division/": {c: "district" for c in ("neighborhood", "microhood", "macrohood", "locality", "county", "borough")},
    "theme=base/type=land_use/": {
        **WORSHIP, "park": "park", "garden": "park", "nature_reserve": "park", "plaza": "sight", "pedestrian": "sight",
        "cemetery": "sight", "university": "other", "hospital": "health", "stadium": "sport", "zoo": "park", "theme_park": "culture",
        "marina": "sight", "beach_resort": "park", "retail": "shop"},
    "theme=base/type=infrastructure/": {
        "artwork": "sight", "fountain": "sight", "viewpoint": "sight", "lighthouse": "sight", "pier": "sight", "bridge": "sight",
        "tower": "sight", "aqueduct": "sight", "toilets": "public", "information": "public", "international_airport": "public",
        "airport": "public"},
    "theme=base/type=land/": {"beach": "park", "island": "sight", "islet": "sight", "peak": "sight", "hill": "sight", "forest": "park"},
    "theme=buildings/type=building/": {
        **WORSHIP, "hotel": "hotel", "museum": "museum", "civic": "public", "government": "public", "public": "public",
        "library": "culture", "stadium": "sport", "hospital": "health", "train_station": "sight", "retail": "shop",
        "supermarket": "shop", "*": "sight"},
}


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


def version(release, hours=True):
    """Changes when the source or our selection changes. Without opening hours the next run tries again."""
    return f"{release}/{RECIPE}{'' if hours else ' without hours'}"


def latest_release():
    return max(re.findall(r"<Prefix>release/([^/<]+)/</Prefix>", _list("release/", "/")))


def _read(layer, release, bbox, columns):
    """Rows of one Overture layer inside the box. Only the matching parts of the files are loaded."""
    import pyarrow.parquet as pq

    west, south, east, north = bbox
    listing = _list(f"release/{release}/{layer}")
    files = re.findall(r"<Key>([^<]+)</Key>.*?<Size>(\d+)</Size>", listing)
    if not files or "<IsTruncated>true" in listing:
        raise ValueError(f"cannot list {layer}")
    url = lambda key: BUCKET + quote(key, safe="/=-._")

    def groups(item):
        meta = pq.read_metadata(Remote(url(item[0]), int(item[1])))
        names = [meta.schema.column(i).path for i in range(meta.num_columns)]
        found = []
        for g in range(meta.num_row_groups):
            s = {k: meta.row_group(g).column(names.index(f"bbox.{k}")).statistics for k in ("xmin", "xmax", "ymin", "ymax")}
            if s["xmin"].min <= east and s["xmax"].max >= west and s["ymin"].min <= north and s["ymax"].max >= south:
                found.append((item, g))
        return found

    def rows(job):
        (key, size), g = job
        out = []
        for batch in pq.ParquetFile(Remote(url(key), int(size))).iter_batches(20000, [g], columns=columns):
            named = batch.filter(pc.is_valid(pc.struct_field(batch.column(batch.schema.get_field_index("names")), "primary")))
            for r in named.to_pylist():
                box = r["bbox"]
                lon, lat = (box["xmin"] + box["xmax"]) / 2, (box["ymin"] + box["ymax"]) / 2
                if west <= lon <= east and south <= lat <= north:
                    out.append((r, round(lat, 5), round(lon, 5)))
        return out

    import pyarrow.compute as pc
    with ThreadPoolExecutor(16) as pool:
        jobs = [job for found in pool.map(groups, files) for job in found]
    with ThreadPoolExecutor(6) as pool:
        return [row for part in pool.map(rows, jobs) for row in part]


def fetch(config, target):
    """Saves what lies in the city's box as JSON.

    places: [name, category path, confidence, lat, lon]
    map: [name, names in other languages, group, class, lat, lon]
    hours: rows of hours.fetch(), or None if no server answered
    """
    release, box = latest_release(), config["bbox"]
    places = [[r["names"]["primary"], r["taxonomy"]["hierarchy"], round(r["confidence"], 3), lat, lon]
              for r, lat, lon in _read("theme=places/type=place/", release, box, COLUMNS)
              if (r["taxonomy"] or {}).get("hierarchy") and "closed" not in (r["operating_status"] or "")]
    objects = []
    for layer, kinds in LAYERS.items():
        for r, lat, lon in _read(layer, release, box, ["bbox", "names", "subtype", "class"]):
            what = r["class"] if r["class"] in kinds else r["subtype"]
            common = dict(r["names"]["common"] or [])
            other = [common[k] for k in LANGUAGES if common.get(k) and common[k] != r["names"]["primary"]]
            group = kinds.get(what)
            if not group and "*" in kinds and (other or not what):
                group, what = kinds["*"], what or "building"
            if group:
                objects.append([r["names"]["primary"], other, group, what, lat, lon])
    try:
        hours = opening.fetch(config.get("streets", config)["bbox"])
    except Exception as error:
        print("No opening hours:", error)
        hours = None
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"release": release, "places": places, "map": objects, "hours": hours}, ensure_ascii=False), encoding="utf-8")
    return target


def group_of(path):
    return next(group for part, group in GROUPS if not part or part in path)


def clean(name):
    """One line without emoji and advertising brackets, or None if no name is left."""
    name = re.sub(r"[^\w\s.,&'’+/|()!:\-–]", " ", name)
    name = re.sub(r"\s*[(|].*$", "", name) or name
    name = re.sub(r"\s+", " ", name).strip(" -–,./|:")
    return name if 2 <= len(name) <= 60 and re.search(r"[^\W\d_]", name) else None


def map_objects(rows):
    """Bridges, towers and buildings are of interest as sights only if they are known abroad."""
    for name, other, group, what, lat, lon in rows:
        if other and group == "sight":
            yield name, other, group, "landmark", lat, lon  # the class of the building says little about it
        elif other or what not in ("bridge", "tower", "building"):
            yield name, other, group, what, lat, lon
        elif what == "building":
            yield name, other, "other", what, lat, lon


def build(source, stops, landmarks=()):
    """source: result of fetch(). stops: [(lat, lon)]. landmarks: from city.yml, for sights that the
    source lacks. Returns the pack document."""
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not stops or not data["places"]:
        raise ValueError("no places")
    kx, ky = 111320 * math.cos(math.radians(stops[0][0])), 110540
    near, reach = set(), range(-1, 2)
    for lat, lon in stops:
        i, j = int(lon * kx // MAX_FROM_STOP), int(lat * ky // MAX_FROM_STOP)
        near.update((i + a, j + b) for a in reach for b in reach)

    # Map objects first: their positions are better. Rank 0 to 9 follows the confidence, 12 stands for
    # objects from the map and 20 for those known by a name in another language.
    found = [(20 if other else 12, name, list(dict.fromkeys(other)), group, what, lat, lon)
             for name, other, group, what, lat, lon in map_objects(data.get("map", []))]
    found += [(21, m["name"], m.get("other", []), "sight", "landmark", *m["at"][::-1]) for m in landmarks]
    found += [(min(9, int((sure - MINIMUM) / (1 - MINIMUM) * 10)), name, [], group_of(path), path[-1], lat, lon)
              for name, path, sure, lat, lon in data["places"] if sure >= MINIMUM and group_of(path)]
    # Places with opening hours that only OpenStreetMap knows
    listed = [(name, other, lat, lon) for _, name, other, _, _, lat, lon in found]
    _, unknown = opening.match(data.get("hours") or [], listed, kx, ky)
    found += [(12, row[2], [], opening.KINDS[row[3]][row[4]], row[4], row[0], row[1])
              for row, _ in unknown if row[4] in opening.KINDS.get(row[3], {})]
    # An entry named like a landmark is that landmark, only in the wrong place or a second time.
    famous = {n.casefold() for p in found if p[0] >= 20 for n in (p[1], *p[2])}
    found = [p for p in found if p[0] > 9 or p[3] not in ("sight", "museum", "culture", "park") or p[1].casefold() not in famous]
    found.sort(key=lambda p: (-p[0], p[1], p[5], p[6]))
    seen, kept = {}, []
    for rank, name, other, group, what, lat, lon in found:
        x, y, name = lon * kx, lat * ky, clean(name)
        if not name or (int(x // MAX_FROM_STOP), int(y // MAX_FROM_STOP)) not in near:
            continue
        distance = SAME_PLACE * (5 if group == "district" else 1)
        twins = seen.setdefault(name.casefold(), [])
        if any(abs(x - a) < distance and abs(y - b) < distance for a, b in twins):
            continue
        twins.append((x, y))
        kept.append((round(lat * 100), round(lon * 100), name, group, what, rank, round(lat * 1e5), round(lon * 1e5), other))
    kept.sort(key=lambda p: (p[0], p[1], p[3], p[2], p[6], p[7]))  # neighbours together compress best
    week, _ = opening.match(data.get("hours") or [], [(p[2], p[8], p[6] / 1e5, p[7] / 1e5) for p in kept], kx, ky)
    weeks = sorted({json.dumps(w) for w in week.values()})
    number, at = {w: i for i, w in enumerate(weeks)}, sorted(week)
    kinds = sorted({(p[3], p[4]) for p in kept})
    position = {k: i for i, k in enumerate(kinds)}
    delta = lambda values: [v - w for v, w in zip(values, [0, *values])]
    return {
        "schemaVersion": 1, "release": data["release"],
        "kinds": {"group": [k[0] for k in kinds], "name": [k[1] for k in kinds]},
        "name": [p[2] for p in kept], "kind": [position[p[3], p[4]] for p in kept], "rank": [p[5] for p in kept],
        "lat": delta([p[6] for p in kept]), "lon": delta([p[7] for p in kept]),
        "other": {"at": delta([i for i, p in enumerate(kept) if p[8]]), "names": [p[8] for p in kept if p[8]]},
        "hours": {"at": delta(at), "week": [number[json.dumps(week[i])] for i in at], "weeks": [json.loads(w) for w in weeks]},
    }
