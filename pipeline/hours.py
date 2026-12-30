"""Opening hours from OpenStreetMap, as a plain week per place.

Overture has no opening hours, so they come from an Overpass server. The query names the few columns
that are used: position, name, kind and hours. Contact details are never asked for.
"""
import csv
import io
import math
import re
import unicodedata
import urllib.parse
import urllib.request

SERVERS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
KEYS = ["amenity", "shop", "tourism", "leisure"]
DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
SAME, INSIDE = 150, 70  # metres, for equal names and for names that contain each other

# Places that the other source lacks are added. Doctors and offices are not, they are often named after a person.
KINDS = {
    "amenity": {"restaurant": "restaurant", "fast_food": "restaurant", "food_court": "restaurant", "cafe": "cafe", "ice_cream": "bakery",
                "bar": "bar", "pub": "bar", "nightclub": "bar", "pharmacy": "pharmacy", "hospital": "health", "bank": "money",
                "bureau_de_change": "money", "theatre": "culture", "cinema": "culture", "library": "culture", "arts_centre": "culture",
                "place_of_worship": "sight", "marketplace": "shop", "post_office": "public", "public_bath": "wellness"},
    "tourism": {"museum": "museum", "gallery": "museum", "attraction": "sight", "viewpoint": "sight", "zoo": "park", "aquarium": "culture",
                "theme_park": "culture", "information": "public"},
    "leisure": {"park": "park", "garden": "park", "hammam": "wellness"},
    "shop": {"bakery": "bakery", "pastry": "bakery", "confectionery": "bakery", "supermarket": "shop", "mall": "shop", "department_store": "shop",
             "convenience": "shop", "books": "shop", "clothes": "shop", "shoes": "shop", "electronics": "shop", "mobile_phone": "shop",
             "chemist": "shop", "cosmetics": "shop", "gift": "shop", "greengrocer": "shop", "deli": "shop", "spices": "shop", "tea": "shop"},
}


def fetch(bbox):
    """Rows [lat, lon, name, key, value, opening_hours]."""
    west, south, east, north = bbox
    columns = ",".join(["::lat", "::lon", "name", *KEYS, "opening_hours"])
    query = (f'[out:csv({columns};false;"\\t")][timeout:120];'
             f'nwr["opening_hours"]["name"]({south},{west},{north},{east});out center;')
    problem = None
    for server in SERVERS:
        request = urllib.request.Request(server, urllib.parse.urlencode({"data": query}).encode(), {"User-Agent": "offline-transit-pipeline"})
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                rows = read(response.read().decode())
            if rows:
                plain = [r[-1] for r in rows if week(r[-1])]
                odd = [r[-1] for r in rows if not week(r[-1])]
                print(f"Opening hours: {len(rows)} places, {len(plain)} understood. Left out, for example: {odd[::len(odd) // 25 + 1]}")
                return rows
            problem = ValueError(f"no opening hours from {server}")
        except (OSError, ValueError) as error:
            problem = error
    raise problem


def read(text):
    out = []
    for row in csv.reader(io.StringIO(text), delimiter="\t"):
        if len(row) != len(KEYS) + 4:
            raise ValueError("unexpected answer from the Overpass server")
        key, value = next(((k, v) for k, v in zip(KEYS, row[3:]) if v), ("", ""))
        if row[0] and row[1]:
            out.append([round(float(row[0]), 5), round(float(row[1]), 5), row[2], key, value, row[-1]])
    return out


# ------------------------------------------------------------- the opening_hours text

_DAY = "(?:Mo|Tu|We|Th|Fr|Sa|Su|PH|SH)"
_DAYS = rf"{_DAY}(?:\s*-\s*{_DAY})?(?:\s*,\s*{_DAY}(?:\s*-\s*{_DAY})?)*"
_SPAN = r"\d{1,2}[:.]\d{2}\s*[-–]\s*\d{1,2}[:.]\d{2}"
_RULE = re.compile(rf"(?P<days>{_DAYS}|PH eve)?\s*:?\s*(?P<what>off|closed|24/7|{_SPAN}(?:\s*,\s*{_SPAN})*)?$", re.I)


