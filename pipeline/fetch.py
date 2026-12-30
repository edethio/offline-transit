"""Downloads the feeds named in city.yml."""
import csv
import io
import os
import shutil
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import poi, streets

FEED_LIST = "https://storage.googleapis.com/storage/v1/b/mdb-csv/o/sources.csv?alt=media"
PROTOMAPS = "https://s3.us-west-2.amazonaws.com/us-west-2.opendata.source.coop/protomaps/openstreetmap/v4.pmtiles"
AGENT = {"User-Agent": "offline-transit-pipeline"}


def download(url, target, timeout=120):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as response:
        with open(part, "wb") as out:
            shutil.copyfileobj(response, out)
    os.replace(part, target)
    return target


def mobility_database(number):
    """The entry of a feed in the Mobility Database. `urls.latest` is a stable address of its newest copy."""
    with urllib.request.urlopen(urllib.request.Request(FEED_LIST, headers=AGENT), timeout=60) as response:
        for row in csv.DictReader(io.TextIOWrapper(response, encoding="utf-8")):
            if row["mdb_source_id"] == str(number) and row["data_type"] == "gtfs" and row["urls.latest"]:
                return row
    raise ValueError(f"the Mobility Database has no feed {number}")


def fetch_feeds(config, folder, refresh=False):
    sources = {}
    for name, feed in config["feeds"].items():
        suffix = Path(urlparse(feed["url"]).path).suffix if "url" in feed else ".zip"
        target = Path(folder) / config["id"] / f"{name}{suffix or '.zip'}"
        if refresh or not target.exists():
            download(feed["url"] if "url" in feed else mobility_database(feed["mobilityDatabase"])["urls.latest"], target)
        sources[name] = target
    return sources


def fetch_streets(config, folder, refresh=False):
    """The street map changes rarely and is large. The daily run keeps the published one."""
    if not config.get("streets"):
        return None
    target = Path(folder) / config["id"] / "streets.pmtiles"
    return streets.fetch(config, target) if refresh or not target.exists() else target


def fetch_places(config, folder, refresh=False):
    """Places are an extra. If their source fails, the last download is used again."""
    if not config.get("places"):
        return None
    target = Path(folder) / config["id"] / "places.json"
    if refresh or not target.exists():
        try:
            poi.fetch(config, target)
        except Exception as error:
            if not target.exists():
                raise
            print("Places not refreshed:", error)
    return target
