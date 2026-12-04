#!/bin/bash
# 装成开机自启（LaunchAgent）。卸载：./bin/uninstall-agent.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$PWD"
PLIST="$HOME/Library/LaunchAgents/com.viralwatch.agent.plist"

# 端口被占的话，装完也是个哑的，先拦一下
if curl -s -m 2 "http://127.0.0.1:8787/api/health" >/dev/null 2>&1; then
  echo "⚠️  8787 上已经有个实例在跑（可能是手动 ./bin/viralwatch run）。"
  echo "    先把它停掉再装，不然两个抢端口。"
  exit 1
fi
mkdir -p "$DIR/logs" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.viralwatch.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>${DIR}/viralwatch.py</string>
    <string>run</string>
  </array>
  <key>WorkingDirectory</key><string>${DIR}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>${DIR}/logs/agent.out.log</string>
  <key>StandardErrorPath</key><string>${DIR}/logs/agent.err.log</string>
  <key>EnvironmentVariables</key>
  <dict><key>PYTHONUNBUFFERED</key><string>1</string></dict>
</dict>
</plist>
EOF
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

for _ in $(seq 1 15); do
  if curl -s -m 1 "http://127.0.0.1:8787/api/health" >/dev/null 2>&1; then
    echo "✅ 已装好并在跑：$PLIST"
    echo "   面板 http://127.0.0.1:8787"
    echo "   日志 tail -f $DIR/logs/agent.out.log"
    exit 0
  fi
  sleep 1
done

echo "❌ 装上了但没起来。看错误："
tail -5 "$DIR/logs/agent.err.log" 2>/dev/null || echo "   （没有 err 日志）"
echo "   卸载重来：./bin/uninstall-agent.sh"
exit 1
