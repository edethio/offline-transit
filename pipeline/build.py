"""Builds one city pack: feeds -> adapter -> timetable -> checks -> files."""
import json
from pathlib import Path

from . import calendar, pack, poi, roads, streets as street_map, timetable, water
from .config import load_adapter
from .feed import FeedError, read_gtfs, validate, write_gtfs

SCHEMA = 1
MAX_LOSS = 0.20
KEEP = "keep"


def check_counts(new, old):
    """Refuse a pack that lost more than a fifth of its content."""
    for key in ("stops", "lines", "trips", "places", "hours"):
        if old.get(key) and key in new and new[key] < old[key] * (1 - MAX_LOSS):
            raise FeedError(f"{key} fell from {old[key]} to {new[key]}")


def previous_meta(root, city_id):
    path = Path(root) / "catalog.json"
    if not path.exists():
        return None
    for city in json.loads(path.read_text())["cities"]:
        if city["id"] == city_id:
            return json.loads((Path(root) / city["meta"]["path"]).read_text())
    return None


def build_city(config, sources, root, today, dump=None, places=None, streets=None):
    """sources: feed name -> downloaded file or folder. places: result of poi.fetch(),
    or KEEP to use the places of the previous pack again. streets: result of streets.fetch(). Without
    it the street map of the previous pack stays.
    Returns (meta, changed)."""
    adapter = load_adapter(config)
    if adapter:
        feeds = {name: validate(feed) for name, feed in adapter.convert(sources, config).items()}
    else:
        feeds = {name: read_gtfs(path) for name, path in sources.items()}
    if dump:
        Path(dump).mkdir(parents=True, exist_ok=True)
        for name, feed in feeds.items():
            write_gtfs(feed, Path(dump) / f"{name}.zip")

    holidays = config.get("holidays", [])
    days, official, active = calendar.build_calendar(feeds, config["timeZone"], today, holidays)
    if not calendar.covers(days, official, today):
        raise FeedError(f"the timetable covers {days[0]} to {days[official - 1]}, not {today}")
    # Some feeds promise years, but hold trips for a part of that time only
    week = range((today - days[0]).days, (today - days[0]).days + 7)
    if not any(day in week for services in active.values() for running in services.values() for day in running):
        raise FeedError(f"no service in the week from {today}")
    document, counts = timetable.build(feeds, config, days, official, active, holidays)
    old = previous_meta(root, config["id"])
    if old:
        check_counts(counts, old["counts"])

    folder = Path(root) / "packs" / config["id"]
    files = {"timetable": {**pack.write_file(folder, "timetable", document), "required": True}}
    if config.get("walk"):
        walk = json.loads((config["folder"] / config["walk"]).read_text())
        files["walk"] = {**pack.write_file(folder, "walk", walk), "required": True}
    elif streets:
        walk = water.grid(streets, config["streets"]["bbox"])
        if walk:
            files["walk"] = {**pack.write_file(folder, "walk", walk), "required": True}
    elif old and config.get("streets") and "walk" in old["files"]:
        files["walk"] = old["files"]["walk"]
    names = roads.build(streets, config) if streets else None
    if names:
        files["roads"] = {**pack.write_file(folder, "roads", names), "required": False}
    elif old and config.get("streets") and "roads" in old["files"]:
        files["roads"] = old["files"]["roads"]
    if config.get("map"):
        files["map"] = {**pack.write_file(folder, "map", pack.raster_map(config)),
                        "required": False, "kind": "raster"}

    if places == KEEP:
        counts.update({k: old["counts"][k] for k in ("places", "hours") if k in old["counts"]})
        files["poi"] = old["files"]["poi"]
    elif places:
        stops = document["stops"]
        found = poi.build(places, list(zip((v / 1e5 for v in pack.undelta(stops["lat"])), (v / 1e5 for v in pack.undelta(stops["lon"])))),
                          config.get("landmarks", []))
        counts["places"], counts["hours"] = len(found["name"]), len(found["hours"]["at"])
        files["poi"] = {**pack.write_file(folder, "poi", found), "required": False,
                        "source": poi.version(found["release"], bool(counts["hours"]))}
        if old:
            check_counts(counts, old["counts"])

    meta = {
        "schemaVersion": SCHEMA, "city": config["id"], "name": config["name"],
        "timeZone": config["timeZone"], "locale": config["locale"],
        "center": config["center"], "bbox": config["bbox"],
        "validFrom": days[0].isoformat(), "validUntil": days[official - 1].isoformat(),
        "extrapolatedUntil": days[-1].isoformat(),
        "sources": config["sources"], "notices": _json_dates(config.get("notices", [])),
        "counts": counts, "files": files,
    }
    # Not in `files`: the app loads the street map only on request
    if streets:
        meta["streets"] = street_map.split(streets, config["streets"]["bbox"], lambda part: pack.write_raw(folder, "streets", part))
        before = (old or {}).get("streets", {}).get("size", 0)
        if meta["streets"]["size"] < before * (1 - MAX_LOSS):
            raise FeedError(f"the street map shrank from {before} to {meta['streets']['size']} bytes")
    elif old and "streets" in old and config.get("streets"):
        meta["streets"] = old["streets"]
    if config.get("names"):
        meta["names"] = config["names"]
    if old and {k: v for k, v in old.items() if k not in ("version", "builtAt")} == json.loads(json.dumps(meta)):
        return old, False
    number = 1
    if old and old["version"].startswith(today.isoformat()):
        number = int(old["version"].split(".")[1]) + 1
    meta = {"version": f"{today.isoformat()}.{number}", "builtAt": today.isoformat(), **meta}
    path = folder / meta["version"] / "meta.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(meta, ensure_ascii=False, indent=1).encode()
    path.write_bytes(data)
    pack.update_catalog(root, config, meta, data, str(path.relative_to(root)))
    return meta, True


def _json_dates(items):
    return [{k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in i.items()} for i in items]
