# Weather: second source (DWD) check

Checked 2026-12-16. Context: the weather script from PR #5 (`hermes-scripts/weather.py`) already uses Open-Meteo as primary and **Bright Sky** (`api.brightsky.dev`, serves DWD MOSMIX forecasts) as secondary, with source status and a PARTIAL fallback.

## Verified (live, from this sandbox)
- `GET https://api.brightsky.dev/weather?lat=47.999&lon=7.842&date=...&last_date=...&tz=Europe/Berlin` (Freiburg) and `lat=47.873&lon=8.003` (Feldberg) return HTTP 200 JSON, hourly rows, no API key. Feldberg resolves to DWD station `FELDBERG/S.` (distance 811 m, type forecast); a 2-day window gave 49 hourly rows.
- Fields present for every hour: temperature, precipitation, precipitation_probability, wind_speed, wind_gust_speed, wind_direction, cloud_cover, condition and icon (text, not WMO code), pressure_msl, sunshine, solar, visibility, dew_point.
- Not provided: apparent temperature, snowfall (cm), WMO weather code; relative humidity and gust direction were empty in the sample. The script maps these to missing, so a day compared across both sources can only be rated on the shared fields and snow/apparent temperature come from Open-Meteo alone (status PARTIAL for those metrics, which the existing status model expresses).

## Could not verify
- Direct DWD open data (`opendata.dwd.de`, `www.dwd.de`) is blocked by this session's network policy, so I could not check the MOSMIX file layout (KMZ with KML, per-station files), the exact station ids for Freiburg and Feldberg, or the licence text. From general knowledge, DWD open data is free to use with source attribution ("Quelle: Deutscher Wetterdienst") under the German geodata use ordinance; treat that as **unverified** until someone reads the DWD terms. Bright Sky's own terms and its availability guarantees (it is a free community-run service) are also **unverified**; its docs host is blocked here too.
- If the PO wants the direct route, `opendata.dwd.de` must be allowed in the environment's network settings first (a decision for the PO, not done).

## Assessment
- Simple? Yes via Bright Sky (one JSON call per place, no key, hourly). Direct MOSMIX is heavier (download KMZ, unzip, parse XML with about 40 parameters, map station ids).
- Independence caveat: Open-Meteo's default model blend can include DWD's ICON models, and MOSMIX is itself post-processed model output, so agreement between the two is weaker evidence than two unrelated providers. The conflict logic should treat "agree" as consistency, not proof.
- Fallback already defined: if Bright Sky fails or is stale, Open-Meteo alone gives status PARTIAL (not VALID); if both fail, UNAVAILABLE.
- Risk: the secondary depends on a third-party host. Keep the retry and timeout bounded and never let it block the briefing.
