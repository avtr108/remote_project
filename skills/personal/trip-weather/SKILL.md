---
name: trip-weather
description: Weather and packing list for one day trip (Feldberg, Freiburg or any town or peak), today up to six days ahead, from a weather script (Open-Meteo plus DWD), never from web pages. Use when the user asks for weather or what to pack for a place and day.
version: 1.0.0
metadata:
  hermes:
    tags: [weather, trip, packing]
    category: personal
---

# Trip Weather

## When to Use
The user names a place and a day, for example "Feldberg morgen", "Wetter Schauinsland Samstag", "was soll ich für den Belchen einpacken". No cron job; answer on request.

## Run
1. Turn the day into `--date`: `heute`, `morgen`, `übermorgen` or `YYYY-MM-DD` (Europe/Berlin). No day given: `morgen`. Several days: `--days 2` or `3`.
2. Run with the terminal tool:
   `python3 $HERMES_HOME/scripts/weather.py --mode trip --place "<Ort>" --date <Datum>`
3. Read the JSON `status`:
   - `AMBIGUOUS`: list the `candidates` (name, region) and ask which one. Then run again with that candidate's `--lat`, `--lon` and `--elevation`, keeping `--place`. Never pick one yourself.
   - `NOT_FOUND`, `BAD_DATE`, `TOO_FAR_AHEAD`: say so in one line using `note`.
   - Otherwise there is one entry under `locations`: write the answer.

## Answer
Short, in the user's language (default German), readable on a phone:
1. **Ort, Tag:** temperature range (`worst_case.tmin`..`tmax`), rain (`prob_max` % and `precip_sum` mm), wind and gusts (`gust_max` km/h, `assessment.wind`), snow (`assessment.snow`).
2. **Einpacken:** the items in `assessment.packing`, plus `assessment.clothing`. Add only basics that do not depend on weather (water, snacks, phone charged); in winter add a headlamp because it gets dark around 16:30.
3. **Daten:** `status`, sources used, and `assessment.note` (path conditions and snow depth are not assessed).

## Rules
- Numbers from the JSON only. `null` is unknown: say "keine Daten", never fill it in.
- `CONFLICTING`: give both sources' values (`per_source`), do not average.
- `STALE`: say the data is old. `UNAVAILABLE`: say the weather is not available and give no packing advice beyond basics.
- Never use web search for weather. Never guess which of two same-named places is meant.
