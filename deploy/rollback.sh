#!/bin/sh
# Put back the version that was running before the last push (kept by
# deploy/server_setup.sh in $APP/previous), and restart. Alert state and
# logs are untouched. Run as root on the server:  sudo sh /opt/flowwatch/deploy/rollback.sh
set -eu
APP="${FLOWWATCH_HOME:-/opt/flowwatch}"
P="$APP/previous"
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
[ -f "$P/scripts/48_serve.py" ] || { echo "no previous version in $P"; exit 1; }
for d in scripts deploy; do rsync -a --delete "$P/$d" "$APP/"; done
for f in requirements.txt constraints.txt; do [ -f "$P/$f" ] && cp "$P/$f" "$APP/"; done
[ -d "$P/web/build" ] && rsync -a --delete "$P/web/build" "$APP/web/"
rsync -a --delete --exclude var/ --exclude data/cache/ "$P/bundle/" "$APP/bundle/"
C=""; [ -f "$APP/constraints.txt" ] && C="-c $APP/constraints.txt"
"$APP/venv/bin/pip" install -q -r "$APP/requirements.txt" $C
systemctl restart flowwatch
echo "rolled back to the previous version; check: curl -s http://127.0.0.1:${FLOWWATCH_PORT:-8001}/health"
