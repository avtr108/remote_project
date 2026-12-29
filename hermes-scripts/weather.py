#!/usr/bin/env python3
"""Weather for Hermes without an LLM in the data path.

Two independent sources, queried by coordinates (so "Freiburg" can never mean the Swiss town):
  open_meteo  Open-Meteo forecast API
  dwd         Bright Sky (api.brightsky.dev), serves DWD MOSMIX forecasts

Prints JSON (default) or short German text to stdout. Always exits 0 with a status in the
output, so a cron job can report "weather unavailable" instead of failing. Python stdlib only.

Day status: VALID, PARTIAL, CONFLICTING, UNAVAILABLE, STALE.
Activity rating: GOOD, CONDITIONAL, POOR, INSUFFICIENT_DATA.
Missing values stay None. Sources are never averaged; assessments use the worst case.
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
LOCATIONS = {
    "freiburg": {"name": "Freiburg im Breisgau", "lat": 47.996, "lon": 7.857},
    "feldberg": {"name": "Feldberg (Schwarzwald)", "lat": 47.873, "lon": 8.003, "elevation": 1493},
    "nuernberg": {"name": "Nürnberg", "lat": 49.405, "lon": 11.121},
    "koeln": {"name": "Köln", "lat": 50.948, "lon": 6.924},
}
ALIASES = {"freiburg im breisgau": "freiburg", "feldberg schwarzwald": "feldberg", "feldberg (schwarzwald)": "feldberg",
           "nürnberg": "nuernberg", "nurnberg": "nuernberg", "nuremberg": "nuernberg",
           "köln": "koeln", "koln": "koeln", "cologne": "koeln"}
HOME = "freiburg"  # the user's home, fixed; travel mode only changes where today's briefing weather is for
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search?"
MAX_TRIP_DAYS = 7  # Open-Meteo and MOSMIX are only useful about a week ahead
TRAVEL_DAYS = 5  # starting travel mode answers with today and the next four days, for packing
SOURCES = ("open_meteo", "dwd")

DAY_START, DAY_END = 8, 20  # local hours [8, 20): the window all day metrics use
MIN_HOURS = 6  # fewer present hours than this and the metric stays missing
CORE = ("tmin", "tmax", "precip_sum", "wind_max", "gust_max")
TOLERANCE = {"tmin": 4.0, "tmax": 4.0, "precip_sum": 3.0, "wind_max": 15.0, "gust_max": 20.0, "prob_max": 40.0}
GOOGLE_METRICS = ("tmax", "precip_sum", "gust_max")  # what a Google day forecast can settle; its minimum is the night
SUMMIT_FROM_M = 1000  # from here on Google's grid value is not the weather up there (geocoded towns have an elevation too)
STALE_AFTER_H = 3  # cached data older than this is reported as STALE
CACHE_MAX_AGE_H = 24  # cached data older than this is not used at all
HTTP_TIMEOUT = 15
MAX_RETRIES = 2
MAX_STATION_DROP_M = 300  # a DWD station this much lower than a mountain place is valley weather, not summit

OPEN_METEO_FIELDS = {
    "temperature_2m": "temp", "apparent_temperature": "apparent", "precipitation_probability": "prob",
    "precipitation": "precip", "wind_speed_10m": "wind", "wind_gusts_10m": "gust",
    "snowfall": "snow", "weather_code": "code",
}
BRIGHTSKY_FIELDS = {
    "temperature": "temp", "precipitation_probability": "prob", "precipitation": "precip",
    "wind_speed": "wind", "wind_gust_speed": "gust",
}


# --------------------------------------------------------------------------- fetching

def http_json(url, timeout=HTTP_TIMEOUT, retries=MAX_RETRIES):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hermes-weather/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except Exception as exc:  # noqa: BLE001 - any failure is a retrieval failure
            last = exc
            if attempt < retries:
                time.sleep(1 + attempt)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def fetch_open_meteo(loc, start, end):
    params = {
        "latitude": loc["lat"], "longitude": loc["lon"], "hourly": ",".join(OPEN_METEO_FIELDS),
        "timezone": "Europe/Berlin", "timeformat": "unixtime", "wind_speed_unit": "kmh",
        "forecast_days": max(2, min(16, (end - datetime.now(TZ).date()).days + 2)),
    }
    if loc.get("elevation") is not None:
        params["elevation"] = loc["elevation"]  # downscale to the summit, not the grid cell
    data = http_json("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params))
    hourly = data["hourly"]
    records = []
    for i, ts in enumerate(hourly["time"]):
        rec = {"t": datetime.fromtimestamp(ts, timezone.utc).astimezone(TZ)}
        for api, key in OPEN_METEO_FIELDS.items():
            series = hourly.get(api) or []
            rec[key] = num(series[i]) if i < len(series) else None
        records.append(rec)
    return records


def fetch_dwd(loc, start, end):
    params = {
        "lat": loc["lat"], "lon": loc["lon"], "date": start.isoformat(),
        "last_date": (end + timedelta(days=1)).isoformat(), "tz": "Europe/Berlin", "units": "dwd",
    }
    data = http_json("https://api.brightsky.dev/weather?" + urllib.parse.urlencode(params))
    sources = {s.get("id"): s for s in data.get("sources") or []}
    records = []
    for row in data["weather"]:
        rec = {"t": datetime.fromisoformat(row["timestamp"]).astimezone(TZ), "apparent": None, "snow": None, "code": None}
        fallback = row.get("fallback_source_ids") or {}
        for api, key in BRIGHTSKY_FIELDS.items():
            source = sources.get(fallback.get(api, row.get("source_id")))
            rec[key] = num(row.get(api)) if station_fits(loc, source) else None
        records.append(rec)
    return records


def station_fits(loc, source):
    """Bright Sky fills gaps from other stations. For a mountain place, drop values from a valley station."""
    if "elevation" not in loc or not source or source.get("height") is None:
        return True
    return loc["elevation"] - source["height"] <= MAX_STATION_DROP_M


FETCHERS = {"open_meteo": fetch_open_meteo, "dwd": fetch_dwd}


# --------------------------------------------------------------------------- places

def geocode(name):
    params = {"name": name, "count": 5, "language": "de", "format": "json"}
    data = http_json(GEOCODE_URL + urllib.parse.urlencode(params))
    out = []
    for r in data.get("results") or []:
        region = ", ".join(x for x in (r.get("admin1"), r.get("country")) if x)
        out.append({"name": r["name"], "region": region, "lat": round(r["latitude"], 3),
                    "lon": round(r["longitude"], 3), "elevation": r.get("elevation")})
    return out


def resolve_place(place, geocoder=geocode):
    """Return (loc_key, loc, candidates). loc is None when the place is unknown or ambiguous."""
    key = ALIASES.get(place.strip().lower(), place.strip().lower())
    if key in LOCATIONS:
        return key, LOCATIONS[key], []
    try:
        candidates = geocoder(place)
    except Exception:  # noqa: BLE001 - reported as NOT_FOUND with the error
        return None, None, []
    if len(candidates) == 1:
        c = candidates[0]
        return slug(c["name"]), {**c, "name": f"{c['name']} ({c['region']})" if c["region"] else c["name"]}, candidates
    return None, None, candidates


def slug(text):
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")[:40] or "place"


# --------------------------------------------------------------------------- cache

def cache_path(cache_dir, loc_key, source):
    return Path(cache_dir) / f"weather-{loc_key}-{source}.json"


def save_cache(cache_dir, loc_key, source, records, retrieved_at):
    if not cache_dir:
        return
    try:
        path = cache_path(cache_dir, loc_key, source)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{**r, "t": r["t"].isoformat()} for r in records]
        path.write_text(json.dumps({"retrieved_at": retrieved_at.isoformat(), "records": rows}))
    except OSError:
        pass  # a cache problem must never break the report


def load_cache(cache_dir, loc_key, source, now):
    try:
        data = json.loads(cache_path(cache_dir, loc_key, source).read_text())
        retrieved = datetime.fromisoformat(data["retrieved_at"])
        if now - retrieved > timedelta(hours=CACHE_MAX_AGE_H):
            return None
        records = [{**r, "t": datetime.fromisoformat(r["t"]).astimezone(TZ)} for r in data["records"]]
        return records, retrieved
    except (OSError, ValueError, KeyError):
        return None


def get_source(loc_key, loc, source, start, end, now, cache_dir, fetchers):
    """Return (records, meta). meta.state: OK, STALE_CACHE or FAILED."""
    meta = {"state": "FAILED", "retrieved_at": None, "from": None, "to": None, "error": None}
    try:
        records = fetchers[source](loc, start, end)
        if not records:
            raise RuntimeError("empty response")
        meta.update(state="OK", retrieved_at=now.isoformat())
        save_cache(cache_dir, loc_key, source, records, now)
    except Exception as exc:  # noqa: BLE001
        meta["error"] = str(exc)[:160]
        cached = load_cache(cache_dir, loc_key, source, now) if cache_dir else None
        if not cached:
            return [], meta
        records, retrieved = cached
        age = now - retrieved
        meta.update(state="STALE_CACHE" if age > timedelta(hours=STALE_AFTER_H) else "OK",
                    retrieved_at=retrieved.isoformat())
    meta["from"] = min(r["t"] for r in records).isoformat()
    meta["to"] = max(r["t"] for r in records).isoformat()
    return records, meta


# --------------------------------------------------------------------------- aggregation

def aggregate(records, day):
    """Daytime metrics for one local date. Missing stays None."""
    rows = [r for r in records if r["t"].date() == day and DAY_START <= r["t"].hour < DAY_END]

    def vals(key):
        out = [r[key] for r in rows if r.get(key) is not None]
        return out if len(out) >= MIN_HOURS else []

    temp, app, prob, precip = vals("temp"), vals("apparent"), vals("prob"), vals("precip")
    wind, gust, snow, code = vals("wind"), vals("gust"), vals("snow"), vals("code")
    return {
        "tmin": min(temp) if temp else None, "tmax": max(temp) if temp else None,
        "apparent_min": min(app) if app else None,
        "prob_max": max(prob) if prob else None,
        "precip_sum": round(sum(precip), 1) if precip else None,
        "wind_max": max(wind) if wind else None, "gust_max": max(gust) if gust else None,
        "snow_sum": round(sum(snow), 1) if snow else None,
        "code_max": int(max(code)) if code else None,
        "hours": len(rows),
    }


def conflicts(a, b):
    out = []
    for key, tol in TOLERANCE.items():
        if a.get(key) is not None and b.get(key) is not None and abs(a[key] - b[key]) > tol:
            out.append({"metric": key, "open_meteo": a[key], "dwd": b[key], "tolerance": tol})
    return out


def worst_case(per_source):
    """Conservative merge for assessments: coldest, wettest, windiest of the available sources."""
    def pick(key, fn):
        vals = [m[key] for m in per_source.values() if m and m.get(key) is not None]
        return fn(vals) if vals else None
    return {
        "tmin": pick("tmin", min), "tmax": pick("tmax", max), "apparent_min": pick("apparent_min", min),
        "prob_max": pick("prob_max", max), "precip_sum": pick("precip_sum", max),
        "wind_max": pick("wind_max", max), "gust_max": pick("gust_max", max),
        "snow_sum": pick("snow_sum", max),
    }


def is_summit(loc):
    return (loc.get("elevation") or 0) >= SUMMIT_FROM_M


def google_check(status, per_source, found, summit=False):
    """Does this day need Google as a third source? Hermes asks Google itself (skill google-maps).

    Yes when both sources are missing or old, or when a metric that matters has only one source or
    differs by more than TOLERANCE. Google has no summit forecast, so on a mountain only rain counts.
    """
    if status in ("UNAVAILABLE", "STALE"):
        return {"needed": True, "summit": summit, "reasons": [{"metric": None, "why": status}]}
    metrics = ("precip_sum",) if summit else GOOGLE_METRICS
    reasons = []
    for key in metrics:
        have = sum(1 for m in per_source.values() if m and m.get(key) is not None)
        if have < 2:
            reasons.append({"metric": key, "why": "NO_SOURCE" if have == 0 else "ONE_SOURCE"})
        elif any(c["metric"] == key for c in found):
            reasons.append({"metric": key, "why": "CONFLICT"})
    return {"needed": bool(reasons), "summit": summit, "reasons": reasons}


def day_report(day, loc_data, summit=False):
    per_source = {s: (aggregate(loc_data[s]["records"], day) if loc_data[s]["records"] else None) for s in SOURCES}
    usable = {s: m for s, m in per_source.items() if m and any(m[k] is not None for k in CORE)}
    complete = {s: m for s, m in usable.items() if all(m[k] is not None for k in CORE)}
    found = conflicts(per_source["open_meteo"], per_source["dwd"]) if len(usable) == 2 else []
    stale = any(loc_data[s]["meta"]["state"] == "STALE_CACHE" for s in usable)

    if not usable:
        status = "UNAVAILABLE"
    elif stale:
        status = "STALE"
    elif found:
        status = "CONFLICTING"
    elif len(complete) == 2:
        status = "VALID"
    else:
        status = "PARTIAL"
    return {
        "date": day.isoformat(), "weekday": ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"][day.weekday()],
        "status": status, "sources_used": sorted(usable), "conflicts": found,
        "per_source": per_source, "worst_case": worst_case(usable),
        "google_check": google_check(status, per_source, found, summit),
    }


# --------------------------------------------------------------------------- assessments

def clothing(m):
    t = m["apparent_min"] if m["apparent_min"] is not None else m["tmin"]
    if t is None:
        return None
    if t <= 0:
        return "Winterjacke, Mütze, Handschuhe"
    if t <= 8:
        return "Winterjacke"
    if t <= 15:
        return "Übergangsjacke"
    if t <= 22:
        return "leichte Jacke"
    return "leichte Kleidung"


def rain_protection(m):
    if m["prob_max"] is None and m["precip_sum"] is None:
        return None
    return (m["prob_max"] or 0) >= 40 or (m["precip_sum"] or 0) >= 1.0


def wind_label(m):
    g = m["gust_max"] if m["gust_max"] is not None else m["wind_max"]
    if g is None:
        return None
    return "stürmisch" if g >= 60 else "windig" if g >= 40 else "ruhig"


def mtb_rating(day):
    m = day["worst_case"]
    if day["status"] == "UNAVAILABLE" or m["precip_sum"] is None or m["tmax"] is None or \
            (m["gust_max"] is None and m["wind_max"] is None):
        return {"rating": "INSUFFICIENT_DATA", "reasons": ["zu wenige Daten"]}
    gust = m["gust_max"] if m["gust_max"] is not None else m["wind_max"]
    poor, cond = [], []
    if m["precip_sum"] >= 5 or (m["prob_max"] or 0) >= 70:
        poor.append("viel Regen")
    elif m["precip_sum"] >= 1 or (m["prob_max"] or 0) >= 40:
        cond.append("Regen möglich")
    if gust >= 60:
        poor.append("Sturmböen")
    elif gust >= 40:
        cond.append("Böen")
    if (m["snow_sum"] or 0) > 0 or m["tmax"] < -2:
        poor.append("Schnee oder Eis")
    elif m["tmax"] < 3 or m["tmax"] > 32:
        cond.append("Temperatur grenzwertig")
    rating = "POOR" if poor else "CONDITIONAL" if cond else "GOOD"
    if day["status"] in ("CONFLICTING", "STALE", "PARTIAL") and rating == "GOOD":
        rating = "CONDITIONAL"
        cond.append(f"Datenlage {day['status']}")
    return {"rating": rating, "reasons": poor + cond, "note": "Bodenzustand nicht bewertet (keine Daten)"}


def assess(loc_key, day):
    m = day["worst_case"]
    if "elevation" not in LOCATIONS.get(loc_key, {}):  # towns: clothing; mountains: snow
        out = {"clothing": clothing(m), "rain_protection": rain_protection(m), "wind": wind_label(m)}
    else:
        snow = m["snow_sum"]
        out = {"wind": wind_label(m), "precipitation_mm": m["precip_sum"],
               "snow": "keine Daten" if snow is None else f"{snow} cm Neuschnee" if snow > 0 else "kein Neuschnee",
               "note": "Schneelage/Schneehöhe nicht verfügbar"}
    out["mountain_biking"] = mtb_rating(day)
    return out


def packing(m):
    """Deterministic packing hints from the worst case. Empty when data is missing."""
    items = []
    t = m["apparent_min"] if m["apparent_min"] is not None else m["tmin"]
    gust = m["gust_max"] if m["gust_max"] is not None else m["wind_max"]
    if t is not None:
        if t <= 0:
            items += ["warme Zwischenschicht", "Mütze", "Handschuhe"]
        elif t <= 8:
            items += ["warme Zwischenschicht", "Mütze"]
    if gust is not None and gust >= 40:
        items.append("winddichte Jacke")
    if rain_protection(m):
        items.append("Regenjacke und Regenhose")
    return items


def ice_risk(m):
    """True when snow or frost makes slippery paths likely; None without data."""
    if m["snow_sum"] is None and m["tmin"] is None:
        return None
    return (m["snow_sum"] or 0) > 0 or (m["tmin"] is not None and m["tmin"] <= 1)


def trip_assess(day):
    m = day["worst_case"]
    snow = m["snow_sum"]
    return {"clothing": clothing(m), "rain_protection": rain_protection(m), "wind": wind_label(m),
            "snow": "keine Daten" if snow is None else f"{snow} cm Neuschnee" if snow > 0 else "kein Neuschnee",
            "packing": packing(m), "ice_risk": ice_risk(m), "note": "Wegzustand und Schneehöhe nicht bewertet (keine Daten)"}


# --------------------------------------------------------------------------- place switches
# The user works irregular days at Feldberg or in Freiburg. A place switched on adds that place's
# weather for tomorrow and the day after to every daily briefing until it is switched off.
# Day-off ranges hide single dates while the switch stays on.

SWITCH_PLACES = ("feldberg", "freiburg")
SWITCH_DAYS = (1, 2)  # tomorrow and the day after


def switch_flag(place, home=None):
    return Path(home or os.environ.get("HERMES_HOME", "/data/.hermes")) / "state" / f"weather-{place}.json"


def read_switch(place, home=None):
    """{"on": bool, "skip": [[from, to], ...]}; a missing or broken file means off, no skips."""
    try:
        data = json.loads(switch_flag(place, home).read_text())
        skip = [[date.fromisoformat(a).isoformat(), date.fromisoformat(b).isoformat()]
                for a, b in data.get("skip", [])]
        return {"on": bool(data.get("on")), "skip": skip}
    except (OSError, ValueError, AttributeError, TypeError):
        return {"on": False, "skip": []}


def read_switches(home=None):
    return {p: read_switch(p, home) for p in SWITCH_PLACES}


# --------------------------------------------------------------------------- travel mode
# Home stays Freiburg. While the user travels, today's briefing weather is for the travel town.

def travel_flag(home=None):
    return switch_flag("travel", home)


def read_travel(home=None):
    """(key, loc) of the travel town, or None at home. A missing or broken file means at home."""
    try:
        data = json.loads(travel_flag(home).read_text())
        loc = data["loc"]
        return data["place"], {"name": str(loc["name"]), "lat": float(loc["lat"]), "lon": float(loc["lon"])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def current_place(home=None):
    """(key, loc) for today's briefing weather: the travel town, else home."""
    return read_travel(home) or (HOME, LOCATIONS[HOME])


