#!/bin/sh
# 双击运行：取消登录自启，并停止当前后台服务。
set -eu
PLIST="$HOME/Library/LaunchAgents/com.lanswitch.agent.plist"

if [ -f "$PLIST" ]; then
  launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "已卸载后台服务（登录时不再自动启动）。"
  echo "程序本身仍可手动双击 .app 运行；配置文件与日志都保留。"
else
  echo "未安装过后台服务（找不到 $PLIST）。"
fi
echo
echo "按回车键关闭…"; read -r _
