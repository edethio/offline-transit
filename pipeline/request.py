"""Answers a request for a new city: looks for timetables, builds the pack and says what was found.

    python3 -m pipeline.request build --city vienna-at --site . --draft /tmp/draft
    python3 -m pipeline.request merge --site . --draft /tmp/draft

The text of a request comes from strangers. Only the short name of a city that is in the list of
world.py is ever taken from it.
result.json tells whether the licence of every feed is known to allow a copy (`clear`).
"""
import argparse
import json
import math
import re
import shutil
import urllib.request
import zipfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml

from . import calendar, pack, world
from .build import build_city
from .config import load_city
from .feed import FeedError, column, read_gtfs
from .fetch import AGENT, fetch_places, fetch_streets
from .new import draft
from .publish import verify

RADIUS = 25  # kilometres around the centre
NEAR = 10  # kilometres in which a feed must have stops
FEW = 5  # stops
SAME = 0.3  # share of common lines from which a second feed repeats the first
MOST = 6  # feeds to try
LARGEST, UNPACKED, SITE = 200e6, 1.5e9, 850e6  # bytes. GitHub Pages holds 1 GB

# Terms that allow to pass on an adapted copy with attribution
OPEN = re.compile(r"creativecommons\.org/(licenses/by(-sa)?/|publicdomain/)|opendatacommons\.org/licenses/|govdata\.de/dl-de/|"
                  r"open-government-licence|licence-ouverte|open-licence|licence-odbl|vvlibri\.org/fr/licence/odbl", re.I)


# Terms that the database lacks and the owner has approved: number of the feed -> what the app shows
KNOWN = {
    648: {"url": "https://www.wienerlinien.at/open-data", "licence": "CC BY 4.0", "licenceUrl": "https://creativecommons.org/licenses/by/4.0/",
          "attribution": "Wiener Linien, Stadt Wien (data.wien.gv.at). Adapted: cut to the city, missing times estimated."},
}


def allowed(entry):
    return entry["id"] in KNOWN or bool(OPEN.search(entry["licence"]))


class Refused(Exception):
    """An answer for the person who asked."""


def city_in(text):
    """The short name in a request, or None. Everything else in it is ignored."""
    match = re.search(r"\b(?:City|Stadt|Ville) ID\s*:?\s*([a-z0-9]+(?:-[a-z0-9]+)*)\b", text or "")
    return match[1] if match and len(match[1]) <= 80 else None


def download(url, target):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=90) as response, open(target, "wb") as out:
        size = 0
        while block := response.read(1 << 20):
            size += len(block)
            if size > LARGEST:
                raise FeedError("the file is too large")
            out.write(block)
    with zipfile.ZipFile(target) as archive:
        if sum(i.file_size for i in archive.infolist()) > UNPACKED:
            raise FeedError("the file is too large")
    return target


def local(feed, city, today):
    """Departures and lines near the centre in the coming week."""
    lat, lon = (pd.to_numeric(feed["stops"][c], errors="coerce") for c in ("stop_lat", "stop_lon"))
    ky = 111.2
    near = ((lat - city["lat"]) * ky) ** 2 + ((lon - city["lon"]) * ky * math.cos(math.radians(city["lat"]))) ** 2 < NEAR ** 2
    services = calendar.active_days(feed)
    week = {s: sum(0 <= (d - today).days < 7 for d in days) for s, days in services.items()}
    if not any(week.values()):
        end = max((max(d) for d in services.values() if d), default=None)
        raise FeedError(f"the timetable ended on {end}" if end and end < today else "no service this week")
    times = feed["stop_times"][feed["stop_times"].stop_id.isin(set(feed["stops"].stop_id[near]))]
    trips = feed["trips"].assign(runs=feed["trips"].service_id.map(week).fillna(0)).set_index("trip_id")
    runs = times.trip_id.map(trips.runs).fillna(0)
    used = times[runs > 0]
    if used.stop_id.nunique() < FEW:
        raise FeedError("hardly any stops near the centre")
    routes = feed["routes"].assign(label=column(feed["routes"], "route_type") + ":" + column(feed["routes"], "route_short_name")).set_index("route_id").label
    return int(runs.sum()), set(used.trip_id.map(trips.route_id).map(routes))


def choose(city, candidates, folder, today):
    """The feed with the most departures and others that add lines. Returns {name: (entry, feed, config)} and notes."""
    good, notes = [], []
    for entry in candidates[:MOST]:
        problem = None  # the operator's own address is newer than the copy in the database
        for config in ({"url": entry["source"]}, {"mobilityDatabase": entry["id"]}):
            try:
                feed = read_gtfs(download(entry["url"] if "mobilityDatabase" in config else entry["source"], Path(folder) / f"{entry['id']}.zip"))
                good.append((*local(feed, city, today), entry, feed, config))
                break
            except Exception as error:  # a broken feed must not stop the others
                if problem is None or isinstance(error, FeedError) and problem.startswith("cannot"):
                    problem = str(error) if isinstance(error, FeedError) else f"cannot be loaded ({type(error).__name__})"
        else:
            notes.append((entry, problem))
    good.sort(key=lambda g: (-g[0], g[2]["id"]))
    chosen, lines = {}, set()
    for _, own, entry, feed, config in good:
        if chosen and len(own & lines) >= SAME * len(own):
            notes.append((entry, "repeats the lines of another source"))
            continue
        chosen[f"feed{len(chosen) + 1}"] = (entry, feed, config)
        lines |= own
    return chosen, notes


