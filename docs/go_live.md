# Going live — the checklist

For whoever puts FlowWatch on a server for a pilot. About 45 minutes, most of
it waiting. Everything here was run end to end on a fresh Ubuntu 24.04
machine in CI (`.github/workflows/tests.yml`, job `server`) — except the
three things only a person can do: open a hosting account, pay for it, and
decide where pages go.

## 1. A server (10 min, ~$6/month)

Any provider's Ubuntu **24.04**, **1 GB RAM** (peak use is 561 MB), with your
SSH key — e.g. a DigitalOcean "Basic" droplet, Hetzner CX22, or Linode
Nanode. Note its IP address.

Optional: a domain name pointed at that IP (an A record) gets you HTTPS.

## 2. Push FlowWatch to it (one command, ~10 min)

From this repo on the Mac (it needs the runtime bundle at
`~/flowwatch-runtime`, not the external drive):

```bash
deploy/push_to_server.sh root@SERVER_IP                         # http://SERVER_IP:8001/app/
deploy/push_to_server.sh root@SERVER_IP flowwatch.example.org   # https://flowwatch.example.org/app/
```

A sudo user (e.g. `ubuntu@SERVER_IP`) works as well as root. Without a domain, open port 8001 in the provider's firewall. The same
command updates a running server later; alert state and logs are kept.

## 3. Say where pages go (5 min)

On the server, edit `/etc/flowwatch.env` (the file explains each line),
then `systemctl restart flowwatch`:

- `FLOODWATCH_WEBHOOK` (+ `FLOODWATCH_WEBHOOK_FORMAT=text` for a Teams /
  Slack / Google Chat channel) and/or `FLOODWATCH_ALERT_EMAIL` + SMTP;
- `FLOODWATCH_DISPATCH_ARGS=--counties 48113` for Dallas County only;
- `FLOODWATCH_PUBLIC_URL` so pages link to the dashboard.

For a shadow pilot, point these at a **test** inbox or channel.

## 4. Prove a page arrives (1 min)

```bash
flowwatch-test-page        # on the server: 0 delivered, 4 a sink failed, 5 nothing configured
```

## 5. Know if it stops (10 min)

Create a free check at healthchecks.io (period 15 min, grace 15 min), put
its ping URL in `FLOODWATCH_HEARTBEAT_URL`, restart. If the server, the
process or its network dies, that service emails you — FlowWatch cannot
report its own death. The ping also fails when the dispatcher fails, and
when `/health` reads `degraded` (the statewide map's sweep stale for over
~40 min), so a county-only setup still hears about a dead map. The service
restarts the API if it stops answering for 5 minutes, and gives a stuck
dispatcher run 14 minutes. Optional: a free USGS key
(api.waterdata.usgs.gov/signup) in `FLOODWATCH_USGS_API_KEY`.

## 6. Check it from the Mac (2 min)

```bash
python3 scripts/49_system_check.py --base http://SERVER_IP:8001     # expect 23 pass
```

The first statewide sweep takes 1–5 minutes after a start; until then
freshness shows as a WARN.

## After that

- `journalctl -u flowwatch -f` and `/opt/flowwatch/logs/` for logs;
  `/health` reports the dispatcher, live accuracy and which USGS feed answers.
- After a retrain: re-export the bundle (`scripts/27`) and re-run step 2.
- Monthly, while USGS's legacy feed still answers (it is retired in Q1
  2027): `python3 scripts/75_usgs_series_map.py` on the Mac, then step 2.
- What the office receives and how good it is: `docs/pilot_setup.md`.

## Until there is a server

The laptop runs everything (`python3 scripts/48_serve.py`), but a sleeping
laptop warns nobody. To have it start at login and restart if it crashes:
`deploy/install_launchd.sh` (undo with `--uninstall`).
