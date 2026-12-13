import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

spec = importlib.util.spec_from_file_location("weather", Path(__file__).resolve().parent.parent / "hermes-scripts" / "weather.py")
weather = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weather)

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)  # Thursday 07:00 Berlin
FRI, SAT, SUN = "2026-12-11", "2026-12-12", "2026-12-13"


def hours(day, **over):
    """24 hourly records for a local date (dry, calm, mild unless overridden)."""
    base = dict(temp=8.0, apparent=6.0, prob=10, precip=0.0, wind=10.0, gust=20.0, snow=0.0, code=1)
    base.update(over)
    d = datetime.fromisoformat(day).replace(tzinfo=TZ)
    return [{"t": d + timedelta(hours=h), **base} for h in range(24)]


def week(**per_day):
    out = []
    for day in (FRI, SAT, SUN):
        out += hours(day, **per_day.get(day, {}))
    return out


def fetchers(om=None, dwd=None):
    def make(records):
        def fetch(loc, start, end):
            if records is None:
                raise RuntimeError("HTTP 503")
            return records
        return fetch
    return {"open_meteo": make(om), "dwd": make(dwd)}


def report(om, dwd, cache_dir=None, now=NOW, mode="weekend"):
    return weather.build_report(mode, now, cache_dir, fetchers(om, dwd))


def day(rep, loc, date):
    return next(d for d in rep["locations"][loc]["days"] if d["date"] == date)


class Weather(unittest.TestCase):
    def test_both_sources_valid(self):
        rep = report(week(), week())
        self.assertEqual([d["status"] for d in rep["locations"]["freiburg"]["days"]], ["VALID"] * 3)
        self.assertEqual(day(rep, "freiburg", FRI)["assessment"]["mountain_biking"]["rating"], "GOOD")
        self.assertEqual(rep["locations"]["feldberg"]["lat"], 47.873)
        self.assertEqual(rep["locations"]["freiburg"]["sources"]["open_meteo"]["state"], "OK")

    def test_one_source_down_is_partial_not_unavailable(self):
        rep = report(week(), None)
        d = day(rep, "freiburg", SAT)
        self.assertEqual(d["status"], "PARTIAL")
        self.assertEqual(d["sources_used"], ["open_meteo"])
        self.assertEqual(rep["locations"]["freiburg"]["sources"]["dwd"]["state"], "FAILED")
        self.assertIn("503", rep["locations"]["freiburg"]["sources"]["dwd"]["error"])
        self.assertNotEqual(d["assessment"]["mountain_biking"]["rating"], "INSUFFICIENT_DATA")

    def test_both_down_is_unavailable(self):
        rep = report(None, None)
        d = day(rep, "feldberg", SUN)
        self.assertEqual(d["status"], "UNAVAILABLE")
        self.assertEqual(d["assessment"]["mountain_biking"]["rating"], "INSUFFICIENT_DATA")
        self.assertIn("keine Wetterdaten", weather.to_text(rep))

    def test_missing_hourly_values_stay_missing(self):
        om = week(**{SAT: dict(gust=None, wind=None)})
        d = day(report(om, None), "freiburg", SAT)
        self.assertIsNone(d["worst_case"]["gust_max"])
        self.assertEqual(d["status"], "PARTIAL")
        self.assertEqual(d["assessment"]["mountain_biking"]["rating"], "INSUFFICIENT_DATA")
        self.assertIsNone(d["assessment"]["wind"])

    def test_conflicting_sources_are_not_averaged(self):
        om = week(**{SAT: dict(temp=2.0)})
        dwd = week(**{SAT: dict(temp=12.0)})
        d = day(report(om, dwd), "freiburg", SAT)
        self.assertEqual(d["status"], "CONFLICTING")
        self.assertEqual(d["per_source"]["open_meteo"]["tmax"], 2.0)
        self.assertEqual(d["per_source"]["dwd"]["tmax"], 12.0)
        self.assertIn("tmax", [c["metric"] for c in d["conflicts"]])
        self.assertNotEqual(d["assessment"]["mountain_biking"]["rating"], "GOOD")

    def test_stale_cache_is_reported_as_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            report(week(), week(), tmp)  # fills the cache
            later = NOW + timedelta(hours=5)
            rep = report(None, None, tmp, now=later)
            src = rep["locations"]["freiburg"]["sources"]["open_meteo"]
            self.assertEqual(src["state"], "STALE_CACHE")
            self.assertEqual(day(rep, "freiburg", SAT)["status"], "STALE")
            self.assertEqual(day(rep, "freiburg", SAT)["assessment"]["mountain_biking"]["rating"], "CONDITIONAL")

    def test_cache_older_than_a_day_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            report(week(), week(), tmp)
            rep = report(None, None, tmp, now=NOW + timedelta(hours=30))
            self.assertEqual(day(rep, "freiburg", SAT)["status"], "UNAVAILABLE")

    def test_rain_and_wind_rate_poor(self):
        om = week(**{SAT: dict(precip=1.0, prob=90, gust=75.0)})
        a = day(report(om, om), "freiburg", SAT)["assessment"]
        self.assertEqual(a["mountain_biking"]["rating"], "POOR")
        self.assertTrue(a["rain_protection"])
        self.assertEqual(a["wind"], "stürmisch")

    def test_snow_reported_for_feldberg_only_when_present(self):
        om = week(**{SUN: dict(snow=0.5, temp=-4.0)})
        a = day(report(om, om), "feldberg", SUN)["assessment"]
        self.assertIn("Neuschnee", a["snow"])
        self.assertEqual(a["mountain_biking"]["rating"], "POOR")

    def test_dwd_has_no_snow_data_so_snow_stays_unknown(self):
        dwd = [{**r, "snow": None, "apparent": None} for r in week()]
        a = day(report(None, dwd), "feldberg", SAT)["assessment"]
        self.assertEqual(a["snow"], "keine Daten")

    def test_weekend_days_follow_today(self):
        self.assertEqual(weather.target_days("weekend", NOW.astimezone(TZ).date()).__len__(), 3)
        sat = datetime(2026, 12, 12, 9, tzinfo=TZ).date()
        self.assertEqual([d.isoformat() for d in weather.target_days("weekend", sat)], [SAT, SUN])
        self.assertEqual(len(weather.target_days("daily", sat)), 1)

    def test_daylight_saving_transitions(self):
        # 2026-10-25: clocks go back, 25 hours; 2026-03-29: clocks go forward, 23 hours.
        for date_str in ("2026-10-25", "2026-03-29"):
            start = datetime.fromisoformat(date_str).replace(tzinfo=TZ).astimezone(timezone.utc)
            recs = [{"t": (start + timedelta(hours=h)).astimezone(TZ), "temp": 5.0, "apparent": 4.0, "prob": 0,
                     "precip": 0.0, "wind": 5.0, "gust": 9.0, "snow": 0.0, "code": 0} for h in range(26)]
            agg = weather.aggregate(recs, datetime.fromisoformat(date_str).date())
            self.assertEqual(agg["hours"], 12, date_str)
            self.assertEqual(agg["precip_sum"], 0.0)
            self.assertEqual(agg["tmax"], 5.0)

    def test_output_is_json_serialisable_and_has_timestamps(self):
        rep = report(week(), week())
        data = json.loads(json.dumps(rep))
        src = data["locations"]["freiburg"]["sources"]["dwd"]
        self.assertTrue(src["retrieved_at"] and src["from"] and src["to"])


if __name__ == "__main__":
    unittest.main()
