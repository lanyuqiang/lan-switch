"""Mac 后台常驻模式的回归测试（不依赖 AppKit / pystray 即可运行）。"""
from __future__ import annotations

import plistlib
import re
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from macmenu import DOT_COLORS, STATUS_TITLES, status_key, status_title  # noqa: E402


class _StubApp:
    """只实现 status_key 需要的最小接口。"""

    def __init__(self, engine="运行中", connection="已连接", owner="mac",
                 running=True, setup_error=None):
        self._s = {"engine": engine, "connection": connection, "owner": owner,
                   "role": "client（主动连接）"}
        self.running = running
        self.self_name = "mac"
        self.setup_error = setup_error

    def status(self):
        return dict(self._s)


class TestStatusKey(unittest.TestCase):
    def test_self(self):
        self.assertEqual(status_key(_StubApp()), "self")
        self.assertEqual(status_title(_StubApp()), "● 本机")

    def test_peer(self):
        self.assertEqual(status_key(_StubApp(owner="windows")), "peer")
        self.assertEqual(status_title(_StubApp(owner="windows")), "○ 对端")

    def test_wait(self):
        self.assertEqual(status_key(_StubApp(connection="未连接，正在重试")), "wait")
        self.assertEqual(status_key(_StubApp(connection="监听中，等待对端连接")), "wait")

    def test_off(self):
        self.assertEqual(status_key(_StubApp(engine="未启动", running=False)), "off")
        self.assertEqual(status_key(_StubApp(running=False)), "off")

    def test_err(self):
        self.assertEqual(status_key(_StubApp(setup_error=RuntimeError("x"))), "err")

    def test_broken_status(self):
        class Broken:
            running = True
            self_name = "mac"
            setup_error = None

            def status(self):
                raise ValueError("boom")

        self.assertEqual(status_key(Broken()), "err")

    def test_palette_complete(self):
        self.assertEqual(set(DOT_COLORS), set(STATUS_TITLES))
        for key in STATUS_TITLES:
            self.assertEqual(len(DOT_COLORS[key]), 4)


class TestDotImage(unittest.TestCase):
    def test_dot_image(self):
        try:
            from PIL import Image  # noqa: F401
        except ImportError:
            self.skipTest("未安装 Pillow")
        from macmenu import _dot_image
        for key in STATUS_TITLES:
            img = _dot_image(key)
            self.assertEqual(img.size, (18, 18))
            self.assertEqual(img.mode, "RGBA")


class TestWebUIQuitCallback(unittest.TestCase):
    def test_quit_invokes_callback(self):
        from webui import WebUI
        ui = object.__new__(WebUI)  # 不起 HTTP 服务
        ui._stop = threading.Event()
        called: list[int] = []
        ui.on_quit = lambda: called.append(1)
        ui.quit()
        self.assertTrue(ui._stop.is_set())
        self.assertEqual(called, [1])

    def test_serving_split_exists(self):
        from webui import WebUI
        self.assertTrue(callable(WebUI.start_serving))
        self.assertTrue(callable(WebUI.stop))
        self.assertTrue(callable(WebUI.run))


class TestDaemonWiring(unittest.TestCase):
    def test_mac_defaults_to_daemon(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('sys.platform == "darwin" and not (args.gui or args.web)', src)
        self.assertIn("args.daemon = True", src)
        self.assertIn("tray_enabled=False", src)

    def test_gui_does_not_block_mainloop(self):
        src = (ROOT / "gui.py").read_text(encoding="utf-8")
        self.assertIn("self.app.start(background=True)", src)
        # 任何无参 start() 都会让 CFRunLoopRun 占住主线程、tkinter 卡死
        self.assertIsNone(
            re.search(r"self\.app\.start\(\s*\)", src),
            "gui.py 里仍有阻塞式 start() 调用",
        )

    def test_spec_hides_dock(self):
        src = (ROOT / "局域网双机协同-后台服务.spec").read_text(encoding="utf-8")
        self.assertIn("'LSUIElement': True", src)
        self.assertIn("'webui'", src)
        self.assertIn("'macmenu'", src)


class TestLaunchAgentPlist(unittest.TestCase):
    def test_plist_structure(self):
        path = ROOT / "macservice" / "com.lanswitch.agent.plist"
        if not path.exists():
            self.skipTest("plist 模板尚未生成")
        data = plistlib.loads(path.read_bytes())
        self.assertEqual(data["Label"], "com.lanswitch.agent")
        self.assertTrue(data["RunAtLoad"])
        self.assertEqual(data["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
        args = data["ProgramArguments"]
        self.assertIn("--daemon", args)
        self.assertIn("--no-browser", args)
        self.assertIn("@APP_EXEC@", args[0])

    def test_install_script_replaces_placeholders(self):
        script = (ROOT / "macservice" / "安装后台服务.command").read_text(encoding="utf-8")
        self.assertIn("@APP_EXEC@", script)
        self.assertIn("@LOG_PATH@", script)
        self.assertIn("launchctl load", script)
        self.assertIn("plutil -lint", script)


if __name__ == "__main__":
    unittest.main()
