# Running FlowWatch for real

> **To put it on a server, follow `docs/go_live.md`** — six steps, one
> command to deploy (`deploy/push_to_server.sh`), tested on Ubuntu 24.04 in
> CI. This page is the reference behind it.

One process runs everything: the forecast API, the dashboard (at `/app/`),
and the alert dispatcher every 15 minutes, restarting the API if it dies.
It reads only a **runtime bundle** — never the external drive.

```bash
python3 scripts/27_export_runtime_bundle.py ~/flowwatch-runtime   # once per retrain; needs the drive
python3 scripts/48_serve.py                                          # then this, any time
open http://localhost:8001/app/
```

First start takes ~15 s for the model and ~1 min if the dashboard needs
building. The first statewide sweep takes 1–5 min (measured 2026-10-08;
it was ~20 min in September). Until it lands the dispatcher logs "statewide
sweep not fresh yet", and if the disk cache is from before a long shutdown,
`scripts/49` shows statewide freshness as a WARN ("first sweep since start
running"), not a FAIL. Both are expected. Since 2026-10-12 the
elevation-datum gauges are forecast (re-referenced, `scripts/65`), so a sweep
should log close to 0 refused; a jump back to ~40 means
`data/raw/datum_offsets.csv` is missing from the bundle.

## Where it can run

| | Laptop (launchd) | Container on a host |
|---|---|---|
| Cost | free | ~$5–7/mo for 1 GB RAM, or a free tier that allows it |
| Warns while the laptop sleeps | **no** | yes |
| Needs | exported bundle | Docker on the machine that builds the image |
| Good for | demos, development, the pitch | anything an EM would actually rely on |

**Memory:** the API holds ~170 MB of model plus a statewide sweep in flight;
measured 2026-10-15 at **561 MB peak** through a full 750-gauge sweep (clean
environment, below). Plan on 1 GB. Free tiers with 512 MB will be OOM-killed.

**Proven deployable without Docker (2026-10-15).** Docker is not installed on
the build laptop, so the image itself has not been built. What the image
does was reproduced instead: a fresh Python 3.13 venv from `requirements.txt`
alone, the image's file layout (`scripts/`, the built dashboard, a copy of
the runtime bundle with empty state), `scripts/48_serve.py --bundle` on a
spare port. Model loaded in 14 s, first sweep in 76 s (750/800 gauges), full
`scripts/49` **20/20**.

**The image itself is built and booted in CI on every push** (2026-10-15,
`.github/workflows/tests.yml`, job `container`): a runtime bundle assembled
from the test fixtures (`tests/fixtures/make_ci_bundle.py`), `docker build`,
`docker run`, then model loaded, dashboard served, a POST forecast, the tz
database, `--test-page`, and Docker's own healthcheck reporting `healthy`.
Its first run caught two dashboard build failures that only a clean
`npm ci` shows (fixed). What CI cannot check is the real 170 MB bundle in
the image — the clean-room run above covers that.

### Laptop

```bash
deploy/install_launchd.sh          # starts at login, restarts on crash
deploy/install_launchd.sh --uninstall
tail -f logs/serve.log
```

It runs under `caffeinate`, which keeps the Mac awake while it runs on power
but cannot stop a closed lid on battery. **A sleeping laptop warns nobody.**

If the log shows `Operation not permitted`, macOS is blocking a background
process from reading `~/Downloads` (where this repo lives): either move the
repo out of `Downloads`, or grant `python3` Full Disk Access in System
Settings → Privacy & Security.

### Container

Build from this working directory — it needs two things git does not carry:

```bash
python3 scripts/27_export_runtime_bundle.py runtime_bundle   # the model, ~170 MB
ls web/public/geo                                            # map layers (scripts/19)
docker build -t flowwatch .
docker run -p 8080:8080 -v flowwatch-var:/bundle/var flowwatch
open http://localhost:8080/app/
```

The volume on `/bundle/var` keeps alert state and the audit log across
restarts; without it, every restart re-sends one alert per open episode.
The image reports healthy once `/health` says the model is loaded.

Any host that runs a Docker image and honours `PORT` works (Fly.io, Railway,
Render's paid tiers, a small VPS). Choosing one means an account and possibly
a bill — that is Aadi's call, not something to set up silently.

## Running it unattended

- **Is alerting alive?** `/health` → `dispatcher`: the last dispatch's time,
  exit code, `ok`, failures in a row and `stale` (nothing for 35 min).
  `scripts/49` fails on a stale or failing dispatcher.
- **Dead man's switch.** Set `FLOODWATCH_HEARTBEAT_URL` (e.g. a
  healthchecks.io check, 15-min period, 15-min grace) and every dispatch
  pings it — `<url>/fail` when the dispatch failed. If the host, the process
  or the network dies, the pings stop and *that* service alerts you: the one
  failure this system cannot report about itself.
