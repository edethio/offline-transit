"""Builds the timetable file of a pack from one or more GTFS feeds."""
import base64
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from .calendar import day_start
from .feed import FeedError, column, seconds

STOP_PENALTY = 80  # metres added per stop, so that dwell and braking count when times are estimated


def distance(lat1, lon1, lat2, lon2):
    """Metres. Accurate enough for the distances inside one city."""
    k = 111195.0
    return np.hypot((lat2 - lat1) * k, (lon2 - lon1) * k * np.cos(np.radians((lat1 + lat2) / 2)))


class Names:
    def __init__(self):
        self.values, self.index = [], {}

    def add(self, text):
        if text not in self.index:
            self.index[text] = len(self.values)
            self.values.append(text)
        return self.index[text]


def bitset(positions, size):
    bits = np.zeros(size, np.uint8)
    bits[list(positions)] = 1
    return base64.b64encode(np.packbits(bits, bitorder="little").tobytes()).decode()


def encode_line(points):
    """Google's polyline encoding with five decimals."""
    out, last = [], (0, 0)
    for lat, lon in points:
        now = (round(lat * 1e5), round(lon * 1e5))
        for value in (now[0] - last[0], now[1] - last[1]):
            value = ~(value << 1) if value < 0 else value << 1
            while value >= 0x20:
                out.append(chr((0x20 | (value & 0x1F)) + 63))
                value >>= 5
            out.append(chr(value + 63))
        last = now
    return "".join(out)


PALETTE = ["1F5FA8", "B3261E", "1B7F79", "7A3E9D", "B25A00", "2E7D32", "A8326E", "5D4037", "3949AB", "6B7300"]


def is_bus(kind):
    """Buses, coaches, trolleybuses and taxis, but not bus rapid transit (702)."""
    return kind in (3, 11) or 200 <= kind < 300 or (700 <= kind < 900 and kind != 702) or kind >= 1500


def is_boat(kind):
    return kind == 4 or 1000 <= kind < 1100 or kind == 1200


def complete_lines(lines, stops, names, patterns):
    """Fills what many feeds leave out: names of lines, and colours and routes of rail lines.

    Every bus route on the map at once would hide the map, so those move to `ridePaths`, which the app
    shows for a chosen ride only."""
    place = [p if p >= 0 else s for s, p in enumerate(stops["parent"])]
    of_line = defaultdict(list)
    for p in patterns:
        weight = len(p["trips"]["start"]) if "trips" in p else 1
        of_line[p["line"]].append((weight, p["stops"]))
    colours, ride_paths = 0, []
    for i, kind in enumerate(lines["type"]):
        found = of_line[i]
        if found and not lines["long"][i]:
            _, longest = max(found, key=lambda f: (f[0], len(f[1])))
            ends = [names[stops["name"][s]] for s in (longest[0], longest[-1])]
            lines["long"][i] = " - ".join(ends)
        bus = is_bus(kind)
        ride_paths.append(lines["paths"][i] if bus else [])
        if bus:
            lines["paths"][i] = []
            continue
        if is_boat(kind):
            continue
        if not lines["color"][i]:
            lines["color"][i], lines["textColor"][i] = PALETTE[colours % len(PALETTE)], "FFFFFF"
            colours += 1
        if not lines["paths"][i]:
            covered = set()  # by station: a train that skips stops adds no second route
            for _, route in sorted(found, key=lambda f: -len(f[1])):
                if not covered.issuperset(place[s] for s in route):
                    covered.update(place[s] for s in route)
                    lines["paths"][i].append(encode_line((stops["lat"][s] / 1e5, stops["lon"][s] / 1e5) for s in route))
    if any(ride_paths):
        lines["ridePaths"] = ride_paths


def delta(values):
    return [int(v) for v in np.diff(np.asarray(values, dtype=np.int64), prepend=0)]


def fractions(lat, lon, travelled, timed):
    """Position of every stop between its timed neighbours: (previous, next, share)."""
    if travelled is None:
        steps = distance(lat[:-1], lon[:-1], lat[1:], lon[1:]) + STOP_PENALTY
        travelled = np.concatenate([[0.0], np.cumsum(steps)])
    anchors = np.flatnonzero(timed)
    where = np.searchsorted(anchors, np.arange(len(timed)), side="right") - 1
    before = anchors[where]
    after = anchors[np.minimum(where + 1, len(anchors) - 1)]
    span = travelled[after] - travelled[before]
    share = np.divide(travelled - travelled[before], span, out=np.zeros(len(timed)), where=span > 0)
    return before, after, share


