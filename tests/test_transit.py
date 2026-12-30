import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location("transit", Path(__file__).resolve().parent.parent / "hermes-scripts" / "transit.py")
transit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transit)

NOW = datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)
HOME = {"name": "Freiburg im Breisgau", "lat": 47.996, "lon": 7.857}
STOPS = {"Köln Hbf": {"id": "k", "name": "Köln Hbf", "lat": 50.943, "lon": 6.958, "areas": [{"name": "Köln", "default": True}]},
         "Ehrenfeld": {"id": "e", "name": "Köln-Ehrenfeld", "lat": 50.952, "lon": 6.915, "areas": []}}


def stop_time(line, planned, real, live=True):
    return {"mode": "TRAM", "routeShortName": line, "headsign": "Ossendorf", "realTime": live,
            "place": {"scheduledDeparture": planned, "departure": real, "track": "2"}}


class Transit(unittest.TestCase):
    def run_it(self, *argv, answers=None):
        self.calls = []

        def fetch(path, params):
            self.calls.append((path, params))
            if path == "v1/geocode":
                return [STOPS[params["text"]]] if params["text"] in STOPS else []
            if isinstance(answers, Exception):
                raise answers
            return answers or {}
        return transit.run(transit.parse(list(argv)), NOW, HOME, fetch)

    def test_destination_is_looked_up_near_the_start(self):
        self.run_it("--from", "Köln Hbf", "--to", "Ehrenfeld")
        self.assertEqual(self.calls[0][1]["place"], "47.996,7.857")
        self.assertEqual(self.calls[1][1]["place"], "50.943,6.958")

    def test_connection_in_berlin_time_with_delay(self):
        tram = {"mode": "TRAM", "routeShortName": "5", "headsign": "Ossendorf", "duration": 480, "realTime": True,
                "from": {"name": "Dom/Hbf", "scheduledDeparture": "2026-12-29T22:18:00Z", "departure": "2026-12-29T22:21:00Z"},
                "to": {"name": "Liebigstr.", "arrival": "2026-12-29T22:29:00Z"}}
        trip = {"startTime": "2026-12-29T22:15:00Z", "endTime": "2026-12-29T22:36:00Z", "duration": 1260, "transfers": 0, "legs": [tram]}
        rep = self.run_it("--from", "Köln Hbf", "--to", "Ehrenfeld", answers={"itineraries": [trip]})
        leg = rep["connections"][0]["legs"][0]
        self.assertIn("destination=50.952,6.915&travelmode=transit", rep["maps_link"])
        self.assertEqual((rep["status"], leg["time"], leg["delay_min"], leg["arrival"]), ("OK", "23:21", 3, "23:29"))

    def test_line_filter_and_timetable_only(self):
        rows = [stop_time("5", "2026-12-29T22:18:00Z", "2026-12-29T22:18:00Z", live=False),
                stop_time("16", "2026-12-29T22:20:00Z", "2026-12-29T22:20:00Z")]
        rep = self.run_it("--stop", "Köln Hbf", "--line", "5", answers={"stopTimes": rows})
        self.assertEqual([d["line"] for d in rep["departures"]], ["5"])
        self.assertFalse(rep["departures"][0]["live"])
        self.assertNotIn("delay_min", rep["departures"][0])

    def test_cancelled_and_unconfirmed_trips_are_marked(self):
        gone = {**stop_time("5", "2026-12-29T22:17:00Z", "2026-12-29T22:17:00Z", live=False), "tripCancelled": True}
        soon = stop_time("5", "2026-12-29T22:18:00Z", "2026-12-29T22:18:00Z", live=False)
        later = stop_time("5", "2026-12-30T06:00:00Z", "2026-12-30T06:00:00Z", live=False)
        rows = self.run_it("--stop", "Köln Hbf", answers={"stopTimes": [gone, soon, later]})["departures"]
        self.assertEqual([r["cancelled"] for r in rows], [True, False, False])
        self.assertEqual([r.get("unconfirmed") for r in rows], [None, True, False])

    def test_arrival_time_is_sent_as_utc(self):
        self.run_it("--from", "Köln Hbf", "--to", "Ehrenfeld", "--at", "2026-12-30T08:00", "--arrive", "--only", "tram")
        self.assertEqual(self.calls[-1][1]["transitModes"], "TRAM,SUBWAY")
        self.assertEqual(self.calls[-1][1]["time"], "2026-12-30T07:00:00Z")
        self.assertEqual(self.calls[-1][1]["arriveBy"], "true")

    def test_problems_are_reported(self):
        self.assertEqual(self.run_it("--stop", "xqzzy")["status"], "NOT_FOUND")
        self.assertEqual(self.run_it("--stop", "Köln Hbf")["status"], "NO_CONNECTION")
        self.assertEqual(self.run_it("--stop", "Köln Hbf", "--at", "morgen")["status"], "BAD_TIME")
        self.assertEqual(self.run_it("--stop", "Köln Hbf", answers=OSError("down"))["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
