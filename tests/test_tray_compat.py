"""回归测试: Windows 托盘启动链路的健壮性.

背景 (真实事故):
  绿色版内置 pystray 0.10, 它的 MenuItem 没有 enabled 参数. 旧代码
  用 enabled=False 构造只读菜单项, 主线程跑 Tray(...) 时抛 TypeError,
  进程随即退出 —— 配置页刚在后台起来就被一起带走, 用户看到的现象
  是"Windows 端网页无法打开".

覆盖:
  1. 0.10 签名 (无 enabled) 下 Tray 能构造成功
  2. 新版签名下 enabled 依然生效 (灰显)
  3. --tray 分支先起 WebUI 再初始化引擎/托盘, 托盘失败有降级
  4. 端口被占满时 WebUI 回退到系统分配端口, 不抛异常
  5. pythonw (stdout/stderr 为 None) 时日志落到 start.log
  6. 重复启动时能探测到已有实例
"""
from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

APP_SRC = (ROOT / "app.py").read_text(encoding="utf-8")


def _fake_pystray(supports_enabled: bool):
    """造一个 pystray 桩模块, 模拟 0.10 / 新版两种 MenuItem 签名."""
    mod = types.ModuleType("pystray")

    class MenuItem:
        if supports_enabled:
            def __init__(self, text, action, checked=None, default=False,
                         visible=True, enabled=True, radio=False):
                self.text = text
                self.action = action
                self.enabled = enabled
        else:
            def __init__(self, text, action, checked=None, default=False,
                         visible=True):
                self.text = text
                self.action = action

        def __call__(self, icon):
            return self.action(icon) if callable(self.action) else None

        def get_text(self, icon=None):
            """复刻 pystray 的 text property: 动态文本会用 self._text(self) 求值."""
            return self.text(icon) if callable(self.text) else self.text

    class Menu:
        SEPARATOR = MenuItem("- - -", None)

        def __init__(self, *items):
            self.items = list(items)

    class Icon:
        def __init__(self, name, icon=None, title=None, menu=None):
            self.name = name
            self.icon = icon
            self.title = title
            self.menu = menu

        def run(self):
            return None

        def stop(self):
            return None

    mod.MenuItem = MenuItem
    mod.Menu = Menu
    mod.Icon = Icon
    return mod


class DummyApp:
    owner = "mac"
    self_name = "mac"


def _close_redirect_stream() -> None:
    """测试收尾: 关掉 redirect_std_streams 打开的文件, 避免句柄泄漏."""
    try:
        import app
        stream = getattr(app, "_REDIRECT_STREAM", None)
        if stream is not None:
            stream.close()
            app._REDIRECT_STREAM = None
    except Exception:
        pass


class TrayCompatTests(unittest.TestCase):
    def _load_tray(self, supports_enabled: bool):
        sys.modules["pystray"] = _fake_pystray(supports_enabled)
        sys.modules.pop("tray", None)
        import importlib
        import tray
        return importlib.reload(tray)

    def test_old_pystray_without_enabled_does_not_crash(self):
        """0.10 的 MenuItem 没有 enabled: 这里必须退化成可点但无动作."""
        tray = self._load_tray(supports_enabled=False)
        instance = tray.Tray(DummyApp())          # 事故点, 此前必抛 TypeError
        self.assertIsNotNone(instance.icon)
        self.assertTrue(instance.icon.menu.items)

    def test_new_pystray_keeps_enabled_flag(self):
        """新版支持 enabled: 只读项仍应灰显."""
        tray = self._load_tray(supports_enabled=True)
        item = tray._menu_item(lambda: "焦点: mac", enabled=False)
        self.assertFalse(item.enabled)

    def test_menu_has_all_actions(self):
        tray = self._load_tray(supports_enabled=False)
        texts = [i.text for i in tray.Tray(DummyApp()).icon.menu.items
                 if isinstance(i.text, str)]
        for label in ("打开配置界面", "切换到对端", "切回本机", "退出"):
            self.assertIn(label, texts)

    def test_dynamic_menu_text_accepts_one_argument(self):
        """pystray 初始化菜单时用 item(self) 求值动态文本.

        原代码写成零参数 lambda, 会在 _mark_ready -> update_menu 时抛
        "takes 0 positional arguments but 1 was given", 托盘照样出不来.
        """
        tray = self._load_tray(supports_enabled=False)
        instance = tray.Tray(DummyApp())
        for item in instance.icon.menu.items:
            text = item.get_text(instance.icon)
            self.assertTrue(text is None or isinstance(text, str))

    def test_update_title_mentions_owner(self):
        tray = self._load_tray(supports_enabled=False)
        instance = tray.Tray(DummyApp())
        instance.update()
        self.assertIn("mac", instance.icon.title)


