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

A sudo user (e.g. `ubuntu@SERVER_IP`) works as well as root if its sudo asks
no password — the default user on cloud images does. Setup turns on the
server's firewall (ufw): SSH on whatever port it listens, plus 80/443 with a
domain or 8001 without one. With a domain the API answers only through
HTTPS — port 8001 is closed to the internet. If the provider also has a
firewall of its own, open the same ports there. The same command updates a
running server later; alert state and logs are kept, and the domain is
remembered, so a later push without it keeps HTTPS.

Updates are staged: the new version installs while the old one serves, and
if it is not healthy within 5 minutes the old one is restored automatically.
To undo a deploy by hand: `sudo sh /opt/flowwatch/deploy/rollback.sh` on the
server. Alert state is kept either way.

## 3. Say where pages go (5 min)

On the server, edit `/etc/flowwatch.env` (the file explains each line),
then `systemctl restart flowwatch`:

- `FLOODWATCH_WEBHOOK` (+ `FLOODWATCH_WEBHOOK_FORMAT=teams` for a Microsoft
  Teams Workflows webhook, `=text` for a
  Slack / Google Chat channel) and/or `FLOODWATCH_ALERT_EMAIL` + SMTP;
- `FLOODWATCH_DISPATCH_ARGS=--counties 48113` for Dallas County only;
- `FLOODWATCH_PUBLIC_URL` so pages link to the dashboard.

For a shadow pilot, point these at a **test** inbox or channel.

## 4. Prove a page arrives (1 min)

```bash
flowwatch-test-page        # on the server (asks for sudo itself): 0 delivered, 4 a sink failed,
                           # 5 nothing configured or a setting it cannot use
```

## 5. Know if it stops (10 min)

Create a free check at healthchecks.io (period 15 min, grace 15 min), put
its ping URL in `FLOODWATCH_HEARTBEAT_URL`, and a second one (period 1 h,
grace 2 h) in `FLOODWATCH_OPS_HEARTBEAT_URL` for slow problems; restart.
A labelled TEST page also goes through your sinks once a week
(`FLOODWATCH_TEST_PAGE_DAYS`), and fails the heartbeat if it can't get
through. If the server, the
process or its network dies, that service emails you — FlowWatch cannot
report its own death. The ping also fails when the dispatcher fails, and
when `/health` reads `degraded` (the statewide map's sweep stale for over
~40 min), so a county-only setup still hears about a dead map. The service
restarts the API if it stops answering for 5 minutes, and gives a stuck
dispatcher run 14 minutes. Optional: a free USGS key
(api.waterdata.usgs.gov/signup) in `FLOODWATCH_USGS_API_KEY`.

## 6. Check it from the Mac (2 min)

```bash
python3 scripts/49_system_check.py --base https://flowwatch.example.org   # with a domain
python3 scripts/49_system_check.py --base http://SERVER_IP:8001          # without; expect 23 pass
```

The first statewide sweep takes 1–5 minutes after a start; until then
freshness shows as a WARN.

## After that

**Everything recurring — backups, the monthly reboot, the USGS feed
retirement in Feb 2027, what each alert email means — is in
`docs/operations.md`.**

- Outside addresses are rate limited (120 requests a minute, 20 for the
  ones that compute live: `/live`, county forecasts, POSTs) so a loop
  against the API cannot starve the paging; the server itself never is.
  `FLOODWATCH_RATE_LIMIT_PER_MIN` / `_HEAVY_PER_MIN` in `/etc/flowwatch.env`.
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
