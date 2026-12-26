---
name: daily-briefing
description: Send a short morning briefing on Telegram (reminders for today and tomorrow, Flat Cleaning Wednesday to Sunday, weather for Freiburg or the town the user is travelling to, plus switched-on work places). Set it up once with /daily-briefing; a cron job then runs it every morning.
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
- The user says they are travelling ("Ich bin in Köln", "Nürnberg an", "Freiburg aus und Nürnberg an") or back home ("zurück nach Freiburg", "wieder zu Hause"): run **Home town**.

## Setup
1. Ask two things, one message: what time (default 07:30) and which time zone (default Europe/Berlin). The weather town is Freiburg im Breisgau by default; while travelling it follows the user's town (see **Home town**).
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

## Home town
Freiburg im Breisgau is home and the default. While the user travels, today's weather line is for the town they are in. Run `python3 $HERMES_HOME/scripts/weather.py --home "<Ort>"` with the terminal tool.
- Travelling ("Nürnberg an", "Ich bin ab heute in Köln"): `--home "<Ort>"`. Nürnberg and Köln are stored with the user's coordinates; any other town is looked up. With `AMBIGUOUS`, show the candidates and ask; then run `--home "<Ort>" --lat <lat> --lon <lon>`. Given coordinates, pass them the same way.
- Back home ("zurück nach Freiburg", "Freiburg an", "Nürnberg aus"): `--home freiburg`. "Wo bin ich gerade?": `--home status`.
- Reply in one line: "Wetter morgens jetzt für Köln." (or the town). This only swaps today's line. The Feldberg/Freiburg switches above are separate and stay as they are. Do not change the cron job.

## Briefing
Keep it short enough to read on a phone lock screen, in the user's language (German or English, from memory; default German). The user's choice (2026-12-26): weather and the reminders they need, nothing else.

1. **Heute:** reminders and scheduled jobs due today (`cronjob` `list`), and dated items from memory. If nothing: "Nichts Festes heute."
2. **Morgen:** reminders, jobs and dated items due tomorrow, so the user can prepare. Leave the section out if there are none.
3. **Flat Cleaning:** Wednesday to Sunday only (use the weekday of today's day in the weather JSON), one line: "Flat Cleaning diese Woche noch erledigen." Leave it out Monday and Tuesday.
4. **Wetter:** one line for the town under `locations` (Freiburg im Breisgau, or where the user is travelling), today, from the weather JSON the cron script put into your context (high/low, rain, wind, clothing). Say the data status if it is not `VALID` (for example "nur eine Quelle"). If the JSON is missing or the day is `UNAVAILABLE`, write "Wetter nicht verfügbar". Never use web search for weather, never guess, and never use a Swiss or other "Freiburg".
   Name the town in the line when it is not Freiburg.
   Then, for each place under `switched` (Feldberg first): a heading with the place name and one line each for its `days` (weekday + date, temperature range, rain, gusts, snow), "Einpacken:" with the items in `assessment.packing`, and "Achtung: Glätte möglich" when `assessment.ice_risk` is true. Skip a place whose `days` is empty. Never suggest Grödel, spikes or a headlamp.

No open-items list and no extra nudges.

## Rules
- No calendar or email is connected. Do not claim to know appointments that are not in memory or reminders.
- Never invent items. If a source is empty, say so in a few words or leave the section out.
- No greetings longer than one word, no motivational filler.

## Verification
After Setup, the cron job appears in `cronjob` `list` with the right schedule. The first briefing arrives at the chosen time.
