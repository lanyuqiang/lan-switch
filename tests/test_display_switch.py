"""回归测试: 显示器切换必须「确认成功」后才转移焦点.

背景 (用户实测): 两端 DDC 命令都还没配好时, 旧版 on_hotkey() 即使
switch_display_to_peer() 失败也照样 _input_capture=True / _set_owner(对端),
结果屏幕没切走, 本机键鼠却已被吞掉转发, 看起来像系统卡死.

本版协议:
  - server 端 (Windows) 自己执行 DDC: command_to_peer / command_to_local
  - client 端 (Mac) proxy_switch=True: 发 SWITCH_REQUEST 请对端代切,
    收到 SWITCH_RESULT(ok=True) 才应用切换, 失败/超时一律保持原状
  - 所有 DDC 命令都在后台线程执行, 不阻塞键鼠钩子或网络接收线程
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import App                       # noqa: E402
from protocol import MsgType              # noqa: E402
import webui                              # noqa: E402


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
    def __init__(self, results: dict | None = None) -> None:
        self.swallow = False
        self.calls: list[str] = []
        self.results = results or {}

    def set_swallow(self, enabled: bool) -> None:
        self.swallow = enabled

    def switch_display(self, key: str) -> tuple[bool, str]:
        self.calls.append(key)
        return self.results.get(key, (True, ""))

    def stop(self) -> None:
        pass

    def get_clipboard_text(self):
        return None

    def get_clipboard_files(self):
        return []


def make_app(*, role="server", name="windows", peer="mac", proxy=False,
             results=None, connected=True):
    tmp = Path(tempfile.mkdtemp())
    cfg = {
        "role": role, "name": name, "peer_name": peer,
        "token": "x" * 16, "hotkey": "ctrl+alt+f12",
        "network": {"listen_host": "0.0.0.0", "peer_ip": "", "port": 47800},
        "inbox_dir": str(tmp / "inbox"), "clipboard_sync": False,
        "display": {
            "command_to_peer": "echo A", "command_to_local": "echo B",
            "proxy_switch": proxy,
        },
    }
    app = App(cfg, config_path=tmp / "cfg.json")
    app.backend = FakeBackend(results)
    app.net = FakeNet(connected)
    app.running = True
    return app


def settle(app, timeout: float = 2.0) -> None:
    """等后台 DDC 线程的结果落地.

    每个用例都新建 App, 初始 notice 为空; set_notice() 是所有切换路径的
    最后一步, 因此以「notice 文本非空」为完成判据, 不受线程调度先后影响.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app._notice["text"]:
            return
        time.sleep(0.005)
    raise AssertionError("DDC 后台线程未在超时内完成")


class LocalSwitchTests(unittest.TestCase):
    """server 端本机直切: 失败绝不转移焦点, 成功才授权接管."""

    def test_ddc_failure_keeps_focus_and_input_free(self):
        app = make_app(results={"command_to_peer": (False, "命令返回 1：未找到显示器")})
        app.on_hotkey()
        settle(app)
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app._input_capture)
        self.assertFalse(app.backend.swallow, "DDC 失败却吞了本机键鼠")
        self.assertFalse(any(m.get("t") == MsgType.SWITCH for m in app.net.sent))
        self.assertIn("失败", app.status()["notice"])
        self.assertFalse(app.status()["notice_ok"])

    def test_ddc_success_transfers_focus(self):
        app = make_app()
        app.on_hotkey()
        settle(app)
        self.assertEqual(app.backend.calls, ["command_to_peer"])
        self.assertEqual(app.owner, "mac")
        self.assertTrue(app._input_capture)
        self.assertTrue(app.backend.swallow)
        switch_msgs = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH]
        self.assertEqual(len(switch_msgs), 1)
        self.assertEqual(switch_msgs[0]["focus"], "mac")
        self.assertTrue(app.status()["notice_ok"])

    def test_switch_to_local_uses_command_to_local(self):
        app = make_app()
        app._set_owner("mac")
        app.switch_to_local()
        settle(app)
        self.assertEqual(app.backend.calls, ["command_to_local"])
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app._input_capture)
        self.assertFalse(app.backend.swallow)

    def test_no_connection_never_touches_capture(self):
        app = make_app(connected=False)
        app.on_hotkey()
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app._input_capture)
        self.assertEqual(app.backend.calls, [])

    def test_switch_notification_does_not_enable_capture(self):
        app = make_app()
        app.on_message({"t": MsgType.SWITCH, "focus": "mac"})
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app._input_capture, "收到通知不应自行授权吞输入")
        self.assertFalse(app.backend.swallow)


