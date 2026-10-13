# Running FlowWatch for real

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
plan on 1 GB. Free tiers with 512 MB will be OOM-killed.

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