def _trips(feed, bbox):
    """Yields trip_id, stop ids, arrival, departure, quality, pickup and drop-off arrays."""
    stops = feed["stops"].drop_duplicates("stop_id").set_index("stop_id")
    lat = pd.to_numeric(stops.stop_lat, errors="coerce")
    lon = pd.to_numeric(stops.stop_lon, errors="coerce")
    known = lat.notna() & lon.notna()
    inside = known & lon.between(bbox[0], bbox[2]) & lat.between(bbox[1], bbox[3])
    table = feed["stop_times"]
    codes, trip_ids = pd.factorize(table.trip_id)
    order = np.lexsort((pd.to_numeric(table.stop_sequence).to_numpy(), codes))
    position = stops.index.get_indexer(table.stop_id)[order]
    arrival = seconds(column(table, "arrival_time")).to_numpy()[order]
    departure = seconds(column(table, "departure_time")).to_numpy()[order]
    arrival = np.where(np.isnan(arrival), departure, arrival)
    departure = np.where(np.isnan(departure), arrival, departure)
    exact = (column(table, "timepoint", "1") != "0").to_numpy()[order]
    pickup = (column(table, "pickup_type", "0") != "1").to_numpy()[order]
    drop = (column(table, "drop_off_type", "0") != "1").to_numpy()[order]
    travelled = None
    if "shape_dist_traveled" in table:
        travelled = pd.to_numeric(table.shape_dist_traveled, errors="coerce").to_numpy()[order]
    codes = codes[order]
    starts = np.flatnonzero(np.r_[True, codes[1:] != codes[:-1]])
    ends = np.r_[starts[1:], len(codes)]
    lat, lon, known, inside = (x.to_numpy() for x in (lat, lon, known, inside))
    cache = {}
    for a, b in zip(starts, ends):
        rows = np.arange(a, b)
        where = position[rows]
        keep = (where >= 0) & known[where]
        if keep.sum() < 2:
            continue
        if not keep.all():
            # A stop without a position cannot be shown, but its time still counts for the ride.
            # Until it is dropped below, it borrows the position of the nearest known stop before it.
            located = np.flatnonzero(keep)
            where = where[located[np.maximum(np.searchsorted(located, np.arange(len(rows)), side="right") - 1, 0)]]
        timed = ~np.isnan(arrival[rows])
        if not (timed[0] and timed[-1]):
            continue
        arr, dep = arrival[rows], departure[rows]
        if not timed.all():
            ride = travelled[rows] if travelled is not None else None
            if ride is not None and (np.isnan(ride).any() or (np.diff(ride) < 0).any()):
                ride = None
            key = (where.tobytes(), timed.tobytes()) if ride is None else None
            if key is None or key not in cache:
                found = fractions(lat[where], lon[where], ride, timed)
                if key is not None:
                    cache[key] = found
            else:
                found = cache[key]
            before, after, share = found
            guess = np.round(dep[before] + share * (arr[after] - dep[before]))
            arr, dep = np.where(timed, arr, guess), np.where(timed, dep, guess)
        times = np.column_stack([arr, dep]).ravel()
        if (np.diff(times) < 0).any():
            continue  # a trip that runs backwards in time cannot be used
        box = inside[where] & keep
        if not box.all():
            rows, where, arr, dep, timed = rows[box], where[box], arr[box], dep[box], timed[box]
            if len(rows) < 2:
                continue
        yield (trip_ids[codes[a]], where, arr.astype(np.int64), dep.astype(np.int64),
               timed & exact[rows], pickup[rows], drop[rows])


def overtakes(p, q, gap):
    """True if a trip with profile q, starting gap seconds after one with p, passes it anywhere."""
    return bool(((q[0] + gap < p[0]) | (q[1] + gap < p[1])).any())


def split_overtaking(trips, profiles, days_of):
    """Distribute trips (start, service, profile) so that none overtakes another on the same day."""
    clash = {}

    def share_day(a, b):
        key = (a, b) if a < b else (b, a)
        if key not in clash:
            clash[key] = not days_of[a].isdisjoint(days_of[b])
        return clash[key]

    groups = []
    slowest = max(int(p[0][-1]) for p in profiles)
    for trip in sorted(trips, key=lambda t: (t[0], int(profiles[t[2]][0][-1]), t[1])):
        for group in groups:
            fits = True
            for other in reversed(group):
                gap = trip[0] - other[0]
                if gap >= slowest:
                    break
                if other[2] == trip[2] or not share_day(other[1], trip[1]):
                    continue
                if overtakes(profiles[other[2]], profiles[trip[2]], gap):
                    fits = False
                    break
            if fits:
                group.append(trip)
                break
        else:
            groups.append([trip])
    return groups


