"""Writes the configuration of a new city, region or country from its GTFS feeds.

python3 -m pipeline.new nuremberg --name Nuremberg --feed 858 [--feed https://...zip] [--around 11.08,49.45,20]

A feed is a number of the Mobility Database or the address of a zip file. Without --around the pack covers
everything the feeds serve. The result is a draft: read it, above all the licence, before you publish.
"""
import argparse
import math
from collections import Counter
from pathlib import Path

import pandas as pd
import yaml

from .config import CITIES
from .feed import column, read_gtfs
from .fetch import PROTOMAPS, fetch_feeds, mobility_database

MARGIN = 0.01  # degrees around the outermost stops


def draft(city_id, name, feeds, entries, around=None):
    """feeds: name -> GTFS tables. entries: name -> feed entry of the configuration."""
    stops = pd.concat([f["stops"].assign(uses=f["stops"].stop_id.map(Counter(f["stop_times"].stop_id)).fillna(0)) for f in feeds.values()])
    lat, lon = (pd.to_numeric(stops[c], errors="coerce") for c in ("stop_lat", "stop_lon"))
    good = lat.between(-85, 85) & lon.between(-180, 180) & ~((lat.abs() < .01) & (lon.abs() < .01)) & (stops.uses > 0)
    if around:
        x, y, km = around
        dy, dx = km / 111.2, km / 111.2 / math.cos(math.radians(y))
        box, center = [x - dx, y - dy, x + dx, y + dy], [x, y]
    else:
        used = stops.uses[good]
        busiest = used.groupby([lat[good].round(2), lon[good].round(2)]).sum().idxmax()
        # Single stops far away, such as a coach to another country, must not blow up the map
        low, high = (lambda v: v.quantile(.002) - MARGIN), (lambda v: v.quantile(.998) + MARGIN)
        box, center = [low(lon[good]), low(lat[good]), high(lon[good]), high(lat[good])], [busiest[1], busiest[0]]
    agencies = pd.concat([f["agency"] for f in feeds.values() if "agency" in f] or [pd.DataFrame()])
    zones, languages = Counter(column(agencies, "agency_timezone")), Counter(column(agencies, "agency_lang"))
    owners = [a for a, _ in Counter(column(agencies, "agency_name")).most_common(3)]
    zone, language = (c.most_common(1)[0][0] if c else "" for c in (zones, languages))
    box = [round(float(v), 3) for v in box]
    return {
        "publish": False, "name": name, "localName": name, "country": "", "timeZone": zone or "UTC",
        "locale": (language or "en").split("-")[0].split("_")[0].lower(), "center": [round(float(v), 4) for v in center], "bbox": box,
        "feeds": entries, "places": True,
        "sources": [
            {"name": "Timetable", "url": "", "licence": "CHECK", "licenceUrl": "", "attribution": ", ".join(owners)},
            {"name": "Restaurants, hotels and sights", "onMap": False, "url": "https://overturemaps.org", "licence": "CDLA Permissive 2.0, Apache 2.0, CC0 1.0, ODbL 1.0",
             "licenceUrl": "https://docs.overturemaps.org/attribution/",
             "attribution": "Overture Maps Foundation. Includes data from Meta, Foursquare, Microsoft and AllThePlaces. Adapted: selected, names shortened. Opening hours and sights: © OpenStreetMap contributors, ODbL 1.0."},
            {"name": "Detailed street map", "url": "https://protomaps.com", "licence": "ODbL 1.0", "licenceUrl": "https://opendatacommons.org/licenses/odbl/1-0/",
             "attribution": "© OpenStreetMap contributors. Tiles: Protomaps. Adapted: cut to the area, buildings and shops left out."}],
        "streets": {"url": PROTOMAPS, "bbox": list(box)},
    }


def main():
    parser = argparse.ArgumentParser(prog="pipeline.new", description="Draft the configuration of a new city, region or country")
    parser.add_argument("city", help="short name of the folder, such as nuremberg")
    parser.add_argument("--name", required=True, help="English name shown in the app")
    parser.add_argument("--feed", action="append", required=True, help="Mobility Database number or address")
    parser.add_argument("--around", type=lambda s: [float(v) for v in s.split(",")], help="lon,lat,kilometres")
    parser.add_argument("--sources", default="sources")
    args = parser.parse_args()
    path = Path(CITIES) / args.city / "city.yml"
    if path.exists():
        parser.error(f"{path} exists already")
    entries = {f"feed{i}": {"mobilityDatabase": int(f)} if f.isdigit() else {"url": f} for i, f in enumerate(args.feed, 1)}
    files = fetch_feeds({"id": args.city, "feeds": entries}, args.sources, False)
    config = draft(args.city, args.name, {n: read_gtfs(p) for n, p in files.items()}, entries, args.around)
    for entry in entries.values():
        if "mobilityDatabase" in entry:
            row = mobility_database(entry["mobilityDatabase"])
            config["country"] = row["location.country_code"]
            config["sources"][0].update(url=row["urls.license"] or row["urls.direct_download"], licenceUrl=row["urls.license"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Draft. Check the licence and the attribution, then remove `publish: false`.\n"
                    + yaml.safe_dump(config, sort_keys=False, allow_unicode=True, default_flow_style=None, width=140), encoding="utf-8")
    print(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
