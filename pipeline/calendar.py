"""Resolves GTFS calendars into concrete days."""
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .feed import FeedError, column

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
EXTRAPOLATE_DAYS = 90


def parse(text):
    return datetime.strptime(text, "%Y%m%d").date()


def active_days(feed):
    """service_id -> set of dates, exactly as the feed says."""
    services = {}
    if "calendar" in feed:
        for row in feed["calendar"].to_dict("records"):
            first, last = parse(row["start_date"]), parse(row["end_date"])
            runs = [row[d] == "1" for d in WEEKDAYS]
            services[row["service_id"]] = {
                first + timedelta(n) for n in range((last - first).days + 1)
                if runs[(first + timedelta(n)).weekday()]}
    if "calendar_dates" in feed:
        table = feed["calendar_dates"]
        for service, day, kind in zip(table.service_id, table.date, table.exception_type):
            days = services.setdefault(service, set())
            days.add(parse(day)) if kind == "1" else days.discard(parse(day))
    return services


def feed_range(feed):
    days = set().union(*active_days(feed).values())
    if not days:
        raise FeedError("no service on any day")
    return min(days), max(days)


def day_start(day, zone):
    """GTFS times count from noon minus 12 hours, which differs from midnight on clock changes."""
    return int(datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo(zone)).timestamp()) - 43200


def build_calendar(feeds, zone, today, holidays=()):
    """Common day axis for all feeds.

    Returns days (list of dates), the number of official days and, per feed, service -> list of
    active day positions. Days after the end of a feed repeat its last regular weeks. Holidays from
    the city configuration apply to the feeds they name, for feeds that do not know holidays.
    """
    ranges = {name: feed_range(feed) for name, feed in feeds.items()}
    official_end = min(r[1] for r in ranges.values())
    month = today.replace(day=1)
    first = max(max(r[0] for r in ranges.values()), (month - timedelta(1)).replace(day=1))
    if official_end < first:
        raise FeedError(f"the timetable ended on {official_end}")
    last = official_end + timedelta(EXTRAPOLATE_DAYS)
    days = [first + timedelta(n) for n in range((last - first).days + 1)]
    result = {}
    for name, feed in feeds.items():
        services, end = active_days(feed), ranges[name][1]
        own = [h for h in holidays if name in h.get("feeds", [name])]
        skip = {h["date"] for h in own}

        def on(day):
            return frozenset(s for s, active in services.items() if day in active)

        def typical(weekday):
            """The usual services of a weekday, taken from the last four weeks of the feed."""
            sample = [end - timedelta(n) for n in range(28)]
            sample = [d for d in sample if d.weekday() == weekday and d not in skip and d >= ranges[name][0]]
            return Counter(on(d) for d in sample).most_common(1)[0][0] if sample else frozenset()

        usual = [typical(w) for w in range(7)]
        replaced = {h["date"]: WEEKDAYS.index(h["runsAs"]) for h in own}
        active = {s: [] for s in services}
        for position, day in enumerate(days):
            if day in replaced:
                running = usual[replaced[day]]
            else:
                running = on(day) if day <= end else usual[day.weekday()]
            for service in running:
                active[service].append(position)
        result[name] = active
    return days, (official_end - first).days + 1, result


def covers(days, official, today: date):
    return days[0] <= today <= days[official - 1]
