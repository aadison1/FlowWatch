# Running FlowWatch through a season — the operator's runbook

Everything that has to happen while FlowWatch runs unattended, in one place.
Setting up the server is `docs/go_live.md`; what the office receives is
`docs/pilot_setup.md`; this is what keeps it trustworthy for months.

## What watches it for you

| Watcher | What it catches | How you hear |
|---|---|---|
| Heartbeat (`FLOODWATCH_HEARTBEAT_URL`, every 15 min) | the server, the service or its network is down; the dispatcher fails; the statewide sweep has gone stale; **the weekly test page did not get through** | healthchecks.io emails you |
| Ops check (`FLOODWATCH_OPS_HEARTBEAT_URL`, hourly) | forecasts worse than "the river stays put" for 6 h running; NWS revised a flood stage; the weekly stage audit is overdue or failing; disk under 2 GB; more than 3 API restarts in a day; USGS series map older than 45 days; over 100 gauges without data (a USGS feed problem) | healthchecks.io emails you, with the reasons |
| Weekly test page (`FLOODWATCH_TEST_PAGE_DAYS=7`) | a rotated SMTP password, a retired Teams/Slack webhook — anything between FlowWatch and the office | a labelled TEST message in the office's channel; if it fails, the heartbeat fails until one gets through |
| Weekly NWS stage audit | a flood stage NWS revised, or a gauge that gained official stages | ops check + `/health` → `nws_stage_audit` |
| `/health` | all of the above in one JSON | `curl https://<domain>/health` |

Set both heartbeat URLs at go-live (`docs/go_live.md` step 5). Also add an
**external** uptime check on `https://<domain>/health` with certificate-expiry
alerts (free at healthchecks.io or UptimeRobot): the heartbeats run on the
server itself and cannot see a lapsed domain or a failed certificate renewal.

## The calendar

| When | Task | How |
|---|---|---|
| On any heartbeat or ops email | Look | `ssh` in; `journalctl -u flowwatch -n 100`; `curl -s localhost:8001/health`; `python3 scripts/49_system_check.py --base https://<domain>` from the Mac |
| Weekly | Back up the alert record | `deploy/backup_from_server.sh root@SERVER` (copies `alerts.jsonl` and the alert state to `~/flowwatch-backups/`). Nightly during a pilot |
| Weekly | Read the system check | `python3 scripts/49_system_check.py --base https://<domain>` — expect 23+ pass; act on any WARN |
| When the stage audit reports a revision | Update the stages | on the Mac with the drive: `python3 scripts/11_compute_flood_stages.py`, then `scripts/27_export_runtime_bundle.py ~/flowwatch-runtime`, then `deploy/push_to_server.sh` |
| Monthly, until 22 Feb 2027 | Refresh the USGS series map | `python3 scripts/75_usgs_series_map.py`, re-export (`scripts/27`), push. It needs the legacy feed, so it stops working at the retirement |
| Monthly | Reboot on a dry day | `[ -f /var/run/reboot-required ] && sudo reboot` — security updates install themselves but never reboot; the service comes back on its own |
| Monthly | Revalidate | `sh scripts/84_full_validation.sh` on the Mac (drive, ~7 h) — `docs/model_maintenance_policy.md` |
| Quarterly | Refresh NWS forecast points | `python3 scripts/81_nws_forecast_points.py`, re-export, push |
| **By 1 Feb 2027** | Prepare for the USGS feed retirement (22 Feb 2027) | a last `scripts/75` run and push; get a free key at api.waterdata.usgs.gov/signup and set `FLOODWATCH_USGS_API_KEY`; after the retirement set `FLOODWATCH_USGS_SOURCE=waterdata` and restart. Failover is automatic before then, but a gauge USGS re-numbers afterwards will drop out of the feed — watch the ops check's "gauges without data" |
| 1 Nov 2026 / 14 Mar 2027 | Daylight saving | nothing — tested; times in pages and on the dashboard follow Central time |
| Yearly | Retrain and re-export | `docs/model_maintenance_policy.md` (retrain, `scripts/43`, `27`, push) |
| Yearly | Renew the domain; pay the server | your registrar and host |

## Updating and rolling back

`deploy/push_to_server.sh root@SERVER` from the Mac updates a running server.
It is staged: the new version installs while the old one keeps serving, then
swaps in; the old one is kept in `/opt/flowwatch/previous`, and if the new
one is not healthy within 5 minutes it is restored automatically. To undo a
deploy by hand: `sudo sh /opt/flowwatch/deploy/rollback.sh`. Alert state and
logs survive both. Pushing during a flood costs about one 15-minute cycle;
open alerts carry on.

## If the server is lost

1. New server, then `deploy/push_to_server.sh root@NEW_IP [domain]`.
2. Before the first flood: copy the newest backup's `alerts.jsonl` and
   `alert_state.json` into `/opt/flowwatch/bundle/var/`, `sudo chown
   flowwatch: /opt/flowwatch/bundle/var/*`, `sudo systemctl restart flowwatch`.
   Without the state file every open flood re-pages as NEW — noisy, never
   silent.
3. `sudo nano /etc/flowwatch.env` — the settings are not in the backup
   (they hold passwords); keep your own copy somewhere safe.

## What the system cannot tell you

- A frozen sensor that keeps reporting the same value looks healthy; on a dry
  day dozens of gauges legitimately do that (`docs/model_scorecard.md`).
- A sensor that fails *high* — reads a flood that is not there — is caught
  only where NWS issues a forecast for that gauge (`reading_check`, 347
  gauges); elsewhere it pages, with its data-quality flags.
- No official gauge has reached moderate flooding while it has been running:
  the first real flood is the real test. The debrief is part of the pilot.
