"""回归测试: 启动时按显示器实际输入源同步焦点 + 菜单栏平台图标.

用户实测: Mac 服务刚启动时菜单栏总显示"mac 控制中", 即使屏幕实际停在
Windows. 现在 Mac 连上后发只读查询, Windows 端 dxva2 读 VCP 0x60,
两端按实际输入源对齐焦点. 读不到/值不匹配一律保持本机, 不吞键鼠.
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import App                       # noqa: E402
from protocol import MsgType               # noqa: E402


class FakeNet:
    def __init__(self, connected: bool = True) -> None:
        self._c = connected
        self.sent: list[dict] = []

    def is_connected(self) -> bool:
        return self._c

    def send(self, msg: dict) -> bool:
        self.sent.append(msg)
        return True

    def stop(self) -> None:
        self._c = False


class FakeBackend:
    def __init__(self, value, detail: str = "") -> None:
        self.value = value
        self.detail = detail
        self.swallow = False
        self.read_calls: list[str] = []

    def set_swallow(self, enabled: bool) -> None:
        self.swallow = enabled

    def read_input_source(self, key: str = "") -> tuple[int | None, str]:
        self.read_calls.append(key)
        return self.value, self.detail

    def get_clipboard_text(self):
        return None

    def get_clipboard_files(self):
        return []

    def stop(self) -> None:
        pass


def make_app(*, role="client", value=None, detail="", probe=True):
    tmp = Path(tempfile.mkdtemp())
    cfg = {
        "role": role, "name": "mac" if role == "client" else "windows",
        "peer_name": "windows" if role == "client" else "mac",
        "token": "x" * 16, "hotkey": "F12",
        "network": {"peer_ip": "1.2.3.4", "port": 47800},
        "inbox_dir": str(tmp / "inbox"), "clipboard_sync": False,
        "display": {
            "mode": "builtin", "proxy_switch": probe,
            "value_peer": 17, "value_local": 15,
            "monitor": "DISPLAY1#0",
        },
    }
    app = App(cfg, config_path=tmp / "cfg.json")
    app.backend = FakeBackend(value, detail)
    app.net = FakeNet()
    app.running = True
    return app


def wait_reply(app, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        replies = [m for m in app.net.sent if m.get("t") == MsgType.FOCUS_REPLY]
        if replies:
            return replies[-1]
        time.sleep(0.005)
    raise AssertionError("focus reply 未在超时内发出")


class FocusProbeTests(unittest.TestCase):
    def test_client_sends_read_only_query_on_connect(self):
        app = make_app()
        app.on_connected()
        queries = [m for m in app.net.sent if m.get("t") == MsgType.FOCUS_QUERY]
        self.assertEqual(len(queries), 1)
        self.assertTrue(queries[0]["rid"])
        self.assertIsNotNone(app._focus_probe, "必须有 rid 才能拒绝迟到回执")

    def test_span_mode_does_not_query_ddc(self):
        app = make_app()
        app.span_mode = True
        app.on_connected()
        self.assertFalse([m for m in app.net.sent
                          if m.get("t") == MsgType.FOCUS_QUERY])

    def test_server_maps_windows_value_to_windows_focus(self):
        app = make_app(role="server", value=15)
        app.on_message({"t": MsgType.FOCUS_QUERY, "rid": "r1"})
        reply = wait_reply(app)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["focus"], "windows")
        self.assertEqual(app.backend.read_calls, ["DISPLAY1#0"])

    def test_server_maps_mac_value_to_mac_focus_and_captures(self):
        app = make_app(role="server", value=17)
        app.on_message({"t": MsgType.FOCUS_QUERY, "rid": "r1"})
        reply = wait_reply(app)
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["focus"], "mac")
        self.assertEqual(app.owner, "mac", "屏幕在 Mac 时 Windows 端焦点必须同步")
        self.assertTrue(app.backend.swallow, "屏幕在 Mac 时 Windows 应转发键鼠")

    def test_server_read_failure_keeps_focus_local(self):
        app = make_app(role="server", value=None, detail="DDC/CI 未开启")
        app.on_message({"t": MsgType.FOCUS_QUERY, "rid": "r1"})
        reply = wait_reply(app)
        self.assertFalse(reply["ok"])
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app.backend.swallow)

    def test_server_unmatched_value_keeps_focus_local(self):
        app = make_app(role="server", value=99)
        app.on_message({"t": MsgType.FOCUS_QUERY, "rid": "r1"})
        reply = wait_reply(app)
        self.assertFalse(reply["ok"])
        self.assertEqual(app.owner, "windows")

    def test_client_applies_windows_focus_from_reply(self):
        app = make_app()
        app.on_connected()
        rid = app._focus_probe["rid"]
        app.on_message({"t": MsgType.FOCUS_REPLY, "rid": rid,
                        "ok": True, "focus": "windows", "value": 15})
        self.assertEqual(app.owner, "windows")
        self.assertTrue(app._input_capture)
        self.assertTrue(app.backend.swallow)

    def test_client_ignores_stale_or_failed_reply(self):
        app = make_app()
        app.on_connected()
        rid = app._focus_probe["rid"]
        app.on_message({"t": MsgType.FOCUS_REPLY, "rid": "wrong",
                        "ok": True, "focus": "windows"})
        self.assertEqual(app.owner, "mac")
        app.on_message({"t": MsgType.FOCUS_REPLY, "rid": rid,
                        "ok": False, "focus": "windows"})
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app.backend.swallow)

    def test_disconnect_invalidates_pending_probe(self):
        app = make_app()
        app.on_connected()
        rid = app._focus_probe["rid"]
        app.on_disconnected()
        app.on_message({"t": MsgType.FOCUS_REPLY, "rid": rid,
                        "ok": True, "focus": "windows"})
        self.assertEqual(app.owner, "mac", "断线后的迟到回执不能改状态")


class MenuIconTests(unittest.TestCase):
    def test_status_images_are_platform_icons(self):
        try:
            from PIL import Image  # noqa: F401
        except ImportError:
            self.skipTest("未安装 Pillow")
        from macmenu import _status_image

        apple = _status_image("self")
        windows = _status_image("peer")
        self.assertEqual(apple.size, (22, 22))
        self.assertEqual(windows.size, (22, 22))
        self.assertNotEqual(apple.tobytes(), windows.tobytes(),
                            "本机/对端必须是不同图标")

    def test_menu_bar_has_no_native_title(self):
        src = (ROOT / "macmenu.py").read_text(encoding="utf-8")
        self.assertNotIn('setTitle_(title)', src,
                         "菜单栏只显示图标, 不能再写状态文字")
        self.assertIn('setTitle_("")', src, "升级后要清掉旧文字")
        self.assertIn("setTemplate_(True)", src, "图标需适配深浅色菜单栏")


class DdcReadOnlyApiTests(unittest.TestCase):
    def test_get_input_source_exists_and_never_writes(self):
        src = (ROOT / "ddcwin.py").read_text(encoding="utf-8")
        self.assertIn("def get_input_source(", src)
        body = src[src.index("def get_input_source("):src.index("def probe(")]
        self.assertNotIn("SetVCPFeature", body)
        self.assertIn("GetVCPFeatureAndVCPFeatureReply", src)
        self.assertIn("read_input_source", (ROOT / "platforms/windows.py").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