- **Is it still accurate?** The supervisor saves each statewide snapshot
  (`<bundle>/var/live_verification/`, 7 days kept, ~45 MB) and once an hour
  scores every live forecast against the reading *h* hours later, against
  "the river stays put" — `/health` → `live_skill`. `scripts/49` warns if the
  1-hour forecast loses to persistence on rivers that moved: the signature of
  a live pipeline feeding the model inputs it was not trained on.
- **Test a page before relying on it.**
  `python3 scripts/33_alert_dispatcher.py --test-page --webhook <url>` (or
  `--email`, SMTP settings from `FLOODWATCH_SMTP_*`) sends one labelled TEST
  message, logs it, and exits 0 delivered / 4 failed / 5 nothing configured.
- **Logs** rotate at 25 MB (`logs/serve*.log`, two old copies kept) without
  restarting anything. The alert audit log (`<bundle>/var/alerts.jsonl`) is
  never rotated.
- **Public endpoints are cached** so a client in a loop cannot hammer USGS or
  the CPU: `/live/{id}` for 60 s per gauge, county forecasts and
  `/alerts/dallas` for 5 min (`FLOODWATCH_LIVE_CACHE_S`,
  `FLOODWATCH_COUNTY_CACHE_S`; 0 disables). The statewide sweep and
  `/severity/current` were already cached.

- **NWS's river forecast beside ours** (`/live` → `nws_river_forecast`, the
  gauge panel, and pages) comes from NOAA's National Water Prediction
  Service API (`api.water.noaa.gov/nwps`) at the 347 gauges that are NWS
  forecast points (`data/raw/nws_forecast_points.csv`, scripts/81, optional
  in the bundle). It is cached 10 min with a 6 s timeout, and if NWPS is slow
  or down the field is simply absent — nothing else waits on it. Re-run
  scripts/81 if NWS adds forecast points.
- **USGS is retiring the feed this system was built on.** The legacy
  WaterServices endpoint (`waterservices.usgs.gov/nwis/iv`) goes in Q1 2027
  — USGS's WaterServices test tool says 22 Feb 2027 — inside a first pilot
  season. The API also reads its replacement, the Water Data API
  (`api.waterdata.usgs.gov`, OGC `continuous`): any request legacy fails is
  asked of the new API at once, and three failures in a row make the new
  API the first choice for 30 min, so the day legacy disappears the system
  keeps forecasting with nothing changed. `/health` → `usgs_source` shows
  which one is answering. `FLOODWATCH_USGS_SOURCE=waterdata` makes it the
  primary; `FLOODWATCH_USGS_API_KEY` (free, api.waterdata.usgs.gov/signup)
  raises its rate limit and is worth setting for a pilot.
  The new API returns every water-level sensor at a gauge, and at ~20 Texas
  gauges the one it flags "Primary" is not the one the model was trained
  on (14 ft apart at one). `data/raw/usgs_series_map.csv` (scripts/75,
  required in the bundle) pins each gauge to the series that reproduces
  legacy's readings; re-run scripts/75 monthly while legacy still answers.
  Measured 2026-10-15 against legacy at all 800 gauges: same newest reading
  at 725, newer at 19, older at none. Not in the new API at all: 08161400,
  08161500, 08161950 (lower Colorado) — they go dark when legacy does.

For an office setting up a shadow pilot, `docs/pilot_setup.md` is the short version:
what arrives, how much, how to receive it, how to test it.

## Alerting

Nothing is sent anywhere until a sink is configured — only the audit log is
written (`<bundle>/var/alerts.jsonl`). To page someone:

```bash
python3 scripts/48_serve.py --dispatch-args "--webhook https://hooks.example/..."
```

By default the dispatcher pages when a gauge's forecast gives a **20% chance of
reaching its moderate flood stage** within six hours (CRITICAL at 20% of the
major stage), at official-stage gauges only, holding new calls 4+ hours out
for an hour to confirm. Pages quote the probability and flag stale or dark
gauges. The threshold is the main dial — `--dispatch-args "--min-probability
0.30"` trades a little warning for fewer false alarms; measured trade-offs
and the episode logic are in `docs/alerting.md`.
The dispatcher also pages a gauge when an official gauge upstream of it is
flooding and rising fast (on by default since 2026-10-10;
`--dispatch-args "--no-upstream-wave"` turns it off; measured cost in
`docs/alerting.md`).

## After a retrain

Re-export the bundle (`scripts/43` does it as its last step), then restart:
`launchctl kickstart -k gui/$(id -u)/com.flowwatch.serve`, or rebuild the
image. **A stale bundle serves the old model with no warning.**
