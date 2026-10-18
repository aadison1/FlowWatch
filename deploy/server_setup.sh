#!/bin/sh
# Install or update FlowWatch on an Ubuntu 24.04 server as a systemd
# service. Run as root from the directory deploy/push_to_server.sh filled
# (default /opt/flowwatch). Idempotent: re-run after every push.
#
#   FLOWWATCH_DOMAIN=flowwatch.example.org   also serve HTTPS on that name
#                                            (Caddy; DNS must point here)
# Needs 1 GB of RAM (peak 561 MB measured). No Docker, no Node.
set -eu
APP="${FLOWWATCH_HOME:-/opt/flowwatch}"
PORT="${FLOWWATCH_PORT:-8001}"
DOMAIN="${FLOWWATCH_DOMAIN:-}"
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
[ -f "$APP/scripts/48_serve.py" ] && [ -d "$APP/bundle/models" ] || {
  echo "$APP is missing scripts/ or bundle/ — run deploy/push_to_server.sh from the Mac first"; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -yq python3 python3-venv libgomp1 tzdata curl >/dev/null
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || {
  echo "Python $(python3 -V) is too old: the pinned numpy/scikit-learn need 3.11+ (use Ubuntu 24.04)"; exit 1; }

# 1 GB droplets ship with no swap; the service peaks at ~560 MB, so a sweep
# plus an apt run could OOM-kill it. A 1 GB swapfile is cheap insurance.
if [ "$(swapon --show --noheadings | wc -l)" -eq 0 ] && [ ! -e /swapfile ]; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
    && echo '/swapfile none swap sw 0 0' >> /etc/fstab && echo "added a 1 GB swapfile"
fi

id flowwatch >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin flowwatch
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q -r "$APP/requirements.txt"
mkdir -p "$APP/logs" "$APP/bundle/var"
chown -R flowwatch: "$APP"
[ -f /etc/flowwatch.env ] || install -m 600 "$APP/deploy/flowwatch.env.example" /etc/flowwatch.env

# flowwatch-test-page: one labelled TEST page through whatever /etc/flowwatch.env
# configures. Exit 0 delivered, 4 a sink failed, 5 nothing configured.
cat > /usr/local/bin/flowwatch-test-page <<WRAP
#!/bin/sh
# KEY=value lines as systemd reads them (values may contain spaces, unquoted)
if [ -r /etc/flowwatch.env ]; then
  while IFS= read -r line; do
    case "\$line" in ''|\#*) continue ;; esac
    export "\${line%%=*}=\${line#*=}"
  done < /etc/flowwatch.env
fi
exec runuser -u flowwatch -- $APP/venv/bin/python $APP/scripts/33_alert_dispatcher.py \\
  --test-page --audit-log $APP/bundle/var/alerts.jsonl "\$@"
WRAP
chmod 755 /usr/local/bin/flowwatch-test-page

cat > /etc/systemd/system/flowwatch.service <<UNIT
[Unit]
Description=FlowWatch flood forecasts, dashboard and paging
After=network-online.target
Wants=network-online.target

[Service]
User=flowwatch
WorkingDirectory=$APP
EnvironmentFile=-/etc/flowwatch.env
ExecStart=$APP/venv/bin/python -u $APP/scripts/48_serve.py --bundle $APP/bundle --port $PORT
Restart=always
RestartSec=10
# 48_serve stops the API and dispatcher on SIGTERM
KillSignal=SIGTERM
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable flowwatch >/dev/null 2>&1
systemctl restart flowwatch

printf "waiting for the model to load"
i=0
until curl -sf "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q '"model_loaded": *true'; do
  i=$((i + 1)); [ $i -gt 60 ] && { echo; echo "not up after 5 min — journalctl -u flowwatch -n 50"; exit 1; }
  printf "."; sleep 5
done
echo " up"

if [ -n "$DOMAIN" ]; then
  apt-get install -yq caddy >/dev/null
  printf '%s {\n\treverse_proxy 127.0.0.1:%s\n}\n' "$DOMAIN" "$PORT" > /etc/caddy/Caddyfile
  systemctl reload caddy || systemctl restart caddy
  echo "FlowWatch: https://$DOMAIN/app/  (certificate is issued on first visit)"
else
  echo "FlowWatch: http://<this server's IP>:$PORT/app/  (open port $PORT in the provider's firewall)"
fi
echo "Settings: /etc/flowwatch.env (then: systemctl restart flowwatch) · logs: $APP/logs/ · journalctl -u flowwatch"
