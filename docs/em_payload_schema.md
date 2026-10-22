# TX-FloodForecast-1.0 — the emergency-services payload

For whoever connects FlowWatch to a CAD or EOC system. Machine-readable
schema: `docs/tx_floodforecast_1.0.schema.json` (JSON Schema 2020-12; the
API's output is validated against it in CI).

## Where it comes from

- `GET /live/{gauge_id}` → `emergency_services_payload` (fresh USGS readings,
  computed on request, cached 60 s). `404` = no such gauge; `503` (with
  `Retry-After: 300`) = a real gauge whose readings did not arrive (USGS
  down, or the gauge silent) — ask again later; `429` = rate-limited.
- Every page the dispatcher sends carries the same object as `payload`
  (webhook in JSON mode; email appends it).

## Versioning

`schema_version` stays `TX-FloodForecast-1.0` while changes are additive.
**Ignore fields you don't know.** It would change only if a field were removed
or given a new meaning.

## What it is — and is not

A gauge-level forecast from an unofficial system. Every `action_recommended`
ends "FlowWatch forecast; NWS products take precedence". It describes what is
forecast; it never instructs a response. Decisions stay with the emergency
manager under local procedures.

## Fields

| Field | Type | Meaning |
|---|---|---|
| `schema_version` | string | always `TX-FloodForecast-1.0` |
| `issued_utc`, `expires_utc` | ISO-8601 UTC | when computed; valid for 6 h |
| `source_system` | string | `TX-FloodForecast/USGS-IV` |
| `gauge_id` | string | USGS site number (8 or 10 digits, zero-padded) |
| `gauge_name`, `county_fips`, `county_name` | string or null | the gauge and its county |
| `threshold_confidence` | `official` / `estimated` / `unrated` | **whether the flood stages are NWS's.** Only `official` gauges page. `estimated` stages come from the gauge's own record and are approximate; `unrated` means no flood rating is given |
| `flood_stages_ft` | object | `action`, `minor`, `moderate`, `major` stage in feet (null where none) |
| `coordinates` | object | `latitude`, `longitude` |
| `current_status` | object | `gage_height_ft` (latest reading) and `rate_ft_per_hr` |
| `alert.level` | `NORMAL` / `WATCH` / `WARNING` / `EMERGENCY` / `NOT_RATED` | FlowWatch's level for the worst hour. These are **not** NWS products |
| `alert.peak_severity` | `NONE` / `LOW` / `MODERATE` / `HIGH` / `CRITICAL` | the worst hour's class: LOW = at action stage, MODERATE = NWS **minor** flooding, HIGH = NWS **moderate**, CRITICAL = NWS **major** |
| `alert.peak_hour_ahead` | 0–6 | hours after the latest reading |
| `alert.action_recommended` | string | what the forecast means; never an order |
| `alert.flood_probability_by_hour[]` | array | `hours_ahead` 1–6, `moderate` and `major`: the chance (0–1) of reaching that NWS stage. **Pages are sent on this** (20% by default). Calibrated: a stated 25% has come true 26–28% of the time |
| `data_quality.status` | `OK` / `DEGRADED` / `STALE` / `OUTAGE` / `NOT_ASSESSED` | from the age of the latest valid reading and any gaps |
| `data_quality.gauge_dark_while_rising` | boolean | the gauge stopped reporting while the river was rising — the Harvey failure |
| `data_quality.forecast_trustworthy` | boolean | false when the readings are stale or missing |
| `data_quality.reading_age_minutes`, `last_reading_utc`, `summary` | | the latest reading's age and time, in words |
| `horizon_reliability` | object | `max_reliable_horizon_h`: how far ahead this gauge's own flood history supports a forecast; `limited_horizons`: hours beyond that, served at reduced confidence |
| `forecast_summary[]` | 6 items | per hour: `hour_ahead`, `valid_time` (UTC, counted from the latest reading), `severity`, `height_ft`, `height_range_ft` (`low`/`high`, the 80% range), `depth_above_action_ft` (null where no action stage), `risk_pct` (= the chance of moderate flooding, in %), `confidence_pct` |
| `nws_river_forecast` | object or null | NWS's own current river forecast where this gauge is an NWS forecast point: `crest_ft`, `crest_utc`, `crest_category`, `shape` (`rising`; `falling` = the crest is already past; `steady` = NWS forecasts less than 0.25 ft of change, so `crest_utc` means nothing), `until_utc` (end of the forecast shown), `series`, `url`. NWS's forecast takes precedence |
| `reading_check` | object or null | the latest reading against NWS's forecast for the same time. `DISAGREES_WITH_NWS` (gap > 2 ft or a quarter of the action-to-major band) usually means a faulty sensor; `summary` says so in words |

## Integrating

- Key on `gauge_id`; display `gauge_name`.
- Treat `threshold_confidence != "official"` as advisory.
- Show `data_quality.summary` whenever `forecast_trustworthy` is false.
- Show `reading_check.summary` whenever it disagrees.
- Re-poll `/live/{id}` at most every minute. Outside addresses are rate
  limited: 20 forecast requests a minute.
