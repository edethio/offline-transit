"""Daily run: rebuilds every city in a published site and keeps the old pack if anything is wrong.

python3 -m pipeline.publish <site folder>. Exit code 1 if a city could not be refreshed. The site is
then still complete, because a pack becomes visible only after it was read back successfully.
"""
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import pack, poi
from .build import KEEP as KEEP_PLACES, build_city, previous_meta
from .config import load_city, published
from .fetch import fetch_feeds, fetch_places, fetch_streets

KEEP = 2  # versions on the server, so that a running download can finish


def verify(root, city_id):
    """Reads the published version back, as the app will."""
    entry = next(c for c in json.loads((root / "catalog.json").read_text())["cities"] if c["id"] == city_id)
    data = (root / entry["meta"]["path"]).read_bytes()
    if len(data) != entry["meta"]["size"] or hashlib.sha256(data).hexdigest() != entry["meta"]["sha256"]:
        raise ValueError("meta.json does not match the catalog")
    meta = json.loads(data)
    for file in meta["files"].values():
        pack.read_file(root / entry["meta"]["path"], file)
    for part in meta.get("streets", {}).get("parts", []):
        pack.read_raw(root / entry["meta"]["path"], part)
    return meta


def prune(root, city_id):
    """Deletes versions and files that neither the current nor the previous version uses."""
    folder = root / "packs" / city_id
    number = lambda p: (p.name.split(".")[0], int(p.name.split(".")[1]))
    versions = sorted((p for p in folder.iterdir() if (p / "meta.json").exists()), key=number)
    for old in versions[:-KEEP]:
        shutil.rmtree(old)
    used = {Path(f["path"]).name for v in versions[-KEEP:]
            for f in pack.entries(json.loads((v / "meta.json").read_text()))}
    for file in (folder / "files").iterdir():
        if file.name not in used:
            file.unlink()


def refresh(root, city_id, downloads, today=None):
    """Builds in a copy and moves the result over only when it is sound. Returns (meta, changed)."""
    config = load_city(city_id)
    today = today or datetime.now(ZoneInfo(config["timeZone"])).date()
    feeds, before, places = fetch_feeds(config, downloads, True), previous_meta(root, city_id), None
    if config.get("places"):
        # The source appears once a month and is large, so load it only when it is new.
        known = ((before or {}).get("files", {}).get("poi") or {}).get("source")
        try:
            places = KEEP_PLACES if known and known == poi.version(poi.latest_release()) else fetch_places(config, downloads, True)
            if places != KEEP_PLACES and before and before["counts"].get("hours") and not json.loads(Path(places).read_text(encoding="utf-8")).get("hours"):
                places = KEEP_PLACES  # better last month's places than none with opening hours
        except Exception as error:
            if not known:
                raise
            print("Places not refreshed:", error)
            places = KEEP_PLACES
    streets = None if before else fetch_streets(config, downloads)  # large and changes rarely: only for a new city
    with tempfile.TemporaryDirectory() as folder:
        draft = Path(folder) / "site"
        draft.mkdir()
        if (root / "catalog.json").exists():
            shutil.copy(root / "catalog.json", draft)
            shutil.copytree(root / "packs", draft / "packs")
        meta, changed = build_city(config, feeds, draft, today, places=places, streets=streets)
        if changed:
            verify(draft, city_id)
            prune(draft, city_id)
            shutil.copytree(draft / "packs", root / "packs", dirs_exist_ok=True)
            shutil.copy(draft / "catalog.json", root)
            prune(root, city_id)
    return meta, changed


def main(root):
    failed = False
    for city in published():
        try:
            with tempfile.TemporaryDirectory() as downloads:
                meta, changed = refresh(root, city, downloads)
            print(f"{city}: {'new version' if changed else 'unchanged'} {meta['version']}, valid until {meta['validUntil']}")
        except Exception as error:  # one broken city must not stop the others
            failed = True
            print(f"{city}: not updated, the old version stays. {type(error).__name__}: {error}")
    sys.exit(failed)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
