"""回归测试: Windows 低级钩子不得阻塞系统输入.

背景: WH_KEYBOARD_LL / WH_MOUSE_LL 回调由系统在输入派发链上同步调用,
回调里做网络发送 / 日志 / subprocess 会让整个桌面键鼠冻结. 这些测试
同时覆盖:
  1. InputForwarder 的真实并发行为 (平台无关, 可直接跑);
  2. 源码级约束, 防止后人把阻塞调用写回钩子回调;
  3. 64 位 Win32 ABI 声明、注入标记、输入接管授权门;
  4. 交付包内确实是修复后的源码.
"""
from __future__ import annotations

import struct
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

from app import App                      # noqa: E402
from inputqueue import HOTKEY, InputForwarder   # noqa: E402
from protocol import MsgType             # noqa: E402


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
    def __init__(self) -> None:
        self.swallow = False
        self.stopped = False
        self.switched = 0
        self.display_keys: list[str] = []
        self.display_ok = True
        self.display_detail = ""

    def set_swallow(self, enabled: bool) -> None:
        self.swallow = enabled

    def switch_display(self, key: str) -> tuple[bool, str]:
        self.display_keys.append(key)
        self.switched += 1
        return self.display_ok, self.display_detail

    def switch_display_to_peer(self) -> bool:
        self.switched += 1
        return self.display_ok

    def stop(self) -> None:
        self.stopped = True

    def get_clipboard_text(self):
        return None

    def get_clipboard_files(self):
        return []


class InputForwarderTests(unittest.TestCase):
    def test_submit_never_blocks_when_send_stalls(self):
        started = threading.Event()
        release = threading.Event()
        sent: list[dict] = []

        def send(ev):
            sent.append(ev)
            started.set()
            release.wait(2)

        f = InputForwarder(send)
        f.start()
        # 先让转发线程真正卡在 send 上, 再计时批量 submit.
        f.submit({"t": "key", "name": "a", "down": True})
        self.assertTrue(started.wait(1.0), "转发线程未启动")
        t0 = time.monotonic()
        for i in range(200):
            f.submit({"t": "key", "name": "a", "down": True, "seq": i})
        elapsed = time.monotonic() - t0
        release.set()
        f.stop()
        # 200 次入队必须在 0.5s 内完成, 即使 send 被阻塞 2 秒.
        self.assertLess(elapsed, 0.5, "submit 被 send 阻塞了")

    def test_mouse_moves_are_coalesced_to_latest(self):
        sent: list[dict] = []
        got = threading.Event()

        def send(ev):
            sent.append(ev)
            got.set()

        f = InputForwarder(send, move_interval=0.05)
        f.start()
        for i in range(100):
            f.submit({"t": "mouse", "action": "move", "x": i, "y": i})
        self.assertTrue(got.wait(2))
        f.stop()
        moves = [e for e in sent if e.get("action") == "move"]
        self.assertGreaterEqual(len(moves), 1)
        self.assertLessEqual(len(moves), 4, "鼠标移动没有合并/节流")
        self.assertEqual(moves[-1]["x"], 99, "应只保留最新坐标")

    def test_relative_moves_are_accumulated_not_overwritten(self):
        """相对位移必须累加: 连续两次 dx=5 应合成 dx=10, 不能被覆盖成 5."""
        sent: list[dict] = []
        got = threading.Event()

        def send(ev):
            sent.append(ev)
            got.set()

        f = InputForwarder(send, move_interval=10.0)  # 节流窗口拉大, 确保都在窗口内
        f.start()
        for _ in range(5):
            f.submit({"t": "mouse", "action": "move", "dx": 5, "dy": -2})
        f._flush_move()  # 直接冲刷, 不受节流窗口影响
        f.stop()
        moves = [e for e in sent if e.get("action") == "move"]
        self.assertEqual(len(moves), 1, "所有位移应合并为一次发送")
        self.assertEqual(moves[0]["dx"], 25, "dx 应累加 5*5=25")
        self.assertEqual(moves[0]["dy"], -10, "dy 应累加 -2*5=-10")

    def test_absolute_move_coalesces_to_latest(self):
        """绝对坐标模式仍只保留最新位置, 不受位移累加逻辑影响."""
        def send(ev):
            pass

        f = InputForwarder(send, move_interval=10.0)
        for i in range(5):
            f.submit({"t": "mouse", "action": "move", "x": i, "y": i})
        ev = f._moves[-1]
        self.assertEqual(ev.get("x"), 4, "绝对坐标应保留最新位置")
        self.assertEqual(len(f._moves), 1, "应合并为一条")

    def test_click_flushes_latest_move_before_it(self):
        sent: list[dict] = []
        f = InputForwarder(lambda ev: sent.append(ev), move_interval=10.0)
        f.start()
        f.submit({"t": "mouse", "action": "move", "x": 7, "y": 8})
        f.submit({"t": "mouse", "action": "click", "button": "left", "down": True})
        deadline = time.monotonic() + 2
        while len(sent) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        f.stop()
        self.assertEqual([e.get("action") for e in sent], ["move", "click"])
        self.assertEqual(sent[0]["x"], 7)

    def test_hotkey_runs_off_forwarder_loop(self):
        release = threading.Event()
        hotkey_done = threading.Event()

        def send(_ev):
            release.wait(2)   # 占住转发线程

        f = InputForwarder(send, on_hotkey=hotkey_done.set)
        f.start()
        f.submit({"t": "key", "name": "a", "down": True})
        f.submit({"t": HOTKEY})
        self.assertTrue(hotkey_done.wait(1.0), "热键被慢发送阻塞了")
        release.set()
        f.stop()

    def test_full_queue_drops_instead_of_blocking(self):
        f = InputForwarder(lambda ev: None, maxsize=2)
        t0 = time.monotonic()
        for _ in range(500):
            f.submit({"t": "key", "name": "a", "down": True})
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(f.dropped, 498)
        f.stop()

    def test_stop_ends_forwarder_thread(self):
        f = InputForwarder(lambda ev: None)
        f.start()
        f.stop()
        f._thread.join(1.0)
        self.assertFalse(f._thread.is_alive())


