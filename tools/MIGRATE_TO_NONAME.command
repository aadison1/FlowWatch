#!/usr/bin/env bash
# Migrates data/ and models/ to the NONAME external drive
# and replaces them with symlinks so all scripts work unchanged.
exec 2>&1

PROJECT="$HOME/Downloads/Flashflood Spread (CNN)"
# Auto-detect the drive — try both "NO NAME" and "NONAME"
if [ -d "/Volumes/NO NAME" ]; then
    DRIVE="/Volumes/NO NAME"
elif [ -d "/Volumes/NONAME" ]; then
    DRIVE="/Volumes/NONAME"
else
    # Fall back: find any external drive that isn't Macintosh HD
    DRIVE=$(ls /Volumes/ | grep -v "Macintosh HD" | grep -v "^$" | head -1)
    DRIVE="/Volumes/$DRIVE"
fi
DEST="$DRIVE/FlashfloodSpread"

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   MIGRATE DATA → NONAME DRIVE                                ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ── Preflight checks ──────────────────────────────────────────────
if [ ! -d "$DRIVE" ]; then
    echo "✗ Drive not found. Available volumes:"
    ls /Volumes/
    read -rp "Press Enter to close..."
    exit 1
fi

FREE_GB=$(df -g "$DRIVE" 2>/dev/null | awk 'NR==2{print $4}')
echo "✓ NONAME drive found — ${FREE_GB}GB free"
echo ""

# ── Create destination folder ─────────────────────────────────────
mkdir -p "$DEST"
echo "✓ Destination: $DEST"
echo ""

# ── Migrate data/ ─────────────────────────────────────────────────
if [ -L "$PROJECT/data" ]; then
    echo "  data/ is already a symlink — skipping"
elif [ -d "$PROJECT/data" ]; then
    DATA_SIZE=$(du -sh "$PROJECT/data" 2>/dev/null | cut -f1)
    echo "Moving data/ ($DATA_SIZE) to NONAME..."
    mv "$PROJECT/data" "$DEST/data"
    ln -s "$DEST/data" "$PROJECT/data"
    echo "  ✓ data/ moved and symlinked"
else
    echo "  (no data/ folder yet — will auto-create on NONAME when scripts run)"
    mkdir -p "$DEST/data/raw/usgs_iv" "$DEST/data/processed" "$DEST/data/eda_plots"
    ln -s "$DEST/data" "$PROJECT/data"
    echo "  ✓ data/ symlink created"
fi
echo ""

# ── Migrate models/ ───────────────────────────────────────────────
if [ -L "$PROJECT/models" ]; then
    echo "  models/ is already a symlink — skipping"
elif [ -d "$PROJECT/models" ]; then
    MDL_SIZE=$(du -sh "$PROJECT/models" 2>/dev/null | cut -f1)
    echo "Moving models/ ($MDL_SIZE) to NONAME..."
    mv "$PROJECT/models" "$DEST/models"
    ln -s "$DEST/models" "$PROJECT/models"
    echo "  ✓ models/ moved and symlinked"
else
    mkdir -p "$DEST/models"
    ln -s "$DEST/models" "$PROJECT/models"
    echo "  ✓ models/ symlink created"
fi
echo ""

# ── Verify ────────────────────────────────────────────────────────
echo "═══════════════════════════════════"
echo "Verification:"
echo ""
ls -la "$PROJECT/data" 2>/dev/null && echo ""
ls -la "$PROJECT/models" 2>/dev/null && echo ""

echo "Contents on NONAME:"
du -sh "$DEST"/* 2>/dev/null
echo ""
FREE_AFTER=$(df -g "$DRIVE" 2>/dev/null | awk 'NR==2{print $4}')
echo "NONAME free space: ${FREE_AFTER}GB"
echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   ✓ MIGRATION COMPLETE                                       ║"
echo "║   All scripts will work exactly as before via symlinks.      ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
read -rp "Press Enter to close..."
