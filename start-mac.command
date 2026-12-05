#!/bin/bash
# OpenRouter Cache Proxy - macOS launcher (double-click in Finder, or run in Terminal).
# Settings: edit config.env in this folder.
cd "$(dirname "$0")" || exit 1

PY=""
for c in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
    PY="$(command -v "$c")"; break
  fi
done
if [ -z "$PY" ]; then
  echo "未找到 Python 3.8+。请安装：https://www.python.org/downloads/macos/  或  brew install python"
  echo "（也可以在终端运行 xcode-select --install 安装苹果自带的 python3）"
  read -r -p "按回车键退出..." _
  exit 1
fi

echo "Using $PY ($("$PY" --version 2>&1))"
"$PY" openrouter_cache_proxy.py "$@"
code=$?
if [ $code -ne 0 ]; then
  echo
  echo "代理已退出 (exit code $code)。请查看上面的错误信息。"
  read -r -p "按回车键关闭窗口..." _
fi
exit $code
