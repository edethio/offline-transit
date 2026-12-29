"""Downloads the feeds named in city.yml."""
import os
import shutil
import urllib.request
from pathlib import Path

from . import poi, streets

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


def fetch_feeds(config, folder, refresh=False):
    sources = {}
    for name, feed in config["feeds"].items():
        target = Path(folder) / config["id"] / f"{name}{Path(feed['url']).suffix}"
        if refresh or not target.exists():
            download(feed["url"], target)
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
