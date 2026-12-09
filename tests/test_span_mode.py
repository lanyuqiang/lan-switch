"""回归测试: 跨屏协同模式 (mode=span).

需求背景: 保留原「单屏 + DDC 切输入源」模式不变, 新增「Mac 自带屏与
Windows 屏拼成一块大屏」模式 —— 鼠标滑到拼接边缘自动切换键鼠焦点,
两端各显示各的桌面, 不写 VCP 60. 剪贴板沿用原有双向同步链路.

本文件验证:
  1. span 模式切换绝不执行 DDC, 只发 SPAN_FOCUS 同步焦点
  2. 对端 SPAN_FOCUS 会把光标放到拼接边缘内侧
  3. Mac 端边缘推力检测: 到边缘 + 朝外推才触发, 防误触
  4. Windows 端回切检测逻辑存在且用真实光标位置
  5. 配置模板带 span_position 默认值
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TESTS))

from app import App                       # noqa: E402
from protocol import MsgType               # noqa: E402
from inputqueue import SPAN_CROSS          # noqa: E402
from platforms.base import (               # noqa: E402
    SPAN_ENTRY_MARGIN, SPAN_REARM_DISTANCE,
)
import test_macos_events as macstub        # noqa: E402
from test_macos_events import (            # noqa: E402
    EVENT_TYPES, DELTA_STATE, _Event, _Point,
)
from test_display_switch import FakeNet    # noqa: E402


class SpanFakeBackend:
    def __init__(self):
        self.swallow = False
        self.calls: list[str] = []
        self.warped: list[tuple] = []

    def set_swallow(self, enabled: bool) -> None:
        self.swallow = enabled

    def switch_display(self, key: str):
        self.calls.append(key)
        return True, ""

    def warp_to_edge(self, position, u, incoming=True):
        self.warped.append((position, u, incoming))

    def stop(self):
        pass

    def get_clipboard_text(self):
        return None

    def get_clipboard_files(self):
        return []


def make_span_app(position="right", *, name="mac", peer="windows"):
    tmp = Path(tempfile.mkdtemp())
    cfg = {
        "role": "client" if name == "mac" else "server",
        "name": name, "peer_name": peer,
        "token": "x" * 16, "hotkey": "F12",
        "network": {"listen_host": "0.0.0.0", "peer_ip": "1.2.3.4", "port": 47800},
        "inbox_dir": str(tmp / "inbox"), "clipboard_sync": False,
        "display": {
            "mode": "span", "span_position": position, "proxy_switch": True,
            # 故意填非空 DDC 命令: span 模式下一旦被调用就能被发现
            "command_to_peer": "echo SHOULD_NOT_RUN",
            "command_to_local": "echo SHOULD_NOT_RUN",
        },
    }
    app = App(cfg, config_path=tmp / "cfg.json")
    app.backend = SpanFakeBackend()
    app.net = FakeNet()
    app.running = True
    return app


def span_messages(app) -> list[dict]:
    return [m for m in app.net.sent if m.get("t") == MsgType.SPAN_FOCUS]


class SpanProtocolTests(unittest.TestCase):
    def test_span_focus_message_type_exists(self):
        self.assertEqual(MsgType.SPAN_FOCUS, "span_focus")


class SpanAppTests(unittest.TestCase):
    def test_span_switch_never_executes_ddc(self):
        app = make_span_app()
        app.on_hotkey()  # 焦点在本机 -> 切到对端
        self.assertEqual(app.owner, "windows")
        self.assertTrue(app.backend.swallow)
        self.assertEqual(app.backend.calls, [], "跨屏模式绝不能执行 DDC 命令")
        msgs = span_messages(app)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["focus"], "windows")
        # 本机视角 right -> 发对端时要 mirror 成 left
        self.assertEqual(msgs[0]["position"], "left")

    def test_span_focus_sends_mirrored_position(self):
        """两端都填"对端在我哪侧": 发送时必须镜像, 否则对端方向反."""
        for local, expected in (("left", "right"), ("right", "left"),
                                ("top", "bottom"), ("bottom", "top")):
            app = make_span_app(local)
            app.on_hotkey()
            msgs = span_messages(app)
            self.assertEqual(msgs[0]["position"], expected,
                             f"本机 {local} 应发对端 {expected}")

    def test_span_cross_toggles_back_to_local(self):
        app = make_span_app()
        app.owner = "windows"
        app._input_capture = True
        app.on_span_cross({"t": SPAN_CROSS, "target": "mac", "u": 0.25})
        self.assertEqual(app.owner, "mac")
        self.assertFalse(app.backend.swallow)
        msgs = span_messages(app)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["focus"], "mac")
        self.assertAlmostEqual(msgs[0]["u"], 0.25)

    def test_span_cross_ignores_stale_target(self):
        app = make_span_app()
        app.owner = "mac"
        app.on_span_cross({"target": "mac", "u": 0.5})
        self.assertEqual(span_messages(app), [], "目标与当前焦点相同不应切换")

    def test_received_span_focus_warps_cursor_to_edge(self):
        app = make_span_app("left")
        app.owner = "windows"
        app.on_message({
            "t": MsgType.SPAN_FOCUS, "focus": "mac",
            "position": "left", "u": 0.7,
        })
        self.assertEqual(app.owner, "mac")
        self.assertEqual(app.backend.warped[-1], ("left", 0.7, True))

    def test_peer_layout_wins_when_configs_differ(self):
        app = make_span_app("right")
        app.on_message({
            "t": MsgType.SPAN_FOCUS, "focus": "mac",
            "position": "top", "u": 0.4,
        })
        self.assertEqual(app.span_position, "top")

    def test_invalid_layout_falls_back_to_right(self):
        app = make_span_app("bottom")
        app.on_message({
            "t": MsgType.SPAN_FOCUS, "focus": "mac",
            "position": "nonsense", "u": 0.4,
        })
        self.assertEqual(app.span_position, "right")

    def test_status_reports_span_mode(self):
        app = make_span_app("top")
        self.assertIn("跨屏协同", app.status()["switch_mode"])
        self.assertIn("上方", app.status()["switch_mode"])

    def test_default_mode_is_not_span(self):
        """旧配置没有 mode 字段时仍走 DDC, 行为完全不变."""
        tmp = Path(tempfile.mkdtemp())
        cfg = {
            "role": "server", "name": "windows", "peer_name": "mac",
            "token": "x" * 16, "hotkey": "F12",
            "network": {"peer_ip": "", "port": 47800},
            "inbox_dir": str(tmp / "inbox"), "clipboard_sync": False,
            "display": {"command_to_peer": "echo A", "command_to_local": "echo B",
                        "proxy_switch": False},
        }
        app = App(cfg, config_path=tmp / "cfg.json")
        self.assertFalse(app.span_mode)
        self.assertEqual(app.span_position, "right")


class SpanMacEdgeTests(unittest.TestCase):
    """用桩验证 Mac 端边缘检测: 到边缘 + 朝外推才切, 防误触."""

    def setUp(self):
        self.saved = macstub._install_stubs()
        for name in ("platforms.macos", "inputqueue", "keymap", "platforms"):
            sys.modules.pop(name, None)
        from platforms.macos import MacBackend
        cfg = {
            "hotkey": "F12", "peer_name": "windows",
            "display": {"mode": "span", "span_position": "right"},
        }
        self.backend = MacBackend(cfg, lambda e: None, lambda: None,
                                  on_span_cross=lambda d: None)
        self.backend._swallow = False
        self.backend._screen = (1920, 1080)
        self.backend._span_gate_until = 0.0
        self.backend._span_armed = False
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1918, 500)
        self.submits: list[dict] = []
        self.backend._forwarder.submit = self.submits.append
        DELTA_STATE["dx"], DELTA_STATE["dy"] = 0, 0

    def tearDown(self):
        macstub._restore_stubs(self.saved)

    def _arm(self):
        """模拟光标从屏幕内部移动, 重新武装边缘检测(切换必须先离开边缘)."""
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(200, 500)
        self.backend._on_native_event(EVENT_TYPES["kCGEventMouseMoved"], _Event())
        self.submits.clear()

    def _push(self, times=6):
        for _ in range(times):
            self.backend._on_native_event(EVENT_TYPES["kCGEventMouseMoved"], _Event())

    def _crosses(self):
        return [e for e in self.submits if e.get("t") == SPAN_CROSS]

    def test_at_right_edge_pushing_right_crosses(self):
        self._arm()
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1918, 500)
        DELTA_STATE["dx"] = 10
        self._push()
        crosses = self._crosses()
        self.assertEqual(len(crosses), 1)
        self.assertEqual(crosses[0]["target"], "windows")
        self.assertAlmostEqual(crosses[0]["u"], 500 / 1080, places=2)

    def test_rearm_latch_blocks_push_before_leaving_edge(self):
        """关键防乒乓: 未离开边缘时往回推, 绝不能立刻切回对端."""
        # setUp 默认 _span_armed=False, 光标停在右边缘内侧
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1917, 500)
        DELTA_STATE["dx"] = 10
        self._push()
        self.assertEqual(self._crosses(), [], "光标没离开边缘就被推, 不应触发切换")

    def test_away_from_edge_does_not_cross(self):
        self._arm()
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(200, 500)
        DELTA_STATE["dx"] = 10
        self._push()
        self.assertEqual(self._crosses(), [])

    def test_wrong_direction_does_not_cross(self):
        self._arm()
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1918, 500)
        DELTA_STATE["dx"] = -10  # 往左推, 远离右边缘
        self._push()
        self.assertEqual(self._crosses(), [])

    def test_small_push_does_not_cross(self):
        self._arm()
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1918, 500)
        DELTA_STATE["dx"] = 1
        self._push(times=5)  # 累计 5 < 40
        self.assertEqual(self._crosses(), [])

    def test_cooldown_blocks_immediate_recross(self):
        self._arm()
        self.backend._q["CGEventGetLocation"] = lambda *a: _Point(1918, 500)
        DELTA_STATE["dx"] = 10
        self._push()
        self.assertEqual(len(self._crosses()), 1)
        self._push()  # 切换后已解除武装, 再推也不该切
        self.assertEqual(len(self._crosses()), 1)

    def test_disabled_span_does_not_detect(self):
        self.backend._span_enabled = False
        DELTA_STATE["dx"] = 10
        self._push()
        self.assertEqual(self._crosses(), [])

    def test_swallow_decouples_and_recouples_cursor(self):
        """关键: 焦点在对端时必须解耦物理鼠标与光标, 切回时恢复耦合.

        只 warp 光标不够 —— CGEventTap 吞事件无法阻止 macOS 在更低层
        移动光标, 这就是"切到 Windows 后 Mac 光标还在动"的根因.
        """
        calls: list[bool] = []
        self.backend._q["CGAssociateMouseAndMouseCursorPosition"] = calls.append
        self.backend._swallow = False
        self.backend.set_swallow(True)
        self.assertEqual(calls, [False], "接管对端时应解耦(False)")
        self.backend.set_swallow(False)
        self.assertEqual(calls, [False, True], "切回本机时应恢复耦合(True)")

    def test_stop_restores_cursor_coupling(self):
        """程序退出必须恢复耦合, 否则用户光标永久不动."""
        calls: list[bool] = []
        self.backend._q["CGAssociateMouseAndMouseCursorPosition"] = calls.append
        self.backend._forwarder.stop = lambda: None
        self.backend._tap = None
        self.backend._runloop = None
        self.backend.stop()
        self.assertEqual(calls, [True], "stop() 必须恢复光标耦合")

    def test_warp_to_edge_four_positions(self):
        warps = []
        self.backend._q["CGWarpMouseCursorPosition"] = lambda p: warps.append(p)
        self.backend.warp_to_edge("right", 0.5)
        self.backend.warp_to_edge("left", 0.5)
        self.backend.warp_to_edge("top", 0.5)
        self.backend.warp_to_edge("bottom", 0.5)
        # 落点必须落在「重新武装区」(距边缘 > SPAN_REARM_DISTANCE=80),
        # 否则用户往边缘推只会离武装区更远, 闩锁永远无法重新武装,
        # 表现就是切到对端后再也切不回来.
        m = SPAN_ENTRY_MARGIN
        self.assertEqual(warps[0], (1920.0 - m, 540.0))
        self.assertEqual(warps[1], (float(m), 540.0))
        self.assertEqual(warps[2], (960.0, float(m)))
        self.assertEqual(warps[3], (960.0, 1080.0 - m))

    def test_entry_margin_is_inside_rearm_zone(self):
        """回归: 落点距离必须大于重新武装距离, 否则切过去就切不回来."""
        self.assertGreater(
            SPAN_ENTRY_MARGIN, SPAN_REARM_DISTANCE,
            "落点必须处于武装区, 否则往边缘推永远无法重新武装")

    def test_swallow_hides_and_shows_cursor_on_all_displays(self):
        """回归: 必须逐屏隐藏光标, 只藏主屏时副屏上指针照样可见."""
        hidden = []
        main_id = self.backend._q["CGMainDisplayID"]()
        self.assertNotEqual(main_id, 0, "测试桩主屏 ID 应为非 0, 否则测不出传 0 的 bug")
        self.backend._q["CGDisplayHideCursor"] = lambda d: hidden.append(("hide", d))
        self.backend._q["CGDisplayShowCursor"] = lambda d: hidden.append(("show", d))
        self.backend._swallow = False
        self.backend.set_swallow(True)
        self.backend.set_swallow(False)
        self.assertEqual(hidden, [("hide", 1), ("hide", 2),
                                  ("show", 1), ("show", 2)])

    def test_cursor_hide_show_is_idempotent(self):
        """Hide/Show 是计数式的: 反复切换必须成对调用, 否则光标永久隐藏."""
        calls = []
        self.backend._q["CGDisplayHideCursor"] = lambda d: calls.append("hide")
        self.backend._q["CGDisplayShowCursor"] = lambda d: calls.append("show")
        self.backend._swallow = False
        self.backend.set_swallow(True)
        self.backend.set_swallow(True)   # 重复接管不应再 hide
        self.backend.set_swallow(False)
        self.backend.set_swallow(False)  # 重复放回不应再 show
        # 两块屏各一次 hide/show, 重复切换不能叠加 (计数式 API 会永久隐藏).
        self.assertEqual(calls, ["hide", "hide", "show", "show"],
                         "hide/show 必须按屏严格成对")

    def test_stop_restores_cursor_visible(self):
        """程序退出必须恢复光标显示, 否则光标消失了."""
        shown = []
        self.backend._q["CGDisplayHideCursor"] = lambda d: None
        self.backend._q["CGDisplayShowCursor"] = lambda d: shown.append(d)
        self.backend._swallow = False
        self.backend.set_swallow(True)   # 先进入隐藏状态
        shown.clear()
        self.backend._forwarder.stop = lambda: None
        self.backend._tap = None
        self.backend._runloop = None
        self.backend.stop()
        self.assertTrue(shown, "stop() 必须恢复光标显示")


class SpanWindowsSourceTests(unittest.TestCase):
    """Windows 后端在 Mac 上无法 import, 用源码级断言守住关键逻辑."""

    def setUp(self):
        self.src = (ROOT / "platforms" / "windows.py").read_text(encoding="utf-8")

    def test_span_exit_uses_real_cursor_position(self):
        self.assertIn("def _span_check_exit", self.src)
        self.assertIn("user32.GetCursorPos", self.src)
        self.assertIn("self._span_check_exit(int(dx), int(dy))", self.src)

    def test_span_exit_has_rearm_latch(self):
        """防乒乓: Windows 端同样要有离开边缘才重新武装的闩锁."""
        self.assertIn("self._span_armed", self.src)
        self.assertIn("SPAN_REARM_DISTANCE", self.src)
        self.assertIn("if not self._span_armed:", self.src)
        self.assertIn("self._span_armed = False", self.src)

    def test_span_constants_shared_from_base(self):
        """两端阈值必须来自同一处, 避免一边 40px 一边 60px 判定不一致."""
        for mod in ("platforms/macos.py", "platforms/windows.py"):
            src = (ROOT / mod).read_text(encoding="utf-8")
            self.assertIn("SPAN_REARM_DISTANCE", src, mod)
            self.assertIn("SPAN_EDGE_PUSH", src, mod)

    def test_span_warp_uses_setcursorpos(self):
        self.assertIn("def warp_to_edge", self.src)
        self.assertIn("user32.SetCursorPos", self.src)

    def test_relative_move_still_used(self):
        self.assertIn("dwFlags=MOUSEEVENTF_MOVE", self.src)
        self.assertIn("INJECT_MAGIC", self.src)


class SpanConfigTests(unittest.TestCase):
    def test_templates_carry_span_position(self):
        for name in ("config.mac.example.json", "config.windows.example.json"):
            data = json.loads((ROOT / name).read_text(encoding="utf-8"))
            self.assertEqual(data["display"]["span_position"], "right", name)

    def test_webui_exposes_span_selector(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        for token in ('id="f_span_position"', "span_position: $('f_span_position').value",
                      'id="f_display_mode"', "跨屏协同"):
            self.assertIn(token, src, token)


if __name__ == "__main__":
    unittest.main()
