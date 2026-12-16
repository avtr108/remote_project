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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")
LOCATIONS = {
    "freiburg": {"name": "Freiburg im Breisgau", "lat": 47.999, "lon": 7.842},
    "feldberg": {"name": "Feldberg (Schwarzwald)", "lat": 47.873, "lon": 8.003},
}
SOURCES = ("open_meteo", "dwd")

DAY_START, DAY_END = 8, 20  # local hours [8, 20): the window all day metrics use
MIN_HOURS = 6  # fewer present hours than this and the metric stays missing
CORE = ("tmin", "tmax", "precip_sum", "wind_max", "gust_max")
TOLERANCE = {"tmin": 4.0, "tmax": 4.0, "precip_sum": 3.0, "wind_max": 15.0, "gust_max": 20.0, "prob_max": 40.0}
STALE_AFTER_H = 3  # cached data older than this is reported as STALE
CACHE_MAX_AGE_H = 24  # cached data older than this is not used at all
HTTP_TIMEOUT = 15
MAX_RETRIES = 2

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
        "forecast_days": max(2, min(16, (end - start).days + 2)),
    }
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
    records = []
    for row in data["weather"]:
        rec = {"t": datetime.fromisoformat(row["timestamp"]).astimezone(TZ), "apparent": None, "snow": None, "code": None}
        for api, key in BRIGHTSKY_FIELDS.items():
            rec[key] = num(row.get(api))
        records.append(rec)
    return records


FETCHERS = {"open_meteo": fetch_open_meteo, "dwd": fetch_dwd}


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


def day_report(day, loc_data):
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
    if loc_key == "freiburg":
        out = {"clothing": clothing(m), "rain_protection": rain_protection(m), "wind": wind_label(m)}
    else:
        snow = m["snow_sum"]
        out = {"wind": wind_label(m), "precipitation_mm": m["precip_sum"],
               "snow": "keine Daten" if snow is None else f"{snow} cm Neuschnee" if snow > 0 else "kein Neuschnee",
               "note": "Schneelage/Schneehöhe nicht verfügbar"}
    out["mountain_biking"] = mtb_rating(day)
    return out


# --------------------------------------------------------------------------- report

def target_days(mode, today):
    if mode == "daily":
        return [today]
    friday = today + timedelta(days=4 - today.weekday())  # Sat/Sun: this weekend's Friday
    days = [friday + timedelta(days=i) for i in range(3)]
    return [d for d in days if d >= today]


def build_report(mode="daily", now=None, cache_dir=None, fetchers=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    fetchers = fetchers or FETCHERS
    today = now.astimezone(TZ).date()
    days = target_days(mode, today)
    start, end = days[0], days[-1]
    locs = ["freiburg"] if mode == "daily" else ["freiburg", "feldberg"]
    report = {"generated_at": now.isoformat(), "mode": mode, "timezone": "Europe/Berlin",
              "day_window": f"{DAY_START:02d}:00-{DAY_END:02d}:00", "locations": {}}
    for key in locs:
        loc = LOCATIONS[key]
        data = {}
        for source in SOURCES:
            records, meta = get_source(key, loc, source, start, end, now, cache_dir, fetchers)
            data[source] = {"records": records, "meta": meta}
        reports = [day_report(d, data) for d in days]
        for rep in reports:
            rep["assessment"] = assess(key, rep)
        report["locations"][key] = {
            "name": loc["name"], "lat": loc["lat"], "lon": loc["lon"],
            "sources": {s: data[s]["meta"] for s in SOURCES}, "days": reports,
        }
    return report


def to_text(report):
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
            lines.append(line)
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mode", choices=("daily", "weekend"), default="daily")
    ap.add_argument("--format", choices=("json", "text"), default=os.environ.get("WEATHER_FORMAT", "json"))
    ap.add_argument("--now", help="ISO timestamp (tests)")
    ap.add_argument("--cache-dir", default=str(Path(os.environ.get("HERMES_HOME", "/data/.hermes")) / "cache"))
    args = ap.parse_args(argv)
    now = datetime.fromisoformat(args.now) if args.now else None
    report = build_report(args.mode, now, args.cache_dir)
    print(to_text(report) if args.format == "text" else json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