def build(feeds, config, days, official, active, holidays=()):
    """Returns the timetable document and its counts."""
    names, stop_columns, stop_index = Names(), defaultdict(list), {}
    line_columns, line_index = defaultdict(list), {}
    services, service_days, service_index = [], [], {}
    patterns, skipped, transfer_columns = [], 0, defaultdict(list)
    departures = 0
    many = len(feeds) > 1

    for feed_name, feed in feeds.items():
        prefix = f"{feed_name}:" if many else ""
        stops = feed["stops"].drop_duplicates("stop_id").reset_index(drop=True)
        rows = stops.to_dict("records")
        row_of = {r["stop_id"]: i for i, r in enumerate(rows)}

        def stop(i):
            row = rows[i]
            key = prefix + row["stop_id"]
            if key in stop_index:
                return stop_index[key]
            parent = -1
            if row.get("parent_station") in row_of:
                parent = stop(row_of[row["parent_station"]])
            stop_index[key] = len(stop_index)
            stop_columns["id"].append(key)
            stop_columns["name"].append(names.add(row["stop_name"]))
            stop_columns["lat"].append(round(float(row["stop_lat"]) * 1e5))
            stop_columns["lon"].append(round(float(row["stop_lon"]) * 1e5))
            stop_columns["parent"].append(parent)
            stop_columns["kind"].append(int(row.get("location_type") or 0))
            stop_columns["platform"].append(row.get("platform_code") or "")
            return stop_index[key]

        for service, positions in sorted(active[feed_name].items()):
            service_index[prefix + service] = len(services)
            services.append(bitset(positions, len(days)))
            service_days.append(set(positions))

        routes = feed["routes"].drop_duplicates("route_id").set_index("route_id").to_dict("index")
        shapes = _shapes(feed)
        trips = feed["trips"].drop_duplicates("trip_id").set_index("trip_id").to_dict("index")
        frequencies = defaultdict(list)
        if "frequencies" in feed:
            for row in feed["frequencies"].to_dict("records"):
                frequencies[row["trip_id"]].append(row)

        def line(route_id):
            key = prefix + route_id
            if key not in line_index:
                route = routes[route_id]
                line_index[key] = len(line_index)
                line_columns["id"].append(key)
                line_columns["short"].append(route.get("route_short_name") or "")
                line_columns["long"].append(route.get("route_long_name") or "")
                line_columns["type"].append(int(route["route_type"]))
                line_columns["color"].append(route.get("route_color") or "")
                line_columns["textColor"].append(route.get("route_text_color") or "")
                line_columns["paths"].append([])
            return line_index[key]

        grouped = {}
        for trip_id, where, arr, dep, exact, pickup, drop in _trips(feed, config["bbox"]):
            trip = trips.get(trip_id)
            if trip is None or trip["route_id"] not in routes:
                skipped += 1
                continue
            service = service_index.get(prefix + trip["service_id"])
            if service is None or not service_days[service]:
                continue
            quality = "".join("s" if q else "e" for q in exact)
            key = (trip["route_id"], trip.get("direction_id") or "0", where.tobytes(),
                   pickup.tobytes(), drop.tobytes(), quality)
            group = grouped.get(key)
            if group is None:
                group = grouped[key] = dict(stops=where, pickup=pickup, drop=drop, quality=quality,
                                            profiles=[], index={}, trips=set(), frequencies=[],
                                            headsigns=Counter(), shapes=set())
            start = int(dep[0])
            profile = (arr - start, dep - start)
            code = profile[0].tobytes() + profile[1].tobytes()
            number = group["index"].setdefault(code, len(group["profiles"]))
            if number == len(group["profiles"]):
                group["profiles"].append(profile)
            group["headsigns"][trip.get("trip_headsign") or ""] += 1
            if trip.get("shape_id"):
                group["shapes"].add(trip["shape_id"])
            if trip_id not in frequencies:
                group["trips"].add((start, service, number))
                continue
            for row in frequencies[trip_id]:
                begin, end = (int(x) for x in seconds(pd.Series([row["start_time"], row["end_time"]])))
                headway = int(row["headway_secs"])
                if row.get("exact_times") == "1":
                    group["trips"].update((t, service, number) for t in range(begin, end, headway))
                    continue
                entry = {"service": service, "from": begin, "to": end, "headway": headway, "profile": number}
                for source, target in (("headway_min_secs", "headwayMin"), ("headway_max_secs", "headwayMax")):
                    if row.get(source):
                        entry[target] = int(row[source])
                group["frequencies"].append(entry)

        for key, group in grouped.items():
            position = line(key[0])
            indices = [stop(i) for i in group["stops"]]
            base = {"line": position, "direction": int(key[1]),
                    "headsign": names.add(group["headsigns"].most_common(1)[0][0]
                                          or rows[group["stops"][-1]]["stop_name"]),
                    "stops": indices, "quality": group["quality"]}
            for field, allowed in (("noPickup", group["pickup"]), ("noDropOff", group["drop"])):
                blocked = np.flatnonzero(~allowed)
                if len(blocked):
                    base[field] = blocked.tolist()
            if "e" not in group["quality"]:
                base.pop("quality")
            for path in sorted(group["shapes"]):
                if path in shapes and shapes[path] not in line_columns["paths"][position]:
                    line_columns["paths"][position].append(shapes[path])
            parts = split_overtaking(group["trips"], group["profiles"], service_days) if group["trips"] else []
            for part in parts:
                patterns.append({**base, **_part(part, group["profiles"])})
                departures += len(part)
            if group["frequencies"]:
                used = sorted({f["profile"] for f in group["frequencies"]})
                patterns.append({**base, "profiles": _profiles(group["profiles"], used),
                                 "frequencies": [{**f, "profile": used.index(f["profile"])}
                                                 for f in group["frequencies"]]})

        for row in feed["transfers"].to_dict("records") if "transfers" in feed else ():
            a, b = (stop_index.get(prefix + row[k]) for k in ("from_stop_id", "to_stop_id"))
            if a is None or b is None or row.get("transfer_type") in ("1", "4", "5"):
                continue
            transfer_columns["from"].append(a)
            transfer_columns["to"].append(b)
            transfer_columns["minSeconds"].append(int(row.get("min_transfer_time") or 0))
            transfer_columns["type"].append(int(row.get("transfer_type") or 0))

    if not patterns:
        raise FeedError("no usable trips")
    complete_lines(line_columns, stop_columns, names.values, patterns)
    if not any(stop_columns["platform"]):
        stop_columns.pop("platform")
    for coordinate in ("lat", "lon"):
        stop_columns[coordinate] = delta(stop_columns[coordinate])
    document = {
        "schemaVersion": 1,
        "days": {"first": days[0].isoformat(), "official": official,
                 "start": delta([day_start(d, config["timeZone"]) for d in days]),
                 "holiday": [i for i, d in enumerate(days) if d in {h["date"] for h in holidays}]},
        "services": services, "names": names.values, "stops": dict(stop_columns),
        "lines": dict(line_columns), "patterns": patterns,
        "transfers": {k: transfer_columns[k] for k in ("from", "to", "minSeconds", "type")},
    }
    counts = {"stops": len(stop_index), "lines": len(line_index), "patterns": len(patterns),
              "trips": departures, "skippedTrips": skipped}
    return document, counts


def _profiles(profiles, used):
    result = []
    for number in used:
        arr, dep = profiles[number]
        entry = {"arr": delta(arr)}
        if not np.array_equal(arr, dep):
            entry["dep"] = delta(dep)
        result.append(entry)
    return result


def _part(trips, profiles):
    trips = sorted(trips)
    used = sorted({t[2] for t in trips})
    place = {n: i for i, n in enumerate(used)}
    return {"profiles": _profiles(profiles, used),
            "trips": {"start": delta([t[0] for t in trips]), "service": [t[1] for t in trips],
                      "profile": [place[t[2]] for t in trips]}}


def _shapes(feed):
    if "shapes" not in feed:
        return {}
    table = feed["shapes"].assign(n=pd.to_numeric(feed["shapes"].shape_pt_sequence)).sort_values(["shape_id", "n"])
    return {name: encode_line(zip(g.shape_pt_lat.astype(float), g.shape_pt_lon.astype(float)))
            for name, g in table.groupby("shape_id")}