class HotkeyToggleTests(unittest.TestCase):
    """热键必须在「本机 <-> 对端」间双向切换, 不能只能切过去切不回来."""

    def test_hotkey_from_local_switches_to_peer(self):
        app = make_app()
        self.assertEqual(app.owner, "windows")       # 初始焦点在本机
        app.on_hotkey()
        settle(app)
        self.assertEqual(app.owner, "mac", "本机按热键应切到对端")
        self.assertEqual(app.backend.calls, ["command_to_peer"])

    def test_hotkey_from_peer_switches_back_to_local(self):
        """焦点已在对端时再按热键, 必须切回本机(旧版这里直接拒绝)."""
        app = make_app()
        app._set_owner("mac")                        # 焦点已在对端
        app.on_hotkey()
        settle(app)
        self.assertEqual(app.owner, "windows", "对端按热键应切回本机")
        self.assertEqual(app.backend.calls, ["command_to_local"])

    def test_hotkey_toggle_via_proxy_sends_correct_focus(self):
        """Mac 端 proxy 模式: 切回本机要发 focus=本机名给对端代切."""
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        app._set_owner("windows")                    # 焦点在 Windows
        app.on_hotkey()
        reqs = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH_REQUEST]
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["focus"], "mac", "应请求对端把焦点切回 mac")


class ProxySwitchTests(unittest.TestCase):
    """Mac 端 proxy_switch=True: 请求-确认, 失败/超时保持原状."""

    def _start_request(self, app):
        app.on_hotkey()
        reqs = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH_REQUEST]
        self.assertEqual(len(reqs), 1)
        return reqs[0]

    def test_request_sent_without_changing_state(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        req = self._start_request(app)
        self.assertEqual(req["focus"], "windows")
        self.assertTrue(req["rid"])
        self.assertEqual(app.backend.calls, [], "Mac 不应执行任何 DDC 命令")
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app._input_capture)
        self.assertFalse(app.backend.swallow)
        self.assertIsNotNone(app._switch_pending)

    def test_success_result_applies_switch(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        req = self._start_request(app)
        app.on_message({"t": MsgType.SWITCH_RESULT, "rid": req["rid"],
                        "ok": True, "focus": "windows"})
        self.assertEqual(app.owner, "windows")
        self.assertTrue(app._input_capture)
        self.assertTrue(app.backend.swallow)
        self.assertIsNone(app._switch_pending)
        self.assertTrue(app.status()["notice_ok"])

    def test_failure_result_keeps_state(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        req = self._start_request(app)
        app.on_message({"t": MsgType.SWITCH_RESULT, "rid": req["rid"],
                        "ok": False, "focus": "windows", "detail": "命令返回 1"})
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app._input_capture)
        self.assertFalse(app.backend.swallow)
        self.assertIsNone(app._switch_pending)
        self.assertFalse(app.status()["notice_ok"])
        self.assertIn("命令返回 1", app.status()["notice"])

    def test_timeout_keeps_state(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        req = self._start_request(app)
        app._switch_timeout(req["rid"])
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app._input_capture)
        self.assertIsNone(app._switch_pending)
        self.assertIn("超时", app.status()["notice"])

    def test_stale_result_is_ignored(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        req = self._start_request(app)
        app._switch_timeout(req["rid"])
        app.on_message({"t": MsgType.SWITCH_RESULT, "rid": req["rid"],
                        "ok": True, "focus": "windows"})
        self.assertEqual(app.owner, "mac", "超时后迟到的成功回执不能改状态")

    def test_second_request_while_pending_is_rejected(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        self._start_request(app)
        app.on_hotkey()
        self.assertEqual(
            len([m for m in app.net.sent if m.get("t") == MsgType.SWITCH_REQUEST]), 1)

    def test_disconnect_clears_pending(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        self._start_request(app)
        app.on_disconnected()
        self.assertIsNone(app._switch_pending)
        self.assertFalse(app._input_capture)

    def test_shutdown_clears_pending(self):
        app = make_app(role="client", name="mac", peer="windows", proxy=True)
        self._start_request(app)
        app.shutdown()
        self.assertIsNone(app._switch_pending)
        self.assertFalse(app.backend.swallow)


class ProxyExecutorTests(unittest.TestCase):
    """Windows 作为代切执行方: 按 focus 选命令, 先同步焦点再回执."""

    def test_executes_command_to_local_when_focus_is_self(self):
        app = make_app(results={"command_to_local": (True, "ok")})
        app.on_message({"t": MsgType.SWITCH_REQUEST, "rid": "r1", "focus": "windows"})
        settle(app)
        self.assertEqual(app.backend.calls, ["command_to_local"])
        replies = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH_RESULT]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["ok"])
        self.assertEqual(replies[0]["focus"], "windows")
        self.assertEqual(app.owner, "windows")

    def test_executes_command_to_peer_when_focus_is_peer(self):
        app = make_app(results={"command_to_peer": (True, "ok")})
        app.on_message({"t": MsgType.SWITCH_REQUEST, "rid": "r2", "focus": "mac"})
        settle(app)
        self.assertEqual(app.backend.calls, ["command_to_peer"])
        replies = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH_RESULT]
        self.assertTrue(replies[0]["ok"])
        self.assertEqual(replies[0]["focus"], "mac")

    def test_failure_replies_false_and_keeps_focus(self):
        app = make_app(results={"command_to_local": (False, "未找到显示器")})
        app.on_message({"t": MsgType.SWITCH_REQUEST, "rid": "r3", "focus": "windows"})
        settle(app)
        replies = [m for m in app.net.sent if m.get("t") == MsgType.SWITCH_RESULT]
        self.assertFalse(replies[0]["ok"])
        self.assertIn("未找到显示器", replies[0]["detail"])
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app._input_capture)

    def test_legacy_display_message_still_handled(self):
        app = make_app(results={"command_to_peer": (True, "ok")})
        app.on_message({"t": MsgType.DISPLAY, "rid": "old", "focus": "mac"})
        settle(app)
        self.assertEqual(app.backend.calls, ["command_to_peer"])


