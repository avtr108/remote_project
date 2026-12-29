---
name: daily-briefing
description: Short morning briefing on Telegram (reminders today and tomorrow, Flat Cleaning Wednesday to Sunday, weather). Also use it when the user says "<Ort> an/aus" (Feldberg, Freiburg, or any travel town like Nürnberg or Berlin), names days off, or says they are travelling or back home.
version: 1.0.0
metadata:
  hermes:
    tags: [briefing, cron, daily]
    category: personal
---

# Daily Briefing

## When to Use
- The user runs `/daily-briefing` or asks for a morning briefing: run **Setup**.
- A cron job loads this skill: run **Briefing**.
- The user asks to pause, move or stop it: use the `cronjob` tool (`list`, then `update`, `pause` or `remove`).
- The user says "Feldberg an/aus", "Freiburg an/aus", names days off, or asks what is on: run **Place switch**.
- The user says "<Ort> an" for any place other than Feldberg or Freiburg, says they are travelling ("Ich bin in Köln") or back home ("zurück nach Freiburg", "Reisemodus aus"): run **Travel mode**.

## Setup
1. Ask two things, one message: what time (default 07:30) and which time zone (default Europe/Berlin). The weather town is Freiburg im Breisgau by default; while travelling it follows the travel town (see **Travel mode**).
2. Check `cronjob` `list` first. If a job named `daily-briefing` exists, update it instead of creating a second one.
3. Create the job: `action: create`, `name: daily-briefing`, `schedule` as a cron expression in Berlin local time (Hermes runs in Europe/Berlin, so `30 7 * * *` is 07:30 all year; never convert to UTC), `model: {provider: openrouter, model: anthropic/claude-haiku-5.5}` (always pinned: an unpinned job is skipped after any model change), `skills: ["daily-briefing"]`, `script: weather_daily.py`, `attach_to_session: false` (each briefing runs in its own fresh session and never piles up in the chat history), and a `prompt` that says "Run the daily briefing" plus the time zone. Omit `deliver` so it goes to this chat.
4. Confirm in one line: time, time zone, town, and how to stop it ("say: stop the daily briefing").

## Place switch
The user works irregular days at Feldberg or in Freiburg, so this is not tied to weekdays. A place switched on adds its weather for tomorrow and the day after to every briefing until it is switched off. Days off can be entered ahead. Places: `feldberg`, `freiburg`.
All with the terminal tool, `python3 $HERMES_HOME/scripts/weather.py --switch <place> <action>`:
- "Feldberg an" / "Freiburg an": action `on`. Reply "Feldberg an." and then, right away, the weather for tomorrow and the day after from `report.switched.<place>`, in the same format as in the briefing. If both days are in `skipped`, say from which day it starts instead. Switched on before the briefing at 07:30, it is already in today's briefing.
- "... aus": action `off`. Days off stay stored.
- Days off ("8. bis 10. Januar kein Feldberg", "Feldberg ab 3. Januar"): action `skip --from YYYY-MM-DD --to YYYY-MM-DD`, once per range. "Ab 3. Januar" from today means: switch on and skip today until 2 January. Ask if the place, year or range is unclear.
- "Pausen löschen": action `clear-skips`. "Was ist an?": action `status` for both places.
Confirm in one line per place from the JSON (state and stored day-off ranges). Do not change the cron job for any of this.

## Travel mode
Home is always Freiburg im Breisgau and never changes. While the user travels, travel mode moves today's briefing weather to the travel town. It works for **any** town, not only stored ones (Nürnberg and Köln have the user's coordinates). Run `python3 $HERMES_HOME/scripts/weather.py --travel "<Ort>"` with the terminal tool. Never edit `weather.py` or anything in `$HERMES_HOME/scripts` (read-only by design), and never use `--switch` for a travel town: switches are only `feldberg` and `freiburg`.
- "<Ort> an" for any place other than Feldberg or Freiburg ("Nürnberg an", "Berlin an 52.52, 13.405", "Ich bin ab heute in Köln"): ask first, in one short line: "Reisemodus für <Ort> aktivieren?" Only after a yes run `--travel "<Ort>"`, or `--travel "<Ort>" --lat <lat> --lon <lon>` when the user gave coordinates. With `AMBIGUOUS`, show the candidates and ask which one, then run it with that candidate's `--lat/--lon`. With `NOT_FOUND`, ask for coordinates.
- After starting, reply "Reisemodus: <Ort>." and then the forecast in `report` for 5 days, one line per day (weekday + date, temperature range, rain, gusts), and one "Einpacken:" line that combines `assessment.packing` of all days without repeats. Add "Achtung: Glätte möglich" when any day has `assessment.ice_risk`. Never suggest Grödel, spikes or a headlamp.
- Back home ("Reisemodus aus", "zurück nach Freiburg", "wieder zu Hause"): `--travel off`, no question, reply "Reisemodus aus, Wetter wieder für Freiburg." "Wo bin ich gerade?" / "Reisemodus?": `--travel status`.
- Travel mode only changes today's line in the briefing. The Feldberg/Freiburg work switches above are separate and stay as they are. Do not change the cron job.

## Briefing
Keep it short enough to read on a phone lock screen, in the user's language (German or English, from memory; default German). The user's choice (2026-12-26): weather and the reminders they need, nothing else.

1. **Heute:** reminders and scheduled jobs due today (`cronjob` `list`), and dated items from memory. If nothing: "Nichts Festes heute."
2. **Morgen:** reminders, jobs and dated items due tomorrow, so the user can prepare. Leave the section out if there are none.
3. **Flat Cleaning:** Wednesday to Sunday only (use the weekday of today's day in the weather JSON), one line: "Flat Cleaning diese Woche noch erledigen." Leave it out Monday and Tuesday.
4. **Wetter:** one line for the town under `locations`, today: Freiburg im Breisgau, or the travel town when `travel` is true, from the weather JSON the cron script put into your context (high/low, rain, wind, clothing). Say the data status if it is not `VALID` (for example "nur eine Quelle"). If the JSON is missing or the day is `UNAVAILABLE`, write "Wetter nicht verfügbar". Never use web search for weather, never guess, and never use a Swiss or other "Freiburg".
   Name the town in the line when it is not Freiburg.
   Then, for each place under `switched` (Feldberg first): a heading with the place name and one line each for its `days` (weekday + date, temperature range, rain, gusts, snow), "Einpacken:" with the items in `assessment.packing`, and "Achtung: Glätte möglich" when `assessment.ice_risk` is true. Skip a place whose `days` is empty. Never suggest Grödel, spikes or a headlamp.

No open-items list and no extra nudges.

## Rules
- If `google_check.needed` is true for a day you report, load the skill `google-maps` and add its line from **Weather as third source** after the weather.
- The briefing does not read the calendar or email. Do not claim to know appointments that are not in memory or reminders.
- Never invent items. If a source is empty, say so in a few words or leave the section out.
- No greetings longer than one word, no motivational filler.

## Verification
After Setup, the cron job appears in `cronjob` `list` with the right schedule. The first briefing arrives at the chosen time.
