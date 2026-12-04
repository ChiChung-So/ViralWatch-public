#!/bin/bash
# 把工作区里的代码同步到实际运行的 ~/viralwatch，然后重启服务
# 保留那边的 config.json（飞书 webhook 在里面）、data/、logs/、.chrome-profiles/、vendor/
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
DST="${1:-$HOME/viralwatch}"

if [ ! -d "$DST" ]; then
  echo "❌ 目标不存在：$DST（先跑一次 ./bin/install-agent.sh 那套部署流程）"
  exit 1
fi

echo "同步 $SRC → $DST"
rsync -a \
  --exclude 'config.json' \
  --exclude 'config.demo.json' \
  --exclude 'data/' \
  --exclude 'logs/' \
  --exclude '.chrome-profiles/' \
  --exclude 'vendor/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  "$SRC"/ "$DST"/

/usr/bin/python3 - "$DST/config.json" <<'PY'
import json
import sys

path = sys.argv[1]
cfg = json.load(open(path, encoding="utf-8"))
cfg.setdefault("report", {"enabled": True, "times": ["09:05", "13:35"],
                          "window_hours": 12, "grace_minutes": 120})
cfg.setdefault("texts", {"enabled": True, "max_age_hours": 72, "refresh_hours": 6,
                         "max_posts_per_cycle": 2, "max_comments": 100, "max_danmaku": 1500})
with open(path, "w", encoding="utf-8") as fh:
    json.dump(cfg, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
print("定时报告：", "、".join(cfg["report"]["times"]),
      "| 评论热词:", "开" if cfg["texts"]["enabled"] else "关", "| 飞书:",
      "已绑定" if cfg["notify"]["feishu"]["webhook"] else "未绑定")
PY

launchctl kickstart -k "gui/$(id -u)/com.viralwatch.agent" 2>/dev/null \
  || launchctl load "$HOME/Library/LaunchAgents/com.viralwatch.agent.plist"

for _ in $(seq 1 15); do
  if curl -s -m 1 "http://127.0.0.1:8787/api/health" >/dev/null 2>&1; then
    echo "✅ 已同步并重启，面板 http://127.0.0.1:8787"
    exit 0
  fi
  sleep 1
done
echo "⚠️ 服务没起来，看日志：tail -20 $DST/logs/agent.err.log"
exit 1