class ConfigAndUITests(unittest.TestCase):
    def test_status_exposes_switch_mode(self):
        local = make_app()
        self.assertIn("内置 DDC", local.status()["switch_mode"])
        proxy = make_app(proxy=True)
        self.assertIn("对端代切", proxy.status()["switch_mode"])
        cmd_app = make_app()
        cmd_app.config["display"]["mode"] = "command"
        self.assertIn("外部命令", cmd_app.status()["switch_mode"])

    def test_legacy_config_auto_migrates_by_platform(self):
        """用户已有 config.json 不会重建, 缺 proxy_switch 时按平台补默认值."""
        tmp = Path(tempfile.mkdtemp())
        legacy = {
            "role": "client", "name": "mac", "peer_name": "windows",
            "token": "x" * 16, "network": {"peer_ip": "192.168.1.2", "port": 47800},
            "inbox_dir": str(tmp / "inbox"), "clipboard_sync": False,
            "display": {"command_to_peer": "betterdisplaycli set -name=X -ddc -vcp=0x60 -value=17"},
        }
        with mock.patch.object(sys, "platform", "darwin"):
            mac_app = App(dict(legacy), config_path=tmp / "mac.json")
        self.assertTrue(mac_app.proxy_switch, "Mac 旧配置必须默认由 Windows 代切")
        legacy["role"] = "server"
        with mock.patch.object(sys, "platform", "win32"):
            win_app = App(dict(legacy), config_path=tmp / "win.json")
        self.assertFalse(win_app.proxy_switch, "Windows 必须默认自己执行 DDC")

    def test_webui_state_fills_defaults_for_legacy_config(self):
        tmp = Path(tempfile.mkdtemp())
        cfg = {"role": "client", "name": "mac", "peer_name": "windows",
               "token": "x" * 16, "network": {"port": 47800},
               "display": {"command_to_peer": "betterdisplaycli ..."}}
        (tmp / "cfg.json").write_text(json.dumps(cfg), encoding="utf-8")
        ui = object.__new__(webui.WebUI)
        ui.app = SimpleNamespace(
            config_path=tmp / "cfg.json", config=cfg,
            setup_error=None,
            status=lambda: {"engine": "未启动"},
        )
        ui.first_run = False
        ui._log_handler = SimpleNamespace(snapshot=lambda: [])
        state = ui.state()
        disp = state["config"]["display"]
        self.assertIn("command_to_local", disp)
        self.assertEqual(disp["proxy_switch"], sys.platform == "darwin")

    def test_config_templates_have_new_fields(self):
        mac = json.loads((ROOT / "config.mac.example.json").read_text(encoding="utf-8"))
        win = json.loads((ROOT / "config.windows.example.json").read_text(encoding="utf-8"))
        self.assertTrue(mac["display"]["proxy_switch"])
        self.assertEqual(mac["display"]["command_to_peer"], "")
        self.assertFalse(win["display"]["proxy_switch"])
        # 新版 Windows 模板默认内置 DDC: 命令留空, 靠两个输入源值工作
        self.assertEqual(win["display"]["mode"], "builtin")
        self.assertEqual(win["display"]["command_to_peer"], "")
        for field in ("monitor", "value_peer", "value_local"):
            self.assertIn(field, win["display"], field)
        fallback = (ROOT / "paths.py").read_text(encoding="utf-8")
        self.assertIn('"proxy_switch": true', fallback)
        self.assertIn('"mode": "builtin"', fallback)

    def test_save_config_preserves_new_display_fields(self):
        ui = object.__new__(webui.WebUI)  # 不起 HTTP 服务
        tmp = Path(tempfile.mkdtemp())
        ui.app = SimpleNamespace(
            config_path=tmp / "cfg.json",
            is_config_ready=lambda cfg: False,
            shutdown=lambda: None,
            _apply_config=lambda cfg: None,
        )
        ui.first_run = True
        cfg = {
            "role": "client", "name": "mac", "peer_name": "windows",
            "token": "x" * 16, "network": {"port": 47800},
            "display": {"command_to_peer": "", "command_to_local": "B",
                        "proxy_switch": True},
        }
        result = ui.save_config(cfg)
        self.assertTrue(result["ok"])
        saved = json.loads((tmp / "cfg.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["display"]["command_to_local"], "B")
        self.assertTrue(saved["display"]["proxy_switch"])

    def test_find_exe_extracts_quoted_windows_path(self):
        exe = webui.WebUI._find_exe(
            r'"C:\Users\1\Desktop\ControlMyMonitor.exe" /SetValue "\\.\DISPLAY1\Monitor0" 60 18')
        self.assertEqual(exe, r"C:\Users\1\Desktop\ControlMyMonitor.exe")

    def test_probe_on_mac_uses_readonly_system_profiler(self):
        with mock.patch.object(webui.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="DELL U2723QE", stderr="")
            result = webui.WebUI.probe_monitors("")
        self.assertTrue(result["ok"])
        self.assertIn("DELL U2723QE", result["message"])
        self.assertIn("system_profiler", run.call_args[0][0])
        self.assertNotIn("SetValue", run.call_args[0][0])

    def test_probe_windows_prefers_builtin_ddc(self):
        """内置 DDC 优先: 有结果时完全不依赖外部 exe, 也不执行任何子进程."""
        builtin = {
            "ok": True,
            "monitors": [{"key": r"\\.\DISPLAY1#0", "description": "DELL U2723QE",
                          "current": 17, "error": ""}],
            "message": "内置 DDC 探测完成（只读）\n- DELL U2723QE  VCP 60 当前输入源值 = 17",
        }
        with mock.patch.object(webui.sys, "platform", "win32"), \
             mock.patch("ddcwin.probe", return_value=builtin), \
             mock.patch.object(webui.subprocess, "run") as run:
            result = webui.WebUI.probe_monitors(
                r'"C:\NotExist\ControlMyMonitor.exe" /SetValue Primary 60 18')
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(len(result["monitors"]), 1)
        self.assertIn("VCP 60", result["message"])
        run.assert_not_called()

    def test_probe_external_fallback_is_readonly(self):
        """内置不可用时回退外部 exe, 仍只跑只读命令 (绝不 SetValue)."""
        tmp = Path(tempfile.mkdtemp())
        exe = tmp / "ControlMyMonitor.exe"
        exe.write_bytes(b"MZ")
        cmd = f'"{exe}" /SetValue Primary 60 18'
        failed = {"ok": False, "monitors": [],
                  "message": "没有检测到支持 DDC/CI 的物理显示器。请确认 OSD 已开启 DDC/CI。"}
        with mock.patch.object(webui.sys, "platform", "win32"), \
             mock.patch("ddcwin.probe", return_value=failed), \
             mock.patch.object(webui.subprocess, "run") as run:
            run.return_value = SimpleNamespace(
                returncode=0, stdout='\\\\.\\DISPLAY1\\Monitor0,60,Input Select,17',
                stderr="")
            result = webui.WebUI.probe_monitors(cmd)
        self.assertFalse(result["ok"])
        executed = [c.args[0] for c in run.call_args_list]
        self.assertEqual(len(executed), 2)
        for line in executed:
            self.assertIn("/s", line)
            self.assertNotIn("SetValue", line, "探测绝不能执行切换命令")
        self.assertIn("Input Select", result["message"])

    def test_probe_builtin_does_not_need_exe(self):
        """内置探测失败且没装 exe 时, 明确告诉用户内置方式不需要 exe."""
        cmd = r'"C:\NotExist\ControlMyMonitor.exe" /SetValue Primary 60 18'
        failed = {"ok": False, "monitors": [],
                  "message": "没有检测到支持 DDC/CI 的物理显示器。请确认 OSD 已开启 DDC/CI。"}
        with mock.patch.object(webui.sys, "platform", "win32"), \
             mock.patch("ddcwin.probe", return_value=failed):
            result = webui.WebUI.probe_monitors(cmd)
        self.assertFalse(result["ok"])
        self.assertIn("内置", result["message"])
        self.assertIn("外部命令", result["message"])
        self.assertNotIn("SetValue Primary 60 18", result["message"])


class SourceGuardTests(unittest.TestCase):
    """源码护栏: 防止把「失败仍转移焦点」写回来."""

    def test_hotkey_never_calls_ddc_directly(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        body = src[src.index("    def on_hotkey"):src.index("    # ---------- 显示器切换")]
        # 双向 toggle: 目标由 owner 决定, 但必须统一走 request_switch,
        # 绝不在热键里直接调 DDC (失败仍转移焦点的老缺陷).
        self.assertIn("self.request_switch(target)", body)
        self.assertIn("self.owner == self.peer_name", body)
        self.assertNotIn("switch_display_to_peer()", body)
        self.assertNotIn("self._exec_display(", body)

    def test_apply_switch_only_after_success(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("if not ok:", src)
        self.assertIn("if msg.get(\"ok\"):", src)
        self.assertIn('self._apply_switch(focus, as_initiator=True)', src)
        self.assertIn("DDC 命令成功", src)

    def test_backend_has_two_direction_commands(self):
        src = (ROOT / "platforms/base.py").read_text(encoding="utf-8")
        self.assertIn("def run_display_command", src)
        self.assertIn("def switch_display(self, key: str)", src)
        self.assertIn('"command_to_local"', src)
        self.assertIn("timeout=10", src)

    def test_webui_has_new_controls_and_probe(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        for token in ('id="f_command_to_local"', 'id="f_proxy_switch"',
                      'id="switchNotice"', 'id="stSwitchMode"',
                      "testIt('probe')", "def probe_monitors",
                      '/smonitors ""', '/scomma ""'):
            self.assertIn(token, src)

    def test_protocol_has_request_and_result(self):
        src = (ROOT / "protocol.py").read_text(encoding="utf-8")
        self.assertIn("SWITCH_REQUEST", src)
        self.assertIn("SWITCH_RESULT", src)


if __name__ == "__main__":
    unittest.main()