def _day_set(text):
    chosen, special = set(), False
    for part in re.split(r"\s*,\s*", text):
        ends = [d.capitalize() if d.upper() not in ("PH", "SH") else d.upper() for d in re.split(r"\s*-\s*", part)]
        if any(d in ("PH", "SH") for d in ends):
            special = True
            continue
        a, b = DAYS.index(ends[0]), DAYS.index(ends[-1])
        chosen.update((a + i) % 7 for i in range((b - a) % 7 + 1))
    return chosen, special


def week(text):
    """'Mo-Fr 09:00-18:00; Sa 10:00-14:00' -> seven lists [open, close, ...] in minutes, Monday first.
    Closing after midnight counts on: 02:00 is 1560. None for everything that is not such a plain week,
    because half understood hours are worse than none."""
    days = [None] * 7
    # A comma before a day starts a further rule, unless it only lists days
    text = re.sub(rf"(\d{{2}}|off|closed)\s*,\s*(?={_DAY})", r"\1;", text.strip(), flags=re.I)
    text = re.sub(r"^Jan-Dec:?\s+", "", text)
    for rule in filter(None, (r.strip() for r in text.split(";"))):
        match = _RULE.match(rule)
        if not match or not match["what"]:
            return None
        if (match["days"] or "").lower() == "ph eve":
            continue
        chosen, special = _day_set(match["days"]) if match["days"] else (set(range(7)), False)
        if special and not chosen:
            continue  # only about public or school holidays
        what, spans = match["what"].lower(), []
        if what == "24/7":
            spans = [0, 1440]
        elif what not in ("off", "closed"):
            for span in what.split(","):
                a, b, c, d = map(int, re.findall(r"\d+", span))
                start, end = a * 60 + b, c * 60 + d
                if b > 59 or d > 59 or start >= 1440 or end > 2880:
                    return None
                spans += [start, end if end > start else end + 1440]
            pairs = sorted(zip(spans[::2], spans[1::2]))
            if any(p[1] > q[0] for p, q in zip(pairs, pairs[1:])):
                return None
            spans = [v for p in pairs for v in p]
        for day in chosen:
            days[day] = spans
    return [d or [] for d in days] if any(days) else None


# ------------------------------------------------------------- matching

def fold(name):
    name = unicodedata.normalize("NFD", name.replace("ı", "i").replace("İ", "i").casefold())
    return re.sub(r"[\W_]+", " ", "".join(c for c in name if not unicodedata.combining(c))).strip()


def match(rows, places, kx, ky):
    """places: [(name, other names, lat, lon)]. Returns {position: week} and the rows that fit no place."""
    cells, found, rest = {}, {}, []
    for i, (name, other, lat, lon) in enumerate(places):
        x, y = lon * kx, lat * ky
        cells.setdefault((int(x // SAME), int(y // SAME)), []).append((x, y, i, [fold(n) for n in (name, *other)]))
    for row in rows:
        lat, lon, name, _, _, text = row
        hours, key = week(text), fold(name)
        if not hours or len(key) < 2:
            continue
        x, y, best = lon * kx, lat * ky, None
        for i in range(int(x // SAME) - 1, int(x // SAME) + 2):
            for j in range(int(y // SAME) - 1, int(y // SAME) + 2):
                for a, b, at, names in cells.get((i, j), []):
                    far = math.hypot(a - x, b - y)
                    part = any(min(len(n), len(key)) > 3 and (f" {key} " in f" {n} " or f" {n} " in f" {key} ") for n in names)
                    if far <= (SAME if key in names else INSIDE if part else -1) and (best is None or (key not in names, far, at) < best[:3]):
                        best = (key not in names, far, at)
        if best is None:
            rest.append((row, hours))
        elif best[2] not in found or best[:2] < found[best[2]][0]:
            found[best[2]] = (best[:2], hours)
    return {i: h for i, (_, h) in found.items()}, rest
