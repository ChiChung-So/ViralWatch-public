#!/bin/bash
# 手动预热/调试某个号的 Chrome
#   ./bin/start-browser.sh douyin-01            # 无头（不出窗口）
#   ./bin/start-browser.sh douyin-01 --windowed # 出窗口（要登录时用）
set -euo pipefail
cd "$(dirname "$0")/.."
PROFILE="${1:-douyin-01}"
MODE="${2:-}"
WINDOWED="0"
[[ "$MODE" == "--windowed" ]] && WINDOWED="1"
shift || true
/usr/bin/python3 - "$PROFILE" "$WINDOWED" <<'PY'
import sys
sys.path.insert(0, ".")
from monitor import config
from monitor.browser import BrowserPool

profile, windowed = sys.argv[1], sys.argv[2] == "1"
cfg = config.load()
pool = BrowserPool(cfg)
browser = pool.acquire(profile, headless=not windowed)
print(f"✅ Chrome 就绪：profile={profile} 端口={browser.port} 无头={not windowed}")
print(f"   日志：{cfg['browser']['profile_root']}/{profile}.chrome.log")
PY