class CaptureGateTests(unittest.TestCase):
    """App 层: 启动/断线/未连接绝不吞本机键鼠."""

    def make_app(self, connected: bool = True) -> App:
        tmp = Path(tempfile.mkdtemp())
        cfg = {
            "role": "server", "name": "windows", "peer_name": "mac",
            "token": "x" * 16, "hotkey": "ctrl+alt+f12",
            "network": {"listen_host": "0.0.0.0", "peer_ip": "", "port": 47800},
            "inbox_dir": str(tmp / "inbox"),
            "clipboard_sync": False,
            # 本组测试测的是输入接管门, 明确用本机直切; 否则在 macOS 上
            # 旧配置迁移会把 proxy_switch 补成 True, 走代切等待回执.
            "display": {"command_to_peer": "", "proxy_switch": False},
        }
        app = App(cfg, config_path=tmp / "cfg.json")
        app.backend = FakeBackend()
        app.net = FakeNet(connected)
        app.running = True
        return app

    @staticmethod
    def settle(app, timeout: float = 2.0) -> None:
        """等后台 DDC 线程的结果落地.

        每个用例都新建 App, 初始 notice 为空; set_notice() 是切换成功/失败
        路径的最后一步, 因此以「notice 文本非空」为完成判据.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if app._notice["text"]:
                return
            time.sleep(0.005)
        raise AssertionError("切换后台线程未在超时内完成")

    def test_start_never_captures_local_input(self):
        app = self.make_app()
        app._set_owner(app.owner)
        self.assertFalse(app.backend.swallow)
        self.assertIn("未接管", app.status()["capture"])

    def test_client_initial_state_does_not_steal_server_focus(self):
        app = self.make_app()
        app.on_message({"t": MsgType.STATE, "owner": "mac", "clipboard": None})
        self.assertEqual(app.owner, "windows")
        self.assertFalse(app.backend.swallow)

    def test_capture_requires_explicit_hotkey(self):
        app = self.make_app()
        # 仅靠焦点变化 (例如收到对端消息) 不应吞输入
        app._set_owner("mac")
        self.assertFalse(app.backend.swallow, "未授权时即使焦点在对端也不吞输入")
        # 复位到本机后, 由用户主动按热键才授权接管
        app._set_owner("windows")
        app.on_hotkey()
        self.settle(app)
        self.assertTrue(app._input_capture)
        self.assertTrue(app.backend.swallow)
        self.assertEqual(app.owner, "mac")
        self.assertEqual(app.backend.switched, 1)

    def test_hotkey_without_connection_is_noop(self):
        app = self.make_app(connected=False)
        app.on_hotkey()
        self.settle(app)
        self.assertFalse(app._input_capture)
        self.assertFalse(app.backend.swallow)
        self.assertEqual(app.net.sent, [])

    def test_disconnect_releases_capture(self):
        app = self.make_app()
        app.on_hotkey()
        self.settle(app)
        self.assertTrue(app.backend.swallow)
        app.net._c = False
        app.on_disconnected()
        self.assertFalse(app.backend.swallow)
        self.assertFalse(app._input_capture)
        self.assertEqual(app.owner, "windows")

    def test_local_input_gate_matches_swallow(self):
        app = self.make_app()
        app.on_local_input({"t": "key", "name": "a"})
        self.assertEqual(app.net.sent, [], "未授权却转发了输入")
        app.on_hotkey()
        self.settle(app)
        baseline = len(app.net.sent)
        app.on_local_input({"t": "key", "name": "a", "down": True})
        self.assertEqual(len(app.net.sent), baseline + 1)

    def test_shutdown_releases_input_immediately(self):
        app = self.make_app()
        app.on_hotkey()
        self.settle(app)
        self.assertTrue(app.backend.swallow)
        app.shutdown()
        self.assertFalse(app.backend.swallow)
        self.assertFalse(app._input_capture)
        self.assertTrue(app.backend.stopped)


class SourceSafetyTests(unittest.TestCase):
    """源码级护栏: 防止阻塞调用被写回钩子回调 / ABI 声明被删."""

    @staticmethod
    def _proc_body(src: str, name: str) -> str:
        start = src.index("def " + name)
        nxt = src.find("\n    def ", start + 1)
        return src[start:nxt if nxt > 0 else len(src)]

    def test_hook_procs_contain_no_blocking_calls(self):
        src = (ROOT / "platforms/windows.py").read_text(encoding="utf-8")
        forbidden = (
            "self.on_event(", "self.on_hotkey(", "net.send", "log.",
            "screen_size(", "subprocess", "json.dumps", "OpenClipboard",
            "SendInput", "time.sleep", ".wait(",
        )
        for name in ("_keyboard_proc", "_mouse_proc"):
            body = self._proc_body(src, name)
            self.assertIn("_forwarder.submit", body, f"{name} 未走异步队列")
            for token in forbidden:
                self.assertNotIn(token, body, f"{name} 里出现阻塞调用 {token}")

    def test_mac_event_tap_is_non_blocking(self):
        src = (ROOT / "platforms/macos.py").read_text(encoding="utf-8")
        start = src.index("def _on_native_event")
        end = src.index("    # ---------- 注入 ----------")
        body = src[start:end]
        self.assertIn("_forwarder.submit", body)
        for token in ("self.on_event(", "self.on_hotkey(", "log.",
                      "screen_size(", "subprocess", ".wait("):
            self.assertNotIn(token, body, f"CGEventTap 回调里出现阻塞调用 {token}")
        # 修饰键只在需要转发时上报 (旧实现是反的)
        self.assertIn("if mod and self._swallow:", src)
        spec = (ROOT / "局域网双机协同-后台服务.spec").read_text(encoding="utf-8")
        self.assertIn("'inputqueue'", spec)

    def test_64bit_win32_abi_declared(self):
        src = (ROOT / "platforms/windows.py").read_text(encoding="utf-8")
        for fn in ("SetWindowsHookExW", "UnhookWindowsHookEx", "CallNextHookEx",
                   "GetClipboardData", "SetClipboardData", "GlobalLock",
                   "GlobalSize", "SendInput", "GetMessageW"):
            self.assertIn(fn + ".restype", src, f"{fn} 缺 restype (x64 会截断句柄)")
        self.assertIn("PeekMessageW", src)
        self.assertIn("GlobalSize(h)", src)
        self.assertNotIn("while True:\n                        s = ctypes.wstring_at", src)

    def test_all_injections_are_tagged(self):
        src = (ROOT / "platforms/windows.py").read_text(encoding="utf-8")
        self.assertNotIn("dwExtraInfo=None", src)
        self.assertGreaterEqual(src.count("dwExtraInfo=INJECT_MAGIC"), 6)
        self.assertIn("int(data.dwExtraInfo or 0) == INJECT_MAGIC", src)

    def test_hook_install_failure_cleans_up(self):
        src = (ROOT / "platforms/windows.py").read_text(encoding="utf-8")
        self.assertIn("if h1:\n                user32.UnhookWindowsHookEx(h1)", src)
        self.assertIn("self._hooks.clear()", src)
        self.assertEqual(src.count("self._hooks.clear()"), 1, "stop() 里重复 clear")

    def test_app_gate_present(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        for token in ("self._input_capture = False", "and self._input_capture",
                      "self.backend.set_swallow(enabled)",
                      "self._set_owner(self.owner)",
                      "not self.net.is_connected()"):
            self.assertIn(token, src)
        state = src[src.index("elif kind == MsgType.STATE"):]
        state = state[:state.index("elif kind == MsgType.KEY")]
        self.assertNotIn("_set_owner", state, "初始 STATE 又抢焦点了")

    def test_netpeer_send_timeout_and_no_inherited_timeout(self):
        src = (ROOT / "netpeer.py").read_text(encoding="utf-8")
        self.assertIn("conn.settimeout(None)", src)
        self.assertIn("_set_send_timeout(conn, 2.0)", src)
        self.assertIn("SO_SNDTIMEO", src)

    def test_webui_exposes_capture_state(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        self.assertIn('id="stCapture"', src)
        self.assertIn("s.capture", src)

    def test_console_output_is_ascii_and_bat_forces_utf8(self):
        # start.bat 把 stdout 重定向到 start.log, Windows 默认代码页无法
        # 编码中文, 中文 print 会抛 UnicodeEncodeError 直接杀死进程.
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        seg = src[src.index("def start_serving"):]
        seg = seg[:seg.index("def stop")]
        for line in seg.splitlines():
            if "print(" in line:
                self.assertTrue(line.isascii(), f"控制台输出含非 ASCII: {line}")
        self.assertIn("LanSwitch is running", seg)
        for bat in ("启动.bat", "诊断.bat"):
            data = (ROOT / "build" / bat).read_bytes()
            self.assertTrue(data.isascii(), f"{bat} 含非 ASCII")
            self.assertIn(b"set \"PYTHONIOENCODING=utf-8\"", data)

    def test_build_includes_new_module(self):
        src = (ROOT / "build/build_green.py").read_text(encoding="utf-8")
        seg = src[src.index("APP_FILES = ["):]
        seg = seg[:seg.index("]")]
        self.assertIn('"inputqueue.py"', seg)


def _container_files() -> dict[str, bytes]:
    data = (ROOT / "build/payload.bin").read_bytes()
    assert data[:5] == b"LSWP1"
    (count,) = struct.unpack_from("<I", data, 9)
    pos = 13
    files: dict[str, bytes] = {}
    for _ in range(count):
        (nl,) = struct.unpack_from("<H", data, pos)
        pos += 2
        name = data[pos:pos + nl].decode("ascii")
        pos += nl
        (dl,) = struct.unpack_from("<I", data, pos)
        pos += 4
        files[name] = data[pos:pos + dl]
        pos += dl
    return files


@unittest.skipUnless(
    (ROOT / "局域网双机协同-Windows绿色版.zip").exists(),
    "开源仓库不含构建产物; 本地执行 build/build_green.py 后会自动启用",
)
class DeliverableTests(unittest.TestCase):
    """交付包里必须是修复后的源码, 不能是旧版.

    绿色版 zip / payload.bin / exe 都是构建产物, 不进 Git.
    克隆后直接跑测试会跳过这部分; 本地打包过就会自动校验.
    """

    PAIRS = (
        ("app/inputqueue.py", "inputqueue.py"),
        ("app/ddcwin.py", "ddcwin.py"),
        ("app/platforms/windows.py", "platforms/windows.py"),
        ("app/app.py", "app.py"),
        ("app/netpeer.py", "netpeer.py"),
        ("app/webui.py", "webui.py"),
    )

    def test_green_zip_sources_match(self):
        z = zipfile.ZipFile(ROOT / "局域网双机协同-Windows绿色版.zip")
        self.assertIsNone(z.testzip())
        for arc, local in self.PAIRS:
            self.assertEqual(z.read(arc), (ROOT / local).read_bytes(), arc)

    def test_container_sources_match(self):
        files = _container_files()
        for arc, local in self.PAIRS:
            self.assertEqual(files[arc], (ROOT / local).read_bytes(), arc)

    def test_exe_embeds_payload(self):
        payload = (ROOT / "build/payload.bin").read_bytes()
        exe = (ROOT / "局域网双机协同-Windows安装包.exe").read_bytes()
        self.assertIn(payload, exe)


if __name__ == "__main__":
    unittest.main()
