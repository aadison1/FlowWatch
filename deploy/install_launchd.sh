#!/bin/sh
# Install FlowWatch as a login agent on this Mac. Re-run to update; pass
# --uninstall to remove. Needs an exported runtime bundle (scripts/27).
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="${FLOWWATCH_BUNDLE:-$HOME/flowwatch-runtime}"
PY="$(command -v python3)"
DEST="$HOME/Library/LaunchAgents/com.flowwatch.serve.plist"

launchctl bootout "gui/$(id -u)/com.flowwatch.serve" 2>/dev/null || true
if [ "$1" = "--uninstall" ]; then rm -f "$DEST"; echo "removed"; exit 0; fi

python3 "$REPO/scripts/27_export_runtime_bundle.py" "$BUNDLE" --check >/dev/null || {
  echo "No complete runtime bundle at $BUNDLE — export one first:"
  echo "  python3 scripts/27_export_runtime_bundle.py $BUNDLE"; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$REPO/logs"
sed -e "s|__PYTHON__|$PY|g" -e "s|__REPO__|$REPO|g" -e "s|__BUNDLE__|$BUNDLE|g" \
    "$REPO/deploy/com.flowwatch.serve.plist" > "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "FlowWatch installed — http://localhost:8001/app/  (log: $REPO/logs/serve.log)"
