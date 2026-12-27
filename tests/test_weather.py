import argparse
import importlib.util
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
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


class DwdStations(unittest.TestCase):
    def fetch(self, loc, rows, sources):
        orig = weather.http_json
        weather.http_json = lambda url, **kw: {"weather": rows, "sources": sources}
        try:
            return weather.fetch_dwd(loc, date(2026, 12, 26), date(2026, 12, 26))
        finally:
            weather.http_json = orig

    SOURCES = [{"id": 1, "station_name": "FELDBERG/S.", "height": 1486},
               {"id": 2, "station_name": "BUCHENBACH", "height": 445}]

    def row(self, **over):
        return {"timestamp": "2026-12-26T12:00:00+01:00", "source_id": 1, "temperature": -2.0,
                "precipitation": 0.0, "precipitation_probability": 10, "wind_speed": 30.0,
                "wind_gust_speed": 50.0, **over}

    def test_feldberg_drops_values_filled_from_a_valley_station(self):
        rec = self.fetch(weather.LOCATIONS["feldberg"], [self.row(fallback_source_ids={"wind_gust_speed": 2})], self.SOURCES)[0]
        self.assertEqual(rec["temp"], -2.0)
        self.assertIsNone(rec["gust"])

    def test_feldberg_drops_a_valley_primary_station(self):
        rec = self.fetch(weather.LOCATIONS["feldberg"], [self.row(source_id=2)], self.SOURCES)[0]
        self.assertIsNone(rec["temp"])

    def test_freiburg_keeps_any_station(self):
        rec = self.fetch(weather.LOCATIONS["freiburg"], [self.row(source_id=2)], self.SOURCES)[0]
        self.assertEqual(rec["temp"], -2.0)


