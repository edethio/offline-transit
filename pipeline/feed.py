"""GTFS tables in memory: reading, writing and merging feeds."""
import io
import zipfile
from pathlib import Path

import pandas as pd

TABLES = ["agency", "stops", "routes", "trips", "stop_times", "calendar", "calendar_dates",
          "frequencies", "transfers", "shapes"]
REQUIRED = ["stops", "routes", "trips", "stop_times"]


class FeedError(Exception):
    """The feed cannot be used. The pipeline then keeps the old pack."""


def _csv(handle):
    table = pd.read_csv(handle, dtype=str, encoding="utf-8-sig", index_col=False,
                        keep_default_na=False, skipinitialspace=True)
    table.columns = [c.strip() for c in table.columns]
    return table


def read_gtfs(path):
    """Read a GTFS directory or zip file. All columns are strings, missing values are ''."""
    path = Path(path)
    feed = {}
    if path.is_dir():
        for name in TABLES:
            if (path / f"{name}.txt").exists():
                feed[name] = _csv(path / f"{name}.txt")
    else:
        with zipfile.ZipFile(path) as archive:
            members = {Path(n).name: n for n in archive.namelist()}
            for name in TABLES:
                if f"{name}.txt" in members:
                    feed[name] = _csv(io.BytesIO(archive.read(members[f"{name}.txt"])))
    return validate(feed)


def validate(feed):
    for name in REQUIRED:
        if name not in feed or feed[name].empty:
            raise FeedError(f"{name}.txt is missing or empty")
    if "calendar" not in feed and "calendar_dates" not in feed:
        raise FeedError("calendar.txt and calendar_dates.txt are both missing")
    return feed


def write_gtfs(feed, path):
    """Write the tables as a standard GTFS zip, for inspection with other tools."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, table in feed.items():
            archive.writestr(f"{name}.txt", table.to_csv(index=False))


def column(table, name, default=""):
    """A column, or the default for every row if the feed does not have it."""
    if name in table:
        return table[name].fillna(default).replace("", default)
    return pd.Series([default] * len(table), index=table.index, dtype=object)


def seconds(values):
    """'25:01:30' -> 90090 as float, empty -> NaN."""
    text = values.fillna("").astype(str).str.strip()
    unique = {}
    for t in text.unique():
        parts = t.split(":")
        try:
            unique[t] = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]) if t else float("nan")
        except (ValueError, IndexError):
            raise FeedError(f"invalid time {t!r}") from None
    return text.map(unique).astype(float)
