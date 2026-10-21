#!/bin/sh
# Copy the server's alert record and state to this Mac:
#   deploy/backup_from_server.sh root@SERVER_IP
# Run it weekly (or nightly in a pilot). A lost server otherwise loses the
# audit log — the record of every page sent — and a rebuilt one would re-page
# every open flood as NEW. To restore onto a new server, after its first
# push:  rsync the newest backup's files into /opt/flowwatch/bundle/var/,
# chown flowwatch: them, then  sudo systemctl restart flowwatch.
set -eu
HOST="${1:?usage: deploy/backup_from_server.sh user@server}"
APP=/opt/flowwatch
DEST="${FLOWWATCH_BACKUPS:-$HOME/flowwatch-backups}/$(echo "$HOST" | tr '@:' '__')/$(date +%Y%m%d-%H%M)"
mkdir -p "$DEST"
rsync -az --rsync-path="sudo rsync" \
  "$HOST:$APP/bundle/var/alerts.jsonl" "$HOST:$APP/bundle/var/alert_state.json" \
  "$HOST:$APP/bundle/var/dispatch_status.json" "$DEST/" 2>/dev/null || true
rsync -az --rsync-path="sudo rsync" "$HOST:$APP/bundle/var/ops_status.json" \
  "$HOST:$APP/bundle/var/nws_stage_audit.json" "$DEST/" 2>/dev/null || true
ls -la "$DEST"
[ -s "$DEST/alerts.jsonl" ] || [ -s "$DEST/alert_state.json" ] || { echo "nothing copied — check the host"; exit 1; }
echo "backed up to $DEST"
