#!/usr/bin/env python3
"""Bus, tram and train departures for Hermes. Standard library only, prints JSON.

    transit.py --from "Köln Hbf" --to Ehrenfeld [--only tram] [--at 2026-12-30T08:00] [--arrive]
    transit.py --stop Bertoldsbrunnen [--line 1] [--at ...]

Source: Transitous (https://transitous.org/api/), a community service on open timetable data. Its
policy: open-source, non-commercial, light use, User-Agent with a contact, link to its sources.
Names are looked up near the travel town if travel mode is on, otherwise near home (weather.py).
Times are Berlin time, also for places in other time zones. Always exits 0 with a status: OK, NOT_FOUND, NO_CONNECTION, BAD_TIME, FAILED.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from weather import current_place  # noqa: E402

API = "https://api.transitous.org/api/"
USER_AGENT = "hermes-personal/1.0 (+https://github.com/avtr108/remote_project)"
MAPS = "https://www.google.com/maps/"
SOURCES_URL = "https://transitous.org/sources/"
TZ = ZoneInfo("Europe/Berlin")
ONLY = {"tram": "TRAM,SUBWAY", "bus": "BUS", "train": "RAIL"}
SOON = timedelta(minutes=45)
MAX_ROWS = 6
FETCH_ROWS = 60  # enough to find one line at a busy stop


def get(path, params):
    url = API + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def local(value):
    return datetime.fromisoformat(value).astimezone(TZ) if value else None


def maps_link(a, b=None):
    """Link that opens Google's own live view; no API call and no key."""
    if b is None:
        return f"{MAPS}search/?api=1&query={a['lat']},{a['lon']}"
    return (f"{MAPS}dir/?api=1&origin={a['lat']},{a['lon']}"
            f"&destination={b['lat']},{b['lon']}&travelmode=transit")


def city(hit):
    return next((a["name"] for a in hit.get("areas") or [] if a.get("default")), None)


def find(name, near, fetch, stops_only=False):
    params = {"text": name, "place": f"{near['lat']},{near['lon']}", "placeBias": 5}
    if stops_only:
        params["type"] = "STOP"
    hits = fetch("v1/geocode", params)
    return hits[0] if hits else None


def times(planned, expected, live):
    plan, real = local(planned), local(expected) or local(planned)
    out = {"time": real.strftime("%H:%M"), "date": real.date().isoformat(), "live": bool(live)}
    if plan and live:
        out["delay_min"] = round((real - plan).total_seconds() / 60)
    return out


def mark_unconfirmed(rows, now):
    """A trip that leaves soon and has no live data may be cancelled without notice."""
    for row in rows:
        if row.get("live") is False and not row["cancelled"]:
            leaves = datetime.fromisoformat(f"{row['date']}T{row['time']}").replace(tzinfo=TZ)
            row["unconfirmed"] = timedelta(0) <= leaves - now <= SOON


def leg(part):
    a, b = part["from"], part["to"]
    if part["mode"] == "WALK":
        return {"mode": "WALK", "minutes": round(part["duration"] / 60), "to": b["name"]}
    return {"mode": part["mode"], "line": part.get("routeShortName") or part.get("displayName"),
            "toward": part.get("headsign"), "from": a["name"], "track": a.get("track"),
            **times(a.get("scheduledDeparture"), a.get("departure"), part.get("realTime")),
            "to": b["name"], "arrival": local(b.get("arrival")).strftime("%H:%M"),
            "cancelled": bool(part.get("cancelled"))}


def connections(start, end, when, arrive, near, fetch, only=None):
    a = find(start, near, fetch)
    b = find(end, a, fetch) if a else None  # look near the start: "Ehrenfeld" from Köln is not Bochum's
    if a is None or b is None:
        return {"status": "NOT_FOUND", "note": f"Ort nicht gefunden: {start if a is None else end}"}
    params = {"fromPlace": f"{a['lat']},{a['lon']}", "toPlace": f"{b['lat']},{b['lon']}", "numItineraries": 4}
    if only:
        params["transitModes"] = ONLY[only]
    if when:
        params["time"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        params["arriveBy"] = "true" if arrive else "false"
    found = fetch("v5/plan", params).get("itineraries") or []
    rows = [{"leave": local(i["startTime"]).strftime("%H:%M"), "arrive": local(i["endTime"]).strftime("%H:%M"),
             "minutes": round(i["duration"] / 60), "changes": i["transfers"],
             "legs": [leg(p) for p in i["legs"] if p["mode"] != "WALK" or p["duration"] >= 60]}
            for i in found[:MAX_ROWS]]
    return {"status": "OK" if rows else "NO_CONNECTION",
            "from": {"name": a["name"], "city": city(a)}, "to": {"name": b["name"], "city": city(b)},
            "maps_link": maps_link(a, b),
            "connections": rows}


def departures(stop, line, when, near, fetch):
    hit = find(stop, near, fetch, stops_only=True)
    if hit is None:
        return {"status": "NOT_FOUND", "note": f"Haltestelle nicht gefunden: {stop}"}
    params = {"stopId": hit["id"], "n": FETCH_ROWS}
    if when:
        params["time"] = when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for t in fetch("v5/stoptimes", params).get("stopTimes") or []:
        name = t.get("routeShortName") or t.get("displayName")
        if line and str(name).lower().replace(" ", "") != line.lower().replace(" ", ""):
            continue
        p = t["place"]
        rows.append({"mode": t.get("mode"), "line": name, "toward": t.get("headsign"), "track": p.get("track"),
                     **times(p.get("scheduledDeparture"), p.get("departure"), t.get("realTime")),
                     "cancelled": bool(t.get("cancelled") or t.get("tripCancelled") or p.get("cancelled"))})
    return {"status": "OK" if rows else "NO_CONNECTION", "stop": {"name": hit["name"], "city": city(hit)},
            "maps_link": maps_link(hit),
            "departures": rows[:MAX_ROWS * 2]}


def run(args, now=None, near=None, fetch=get):
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    near = near or current_place()[1]
    base = {"now": now.strftime("%Y-%m-%d %H:%M"), "near": near["name"], "source": SOURCES_URL}
    when = None
    if args.at:
        try:
            when = datetime.fromisoformat(args.at)
        except ValueError:
            return {**base, "status": "BAD_TIME", "note": f"Zeit nicht erkannt: {args.at}"}
        when = when if when.tzinfo else when.replace(tzinfo=TZ)
    try:
        if args.stop:
            rep = departures(args.stop, args.line, when, near, fetch)
        else:
            rep = connections(args.start, args.to, when, args.arrive, near, fetch, args.only)
        mark_unconfirmed(rep.get("departures", []), now)
        for trip in rep.get("connections", []):
            mark_unconfirmed(trip["legs"], now)
        return {**base, **rep}
    except Exception as exc:  # noqa: BLE001 - a network or format problem is reported, never raised
        return {**base, "status": "FAILED", "note": f"{type(exc).__name__}: {exc}"[:160]}


def parse(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to")
    ap.add_argument("--stop")
    ap.add_argument("--line")
    ap.add_argument("--only", choices=sorted(ONLY), help="connections with this vehicle only")
    ap.add_argument("--at", help="YYYY-MM-DDTHH:MM, Berlin time")
    ap.add_argument("--arrive", action="store_true", help="--at is the arrival time")
    args = ap.parse_args(argv)
    if not args.stop and not (args.start and args.to):
        ap.error("--stop, or --from and --to")
    return args


if __name__ == "__main__":
    print(json.dumps(run(parse()), ensure_ascii=False))
