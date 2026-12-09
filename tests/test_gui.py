"""GUI 冒烟测试: 真实创建窗口, 验证表单读写与保存."""

import json
import queue
import tempfile
import unittest
from pathlib import Path

from gui import Gui


def _tk_available() -> bool:
    """打包用的 .venv 可能不含 Tcl/Tk; 没有就跳过真实窗口测试.

    系统 Python 里仍然会真实创建窗口并验证表单, 不会掩盖 GUI 回归.
    """
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        root.destroy()
        return True
    except Exception:
        return False


_TK_OK = _tk_available()


class FakeApp:
    def __init__(self, cfg, path):
        self.config = cfg
        self.config_path = str(path)
        self.events = queue.Queue()
        self.running = False
        self.setup_error = None
        self.tray = None
        self.hotkey_capture = False
        self.gui = None

    def status(self):
        return {"engine": "未启动", "connection": "未启动", "owner": "mac", "role": "client"}

    def is_config_ready(self, cfg):
        return bool(cfg.get("token")) and bool(cfg.get("network", {}).get("peer_ip"))

    def shutdown(self):
        self.running = False

    def restart(self, cfg):
        self.config = cfg

    def start(self):
        self.running = True


@unittest.skipUnless(_TK_OK, "当前 Python 缺少可用的 Tcl/Tk，跳过真实窗口测试")
class TestGui(unittest.TestCase):
    def test_form_roundtrip(self):
        cfg = {
            "role": "client", "name": "mac", "peer_name": "windows",
            "token": "test-token", "hotkey": "ctrl+alt+f12",
            "network": {"peer_ip": "10.0.0.2", "port": 47800},
            "inbox_dir": "", "clipboard_sync": True,
            "display": {"command_to_peer": "echo switch"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            app = FakeApp(cfg, path)
            gui = Gui(app)
            try:
                gui.root.update()
                self.assertEqual(gui.vars["network.peer_ip"].get(), "10.0.0.2")
                self.assertEqual(gui.vars["token"].get(), "test-token")

                gui.vars["network.port"].set("47801")
                gui.vars["clipboard_sync"].set(False)
                gui._cmd_text.delete("1.0", "end")
                gui._cmd_text.insert("1.0", "echo new")
                saved = gui._save_form(quiet=True)
                self.assertIsNotNone(saved)
                self.assertEqual(saved["network"]["port"], 47801)
                self.assertFalse(saved["clipboard_sync"])
                self.assertEqual(saved["display"]["command_to_peer"], "echo new")
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["network"]["port"], 47801)
                gui.root.update()
            finally:
                gui.quit()


if __name__ == "__main__":
    unittest.main()
