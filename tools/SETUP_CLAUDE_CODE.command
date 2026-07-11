#!/usr/bin/env bash
exec 2>&1

PROJECT="$HOME/Downloads/Flashflood Spread (CNN)"

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   CLAUDE CODE SETUP                                          ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ── Set up user-local npm prefix (avoids sudo/permission issues) ──
NPM_PREFIX="$HOME/.npm-global"
mkdir -p "$NPM_PREFIX"
npm config set prefix "$NPM_PREFIX"
echo "✓ npm prefix set to $NPM_PREFIX"

# Add to PATH for this session and persist to ~/.zshrc
export PATH="$NPM_PREFIX/bin:$PATH"
if ! grep -q "npm-global" "$HOME/.zshrc" 2>/dev/null; then
    echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> "$HOME/.zshrc"
    echo "✓ Added npm-global to ~/.zshrc"
fi

# ── Install Claude Code ───────────────────────────────────────────
echo ""
echo "Installing Claude Code..."
npm install -g @anthropic-ai/claude-code
echo ""

# ── Verify install ────────────────────────────────────────────────
CLAUDE_BIN="$NPM_PREFIX/bin/claude"
if [ -f "$CLAUDE_BIN" ]; then
    echo "✓ Claude Code installed at $CLAUDE_BIN"
else
    echo "✗ Install failed — try running manually:"
    echo "  npm install -g @anthropic-ai/claude-code"
    read -rp "Press Enter to close..."
    exit 1
fi

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║   ✓ CLAUDE CODE READY                                        ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║                                                              ║"
echo "║   To start working:                                          ║"
echo "║   1. In VS Code → open Terminal (View > Terminal)            ║"
echo "║   2. Type:  claude                                           ║"
echo "║   3. Log in with mr.aadi.soni@gmail.com in the browser       ║"
echo "║                                                              ║"
echo "║   Claude Code will read CLAUDE.md automatically and          ║"
echo "║   understand the entire project from the start.              ║"
echo "║                                                              ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ── Open VS Code at project (ensure it's focused on right folder) ─
code "$PROJECT"

read -rp "Press Enter to close..."
