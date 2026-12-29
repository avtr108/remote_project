---
name: weekend-weather
description: Thursday weekend forecast for Freiburg and Feldberg with a mountain biking rating, built from a weather script (Open-Meteo plus DWD), never from web pages. Set up once with /weekend-weather; a cron job then runs it every Thursday.
version: 1.0.0
metadata:
  hermes:
    tags: [weather, cron, weekend]
    category: personal
---

# Weekend Weather

## When to Use
- The user runs `/weekend-weather` or asks for the weekend forecast: run **Setup**, or **Report** if asked for it now.
- A cron job loads this skill: run **Report**.

## Setup
1. Check `cronjob` `list` first. If a job named `weekend-weather` exists, update it instead of creating a second one.
2. Create the job: `action: create`, `name: weekend-weather`, `schedule` `0 17 * * 4` (Berlin local time, Hermes runs in Europe/Berlin; ask only if the user wants another time), `model: {provider: openrouter, model: anthropic/claude-haiku-5.5}` (always pinned), `skills: ["weekend-weather"]`, `script: weather_weekend.py`, `attach_to_session: false`, a `prompt` "Run the weekend weather report", and no `deliver` so it goes to this chat.
3. Confirm in one line: day, time, and how to stop it.

## Report
The cron script has put a JSON weather report into your context. For a manual request, run `python3 $HERMES_HOME/scripts/weather.py --mode weekend` with the terminal tool instead. Do not read weather web pages.

Write a short message in the user's language (default German) for Friday to Sunday:
1. **Freiburg:** temperature range, rain (probability and mm), wind and gusts, clothing and rain protection.
2. **Feldberg:** temperature range, rain, wind and gusts, snow only if the JSON has data.
3. **Mountain biking:** the `mountain_biking.rating` per day (GOOD, CONDITIONAL, POOR, INSUFFICIENT_DATA) with its `reasons`. Always add that surface conditions are not assessed.
4. **Data:** the worst day `status`, the sources used and the retrieval time (`sources.*.retrieved_at`).

## Rules
- Report numbers from the JSON only. A `null` value is unknown: say "keine Daten", never fill it in.
- If `google_check.needed` is true for a day you report, load the skill `google-maps` and add its line from **Weather as third source** after the weather.
- `CONFLICTING`: show both sources' values (`per_source`) and say they disagree. Do not average them.
- `STALE`: say the data is old. `UNAVAILABLE` or `INSUFFICIENT_DATA`: say so plainly and do not recommend.
- Do not repeat the daily task list or reminders here.
- No greetings longer than one word, no filler.
