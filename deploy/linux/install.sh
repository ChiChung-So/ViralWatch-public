#!/bin/bash
# Debian / Ubuntu 一键部署脚本
# 用法：sudo bash deploy/linux/install.sh <用户名>
set -euo pipefail

USER_NAME="${1:-$(logname 2>/dev/null || echo $SUDO_USER)}"
if [ -z "$USER_NAME" ] || [ "$USER_NAME" = "root" ]; then
  echo "用法: sudo bash install.sh <普通用户名>"; exit 1
fi

INSTALL_DIR="/opt/viralwatch"
SRC="$(cd "$(dirname "$0")/../.." && pwd)"

echo "==> 1/6 安装依赖（chromium + python3）"
apt-get update -qq
apt-get install -y -qq chromium python3 curl >/dev/null

echo "==> 2/6 部署代码到 $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
cp -a "$SRC"/. "$INSTALL_DIR"/
chown -R "$USER_NAME":"$USER_NAME" "$INSTALL_DIR"

echo "==> 3/6 生成配置（从模板）"
if [ ! -f "$INSTALL_DIR/config.json" ]; then
  cp "$INSTALL_DIR/config.example.json" "$INSTALL_DIR/config.json"
  echo "    [!] 请编辑 $INSTALL_DIR/config.json 填入："
  echo "        - browser.chrome = /usr/bin/chromium"
  echo "        - notify.feishu.webhook = 你的飞书机器人地址"
  echo "        - notify.feishu.dry_run = false"
fi

echo "==> 4/6 安装 systemd 服务"
sed "s#%i#$USER_NAME#g" "$SRC/deploy/linux/viralwatch.service" \
  > /etc/systemd/system/viralwatch@"$USER_NAME".service
systemctl daemon-reload

echo "==> 5/6 关闭合盖休眠（服务器必需）"
mkdir -p /etc/systemd/sleep.conf.d
cat > /etc/systemd/sleep.conf.d/99-no-suspend.conf <<'EOF'
[Sleep]
AllowSuspend=no
AllowHibernation=no
AllowHybridSleep=no
AllowSuspendThenHibernate=no
EOF
loginctl enable-linger "$USER_NAME"

echo "==> 6/6 启动服务"
systemctl enable --now "viralwatch@$USER_NAME.service"

echo ""
echo "✅ 完成。常用命令："
echo "   systemctl status viralwatch@$USER_NAME"
echo "   journalctl -u viralwatch@$USER_NAME -f"
echo "   面板 http://127.0.0.1:8946"
echo ""
echo "⚠️  下一步：登录各平台账号（会开窗口扫码）"
echo "   cd $INSTALL_DIR && ./bin/viralwatch login"
