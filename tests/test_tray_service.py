"""回归测试: Windows 托盘常驻服务 (--tray, 无黑框).

覆盖:
  1. app.py 有 --tray 参数且分支完整 (WebUI 后台服务 + 托盘主线程)
  2. 托盘退出能干净停止 WebUI (ui.stop)
  3. tray.py 菜单有切回本机 / 打开配置, 标题显示当前焦点端
  4. WebUI 有 open_browser 供托盘调用, 且 print 被保护(pythonw 无 stdout)
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

APP_SRC = (ROOT / "app.py").read_text(encoding="utf-8")
TRAY_SRC = (ROOT / "tray.py").read_text(encoding="utf-8")
WEB_SRC = (ROOT / "webui.py").read_text(encoding="utf-8")


class TrayServiceTests(unittest.TestCase):
    def test_tray_flag_exists(self):
        self.assertIn('parser.add_argument("--tray"', APP_SRC)

    def test_tray_branch_uses_webui_background_and_tray_mainloop(self):
        body = APP_SRC[APP_SRC.index("    if args.tray:"):APP_SRC.index("    if args.web:")]
        self.assertIn("ui.start_serving(", body, "WebUI 必须在后台启动服务")
        self.assertIn("tray.icon.run()", body, "主线程必须跑托盘消息循环")
        self.assertIn("ui.stop()", body, "托盘退出必须停掉 WebUI 服务")

    def test_tray_quit_stops_webui(self):
        body = APP_SRC[APP_SRC.index("    if args.tray:"):APP_SRC.index("    if args.web:")]
        self.assertIn("def _quit()", body)
        quit_body = body[body.index("def _quit()"):body.index("tray = Tray(")]
        self.assertIn("ui.stop()", quit_body)

    def test_tray_menu_has_switch_back_and_config(self):
        for label in ("切回本机", "切换到对端", "打开配置界面"):
            self.assertIn(label, TRAY_SRC)

    def test_tray_title_shows_owner(self):
        self.assertIn("控制中", TRAY_SRC)
        self.assertIn("self.app.owner", TRAY_SRC)

    def test_webui_open_browser_method(self):
        self.assertIn("def open_browser(self)", WEB_SRC)
        self.assertIn("webbrowser.open", WEB_SRC[WEB_SRC.index("def open_browser"):][:200])

    def test_stdout_print_is_guarded_for_pythonw(self):
        """pythonw.exe 没有 stdout, print 必须包 try, 否则启动即崩."""
        body = WEB_SRC[WEB_SRC.index("def start_serving"):WEB_SRC.index("def open_browser")]
        self.assertIn("try:", body)
        self.assertIn("except Exception:", body)
        # print 出现在 try 之后
        self.assertIn("print(", body[body.index("try:"):])


if __name__ == "__main__":
    unittest.main()
