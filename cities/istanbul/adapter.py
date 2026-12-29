"""Converts the Istanbul sources into standard GTFS. All city quirks live here."""
import json
import re
import zipfile

import numpy as np
import pandas as pd

from pipeline.feed import FeedError, read_gtfs

FIRST_DAY, LAST_DAY = "20260101", "20271231"  # the rail source has no end date
METROBUS = re.compile(r"34(A|AS|BZ|C|G|U|Z|T)?")
ROUTE_TYPES = {"metro": 1, "tram": 0, "funicular": 7, "marmaray": 109, "ferry": 4, "cablecar": 6}

# Headways in minutes that the operator publishes as a range (rush hour to off-peak).
RANGES = {"M1A": (5, 10), "M1B": (5, 10), "M2": (4, 7), "M3": (7, 10), "M4": (4, 8), "M5": (4, 8),
          "M6": (5, 7), "M7": (5, 8), "M8": (6, 10), "M9": (6, 10), "M11": (8, 15)}
NIGHT_LINES = {"M1A", "M1B", "M2", "M4", "M5", "M6", "M7"}  # Fri to Sat and Sat to Sun, every 30 min
NIGHT_END = 30 * 60
UNKNOWN_HOURS = {"T2": (420, 1365), "F2": (420, 1365)}  # unverified
DEFAULT_HOURS = (360, 1440)


def convert(sources, config):
    rail = json.loads(open(sources["rail"], encoding="utf-8").read())
    return {"iett": bus_feed(read_gtfs(sources["iett"]), rail), "rail": rail_feed(rail)}


# ---------------------------------------------------------------- bus and Metrobus

def repair(text):
    """Undo UTF-8 that was read as cp1252, for example 'KADIKÃ–Y'."""
    raw = bytearray()
    for ch in text:
        try:
            raw += ch.encode("cp1252")
        except UnicodeEncodeError:
            if ord(ch) > 255:
                return text
            raw.append(ord(ch))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return text


def title(text):
    """Turkish title case: 'RIFAT ILGAZ CADDESİ' -> 'Rıfat Ilgaz Caddesi'."""
    text = re.sub(r"\s+", " ", text.strip()).replace("I", "ı").replace("İ", "i").lower()
    out, start = "", True
    for ch in text:
        out += {"i": "İ", "ı": "I"}.get(ch, ch.upper()) if start else ch
        start = ch in " .-/(–"
    return out


def bus_feed(feed, rail):
    routes, trips = feed["routes"].copy(), feed["trips"].copy()
    routes = routes[(routes.agency_id != "") & (routes.route_id != "")]
    routes["line"] = routes.route_short_name.map(repair)
    code = routes.route_code.str.split("_").str[-2]
    routes["direction"] = code.map({"D": "0", "G": "1"})
    trips = trips.merge(routes[["route_id", "line", "direction", "route_code"]], on="route_id", how="inner")
    if trips.empty:
        raise FeedError("no IETT trip has a known route")
    # The feed's own direction_id is the reverse of the letter in route_code.
    fallback = trips.direction_id.map({"0": "1", "1": "0"}).fillna("1")
    trips["direction"] = trips.direction.fillna(fallback)

    # The feed lists every variant as a route of its own. Travellers know lines.
    names = routes.set_index("route_id").route_long_name
    main = trips.assign(order=~trips.route_code.str.contains("_D_D0", regex=False)) \
        .groupby(["line", "order", "route_id"]).size().reset_index(name="n") \
        .sort_values(["line", "order", "n"], ascending=[True, True, False]).drop_duplicates("line")
    colour = next(l["color"] for l in rail["lines"] if l["code"] == "METROBUS").lstrip("#")
    metrobus = main.line.map(lambda l: bool(METROBUS.fullmatch(l)))
    lines = pd.DataFrame({
        "route_id": main.line, "agency_id": "1", "route_short_name": main.line,
        "route_long_name": [title(repair(names[r])).replace(" - ", " – ") for r in main.route_id],
        "route_type": np.where(metrobus, "702", "3"),
        "route_color": np.where(metrobus, colour, ""), "route_text_color": np.where(metrobus, "000000", "")})

    trips = pd.DataFrame({
        "trip_id": trips.trip_id, "route_id": trips.line, "service_id": trips.service_id,
        "trip_headsign": trips.trip_headsign.map({h: title(repair(h)) for h in trips.trip_headsign.unique()}),
        "direction_id": trips.direction,
        "shape_id": np.where(trips.line.map(lambda l: bool(METROBUS.fullmatch(l))), "metrobus", "")})
    stops = feed["stops"].drop_duplicates("stop_id")
    stops = pd.DataFrame({
        "stop_id": stops.stop_id, "stop_code": stops.stop_code, "stop_name": stops.stop_name.map(title),
        "stop_lat": stops.stop_lat, "stop_lon": stops.stop_lon, "location_type": "0"})
    path = next(l["path"] for l in rail["lines"] if l["code"] == "METROBUS")
    return {"agency": feed["agency"], "routes": lines, "trips": trips, "stops": stops,
            "stop_times": plausible_times(feed["stop_times"], trips), "calendar": feed["calendar"],
            "shapes": shape_rows("metrobus", path)}


