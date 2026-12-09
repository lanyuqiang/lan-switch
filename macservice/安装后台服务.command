#!/bin/sh
# 双击运行：把 Mac 端注册成「登录时自动启动」的后台服务。
# 只写 ~/Library/LaunchAgents 一份 plist，不改动系统目录。
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/局域网双机协同.app"
EXEC="$APP/Contents/MacOS/局域网双机协同"
PLIST_SRC="$HERE/com.lanswitch.agent.plist"
PLIST_DST="$HOME/Library/LaunchAgents/com.lanswitch.agent.plist"
LOG="$HOME/Library/Application Support/lan-switch/launchd.log"

if [ ! -x "$EXEC" ]; then
  echo "找不到可执行程序：$EXEC"
  echo "请确认 .app 与本脚本在同一文件夹，并且 zip 是「全部解压」出来的。"
  echo "若提示无执行权限，可在终端运行： chmod +x \"$EXEC\""
  echo
  echo "按回车键关闭…"; read -r _; exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Application Support/lan-switch"
sed -e "s|@APP_EXEC@|$EXEC|g" -e "s|@LOG_PATH@|$LOG|g" "$PLIST_SRC" > "$PLIST_DST"
plutil -lint "$PLIST_DST" >/dev/null

launchctl unload "$PLIST_DST" 2>/dev/null || true
launchctl load "$PLIST_DST"

echo "=========================================="
echo "  已安装后台服务，并立即启动了一次。"
echo "  以后每次登录 Mac 都会自动在后台运行，"
echo "  顶部菜单栏会出现「● 本机 / ○ 对端 / … 连接中」状态图标。"
echo "  点菜单栏 →「打开配置界面」可随时改配置；"
echo "  关闭浏览器标签页不会影响后台运行。"
echo "  不想开机自启了，双击「卸载后台服务.command」。"
echo "  服务日志：$LOG"
echo "=========================================="
echo
echo "按回车键关闭…"; read -r _
