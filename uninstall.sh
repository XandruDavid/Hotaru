#!/usr/bin/env bash
# Remove Hotaru's hooks, plugin and state. Leaves SwiftBar itself installed.
set -euo pipefail

HOTARU_DIR="$HOME/.hotaru"
BUNDLE_ID="com.ameba.SwiftBar"

say() { printf '\033[38;5;108m%s\033[0m\n' "$*"; }

if [[ -f "$HOTARU_DIR/wire_hooks.py" ]]; then
  say "Removing hook entries..."
  python3 "$HOTARU_DIR/wire_hooks.py" --remove
fi

PLUGIN_DIR="$(defaults read "$BUNDLE_ID" PluginDirectory 2>/dev/null || echo "$HOME/.swiftbar")"
rm -f "$PLUGIN_DIR/hotaru.5s.py"
rm -rf "$HOTARU_DIR"
say "Removed the plugin and $HOTARU_DIR"

if pgrep -q SwiftBar; then
  osascript -e 'quit app "SwiftBar"' >/dev/null 2>&1 || true
  sleep 1
  open -a /Applications/SwiftBar.app
fi

say "Done. Config backups were left in place next to each config file."
