"""回归测试: macOS CGEventTap 回调的事件类型常量必须齐全.

真实事故: self._q 字典漏登记 kCGEventLeftMouseDragged 等鼠标常量,
但 _on_native_event 用 q[...] 取值. 用户切到对端后一拖动鼠标就 KeyError,
异常冒泡到 CFRunLoopRun 导致整个 CGEventTap 退出 -> 键鼠引擎永久失效.

本测试不依赖真实 Quartz (任意平台可跑): 注入桩模块构造 MacBackend,
逐一喂入所有鼠标事件类型, 断言不再抛 KeyError; 并验证 callback 层的
异常兜底: 单个事件异常不会让回调把异常抛回系统.
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# --- Quartz / CoreFoundation 桩 -------------------------------------------
# 事件类型值取真实 Quartz 常量, 数字本身不关键, 关键是每个名字都存在.

EVENT_TYPES = {
    "kCGEventKeyDown": 10, "kCGEventKeyUp": 11, "kCGEventFlagsChanged": 12,
    "kCGEventLeftMouseDown": 1, "kCGEventLeftMouseUp": 2,
    "kCGEventLeftMouseDragged": 6,
    "kCGEventRightMouseDown": 3, "kCGEventRightMouseUp": 4,
    "kCGEventRightMouseDragged": 7,
    "kCGEventOtherMouseDown": 25, "kCGEventOtherMouseUp": 26,
    "kCGEventOtherMouseDragged": 27,
    "kCGEventMouseMoved": 5, "kCGEventScrollWheel": 22,
}

TAP_LIFE = {"created": 0, "enabled": 0, "run": 0, "stop": 0}
# 供测试定制 delta: CGEventGetIntegerValueField(event, field) 按 field 返回
DELTA_STATE = {"dx": 0, "dy": 0}
# 滚动字段实测值: DeltaAxis1(垂直)=11, DeltaAxis2(水平)=12.
SCROLL_AXIS1, SCROLL_AXIS2 = 11, 12
SCROLL_STATE = {"dx": 0, "dy": 0}


class _Point:
    def __init__(self, x=10, y=20):
        self.x, self.y = x, y


class _Event:
    pass


def _make_quartz():
    q = types.ModuleType("Quartz")
    # 函数桩
    q.CGEventTapCreate = lambda *a: object()
    q.CGEventTapEnable = lambda *a: TAP_LIFE.__setitem__("enabled", TAP_LIFE["enabled"] + 1)
    q.CFMachPortCreateRunLoopSource = lambda *a: object()
    q.CFRunLoopAddSource = lambda *a: None
    q.CFRunLoopGetCurrent = lambda: object()
    q.CFRunLoopRun = lambda: None
    q.CFRunLoopStop = lambda *a: None
    q.CGEventGetIntegerValueField = lambda *a: 0
    q.CGEventGetFlags = lambda *a: 0
    q.CGEventGetType = lambda *a: 0
    q.CGEventCreateKeyboardEvent = lambda *a: _Event()
    q.CGEventSetFlags = lambda *a: None
    q.CGEventPost = lambda *a: None
    q.CGEventCreateMouseEvent = lambda *a: _Event()
    q.CGEventCreateScrollWheelEvent = lambda *a: _Event()
    q.CGEventGetLocation = lambda *a: _Point()
    # 真实 macOS 主屏 ID 非 0 (kCGNullDirectDisplay=0 不能用于隐藏光标).
    q.CGMainDisplayID = lambda: 1
    # 两块屏: 主屏 1920x1080, 副屏在左侧 (x 为负), 用于验证
    # "按鼠标所在屏取尺寸" 与 "逐屏隐藏光标".
    q.CGDisplayBounds = lambda did: (
        types.SimpleNamespace(
            origin=types.SimpleNamespace(x=0, y=0),
            size=types.SimpleNamespace(width=1920, height=1080))
        if did == 1 else
        types.SimpleNamespace(
            origin=types.SimpleNamespace(x=-2560, y=320),
            size=types.SimpleNamespace(width=2560, height=1440)))
    # pyobjc 包装: (maxDisplays, None, None) -> (err, (ids...), count)
    q.CGGetActiveDisplayList = lambda *a: (0, (1, 2), 2)
    # 基础常量
    q.kCGHIDEventTap = 0
    q.kCGHeadInsertEventTap = 0
    q.kCGEventTapOptionDefault = 0
    q.kCGEventMaskForAllEvents = (1 << 64) - 1
    q.kCGKeyboardEventKeycode = 9
    q.kCGMouseButtonLeft = 0
    q.kCGScrollEventUnitPixel = 0
    q.kCGScrollEventUnitLine = 1
    q.kCGMouseEventDeltaX = 4
    q.kCGMouseEventDeltaY = 5
    q.kCGScrollWheelEventDeltaAxis1 = SCROLL_AXIS1
    q.kCGScrollWheelEventDeltaAxis2 = SCROLL_AXIS2

    def _field_value(event, field):
        if field == 4:
            return DELTA_STATE["dx"]
        if field == 5:
            return DELTA_STATE["dy"]
        if field == SCROLL_AXIS1:
            return SCROLL_STATE["dy"]
        if field == SCROLL_AXIS2:
            return SCROLL_STATE["dx"]
        return 0

    q.CGEventGetIntegerValueField = _field_value
    q.CGAssociateMouseAndMouseCursorPosition = lambda *a: 0
    q.CGWarpMouseCursorPosition = lambda *a: 0
    q.CGDisplayHideCursor = lambda *a: 0
    q.CGDisplayShowCursor = lambda *a: 0
    q.CGEventCreate = lambda *a: _Event()
    # 所有事件类型常量
    for name, value in EVENT_TYPES.items():
        setattr(q, name, value)
    return q


def _install_stubs():
    cf = types.ModuleType("CoreFoundation")
    cf.kCFRunLoopDefaultMode = "kCFRunLoopDefaultMode"
    saved = {}
    for name, mod in (("Quartz", _make_quartz()), ("CoreFoundation", cf)):
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    return saved


def _restore_stubs(saved):
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


class MacEventTapTests(unittest.TestCase):
    def setUp(self):
        self.saved = _install_stubs()
        # 清掉可能缓存的旧模块, 确保用桩重新 import
        for name in ("platforms.macos", "platforms", "inputqueue", "keymap"):
            sys.modules.pop(name, None)
        sys.path.insert(0, str(ROOT))
        from platforms.macos import MacBackend
        self.MacBackend = MacBackend
        self.submitted = []

        def on_event(ev):
            self.submitted.append(ev)

        self.backend = MacBackend(
            {"hotkey": "ctrl+alt+f12", "display": {}},
            on_event=on_event, on_hotkey=lambda: None,
        )
        # 打开接管门, 让 _on_native_event 走完整的事件转发分支
        self.backend._swallow = True

    def tearDown(self):
        _restore_stubs(self.saved)
        for name in ("platforms.macos", "inputqueue", "keymap", "platforms"):
            sys.modules.pop(name, None)

    def test_all_referenced_q_keys_present(self):
        """源码里 q[...] 引用的每个键都必须在 self._q 中登记."""
        import re
        src = (ROOT / "platforms" / "macos.py").read_text(encoding="utf-8")
        referenced = set(re.findall(r'q\["(\w+)"\]', src))
        missing = referenced - set(self.backend._q)
        self.assertFalse(missing, f"这些 q 键未登记, 会触发 KeyError: {sorted(missing)}")

    def test_drag_events_do_not_crash(self):
        """所有鼠标拖动事件都能被处理, 不再抛 KeyError."""
        drag_names = ("kCGEventLeftMouseDragged", "kCGEventRightMouseDragged",
                      "kCGEventOtherMouseDragged")
        for name in drag_names:
            with self.subTest(event=name):
                self.submitted.clear()
                self.backend._on_native_event(EVENT_TYPES[name], _Event())

    def test_click_events_do_not_crash(self):
        click_names = ("kCGEventLeftMouseDown", "kCGEventLeftMouseUp",
                       "kCGEventRightMouseDown", "kCGEventRightMouseUp",
                       "kCGEventOtherMouseDown", "kCGEventOtherMouseUp")
        for name in click_names:
            with self.subTest(event=name):
                self.submitted.clear()
                self.backend._on_native_event(EVENT_TYPES[name], _Event())

    def test_mouse_move_sends_relative_delta_not_absolute(self):
        """鼠标移动必须发相对位移 (dx,dy), 不再发绝对坐标 (x,y)."""
        DELTA_STATE["dx"] = 7
        DELTA_STATE["dy"] = -3
        queued = []
        self.backend._forwarder.submit = lambda ev: queued.append(ev)
        self.backend._on_native_event(EVENT_TYPES["kCGEventMouseMoved"], _Event())
        self.assertEqual(len(queued), 1)
        ev = queued[0]
        self.assertEqual(ev["action"], "move")
        self.assertEqual(ev["dx"], 7)
        self.assertEqual(ev["dy"], -3)
        self.assertNotIn("x", ev, "相对位移模式不应再携带绝对坐标 x")
        self.assertNotIn("y", ev, "相对位移模式不应再携带绝对坐标 y")

    def test_zero_delta_not_forwarded(self):
        """位移为 0 的事件不入队, 避免无效流量."""
        DELTA_STATE["dx"] = 0
        DELTA_STATE["dy"] = 0
        queued = []
        self.backend._forwarder.submit = lambda ev: queued.append(ev)
        self.backend._on_native_event(EVENT_TYPES["kCGEventMouseMoved"], _Event())
        self.assertEqual(queued, [])

    def test_scroll_uses_named_axis_fields_not_hardcoded_9_10(self):
        """滚轮必须读 DeltaAxis1/2(11/12), 旧版读 9/10 恒为 0 导致滚轮失效."""
        SCROLL_STATE["dy"] = 3
        SCROLL_STATE["dx"] = -2
        queued = []
        self.backend._forwarder.submit = lambda ev: queued.append(ev)
        self.backend._on_native_event(EVENT_TYPES["kCGEventScrollWheel"], _Event())
        self.assertEqual(len(queued), 1)
        ev = queued[0]
        self.assertEqual(ev["action"], "scroll")
        self.assertEqual(ev["dy"], 3, "垂直滚轮应取自 DeltaAxis1")
        self.assertEqual(ev["dx"], -2, "水平滚轮应取自 DeltaAxis2")

    def test_zero_scroll_not_forwarded(self):
        """ScrollWheel 事件常常连续为 0(触控板分块), 零值不应入队."""
        SCROLL_STATE["dy"] = 0
        SCROLL_STATE["dx"] = 0
        queued = []
        self.backend._forwarder.submit = lambda ev: queued.append(ev)
        self.backend._on_native_event(EVENT_TYPES["kCGEventScrollWheel"], _Event())
        self.assertEqual(queued, [])

    def test_scroll_injection_uses_line_unit_and_no_sign_flip(self):
        """注入滚轮用 Line 单位且方向不取反: dy>0=向上."""
        posts = []
        q = self.backend._q
        q["CGEventCreateScrollWheelEvent"] = lambda *a: (posts.append(a) or _Event())
        self.backend.inject_mouse("scroll", dx=-2, dy=3)
        self.assertEqual(len(posts), 1)
        args = posts[0]
        self.assertEqual(args[1], q["kCGScrollEventUnitLine"], "必须用 Line 单位")
        self.assertEqual(args[3], 3, "dy>0 应原样传入(向上), 不再取反")
        self.assertEqual(args[4], -2, "dx 应原样传入")

    def test_swallow_locks_cursor_in_place(self):
        """让出焦点时光标钉在原地, 切回来时原样恢复.

        旧实现把光标 warp 到屏幕中心 / (0,0), 用户切回本机时会看到
        指针"跳一下"; 现在只隐藏 + 解耦 + 每帧钉回切换前的位置.
        """
        warps = []
        quartz = sys.modules["Quartz"]
        quartz.CGWarpMouseCursorPosition = lambda pt: warps.append(pt)
        self.backend._q["CGWarpMouseCursorPosition"] = quartz.CGWarpMouseCursorPosition
        self.backend._swallow = False
        self.backend.set_swallow(True)
        self.assertEqual(warps, [], "进入接管不应把光标跳到中心")
        self.assertEqual(self.backend._lock_pos, (10.0, 20.0))
        self.backend.set_swallow(False)
        self.assertEqual(len(warps), 1)
        self.assertEqual(tuple(warps[0]), (10.0, 20.0), "切回本机光标回到原位")

    def test_callback_swallows_exceptions(self):
        """回调层兜底: 事件处理抛异常时放行事件, 不把异常抛回系统."""
        # 抓到 run() 里注册的 callback
        captured = {}

        def fake_tap_create(*args):
            captured["callback"] = args[4]
            return object()

        quartz = sys.modules["Quartz"]
        quartz.CGEventTapCreate = fake_tap_create
        self.backend._q["CGEventTapCreate"] = fake_tap_create
        # 故意让事件处理抛异常
        bad_event = _Event()
        self.backend._on_native_event = lambda *_: (_ for _ in ()).throw(
            RuntimeError("boom"))
        # run() 会阻塞在 CFRunLoopRun, 但我们的桩是 no-op, 会直接返回
        self.backend.run()
        callback = captured["callback"]
        # 关键断言: callback 不抛异常, 且放行事件(返回 event 本身)
        returned = callback(None, 999, bad_event, None)
        self.assertIs(returned, bad_event)


if __name__ == "__main__":
    unittest.main(verbosity=2)
