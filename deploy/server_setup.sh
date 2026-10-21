#!/bin/sh
# Install or update FlowWatch on an Ubuntu 24.04 server as a systemd
# service. Run as root; deploy/push_to_server.sh stages each new version in
# $APP/incoming and runs this from there (default /opt/flowwatch).
# Idempotent: re-run any time.
#
# Staged (operations review 2026-10-21): packages install while the running
# version keeps serving; only after they succeed is the live version saved
# to $APP/previous and the new one swapped in; and if it is not healthy
# within 5 min, the previous one is restored automatically. A failed push
# leaves the server as it was. deploy/rollback.sh undoes a deploy by hand.
#
#   FLOWWATCH_DOMAIN=flowwatch.example.org   also serve HTTPS on that name
#                                            (Caddy; DNS must point here).
#                                            Remembered in /etc/flowwatch.domain,
#                                            so a later push without it keeps HTTPS.
#   FLOWWATCH_NO_FIREWALL=1                  leave the firewall (ufw) alone
# Needs 1 GB of RAM (peak 561 MB measured). No Docker, no Node.
set -eu
APP="${FLOWWATCH_HOME:-/opt/flowwatch}"
PORT="${FLOWWATCH_PORT:-8001}"
DOMAIN="${FLOWWATCH_DOMAIN:-}"
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
if [ -z "$DOMAIN" ] && [ -s /etc/flowwatch.domain ]; then DOMAIN="$(cat /etc/flowwatch.domain)"; fi
[ -n "$DOMAIN" ] && printf '%s\n' "$DOMAIN" > /etc/flowwatch.domain
INC="$APP/incoming"
[ -f "$INC/scripts/48_serve.py" ] || INC=""
if [ -n "$INC" ]; then SRC="$INC"; else SRC="$APP"; fi
[ -f "$SRC/scripts/48_serve.py" ] && [ -d "$SRC/bundle/models" ] || {
  echo "$APP is missing scripts/ or bundle/ — run deploy/push_to_server.sh from the Mac first"; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq python3 python3-venv libgomp1 tzdata curl ufw rsync >/dev/null
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || {
  echo "Python $(python3 -V) is too old: the pinned numpy/scikit-learn need 3.11+ (use Ubuntu 24.04)"; exit 1; }

# 1 GB droplets ship with no swap; the service peaks at ~560 MB, so a sweep
# plus an apt run could OOM-kill it. A 1 GB swapfile is cheap insurance.
if [ "$(swapon --show --noheadings | wc -l)" -eq 0 ] && [ ! -e /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
    && echo '/swapfile none swap sw 0 0' >> /etc/fstab && echo "added a 1 GB swapfile"
elif [ -e /swapfile ] && ! swapon --show --noheadings | grep -q '^/swapfile'; then
  # left by an interrupted run: finish the job rather than skip it forever
  chmod 600 /swapfile && { swapon /swapfile 2>/dev/null || { mkswap /swapfile >/dev/null && swapon /swapfile; }; } \
    && { grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab; } \
    && echo "activated the existing swapfile"
fi

id flowwatch >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin flowwatch
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
# every package pinned (constraints.txt): no drift between pushes; no pip
# self-upgrade. Failing here aborts with the running version untouched.
C=""; [ -f "$SRC/constraints.txt" ] && C="-c $SRC/constraints.txt"
"$APP/venv/bin/pip" install -q -r "$SRC/requirements.txt" $C

# swap the staged version in, keeping the running one as previous/
sync_tree() {   # FROM TO — code, dashboard and bundle; never var/ or data/cache/
  mkdir -p "$2/web" "$2/bundle"
  for d in scripts deploy; do [ -d "$1/$d" ] && rsync -a --delete "$1/$d" "$2/"; done
  for f in requirements.txt constraints.txt; do [ -f "$1/$f" ] && cp "$1/$f" "$2/"; done
  [ -d "$1/web/build" ] && rsync -a --delete "$1/web/build" "$2/web/"
  [ -d "$1/bundle/models" ] && rsync -a --delete --exclude var/ --exclude data/cache/ "$1/bundle/" "$2/bundle/"
  return 0
}
if [ -n "$INC" ]; then
  [ -f "$APP/scripts/48_serve.py" ] && sync_tree "$APP" "$APP/previous"
  sync_tree "$INC" "$APP"
  rm -rf "$INC"
fi
mkdir -p "$APP/logs" "$APP/bundle/var" "$APP/bundle/data/cache"
# Code, venv and model are root's: the service (which faces the internet)
# must not be able to change what root runs at the next push — a planted
# .pth in a flowwatch-owned venv would run as root under pip. The service
# owns only what it writes: logs, alert state, the USGS/sweep cache.
find "$APP" \( -path "$APP/logs" -o -path "$APP/bundle/var" -o -path "$APP/bundle/data/cache" \) -prune \
  -o -exec chown -h root:root {} +
# ...and readable by the service: files copied off the Mac's exFAT drive
# arrive mode 0700, and root-owned 0700 is a model the service cannot load
find "$APP" \( -path "$APP/logs" -o -path "$APP/bundle/var" -o -path "$APP/bundle/data/cache" \) -prune \
  -o ! -type l -exec chmod u+rwX,go+rX,go-w {} +
chown -R flowwatch: "$APP/logs" "$APP/bundle/var" "$APP/bundle/data/cache"
[ -f /etc/flowwatch.env ] || install -m 600 "$APP/deploy/flowwatch.env.example" /etc/flowwatch.env

# flowwatch-test-page: one labelled TEST page through whatever /etc/flowwatch.env
# configures. Exit 0 delivered, 4 a sink failed, 5 nothing configured.
cat > /usr/local/bin/flowwatch-test-page <<WRAP
#!/bin/sh
# needs root to read /etc/flowwatch.env (mode 600): re-run under sudo
[ "\$(id -u)" = 0 ] || exec sudo "\$0" "\$@"
# KEY=value lines as systemd reads them (values may contain spaces; one
# pair of surrounding quotes is removed, as systemd does)
if [ -r /etc/flowwatch.env ]; then
  while IFS= read -r line; do
    case "\$line" in ''|\#*) continue ;; esac
    val="\${line#*=}"
    case "\$val" in \"*\") val="\${val#\"}"; val="\${val%\"}" ;; \'*\') val="\${val#\'}"; val="\${val%\'}" ;; esac
    export "\${line%%=*}=\$val"
  done < /etc/flowwatch.env
fi
exec runuser -u flowwatch -- $APP/venv/bin/python $APP/scripts/33_alert_dispatcher.py \\
  --test-page --audit-log $APP/bundle/var/alerts.jsonl "\$@"
WRAP
chmod 755 /usr/local/bin/flowwatch-test-page

# Behind Caddy the API listens on localhost only, so plain HTTP on :$PORT is
# not on the internet (deploy review 2026-10-18)
if [ -n "$DOMAIN" ]; then HOST_BIND=127.0.0.1; else HOST_BIND=0.0.0.0; fi

cat > /etc/systemd/system/flowwatch.service <<UNIT
[Unit]
Description=FlowWatch flood forecasts, dashboard and paging
After=network-online.target
Wants=network-online.target

[Service]
User=flowwatch
WorkingDirectory=$APP
EnvironmentFile=-/etc/flowwatch.env
Environment=FLOODWATCH_HOST=$HOST_BIND
ExecStart=$APP/venv/bin/python -u $APP/scripts/48_serve.py --bundle $APP/bundle --port $PORT
Restart=always
RestartSec=10
# 48_serve stops the API and dispatcher on SIGTERM
KillSignal=SIGTERM
TimeoutStopSec=60
# Hardening: it faces the internet and needs to write only three places
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=$APP/logs $APP/bundle/var $APP/bundle/data/cache
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
# peak 561 MB measured; a runaway is restarted, not left to take the box
MemoryMax=900M

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable flowwatch >/dev/null 2>&1
systemctl restart flowwatch

wait_up() {
  printf "waiting for the model to load"
  i=0
  until curl -sf "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"model_loaded": *true'; do
    i=$((i + 1)); [ $i -gt 60 ] && { echo; return 1; }
    printf "."; sleep 5
  done
  echo " up"
}
if ! wait_up; then
  if [ -n "$INC" ] && [ -f "$APP/previous/scripts/48_serve.py" ]; then
    echo "new version not up after 5 min — restoring the previous one (journalctl -u flowwatch -n 50)"
    sync_tree "$APP/previous" "$APP"
    systemctl restart flowwatch
    wait_up && echo "ROLLED BACK: the previous version is serving; this push failed" || echo "previous version not up either"
  else
    echo "not up after 5 min — journalctl -u flowwatch -n 50"
  fi
  exit 1
fi

if [ -n "$DOMAIN" ]; then
  apt-get install -yq caddy >/dev/null
  printf '%s {\n\treverse_proxy 127.0.0.1:%s\n}\n' "$DOMAIN" "$PORT" > /etc/caddy/Caddyfile
  systemctl reload caddy || systemctl restart caddy
fi

# Firewall: SSH (on whatever port sshd listens) plus the one way in.
if [ "${FLOWWATCH_NO_FIREWALL:-}" != 1 ] && command -v ufw >/dev/null; then
  ufw allow OpenSSH >/dev/null
  for p in $(ss -Htlnp 2>/dev/null | awk '/sshd/ {n = split($4, a, ":"); print a[n]}' | sort -u); do
    ufw allow "$p/tcp" >/dev/null
  done
  if [ -n "$DOMAIN" ]; then
    ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
    ufw delete allow "$PORT/tcp" >/dev/null 2>&1 || true
  else
    ufw allow "$PORT/tcp" >/dev/null
  fi
  ufw --force enable >/dev/null && echo "firewall: on (ssh$([ -n "$DOMAIN" ] && echo ', 80, 443' || echo ", $PORT"))"
fi

if [ -n "$DOMAIN" ]; then
  echo "FlowWatch: https://$DOMAIN/app/  (certificate is issued on first visit)"
else
  echo "FlowWatch: http://<this server's IP>:$PORT/app/  (if the provider has its own firewall, open $PORT there too)"
fi
echo "Settings: /etc/flowwatch.env (then: systemctl restart flowwatch) · logs: $APP/logs/ · journalctl -u flowwatch"
