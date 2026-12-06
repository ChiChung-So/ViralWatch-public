#!/bin/bash
set -euo pipefail
PLIST="$HOME/Library/LaunchAgents/com.viralwatch.agent.plist"
launchctl unload "$PLIST" 2>/dev/null || true
rm -f "$PLIST"
echo "✅ 已卸载开机自启（数据目录和配置没动）"
