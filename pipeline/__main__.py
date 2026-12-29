"""python -m pipeline <city> [--out build/site] [--sources sources] [--refresh] [--dump-gtfs dir]"""
import argparse
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .build import build_city
from .config import load_city
from .feed import FeedError
from .fetch import fetch_feeds, fetch_places, fetch_streets

parser = argparse.ArgumentParser(prog="pipeline", description="Build an offline city pack")
parser.add_argument("city")
parser.add_argument("--out", default="build/site")
parser.add_argument("--sources", default="sources", help="download folder")
parser.add_argument("--refresh", action="store_true", help="download the feeds again")
parser.add_argument("--refresh-streets", action="store_true", help="load the street map again")
parser.add_argument("--today", type=date.fromisoformat, help="build as if it were this day")
parser.add_argument("--dump-gtfs", help="also write the adapted GTFS feeds here")
args = parser.parse_args()

config = load_city(args.city)
today = args.today or datetime.now(ZoneInfo(config["timeZone"])).date()
try:
    meta, changed = build_city(config, fetch_feeds(config, args.sources, args.refresh),
                               args.out, today, args.dump_gtfs,
                               fetch_places(config, args.sources, args.refresh),
                               fetch_streets(config, args.sources, args.refresh_streets))
except FeedError as error:
    sys.exit(f"Not published, the old pack stays: {error}")
print("New version" if changed else "Unchanged", meta["version"], meta["counts"],
      f"valid until {meta['validUntil']}, extrapolated until {meta['extrapolatedUntil']}")
for name, entry in meta["files"].items():
    print(f"  {name}: {entry['size'] / 1e6:.2f} MB")
if "streets" in meta:
    print(f"  streets: {meta['streets']['size'] / 1e6:.2f} MB, OpenStreetMap of {meta['streets']['date']}")