def plausible_times(times, trips):
    """A few trips take 0 to 2 minutes from end to end. Give them the usual time of their line."""
    table = times[times.trip_id.isin(trips.trip_id)].copy()
    timed = table[table.arrival_time != ""]
    unique = {t: int(t[:-6]) * 60 + int(t[-5:-3]) for t in timed.arrival_time.unique()}
    minutes = timed.arrival_time.map(unique)
    order = timed.stop_sequence.astype(int)
    ends = pd.DataFrame({"trip_id": timed.trip_id, "m": minutes, "n": order, "row": timed.index}).sort_values("n")
    first, last = ends.drop_duplicates("trip_id"), ends.drop_duplicates("trip_id", keep="last")
    both = first.merge(last, on="trip_id", suffixes=("_a", "_b")) \
        .merge(trips[["trip_id", "route_id", "direction_id"]], on="trip_id")
    both["d"] = both.m_b - both.m_a
    bad = both.d <= 2
    usual = both[~bad].groupby(["route_id", "direction_id"]).d.median()
    broken = both[bad]
    if len(broken):
        length = [int(usual.get((r, d), 30)) for r, d in zip(broken.route_id, broken.direction_id)]
        end = broken.m_a + length
        text = [f"{m // 60:02d}:{m % 60:02d}:00" for m in end]
        for name in ("arrival_time", "departure_time"):
            table.loc[broken.row_b, name] = text
    return table


# ---------------------------------------------------------------- rail, ferries, airport coach

def clock(text, default):
    return default if text is None else int(text[:2]) * 60 + int(text[3:5])


def gtfs_time(minutes):
    total = round(minutes * 60)
    return f"{total // 3600:02d}:{total // 60 % 60:02d}:{total % 60:02d}"


def shape_rows(name, path):
    points = []
    for segment in path:
        points += [p for p in segment if not points or p != points[-1]]
    return pd.DataFrame({"shape_id": name, "shape_pt_lat": [str(p[1]) for p in points],
                         "shape_pt_lon": [str(p[0]) for p in points],
                         "shape_pt_sequence": [str(i) for i in range(len(points))]})


class RailBuilder:
    def __init__(self):
        self.trips, self.times, self.frequencies = [], [], []

    def add(self, line, stops, run, direction, windows, names, shape=""):
        """windows: (service, first departure, last departure, headway) in minutes."""
        for service, begin, end, headway in windows:
            trip = f"{line}-{len(self.trips)}"
            self.trips.append(dict(trip_id=trip, route_id=line, service_id=service, direction_id=str(direction),
                                   trip_headsign=names[stops[-1]], shape_id=shape))
            now = 0
            for n, stop in enumerate(stops):
                now += run[n - 1] if n else 0
                self.times.append(dict(trip_id=trip, stop_id=stop, stop_sequence=str(n),
                                       arrival_time=gtfs_time(now), departure_time=gtfs_time(now), timepoint="0"))
            low, high = RANGES.get(line, (None, None)) if service == "daily" else (None, None)
            self.frequencies.append(dict(
                trip_id=trip, start_time=gtfs_time(begin), end_time=gtfs_time(end),
                headway_secs=str(round(headway * 60)), exact_times="0",
                headway_min_secs=str(low * 60) if low else "", headway_max_secs=str(high * 60) if high else ""))