class TrayBranchOrderTests(unittest.TestCase):
    def setUp(self):
        self.body = APP_SRC[APP_SRC.index("    if args.tray:"):
                            APP_SRC.index("    if args.web:")]

    def test_http_service_starts_before_engine(self):
        """先起服务再装钩子: 引擎被拦截时网页仍应可打开."""
        self.assertLess(self.body.index("ui.start_serving("),
                        self.body.index("app.setup()"))

    def test_tray_failure_degrades_to_headless(self):
        self.assertIn("wait_stopped()", self.body)
        self.assertIn("notify_fatal(", self.body)

    def test_duplicate_launch_is_short_circuited(self):
        self.assertIn("probe_running_webui(", self.body)

    def test_web_quit_really_stops_tray_loop(self):
        """回归: 网页「退出程序」必须让主线程退出, 否则进程占着文件夹."""
        self.assertIn("ui.on_quit = _quit", self.body)
        self.assertIn("tray.icon.stop()", self.body)
        self.assertIn("ui._stop.set()", self.body)

    def test_tray_failure_popup_does_not_block(self):
        """托盘降级弹窗不能把主线程卡住."""
        self.assertIn("blocking=False", self.body)
        self.assertIn("def notify_fatal(title: str, detail: str = \"\", *, blocking: bool = True)",
                      APP_SRC)


class ForceQuitScriptTests(unittest.TestCase):
    """残留进程占住文件时, 用户要有一键清理入口."""

    def test_script_is_ascii_crlf_and_kills_only_our_processes(self):
        path = ROOT / "build" / "强制退出.bat"
        raw = path.read_bytes()
        self.assertTrue(all(b < 128 for b in raw), " bat 必须纯 ASCII")
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), " 必须是 CRLF")
        text = raw.decode("ascii")
        self.assertIn("Stop-Process", text)
        self.assertIn(r"app[\\/]app\.py", text)   # 只匹配 app\app.py
        self.assertIn("--tray", text)

    def test_script_is_shipped_in_all_packages(self):
        build_src = (ROOT / "build" / "build_green.py").read_text(encoding="utf-8")
        self.assertIn('"强制退出.bat"', build_src)
        self.assertIn('"强制退出.bat": "force_quit.bat"', build_src)
        setup = (ROOT / "build" / "setup.bat").read_text(encoding="utf-8")
        self.assertIn("force_quit.bat", setup)


class _OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"engine": "运行中"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ProbeTests(unittest.TestCase):
    def test_probe_finds_running_instance(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            import app
            self.assertEqual(app.probe_running_webui(port, span=1), port)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_probe_ignores_other_services(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
        port = srv.server_address[1]
        srv.server_close()                  # 关掉后该端口没人监听
        import app
        self.assertIsNone(app.probe_running_webui(port, span=1))


class WebUIPortFallbackTests(unittest.TestCase):
    def test_all_ports_busy_falls_back_to_ephemeral(self):
        """47801-47812 全被占用时仍要起得来, 只是换个端口."""
        blockers = []
        base = 47930
        for i in range(12):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", base + i))
                s.listen(1)
                blockers.append(s)
            except OSError:
                s.close()
        self.assertEqual(len(blockers), 12, "测试端口被占用, 换一组再跑")

        class FakeApp:
            def shutdown(self):
                pass

        try:
            import webui
            ui = webui.WebUI(FakeApp(), port=base)
            threading.Thread(target=ui.server.serve_forever, daemon=True).start()
            try:
                self.assertTrue(ui.port > 0)
                self.assertNotIn(ui.port, range(base, base + 12))
            finally:
                ui.stop()
        finally:
            for s in blockers:
                s.close()


class SilentLogTests(unittest.TestCase):
    def test_stdout_none_redirects_to_start_log(self):
        """pythonw 下 sys.stdout 为 None: 必须重定向, 否则异常全丢."""
        tmp = Path(tempfile.mkdtemp())
        (tmp / "app").mkdir()
        entry = tmp / "app" / "app.py"
        entry.write_text("# stub", encoding="utf-8")

        old_argv, old_out, old_err, old_hook = (
            sys.argv, sys.stdout, sys.stderr, sys.excepthook)
        try:
            sys.argv = [str(entry)]
            import app
            app._REDIRECTED.clear()
            self.assertEqual(app.launcher_log_path().resolve(),
                             (tmp / "start.log").resolve())
            sys.stdout = None
            app.redirect_std_streams()
            self.assertIsNotNone(sys.stdout)
            sys.stdout.write("hello-from-pythonw\n")
            sys.stdout.flush()
            self.assertIn("hello-from-pythonw",
                          (tmp / "start.log").read_text(encoding="utf-8"))
        finally:
            sys.argv, sys.stdout, sys.stderr, sys.excepthook = (
                old_argv, old_out, old_err, old_hook)
            _close_redirect_stream()

    def test_force_tees_console_output_into_start_log(self):
        """有控制台时 force=True 也要落盘: 用户回传 start.log 就够定位."""
        tmp = Path(tempfile.mkdtemp())
        (tmp / "app").mkdir()
        entry = tmp / "app" / "app.py"
        entry.write_text("# stub", encoding="utf-8")

        old_argv, old_out, old_err = sys.argv, sys.stdout, sys.stderr
        try:
            import io
            sys.argv = [str(entry)]
            import app
            app._REDIRECTED.clear()
            buf = io.StringIO()
            sys.stdout = buf
            sys.stderr = buf
            app.redirect_std_streams(force=True)
            sys.stdout.write("tee-line\n")
            sys.stdout.flush()
            self.assertIn("tee-line", buf.getvalue())              # 控制台仍有
            self.assertIn("tee-line",
                          (tmp / "start.log").read_text(encoding="utf-8"))
        finally:
            sys.argv, sys.stdout, sys.stderr = old_argv, old_out, old_err
            _close_redirect_stream()


if __name__ == "__main__":
    unittest.main()
