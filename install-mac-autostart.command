#!/bin/bash
# Install a per-user LaunchAgent so the proxy starts at login and restarts if it crashes.
# Uninstall with uninstall-mac-autostart.command
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="local.openrouter-cache-proxy"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/openrouter-cache-proxy.log"

case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*|"$HOME/Library/Mobile Documents"*)
    echo "当前文件夹位于 桌面/文稿/下载/iCloud 中：$DIR"
    echo "macOS 隐私保护会阻止后台服务读取这些位置的文件。"
    echo "请先把整个文件夹移动到个人目录，例如： mv \"$DIR\" ~/openrouter-cache-proxy"
    echo "然后在新位置重新双击本脚本。"
    read -r -p "按回车键退出..." _
    exit 1;;
esac

PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PY="$(command -v "$c")"; break
  fi
done
[ -z "$PY" ] && { echo "未找到 Python 3.8+"; read -r -p "按回车键退出..." _; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$PY")</string>
    <string>$(xml_escape "$DIR/openrouter_cache_proxy.py")</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml_escape "$DIR")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$(xml_escape "$LOG")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$LOG")</string>
</dict>
</plist>
PLISTEOF
plutil -lint "$PLIST" >/dev/null 2>&1 || true

launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
launchctl kickstart -k "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
sleep 2
echo "已安装开机自启：$PLIST"
echo "Python: $PY"
echo "日志：$LOG   （查看：tail -f \"$LOG\"）"
if curl -s -m 3 http://127.0.0.1:8787/health >/dev/null 2>&1; then
  echo "代理运行中：http://127.0.0.1:8787/health"
else
  echo "提示：没有在 8787 端口检测到代理（如果改过 PORT 请忽略），请查看日志。"
fi
read -r -p "按回车键关闭..." _