class Trip(unittest.TestCase):
    """mode "trip": one place, one to three days, for day trips like Feldberg tomorrow."""

    def args(self, **kw):
        base = dict(place=None, lat=None, lon=None, elevation=None, date=None, days=1, cache_dir=None)
        base.update(kw)
        return type("Args", (), base)

    def trip(self, geocoder=None, om=None, dwd=None, now=NOW, **kw):
        om = om if om is not None else week()
        dwd = dwd if dwd is not None else week()
        return weather.trip_report(self.args(**kw), now, geocoder or (lambda name: []), fetchers(om, dwd))

    def test_known_place_tomorrow_by_default(self):
        rep = self.trip(place="Feldberg")
        loc = rep["locations"]["feldberg"]
        self.assertEqual([d["date"] for d in loc["days"]], [FRI])
        self.assertEqual(loc["days"][0]["status"], "VALID")
        self.assertIn("packing", loc["days"][0]["assessment"])

    def test_aliases_and_relative_dates(self):
        rep = self.trip(place="Feldberg (Schwarzwald)", date="übermorgen", days=2)
        self.assertEqual([d["date"] for d in rep["locations"]["feldberg"]["days"]], [SAT, SUN])
        rep = self.trip(place="freiburg im breisgau", date="heute")
        self.assertEqual(rep["locations"]["freiburg"]["days"][0]["date"], "2026-12-10")

    def test_unknown_place_is_geocoded(self):
        geo = lambda name: [{"name": "Schauinsland", "region": "Baden-Württemberg, Deutschland",
                             "lat": 47.911, "lon": 7.898, "elevation": 1284}]
        rep = self.trip(geo, place="Schauinsland")
        loc = rep["locations"]["schauinsland"]
        self.assertEqual(loc["lat"], 47.911)
        self.assertIn("Baden-Württemberg", loc["name"])

    def test_ambiguous_place_asks_instead_of_guessing(self):
        geo = lambda name: [
            {"name": "Felsberg", "region": "Hessen, Deutschland", "lat": 51.13, "lon": 9.42, "elevation": 180},
            {"name": "Felsberg", "region": "Graubünden, Schweiz", "lat": 46.84, "lon": 9.47, "elevation": 580},
        ]
        rep = self.trip(geo, place="Felsberg")
        self.assertEqual(rep["status"], "AMBIGUOUS")
        self.assertEqual(rep["locations"], {})
        self.assertEqual(len(rep["candidates"]), 2)
        self.assertIn("--lat 51.13", weather.to_text(rep))

    def test_coordinates_pick_the_place(self):
        rep = self.trip(place="Felsberg", lat=49.72, lon=8.70, elevation=514)
        loc = rep["locations"]["felsberg"]
        self.assertEqual((loc["lat"], loc["lon"]), (49.72, 8.70))

    def test_not_found_and_bad_dates(self):
        self.assertEqual(self.trip(place="Nirgendwo")["status"], "NOT_FOUND")
        self.assertEqual(self.trip(place="Feldberg", date="2026-12-01")["status"], "BAD_DATE")
        self.assertEqual(self.trip(place="Feldberg", date="gestern")["status"], "BAD_DATE")
        self.assertEqual(self.trip(place="Feldberg", date="2026-12-30")["status"], "TOO_FAR_AHEAD")

    def test_geocoder_failure_is_not_found(self):
        def broken(name):
            raise RuntimeError("HTTP 503")
        self.assertEqual(self.trip(broken, place="Schauinsland")["status"], "NOT_FOUND")

    def test_packing_follows_worst_case(self):
        cold = week(**{FRI: dict(temp=-1.0, apparent=-6.0, gust=70.0, prob=80, precip=0.5)})
        rep = self.trip(place="Feldberg", om=cold)
        packing = rep["locations"]["feldberg"]["days"][0]["assessment"]["packing"]
        for item in ("Handschuhe", "winddichte Jacke", "Regenjacke und Regenhose"):
            self.assertIn(item, packing)
        self.assertFalse(any("Grödel" in i or "Spikes" in i or "Stirnlampe" in i for i in packing))
        self.assertTrue(rep["locations"]["feldberg"]["days"][0]["assessment"]["ice_risk"])
        warm = week(**{FRI: dict(temp=16.0, apparent=15.0, code=3)})
        mild = self.trip(place="Feldberg", om=warm, dwd=warm)
        self.assertEqual(mild["locations"]["feldberg"]["days"][0]["assessment"]["packing"], [])

    def test_missing_data_gives_no_packing_advice(self):
        down = weather.trip_report(self.args(place="Feldberg"), NOW, lambda n: [], fetchers(None, None))
        d = down["locations"]["feldberg"]["days"][0]
        self.assertEqual(d["status"], "UNAVAILABLE")
        self.assertEqual(d["assessment"]["packing"], [])
        self.assertIn("keine Wetterdaten", weather.to_text(down))

    def test_trip_output_is_json_serialisable(self):
        json.dumps(self.trip(place="Feldberg", days=3), ensure_ascii=False)

    def test_morgen_after_midnight_means_the_coming_day(self):
        night = datetime(2026, 12, 10, 23, 55, tzinfo=timezone.utc)  # Friday 00:55 Berlin
        rep = self.trip(place="Feldberg", date="morgen", now=night)
        self.assertEqual(rep["locations"]["feldberg"]["days"][0]["date"], FRI)
        self.assertEqual(rep["today"], f"Freitag {FRI}")
        self.assertIn("Mitternacht", rep["date_note"])
        day_rep = self.trip(place="Feldberg", date="morgen")  # Thursday 07:00
        self.assertEqual(day_rep["locations"]["feldberg"]["days"][0]["date"], FRI)
        self.assertIsNone(day_rep["date_note"])

    def test_weekday_names(self):
        rep = self.trip(place="Feldberg", date="Sonntag")
        self.assertEqual(rep["locations"]["feldberg"]["days"][0]["date"], SUN)
        rep = self.trip(place="Feldberg", date="donnerstag")  # today is Thursday
        self.assertEqual(rep["locations"]["feldberg"]["days"][0]["date"], "2026-12-10")


