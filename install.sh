#!/usr/bin/env bash
# Install Hotaru: the state reporter, the SwiftBar plugin, and the CLI hooks.
# Safe to re-run; hook entries are merged rather than appended blindly.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOTARU_DIR="$HOME/.hotaru"
BUNDLE_ID="com.ameba.SwiftBar"

say() { printf '\033[38;5;108m%s\033[0m\n' "$*"; }
warn() { printf '\033[38;5;179m%s\033[0m\n' "$*"; }
die() { printf '\033[38;5;167m%s\033[0m\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Darwin" ]] || die "Hotaru is macOS only (it draws in the menu bar)."
command -v python3 >/dev/null || die "python3 is required but not on PATH."

# ── SwiftBar ──────────────────────────────────────────────────────────────
if [[ ! -d /Applications/SwiftBar.app ]]; then
  if command -v brew >/dev/null; then
    say "Installing SwiftBar..."
    brew install --cask swiftbar
  else
    die "SwiftBar not found. Install it from https://swiftbar.app then re-run."
  fi
fi

# Respect an existing plugin folder; only pick a default if none is configured.
PLUGIN_DIR="$(defaults read "$BUNDLE_ID" PluginDirectory 2>/dev/null || true)"
if [[ -z "$PLUGIN_DIR" ]]; then
  PLUGIN_DIR="$HOME/.swiftbar"
  defaults write "$BUNDLE_ID" PluginDirectory "$PLUGIN_DIR"
  say "Set SwiftBar plugin folder to $PLUGIN_DIR"
fi
mkdir -p "$PLUGIN_DIR"

# ── Files ─────────────────────────────────────────────────────────────────
say "Installing files..."
mkdir -p "$HOTARU_DIR/sessions"
install -m 755 "$REPO/src/report.py" "$HOTARU_DIR/report.py"
install -m 755 "$REPO/src/wire_hooks.py" "$HOTARU_DIR/wire_hooks.py"
install -m 755 "$REPO/src/hotaru.5s.py" "$PLUGIN_DIR/hotaru.5s.py"
echo "  $HOTARU_DIR/report.py"
echo "  $PLUGIN_DIR/hotaru.5s.py"

# ── Hooks ─────────────────────────────────────────────────────────────────
say "Wiring agent hooks..."
python3 "$HOTARU_DIR/wire_hooks.py"

# ── Launch ────────────────────────────────────────────────────────────────
say "Starting SwiftBar..."
if pgrep -q SwiftBar; then
  osascript -e 'quit app "SwiftBar"' >/dev/null 2>&1 || true
  sleep 2
fi
open -a /Applications/SwiftBar.app
sleep 3
pgrep -q SwiftBar || warn "SwiftBar did not start; launch it manually once."

cat <<'EOF'

Hotaru is installed. Look for a hollow grey dot in your menu bar.

  One thing to know: both CLIs read their hook config only at startup, so
  sessions you already have open will not appear. Start a new cursor-agent
  or claude session and the dot will come alive.

    grey   no sessions running
    yellow an agent needs you (Claude Code only)
    red    an agent is thinking
    green  every session is free and waiting on you

EOF
