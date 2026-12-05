#!/bin/bash
LABEL="local.openrouter-cache-proxy"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
rm -f "$PLIST"
echo "已停止并移除开机自启（$PLIST）。"
read -r -p "按回车键关闭..." _
