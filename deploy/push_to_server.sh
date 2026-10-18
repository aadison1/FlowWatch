#!/bin/sh
# Copy FlowWatch to an Ubuntu server and install/update it there (one command).
#
#   deploy/push_to_server.sh root@203.0.113.7
#   deploy/push_to_server.sh root@203.0.113.7 flowwatch.example.org   # with HTTPS
#   deploy/push_to_server.sh ubuntu@203.0.113.7                         # a sudo user works too
#
# Sends: scripts/, requirements.txt, deploy/, the built dashboard and the
# runtime bundle (~190 MB; never the external drive). The server's alert
# state and logs (bundle/var, logs/) are kept across pushes.
set -eu
HOST="${1:?usage: deploy/push_to_server.sh user@server [domain]}"
DOMAIN="${2:-}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="${FLOWWATCH_BUNDLE:-$HOME/flowwatch-runtime}"
APP=/opt/flowwatch
cd "$REPO"

python3 scripts/27_export_runtime_bundle.py "$BUNDLE" --check >/dev/null || {
  echo "No complete runtime bundle at $BUNDLE (scripts/27)"; exit 1; }
python3 -c "import sys; sys.path.insert(0, 'scripts'); import importlib; \
sys.exit(0 if importlib.import_module('48_serve').build_web(False) else 1)" || {
  echo "Dashboard build missing or failed (cd web && npm ci, then retry)"; exit 1; }

# The copy runs as the login user; setup (as root, via sudo) hands it to the service user.
ssh "$HOST" "sudo mkdir -p $APP/web $APP/bundle && sudo chown -R \$(id -un) $APP"
rsync -az --delete scripts requirements.txt deploy "$HOST:$APP/"
rsync -az --delete web/build "$HOST:$APP/web/"
rsync -az --delete --exclude var/ --exclude data/cache/ "$BUNDLE/" "$HOST:$APP/bundle/"
ssh "$HOST" "sudo FLOWWATCH_DOMAIN='$DOMAIN' sh $APP/deploy/server_setup.sh"
