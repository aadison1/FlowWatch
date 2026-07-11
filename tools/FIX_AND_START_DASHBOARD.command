#!/usr/bin/env bash
# Fixes ajv dependency conflict and starts the React dashboard
# The issue: webpack-dev-server needs ajv@^8 but CRA ships ajv@6
exec 2>&1
set +e

PROJECT="$HOME/Downloads/Flashflood Spread (CNN)"
cd "$PROJECT/web" || { echo "ERROR: web dir not found"; read -rp "Press Enter to close..."; exit 1; }

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   TEXAS FLOOD DASHBOARD — FIX + START                        ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "Fixing ajv dependency (webpack-dev-server needs ajv@^8)..."
npm install ajv@^8 --legacy-peer-deps --silent
echo "✓ ajv fixed"
echo ""
echo "Starting React dashboard at http://localhost:3000 ..."
echo "  (API must be running at http://localhost:8001)"
echo ""
npm start