def rail_feed(data):
    stations = {k: tuple(v) for k, v in data["stations"].items()}
    stations["hb-taksim"] = ("Taksim Gezi Park (Havabüs)", 28.9867, 41.0375)
    stations["hb-saw"] = ("Sabiha Gökçen Havalimanı", 29.3135, 40.9060)
    names = {k: v[0] for k, v in stations.items()}
    builder, routes, shapes = RailBuilder(), [], []
    for line in data["lines"]:
        code = line["code"]
        if code == "METROBUS":
            continue  # part of the IETT feed
        routes.append(dict(route_id=code, agency_id="rail", route_long_name=line["name"],
                           route_short_name="Marmaray" if code == "MARMARAY" else code,
                           route_type=str(ROUTE_TYPES[line["type"]]), route_color=line["color"].lstrip("#")))
        shapes.append(shape_rows(code, line["path"]))
        for stops, run, windows in sections(line, names):
            for direction in (0, 1):
                step = -1 if direction else 1
                builder.add(code, stops[::step], run[::step], direction, windows(direction), names, code)
    routes.append(dict(route_id="Havabus", agency_id="rail", route_short_name="Havabüs", route_type="200",
                       route_long_name="Taksim – Sabiha Gökçen Havalimanı", route_color="1D1D1D"))
    builder.add("Havabus", ["hb-taksim", "hb-saw"], [90], 0, [("daily", 180, 1320, 30)], names)
    builder.add("Havabus", ["hb-saw", "hb-taksim"], [90], 1, [("daily", 390, 1530, 30)], names)

    used = {t["stop_id"] for t in builder.times}
    calendar = [("daily", "1111111"), ("night", "0000110"), ("sun-thu", "1111001")]
    days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    return {
        "agency": pd.DataFrame([dict(agency_id="rail", agency_name="Istanbul rail and ferries",
                                     agency_url="https://www.metro.istanbul", agency_timezone="Europe/Istanbul")]),
        "routes": pd.DataFrame(routes), "trips": pd.DataFrame(builder.trips),
        "stop_times": pd.DataFrame(builder.times), "frequencies": pd.DataFrame(builder.frequencies),
        "stops": pd.DataFrame([dict(stop_id=k, stop_name=v[0], stop_lon=str(v[1]), stop_lat=str(v[2]),
                                    location_type="0") for k, v in stations.items() if k in used]),
        "calendar": pd.DataFrame([dict(service_id=s, start_date=FIRST_DAY, end_date=LAST_DAY, **dict(zip(days, bits)))
                                  for s, bits in calendar]),
        "transfers": pd.DataFrame([dict(from_stop_id=x, to_stop_id=y, transfer_type="2",
                                        min_transfer_time=str(round(w * 60)))
                                   for a, b, w in data["walk"] if a in used and b in used for x, y in ((a, b), (b, a))]),
        "shapes": pd.concat(shapes),
    }


def sections(line, names):
    """Parts of a line that trains run through, each with a function giving its hours."""
    code, stops, run = line["code"], line["st"], line["run"]
    if code == "MARMARAY":
        found = [names[s] for s in stops]
        a = found.index("Pendik")
        b = next(i for i, n in enumerate(found) if n.startswith("Atak"))
        low, high = min(a, b), max(a, b)
        yield stops, run, lambda d: marmaray(d, 15)
        yield stops[low:high + 1], run[low:high], lambda d: marmaray(d, 8)
        return
    begin, end = UNKNOWN_HOURS.get(code, (clock(line["first"], DEFAULT_HOURS[0]), clock(line["last"], DEFAULT_HOURS[1])))
    if end < 300:
        end += 1440
    windows = [("daily", begin, end, line["head"])]
    if code in NIGHT_LINES:
        windows.append(("night", end, NIGHT_END, 30))
    start = 0
    for cut in [*line.get("cut", []), len(stops) - 1]:
        if cut > start:
            yield stops[start:cut + 1], run[start:cut], lambda d: windows
        start = cut + 1


def marmaray(direction, headway):
    """Every 30 minutes after 22:50, longer on Friday and Saturday. Sources disagree on the last train."""
    late = 1370
    close, weekend = (1400, 1520) if direction else (1408, 1528)
    return [("daily", 360, late, headway), ("sun-thu", late, close, 30), ("night", late, weekend, 30)]