def start_travel(key, loc, now=None, home=None):
    path = travel_flag(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    loc = {"name": loc["name"], "lat": loc["lat"], "lon": loc["lon"]}
    path.write_text(json.dumps({"place": key, "loc": loc, "changed_at": now.isoformat()}, ensure_ascii=False))
    return {"travel": "on", "place": key, **loc, "changed_at": now.isoformat()}


def end_travel(home=None):
    travel_flag(home).unlink(missing_ok=True)
    return {"travel": "off", "place": HOME, "name": LOCATIONS[HOME]["name"]}


def travel_status(home=None):
    trip = read_travel(home)
    if trip is None:
        return {"travel": "off", "place": HOME, "name": LOCATIONS[HOME]["name"]}
    return {"travel": "on", "place": trip[0], **trip[1]}


def skipped(day, skip):
    return any(date.fromisoformat(a) <= day <= date.fromisoformat(b) for a, b in skip)


def write_switch(place, state, now=None, home=None):
    path = switch_flag(place, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    skip = sorted(r for r in state["skip"] if date.fromisoformat(r[1]) >= now.date())  # drop past ranges
    path.write_text(json.dumps({"on": state["on"], "skip": skip, "changed_at": now.isoformat()}))
    return {"place": place, "state": "on" if state["on"] else "off", "skip": skip, "changed_at": now.isoformat()}


def set_switch(place, on, now=None, home=None):
    return write_switch(place, {**read_switch(place, home), "on": bool(on)}, now, home)


def skip_switch(place, start, end, now=None, home=None):
    if end < start:
        start, end = end, start
    state = read_switch(place, home)
    state["skip"] = state["skip"] + [[start.isoformat(), end.isoformat()]]
    return write_switch(place, state, now, home)


def clear_skips(place, now=None, home=None):
    return write_switch(place, {**read_switch(place, home), "skip": []}, now, home)


def target_days(mode, today, trip_date=None, trip_days=1):
    if mode == "daily":
        return [today]
    if mode == "trip":
        first = trip_date or today + timedelta(days=1)
        return [first + timedelta(days=i) for i in range(trip_days)]
    friday = today + timedelta(days=4 - today.weekday())  # Sat/Sun: this weekend's Friday
    days = [friday + timedelta(days=i) for i in range(3)]
    return [d for d in days if d >= today]


def fetch_place(key, loc, start, end, now, cache_dir, fetchers):
    data = {}
    for source in SOURCES:
        records, meta = get_source(key, loc, source, start, end, now, cache_dir, fetchers)
        data[source] = {"records": records, "meta": meta}
    return data


def place_entry(loc, data, day_reports):
    return {"name": loc["name"], "lat": loc["lat"], "lon": loc["lon"],
            "sources": {s: data[s]["meta"] for s in SOURCES}, "days": day_reports}


def build_report(mode="daily", now=None, cache_dir=None, fetchers=None, places=None,
                 trip_date=None, trip_days=1, switches=None, here=None):
    """places: {key: loc} for mode "trip"; the fixed locations otherwise.
    switches: {place: {"on", "skip"}}, daily mode only; adds report["switched"]."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    fetchers = fetchers or FETCHERS
    today = now.astimezone(TZ).date()
    days = target_days(mode, today, trip_date, trip_days)
    switches = switches if mode == "daily" else {}
    switch_days, switch_skipped = {}, {}
    for place, st in (switches or {}).items():
        if not st.get("on"):
            continue
        wanted = [today + timedelta(days=n) for n in SWITCH_DAYS]
        switch_skipped[place] = [d.isoformat() for d in wanted if skipped(d, st.get("skip", []))]
        switch_days[place] = [d for d in wanted if d.isoformat() not in switch_skipped[place]]
    start = days[0]
    end = max([days[-1]] + [d for ds in switch_days.values() for d in ds])
    if places is None:
        if mode == "daily":
            key, loc = here or (HOME, LOCATIONS[HOME])
            places = {key: loc}
        else:
            places = {k: LOCATIONS[k] for k in ("freiburg", "feldberg")}
    report = {"generated_at": now.isoformat(), "mode": mode, "timezone": "Europe/Berlin",
              "day_window": f"{DAY_START:02d}:00-{DAY_END:02d}:00", "locations": {}}
    if mode == "daily":
        report["home"] = HOME
        report["here"] = next(iter(places))
        report["travel"] = report["here"] != HOME
        report["switches"] = {p: bool(st.get("on")) for p, st in (switches or {}).items()}
        report["switched"] = {}
    if mode == "trip" and (end - today).days >= MAX_TRIP_DAYS:
        report["status"] = "TOO_FAR_AHEAD"
        report["note"] = f"Vorhersage nur bis {MAX_TRIP_DAYS - 1} Tage im Voraus"
        return report
    cache = {}
    for key, loc in places.items():
        cache[key] = data = fetch_place(key, loc, start, end, now, cache_dir, fetchers)
        reports = [day_report(d, data, is_summit(loc)) for d in days]
        for rep in reports:
            rep["assessment"] = trip_assess(rep) if mode == "trip" else assess(key, rep)
        report["locations"][key] = place_entry(loc, data, reports)
    for place, wanted in switch_days.items():
        entry = {"skipped": switch_skipped[place], "days": []}
        if wanted:
            loc = LOCATIONS[place]
            data = cache.get(place) or fetch_place(place, loc, start, end, now, cache_dir, fetchers)
            reports = [day_report(d, data, is_summit(loc)) for d in wanted]
            for rep in reports:
                rep["assessment"] = trip_assess(rep)
            entry.update(place_entry(loc, data, reports))
        else:
            entry["name"] = LOCATIONS[place]["name"]
        report["switched"][place] = entry
    return report


def to_text(report):
    if report.get("status") in ("AMBIGUOUS", "NOT_FOUND", "TOO_FAR_AHEAD", "BAD_DATE"):
        lines = [f"{report['status']}: {report.get('note', '')}"]
        for c in report.get("candidates", []):
            lines.append(f"  {c['name']} ({c['region']}) --lat {c['lat']} --lon {c['lon']}")
        return "\n".join(lines)
    lines = []
    for key, loc in report["locations"].items():
        lines.append(f"{loc['name']}")
        for d in loc["days"]:
            m, a = d["worst_case"], d["assessment"]
            if d["status"] == "UNAVAILABLE":
                lines.append(f"  {d['weekday']} {d['date']}: keine Wetterdaten verfügbar")
                continue
            temp = "?" if m["tmin"] is None else f"{m['tmin']:.0f}..{m['tmax']:.0f}°C"
            rain = "?" if m["precip_sum"] is None else f"{m['precip_sum']} mm"
            gust = "?" if m["gust_max"] is None else f"{m['gust_max']:.0f} km/h"
            line = f"  {d['weekday']} {d['date']}: {temp}, Regen {rain}, Böen {gust} [{d['status']}]"
            if "mountain_biking" in a:
                line += f", MTB {a['mountain_biking']['rating']}"
            if a.get("packing"):
                line += f"; einpacken: {', '.join(a['packing'])}"
            lines.append(line)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=("daily", "weekend", "trip"), default="daily")
    ap.add_argument("--place", help="trip: place name (Feldberg, Freiburg or any town or peak)")
    ap.add_argument("--lat", type=float, help="trip: pick a place by coordinates (after AMBIGUOUS)")
    ap.add_argument("--lon", type=float)
    ap.add_argument("--elevation", type=float, help="trip: metres, for summits")
    ap.add_argument("--date", help="trip: YYYY-MM-DD, heute/today or morgen/tomorrow (default: tomorrow)")
    ap.add_argument("--days", type=int, default=1, help="trip: number of days from --date (1-3)")
    ap.add_argument("--switch", nargs=2, metavar=("PLACE", "ACTION"),
                    help=f"PLACE {'|'.join(SWITCH_PLACES)}, ACTION on|off|status|skip|clear-skips: "
                         "weather for tomorrow and the day after in every daily briefing; skip takes --from/--to")
    ap.add_argument("--travel", metavar="PLACE",
                    help="travel mode: today's briefing weather for this town (any town, --lat/--lon to pick one); "
                         "'off' back to Freiburg, 'status' to show it")
    ap.add_argument("--from", dest="date_from", help="skip: first day off, YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", help="skip: last day off, YYYY-MM-DD (default: --from)")
    ap.add_argument("--format", choices=("json", "text"), default=os.environ.get("WEATHER_FORMAT", "json"))
    ap.add_argument("--now", help="ISO timestamp (tests)")
    ap.add_argument("--cache-dir", default=str(Path(os.environ.get("HERMES_HOME", "/data/.hermes")) / "cache"))
    args = ap.parse_args(argv)
    now = datetime.fromisoformat(args.now) if args.now else None
    if args.switch:
        print(json.dumps(run_switch(args, now), ensure_ascii=False))
        return 0
    if args.travel:
        print(json.dumps(run_travel(args.travel, now, lat=args.lat, lon=args.lon, cache_dir=args.cache_dir), ensure_ascii=False))
        return 0
    if args.mode == "trip":
        report = trip_report(args, now)
    else:
        report = build_report(args.mode, now, args.cache_dir, switches=read_switches(), here=current_place())
    print(to_text(report) if args.format == "text" else json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0


def run_travel(place, now=None, home=None, lat=None, lon=None, geocoder=geocode, cache_dir=None, fetchers=None):
    word = place.strip().lower()
    if word == "status":
        return travel_status(home)
    if word in ("off", "aus", HOME) or ALIASES.get(word) == HOME:
        return end_travel(home)
    if lat is not None and lon is not None:
        key, loc = slug(place), {"name": place, "lat": lat, "lon": lon}
    else:
        key, loc, candidates = resolve_place(place, geocoder)
        if loc is None:
            status = "AMBIGUOUS" if candidates else "NOT_FOUND"
            note = "Mehrere Orte passen, bitte einen wählen" if candidates else f"Ort nicht gefunden: {place}"
            return {"status": status, "note": note, "candidates": candidates}
    out = start_travel(key, loc, now, home)
    today = (now or datetime.now(timezone.utc)).astimezone(TZ).date()
    out["report"] = build_report("trip", now, cache_dir, fetchers, {key: loc}, today, TRAVEL_DAYS)
    return out


def run_switch(args, now=None):
    place, action = args.switch[0].lower(), args.switch[1].lower()
    if place not in SWITCH_PLACES or action not in ("on", "off", "status", "skip", "clear-skips"):
        return {"status": "BAD_SWITCH", "note": f"Ort {'/'.join(SWITCH_PLACES)}, Aktion on/off/status/skip/clear-skips"}
    if action == "status":
        st = read_switch(place)
        return {"place": place, "state": "on" if st["on"] else "off", "skip": st["skip"]}
    if action == "skip":
        try:
            first = date.fromisoformat(args.date_from)
            last = date.fromisoformat(args.date_to or args.date_from)
        except (TypeError, ValueError):
            return {"status": "BAD_DATE", "note": "--from YYYY-MM-DD [--to YYYY-MM-DD] fehlt"}
        return skip_switch(place, first, last, now)
    if action == "clear-skips":
        return clear_skips(place, now)
    out = set_switch(place, action == "on", now)
    if action == "on":  # answer the switch with tomorrow and the day after right away
        rep = build_report("daily", now, args.cache_dir, switches={place: read_switch(place)})
        out["report"] = {**rep, "locations": {}}
    return out


NIGHT_END = 5  # before 05:00 local, "morgen" means the coming daytime, i.e. today's date
WEEKDAYS = {"montag": 0, "monday": 0, "dienstag": 1, "tuesday": 1, "mittwoch": 2, "wednesday": 2,
            "donnerstag": 3, "thursday": 3, "freitag": 4, "friday": 4, "samstag": 5, "saturday": 5,
            "sonnabend": 5, "sonntag": 6, "sunday": 6}


def parse_trip_date(text, now_local):
    """Return (date, note). note explains a non-obvious reading, else None."""
    today = now_local.date()
    word = (text or "morgen").strip().lower()
    night = now_local.hour < NIGHT_END
    if word in ("morgen", "tomorrow"):
        if night:
            return today, f"nach Mitternacht gefragt: 'morgen' = {WEEKDAY_NAMES[today.weekday()]} {today:%d.%m.}"
        return today + timedelta(days=1), None
    if word in ("heute", "today"):
        return today, None
    if word in ("übermorgen", "uebermorgen"):
        return today + timedelta(days=1 if night else 2), None
    if word in WEEKDAYS:
        ahead = (WEEKDAYS[word] - today.weekday()) % 7  # today counts: "Sonntag" on a Sunday is today
        return today + timedelta(days=ahead), None
    return date.fromisoformat(word), None


WEEKDAY_NAMES = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


def trip_report(args, now=None, geocoder=geocode, fetchers=None):
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_local = now_utc.astimezone(TZ)
    today = now_local.date()
    base = {"generated_at": now_utc.isoformat(), "mode": "trip", "locations": {},
            "today": f"{WEEKDAY_NAMES[today.weekday()]} {today.isoformat()}"}
    try:
        trip_date, date_note = parse_trip_date(args.date, now_local)
    except ValueError:
        return {**base, "status": "BAD_DATE", "note": f"Datum nicht erkannt: {args.date}"}
    if trip_date < today:
        return {**base, "status": "BAD_DATE", "note": "Datum liegt in der Vergangenheit"}
    if args.lat is not None and args.lon is not None:
        name = args.place or f"{args.lat}, {args.lon}"
        key, loc = slug(name), {"name": name, "lat": args.lat, "lon": args.lon, "elevation": args.elevation}
    elif args.place:
        key, loc, candidates = resolve_place(args.place, geocoder)
        if loc is None:
            status = "AMBIGUOUS" if candidates else "NOT_FOUND"
            note = "Mehrere Orte passen, bitte einen wählen" if candidates else f"Ort nicht gefunden: {args.place}"
            return {**base, "status": status, "note": note, "candidates": candidates}
        if args.elevation is not None:
            loc = {**loc, "elevation": args.elevation}
    else:
        return {**base, "status": "NOT_FOUND", "note": "--place oder --lat/--lon fehlt"}
    days = max(1, min(3, args.days))
    report = build_report("trip", now, args.cache_dir, fetchers, {key: loc}, trip_date, days)
    report["today"] = base["today"]
    report["date_note"] = date_note
    return report


if __name__ == "__main__":
    sys.exit(main())
