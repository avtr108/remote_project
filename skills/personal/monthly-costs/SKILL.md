---
name: monthly-costs
description: Monthly model cost report on Telegram, Haiku and Sonnet apart, against the soft budget. Set it up once with /monthly-costs; a cron job then reports the past month on the 1st. Also use it when the user asks what Hermes cost this or last month.
version: 1.0.0
metadata:
  hermes:
    tags: [costs, cron, monthly]
    category: personal
---

# Monthly Costs

## When to Use
- The user runs `/monthly-costs` or asks for a monthly cost report: run **Setup**.
- A cron job loads this skill: run **Report**.
- The user asks what Hermes cost ("Was hat Hermes diesen Monat gekostet?"): run `python3 $HERMES_HOME/scripts/cost_monthly.py --month YYYY-MM` with the terminal tool (this month if they say "diesen Monat", which is then not complete), then **Report**.

## Setup
1. Check `cronjob` `list` first. If a job named `monthly-costs` exists, update it instead of creating a second one.
2. Create the job: `action: create`, `name: monthly-costs`, `schedule` `0 9 1 * *` (09:00 Berlin on the 1st; it reports the month before, so the numbers are complete), `model: {provider: openrouter, model: anthropic/claude-haiku-5.5}` (always pinned), `skills: ["monthly-costs"]`, `script: cost_monthly.py`, `attach_to_session: false`, a `prompt` "Run the monthly cost report", and no `deliver` so it goes to this chat.
3. Confirm in one line: "Kostenbericht jeden 1. um 09:00 für den Vormonat."

## Report
The cron script has put a JSON report into your context. Never estimate or invent numbers. Write in German, short:
1. **Kosten <Monat>:** total in USD with two decimals, budget (`budget_usd`, a soft limit) and the share in percent. Add "Warnung" or "Über Budget" from `status` when it is not `OK`.
2. **Haiku:** `by_family.haiku` USD. **Sonnet:** `by_family.sonnet` USD. Any other family only if present.
3. **Größte Posten:** at most three entries from `by_job` (job names, "Chat" for chats), in USD.
4. If `unpriced_sessions` > 0: "N Sitzungen ohne Preisangabe (nicht mitgezählt)."
If `status` is `UNAVAILABLE`, send one line with the `note` and nothing else.
