"""The list of cities that the app can search, with the feeds that may serve them.

Cities and their names in several languages come from Natural Earth (public domain), feeds from the
Mobility Database. The app gets a small file (`world.json`) and searches it on the phone, so that
nobody learns what someone is looking for. Whether a feed is any good shows only when it is built.

python3 -m pipeline.world <site folder> writes the file.
"""
import csv
import io
import json
import re
import sys
import unicodedata
import urllib.request
from pathlib import Path

from .fetch import AGENT, FEED_LIST

CITIES = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_populated_places.geojson"
LANGUAGES = ("EN", "DE", "FR")  # as in app/src/i18n
WIDEST = 30  # degrees. A larger box is an error in the data or a long-distance coach
ABROAD = 1.5  # degrees. A larger feed of another country is not a local one
LEAST = 0.9  # of the cities of the last list


def _get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=90) as response:
        return response.read()


def feeds(text):
    """Feeds that can be used without a key, with their box, or None if the box is wrong."""
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        if row["data_type"] != "gtfs" or row["status"] in ("deprecated", "inactive", "development") or not row["urls.latest"] \
                or row["urls.authentication_type"] not in ("", "0") or row["redirect.id"]:
            continue
        try:
            box = [float(row[f"location.bounding_box.{k}"]) for k in ("minimum_longitude", "minimum_latitude", "maximum_longitude", "maximum_latitude")]
        except ValueError:
            box = None
        if box and (0 in box or not (box[0] <= box[2] and box[1] <= box[3]) or max(box[2] - box[0], box[3] - box[1]) > WIDEST):
            box = None
        out.append({"id": int(row["mdb_source_id"]), "country": row["location.country_code"], "place": row["location.municipality"].strip(),
                    "region": row["location.subdivision_name"].strip(), "provider": " ".join(row["provider"].replace("\u00ad", "").split()), "box": box,
                    "url": row["urls.latest"], "source": row["urls.direct_download"], "licence": row["urls.license"].strip()})
    return out


def fold(name):
    name = unicodedata.normalize("NFD", name.replace("ı", "i").replace("ß", "ss").replace("ø", "o").replace("ł", "l").casefold())
    return re.sub(r"[^a-z0-9]+", "-", "".join(c for c in name if not unicodedata.combining(c))).strip("-")


def cities(text):
    """[{id, names: [en, de, fr], other, country, lat, lon}], large ones first."""
    out, taken = [], set()
    rows = [f["properties"] for f in json.loads(text)["features"]]
    for p in sorted(rows, key=lambda p: (-(p["POP_MAX"] or 0), p["NE_ID"])):
        country = p["ISO_A2"] if re.fullmatch(r"[A-Z]{2}", p["ISO_A2"] or "") else ""
        names = [p.get(f"NAME_{k}") or p["NAME"] for k in LANGUAGES]
        key = "-".join(filter(None, (fold(names[0]) or fold(p["NAMEASCII"] or ""), country.lower())))
        if not key or key in taken or "station" in (p["FEATURECLA"] or "").lower():
            continue
        taken.add(key)
        other = [n for n in dict.fromkeys((p["NAME"], p["NAMEPAR"], p["NAMEALT"])) if n and n not in names]
        out.append({"id": key, "names": names, "other": other, "country": country, "lat": round(p["LATITUDE"], 4), "lon": round(p["LONGITUDE"], 4)})
    return out


def serving(city, known):
    """Feeds that may serve a city, the most local first."""
    found = []
    names = {fold(n) for n in (*city["names"], *city["other"])}
    for f in known:
        named, box = f["country"] == city["country"] and fold(f["place"]) in names, f["box"]
        inside = box and box[0] <= city["lon"] <= box[2] and box[1] <= city["lat"] <= box[3]
        # Long-distance coaches and trains from abroad call at many cities, but do not serve them
        if inside and f["country"] != city["country"] and max(box[2] - box[0], box[3] - box[1]) > ABROAD:
            continue
        if inside or (named and not box):
            found.append((not named, (box[2] - box[0]) * (box[3] - box[1]) if box else 0, f["id"], f))
    return [f for *_, f in sorted(found, key=lambda x: x[:3])]


def with_places(towns, known):
    """Adds towns that only the feeds name."""
    have = {(c["country"], fold(n)) for c in towns for n in (*c["names"], *c["other"])}
    taken, more = {c["id"] for c in towns}, []
    for f in known:
        names = [n.strip() for n in re.split(r"[,/;]", f["place"]) if n.strip()]
        if not f["box"] or len(names) != 1 or max(f["box"][2] - f["box"][0], f["box"][3] - f["box"][1]) > 1.5:
            continue
        key = "-".join(filter(None, (fold(names[0]), f["country"].lower())))
        if (f["country"], fold(names[0])) in have or key in taken or not fold(names[0]):
            continue
        taken.add(key)
        w, s, e, n = f["box"]
        more.append({"id": key, "names": names * 3, "other": [], "country": f["country"], "lat": round((s + n) / 2, 4), "lon": round((w + e) / 2, 4)})
    return towns + more


def load():
    """(cities, feeds) from the sources."""
    known = feeds(_get(FEED_LIST).decode("utf-8"))
    return with_places(cities(_get(CITIES)), known), known


def document(towns, known):
    return {"schemaVersion": 1, "id": [c["id"] for c in towns], "country": [c["country"] for c in towns],
            "names": [list(dict.fromkeys(c["names"])) if len(set(c["names"])) == 1 else c["names"] for c in towns],
            "other": [c["other"] for c in towns], "lat": [round(c["lat"] * 100) for c in towns], "lon": [round(c["lon"] * 100) for c in towns],
            "data": [int(bool(serving(c, known))) for c in towns]}


def write(root):
    path = Path(root) / "world.json"
    new = document(*load())
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        for key, count in (("cities", lambda d: len(d["id"])), ("cities with data", lambda d: sum(d["data"]))):
            if count(new) < count(old) * LEAST:
                raise ValueError(f"{key} fell from {count(old)} to {count(new)}")
    path.write_text(json.dumps(new, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return new


if __name__ == "__main__":
    done = write(sys.argv[1])
    print(f"{len(done['id'])} cities, {sum(done['data'])} with a feed")
