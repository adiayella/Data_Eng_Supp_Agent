#!/bin/bash
# Installs (or reinstalls) the always-on Glowleaf inbox monitor as a macOS LaunchAgent.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
DEST="$HOME/Library/LaunchAgents/com.glowleaf.monitor.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s#__REPO__#$REPO#g" -e "s#__HOME__#$HOME#g" "$REPO/glowleaf/deploy/com.glowleaf.monitor.plist" > "$DEST"
launchctl bootout "gui/$(id -u)/com.glowleaf.monitor" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "Glowleaf monitor running. Log: $HOME/Library/Logs/glowleaf-monitor.log"