def configure(city, chosen):
    config = draft(city["id"], city["names"][0], {n: c[1] for n, c in chosen.items()}, {n: c[2] for n, c in chosen.items()}, [city["lon"], city["lat"], RADIUS])
    names = dict(zip(("en", "de", "fr"), city["names"]))
    config.update(country=city["country"], names=names, localName=names.get(config["locale"], names["en"]))
    del config["publish"]
    sources = [{"name": f"Timetable {e['provider']}"[:80], "url": e["licence"] or e["source"], "licence": "See the terms", "licenceUrl": e["licence"] or e["source"],
                "attribution": f"{e['provider']}. Adapted: cut to the city, missing times estimated.", **KNOWN.get(e["id"], {})} for e, _, _ in chosen.values()]
    config["sources"] = sources + config["sources"][1:]
    return config


def covering(root, city):
    """A published city whose area holds this one."""
    for c in json.loads((Path(root) / "catalog.json").read_text())["cities"]:
        w, s, e, n = c["bbox"]
        if w <= city["lon"] <= e and s <= city["lat"] <= n:
            return c["name"]
    return None


def folder_size(path):
    return sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file() and ".git" not in f.parts)


def answer(key, root, target, towns, known, day=None):
    """Builds the pack in `target`. Returns the text for the request and whether all licences are known."""
    city = next((c for c in towns if c["id"] == key), None)
    if not city:
        raise Refused("This city is not in the list. Please choose it in the search of the app.")
    if name := covering(root, city):
        raise Refused(f"**{city['names'][0]}** is already in the app, as part of **{name}**.")
    candidates = world.serving(city, known)
    if not candidates:
        raise Refused(f"There is no open timetable for **{city['names'][0]}** in the Mobility Database.")
    target = Path(target)
    downloads = target / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    today = day or datetime.now(ZoneInfo("UTC")).date()
    chosen, notes = choose(city, candidates, downloads, today)
    tried = "\n".join(f"- {e['provider']} (mdb-{e['id']}): {' '.join(str(why).split())[:160]}" for e, why in notes)
    if not chosen:
        raise Refused(f"There are entries for **{city['names'][0]}**, but none can be used at the moment:\n\n{tried}")
    folder = target / "cities" / key
    folder.mkdir(parents=True)
    (folder / "city.yml").write_text(yaml.safe_dump(configure(city, chosen), sort_keys=False, allow_unicode=True, default_flow_style=None, width=140), encoding="utf-8")
    config = load_city(key, target / "cities")
    today = day or datetime.now(ZoneInfo(config["timeZone"])).date()
    try:
        places = fetch_places(config, downloads)
    except Exception as error:
        print("No places:", error)
        places = None
    streets = fetch_streets(config, downloads)
    site = target / "site"
    site.mkdir()
    try:
        meta, _ = build_city(config, {n: downloads / f"{e['id']}.zip" for n, (e, _, _) in chosen.items()}, site, today, places=places, streets=streets)
    except FeedError as error:
        raise Refused(f"The timetable of **{city['names'][0]}** cannot be used: {error}") from error
    verify(site, key)
    if folder_size(root) + folder_size(site) > SITE:
        raise Refused("There is no space left on the server for another city.")
    clear = all(allowed(e) for e, _, _ in chosen.values())
    size = sum(f["size"] for f in meta["files"].values()) / 1e6
    text = [f"**{city['names'][0]}** can be built.", "",
            f"- {meta['counts']['stops']:,} stops, {meta['counts']['lines']:,} lines, valid until {meta['validUntil']}",
            f"- {size:.1f} MB, street map {meta['streets']['size'] / 1e6:.0f} MB" if "streets" in meta else f"- {size:.1f} MB", "", "Sources:"]
    text += [f"- {e['provider']} (mdb-{e['id']}), licence: {KNOWN.get(e['id'], e)['licence'] or 'not stated'}{'' if allowed(e) else ' **(to be checked)**'}" for e, _, _ in chosen.values()]
    return "\n".join(text + (["", "Not used:", tried] if tried else [])), clear


def merge(root, target, key):
    """Moves a finished pack into the site. Other cities stay as they are, also if they changed meanwhile."""
    root, target = Path(root), Path(target)
    shutil.copytree(target / "cities" / key, root / "cities" / key, dirs_exist_ok=True)
    shutil.copytree(target / "site/packs" / key, root / "packs" / key, dirs_exist_ok=True)
    entry = next(c for c in json.loads((target / "site/catalog.json").read_text())["cities"] if c["id"] == key)
    pack.add_to_catalog(root, entry)
    verify(root, key)


def main():
    parser = argparse.ArgumentParser(prog="pipeline.request")
    parser.add_argument("action", choices=["build", "merge"])
    parser.add_argument("--site", default=".")
    parser.add_argument("--draft", required=True)
    parser.add_argument("--request", help="file with the text of the request")
    parser.add_argument("--city", help="short name, instead of --request")
    parser.add_argument("--today", type=date.fromisoformat, help="build as if it were this day")
    args = parser.parse_args()
    draft_folder = Path(args.draft)
    result = draft_folder / "result.json"
    if args.action == "merge":
        done = json.loads(result.read_text())
        merge(args.site, draft_folder, done["city"])
        return
    draft_folder.mkdir(parents=True, exist_ok=True)
    key = args.city or city_in(Path(args.request).read_text(encoding="utf-8"))
    try:
        if not key:
            raise Refused("The request does not name a city from the list. Please send it from the search of the app.")
        text, clear = answer(key, args.site, draft_folder, *world.load(), args.today)
        done = {"city": key, "built": True, "clear": clear, "text": text}
    except Refused as error:
        done = {"city": key, "built": False, "clear": False, "text": str(error)}
    result.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    (draft_folder / "answer.md").write_text(done["text"] + "\n", encoding="utf-8")
    print(done["text"])


if __name__ == "__main__":
    main()