class TravelMode(unittest.TestCase):
    """Home stays Freiburg; travel mode only moves today's briefing weather to the travel town."""

    def setUp(self):
        self.offline = fetchers(week(), week())

    def travel(self, place, home, **kw):
        return weather.run_travel(place, NOW, home, fetchers=self.offline, **kw)

    def test_at_home_by_default(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertIsNone(weather.read_travel(home))
            self.assertEqual(weather.current_place(home)[0], "freiburg")
            self.assertEqual(self.travel("status", home)["travel"], "off")

    def test_nuernberg_then_koeln_then_back_home(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.travel("Nürnberg", home)["place"], "nuernberg")
            key, loc = weather.current_place(home)
            self.assertEqual((key, loc["lat"], loc["lon"]), ("nuernberg", 49.405, 11.121))
            self.travel("Köln", home)
            self.assertEqual(weather.current_place(home)[1]["lat"], 50.948)
            self.assertEqual(self.travel("status", home)["travel"], "on")
            self.assertEqual(self.travel("off", home)["travel"], "off")
            self.assertEqual(weather.current_place(home)[0], "freiburg")
            self.travel("Berlin", home, lat=52.52, lon=13.405)
            self.assertEqual(self.travel("Freiburg", home)["travel"], "off")

    def test_any_town_by_name_or_coordinates(self):
        one = lambda name: [{"name": "Hamburg", "region": "Hamburg, Deutschland", "lat": 53.551, "lon": 9.994}]
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.travel("Hamburg", home, geocoder=one)["lat"], 53.551)
            out = self.travel("Oma", home, lat=48.1, lon=11.6)
            self.assertEqual((out["name"], weather.current_place(home)[1]["lon"]), ("Oma", 11.6))

    def test_ambiguous_town_keeps_travel_mode_off(self):
        two = lambda name: [{"name": "Neustadt", "region": r, "lat": 1.0, "lon": 2.0} for r in ("A", "B")]
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.travel("Neustadt", home, geocoder=two)["status"], "AMBIGUOUS")
            self.assertIsNone(weather.read_travel(home))

    def test_starting_travel_answers_with_five_days_and_packing(self):
        now = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)  # Friday
        with tempfile.TemporaryDirectory() as home:
            out = weather.run_travel("Berlin", now, home, lat=52.52, lon=13.405, fetchers=self.offline)
        days = out["report"]["locations"]["berlin"]["days"]
        self.assertEqual(len(days), 5)
        self.assertEqual([d["date"] for d in days][:3], [FRI, SAT, SUN])
        self.assertIn("packing", days[0]["assessment"])

    def test_going_home_and_status_have_no_forecast(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertNotIn("report", self.travel("off", home))
            self.assertNotIn("report", self.travel("status", home))

    def test_daily_report_keeps_home_and_shows_the_travel_town(self):
        here = ("koeln", weather.LOCATIONS["koeln"])
        rep = weather.build_report("daily", NOW, None, self.offline, switches={}, here=here)
        self.assertEqual((rep["home"], rep["here"], rep["travel"]), ("freiburg", "koeln", True))
        loc = rep["locations"]["koeln"]
        self.assertEqual((loc["lat"], loc["lon"]), (50.948, 6.924))
        self.assertIn("clothing", loc["days"][0]["assessment"])


class Sunglasses(unittest.TestCase):
    """"Sonnenbrille" on days with at least SUN_HOURS clear daytime hours (Open-Meteo codes 0-1)."""

    def day_with(self, codes):
        recs = hours(FRI)
        for i, r in enumerate(recs):
            r["code"] = codes(r["t"].hour)
        return recs + hours(SAT) + hours(SUN)

    def trip_day(self, om):
        args = argparse.Namespace(place="Feldberg", date=FRI, days=1, lat=None, lon=None, elevation=None,
                                  cache_dir=None)
        rep = weather.trip_report(args, NOW, lambda n: [], fetchers(om, hours(FRI)))
        return rep["locations"]["feldberg"]["days"][0]["assessment"]

    def test_clear_codes_count(self):
        for code in (0, 1):
            self.assertIn("Sonnenbrille", self.trip_day(self.day_with(lambda h: code))["packing"])

    def test_cloudy_or_missing_codes_do_not(self):
        for code in (2, 3, None):
            a = self.trip_day(self.day_with(lambda h: code))
            self.assertNotIn("Sonnenbrille", a["packing"])

    def test_four_clear_hours_are_enough(self):
        sunny_morning = self.day_with(lambda h: 0 if 8 <= h < 12 else 3)
        self.assertIn("Sonnenbrille", self.trip_day(sunny_morning)["packing"])
        three = self.day_with(lambda h: 0 if 8 <= h < 11 else 3)
        self.assertNotIn("Sonnenbrille", self.trip_day(three)["packing"])

    def test_dwd_alone_never_gives_sunglasses(self):
        dwd_only = weather.build_report("trip", NOW, None, fetchers(None, hours(FRI)),
                                        {"feldberg": weather.LOCATIONS["feldberg"]}, date.fromisoformat(FRI), 1)
        self.assertNotIn("Sonnenbrille", dwd_only["locations"]["feldberg"]["days"][0]["assessment"]["packing"])

    def test_daily_weekend_and_switched_places(self):
        sunny, grey = week(), week(**{d: dict(code=3) for d in (FRI, SAT, SUN)})
        rep = weather.build_report("weekend", NOW, None, fetchers(sunny, sunny))
        for loc in ("freiburg", "feldberg"):
            self.assertTrue(all(d["assessment"]["sunglasses"] for d in rep["locations"][loc]["days"]))
        rep = weather.build_report("weekend", NOW, None, fetchers(grey, grey))
        self.assertFalse(any(d["assessment"]["sunglasses"] for d in rep["locations"]["freiburg"]["days"]))
        today = hours("2026-12-10")
        rep = weather.build_report("daily", NOW, None, fetchers(today + sunny, today + sunny),
                                   switches={"feldberg": {"on": True, "skip": []}})
        self.assertTrue(rep["locations"]["freiburg"]["days"][0]["assessment"]["sunglasses"])
        self.assertIn("Sonnenbrille", rep["switched"]["feldberg"]["days"][0]["assessment"]["packing"])
        self.assertIn("Sonnenbrille", weather.to_text(rep))


class PlaceSwitch(unittest.TestCase):
    """Feldberg or Freiburg switched on from chat: tomorrow and the day after in every briefing."""

    def daily(self, switches):
        return weather.build_report("daily", NOW, None, fetchers(week(), week()), switches=switches)

    def test_off_by_default_daily_is_freiburg_today_only(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(weather.read_switches(home),
                             {"feldberg": {"on": False, "skip": []}, "freiburg": {"on": False, "skip": []}})
            rep = self.daily(weather.read_switches(home))
        self.assertEqual(list(rep["locations"]), ["freiburg"])
        self.assertEqual(rep["switched"], {})
        self.assertEqual(rep["switches"], {"feldberg": False, "freiburg": False})

    def test_freiburg_uses_the_users_coordinates(self):
        self.assertEqual((weather.LOCATIONS["freiburg"]["lat"], weather.LOCATIONS["freiburg"]["lon"]), (47.996, 7.857))

    def test_switch_on_and_off_per_place(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(weather.set_switch("feldberg", True, NOW, home)["state"], "on")
            self.assertTrue(weather.read_switch("feldberg", home)["on"])
            self.assertFalse(weather.read_switch("freiburg", home)["on"])
            weather.set_switch("feldberg", False, NOW, home)
            self.assertFalse(weather.read_switch("feldberg", home)["on"])

    def test_broken_flag_file_counts_as_off(self):
        with tempfile.TemporaryDirectory() as home:
            path = weather.switch_flag("feldberg", home)
            path.parent.mkdir(parents=True)
            path.write_text("not json")
            self.assertFalse(weather.read_switch("feldberg", home)["on"])

    def test_on_adds_tomorrow_and_day_after_with_packing(self):
        rep = self.daily({"feldberg": {"on": True, "skip": []}, "freiburg": {"on": True, "skip": []}})
        for place in ("feldberg", "freiburg"):
            sw = rep["switched"][place]
            self.assertEqual([d["date"] for d in sw["days"]], [FRI, SAT])  # NOW is Thursday
            self.assertEqual(sw["days"][0]["status"], "VALID")
            self.assertIn("packing", sw["days"][1]["assessment"])
        today = rep["locations"]["freiburg"]["days"]
        self.assertEqual([d["date"] for d in today], ["2026-12-10"])
        self.assertIn("clothing", today[0]["assessment"])

    def test_switches_do_not_change_weekend_report(self):
        rep = weather.build_report("weekend", NOW, None, fetchers(week(), week()),
                                   switches={"feldberg": {"on": True, "skip": []}})
        self.assertNotIn("switched", rep)
        self.assertEqual([d["date"] for d in rep["locations"]["feldberg"]["days"]], [FRI, SAT, SUN])

    def test_days_off_hide_days_but_keep_the_switch_on(self):
        with tempfile.TemporaryDirectory() as home:
            weather.set_switch("feldberg", True, NOW, home)
            weather.skip_switch("feldberg", date(2026, 12, 10), date(2026, 12, 11), NOW, home)
            st = weather.read_switch("feldberg", home)
            self.assertTrue(st["on"])
            sw = self.daily({"feldberg": st})["switched"]["feldberg"]
            self.assertEqual([d["date"] for d in sw["days"]], [SAT])
            self.assertEqual(sw["skipped"], [FRI])
            weather.skip_switch("feldberg", date(2026, 12, 12), date(2026, 12, 12), NOW, home)
            sw = self.daily({"feldberg": weather.read_switch("feldberg", home)})["switched"]["feldberg"]
            self.assertEqual(sw["days"], [])
            self.assertEqual(sw["skipped"], [FRI, SAT])
            weather.clear_skips("feldberg", NOW, home)
            self.assertEqual(weather.read_switch("feldberg", home)["skip"], [])

    def test_past_skip_ranges_are_dropped_and_switch_keeps_skips(self):
        with tempfile.TemporaryDirectory() as home:
            weather.skip_switch("feldberg", date(2026, 12, 1), date(2026, 12, 2), NOW, home)  # past
            weather.skip_switch("feldberg", date(2027, 1, 10), date(2027, 1, 8), NOW, home)  # reversed
            self.assertEqual(weather.read_switch("feldberg", home)["skip"], [["2027-01-08", "2027-01-10"]])
            weather.set_switch("feldberg", True, NOW, home)
            self.assertEqual(weather.read_switch("feldberg", home)["skip"], [["2027-01-08", "2027-01-10"]])

    def test_cli(self):
        import contextlib
        import io
        import os
        with tempfile.TemporaryDirectory() as home:
            old = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = home
            orig = weather.FETCHERS
            weather.FETCHERS = fetchers(week(), week())
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    weather.main(["--switch", "Freiburg", "on", "--now", NOW.isoformat(), "--cache-dir", home])
                    weather.main(["--switch", "freiburg", "skip", "--from", "2026-12-20", "--now", NOW.isoformat()])
                    weather.main(["--switch", "freiburg", "status"])
                    weather.main(["--switch", "freiburg", "off"])
                    weather.main(["--switch", "basel", "on"])
                    weather.main(["--switch", "feldberg", "skip"])
            finally:
                weather.FETCHERS = orig
                if old is None:
                    os.environ.pop("HERMES_HOME")
                else:
                    os.environ["HERMES_HOME"] = old
            on, skip, status, off, bad, bad_date = [json.loads(line) for line in buf.getvalue().splitlines()]
            self.assertEqual(on["state"], "on")
            self.assertEqual([d["date"] for d in on["report"]["switched"]["freiburg"]["days"]], [FRI, SAT])
            self.assertEqual(on["report"]["locations"], {})
            self.assertEqual(skip["skip"], [["2026-12-20", "2026-12-20"]])
            self.assertEqual((status["state"], status["skip"]), ("on", [["2026-12-20", "2026-12-20"]]))
            self.assertEqual(off["state"], "off")
            self.assertNotIn("report", off)
            self.assertEqual(bad["status"], "BAD_SWITCH")
            self.assertEqual(bad_date["status"], "BAD_DATE")
