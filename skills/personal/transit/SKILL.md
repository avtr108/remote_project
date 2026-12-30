---
name: transit
description: Departures and connections for bus, tram, S-Bahn and train, in Germany and abroad. Use it when the user asks when something leaves or comes ("Wann kommt die Straßenbahn nach Ehrenfeld?", "Nächste Linie 1 ab Bertoldsbrunnen", "Wie komme ich mit der Bahn zum Hauptbahnhof?", "Ich muss um 8 in Vauban sein"). Never use web search or curl for this.
version: 1.0.0
metadata:
  hermes:
    tags: [transit, tram, train, departures]
    category: personal
---

# Bus, Tram and Train

Run with the terminal tool, prints JSON:
- Start and destination known: `python3 $HERMES_HOME/scripts/transit.py --from "Köln Hbf" --to "Ehrenfeld"`
- The user names the vehicle ("Straßenbahn"): add `--only tram` (or `bus`, `train`); otherwise the faster S-Bahn hides the tram.
- One stop, optionally one line: `python3 $HERMES_HOME/scripts/transit.py --stop "Bertoldsbrunnen" --line 1`
- Other time: add `--at 2026-12-30T08:00` (Berlin time). `--arrive` makes it the arrival time.

## Before running
- Start missing: ask "Von welcher Haltestelle?" once. Do not guess it.
- Add the town to a name if the user said it. Without a town the script looks near the travel town, otherwise near Freiburg, so abroad always add the town. It looks for the destination near the start.

## Answer
Short, in the user's language (default German):
- Check `from`, `to` or `stop` first. If `city` is not what the user meant, say so and ask. Never present a connection for the wrong town.
- The next 2 or 3 matches, one line each: time, line, direction, stop, track, arrival ("23:18 Linie 5 Richtung Ossendorf ab Dom/Hbf, Gleis 2, an 23:26 Liebigstr.").
- `delay_min` above 0: "+5 Min." The `time` already includes it. `live` false: "laut Fahrplan". `cancelled` true: "fällt aus", and name the next one that runs.
- `unconfirmed` true: it leaves soon but has no live data, so it may be cancelled. Say "ohne Live-Daten, Ausfall möglich" and put the next trip with `live` true beside it. Then add `maps_link` as "[Live in Google Maps prüfen](...)". If no trip in the result has live data, say that once for all of them, not per line.
- All times are Berlin time. For a place in another time zone convert them to local time and say so.
- `now` is the real time. Never list a departure before it.
- End with "Quelle: [Transitous](https://transitous.org/sources/)".

## Rules
- Times from the JSON only. Never invent lines, times or tracks.
- `NOT_FOUND`: ask for the exact stop name. `NO_CONNECTION`: say so. `FAILED`: say the timetable service is not reachable and stop; do not try other sources.
- One call per question, two at most. The service is run by volunteers: no cron jobs and no polling.
