"""回归测试: Mac 端光标隐藏与锁定.

真实事故 (用户反馈「滑到 Windows 后 Mac 指针还在, 隐藏不了」):
  1. CGDisplayHideCursor 只对传入的那块 display 生效, 旧代码只藏主屏;
     鼠标落在另一块屏上时指针照样可见.
  2. 解耦后旧代码把光标 warp 到屏幕中心, 用户看到"指针跳到中间还在动".
  3. 只解耦不解锁, 部分 macOS 版本上系统仍会驱动光标 → 指针乱跑.

本测试覆盖:
  1. 让出焦点时逐屏隐藏光标
  2. 收回焦点时对同一批屏恢复 (计数式 API 必须成对)
  3. 切换时不再把光标 warp 到屏幕中心 / 左上角
  4. 屏幕尺寸按"鼠标所在显示器"取, 而不是固定主屏
  5. 转发过程中把光标拉回锁定位置
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CURSOR = {"x": 10, "y": 20}
HIDE_CALLS: list = []
SHOW_CALLS: list = []
WARPS: list = []


class _Point:
    def __init__(self, x=None, y=None):
        self.x = CURSOR["x"] if x is None else x
        self.y = CURSOR["y"] if y is None else y


class _Event:
    pass


def _make_quartz():
    q = types.ModuleType("Quartz")
    q.CGEventTapCreate = lambda *a: object()
    q.CGEventTapEnable = lambda *a: None
    q.CFMachPortCreateRunLoopSource = lambda *a: object()
    q.CFRunLoopAddSource = lambda *a: None
    q.CFRunLoopGetCurrent = lambda *a: object()
    q.CFRunLoopRun = lambda *a: None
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
    q.CGEventCreate = lambda *a: _Event()
    q.CGMainDisplayID = lambda: 1
    q.CGGetActiveDisplayList = lambda *a: (0, (1, 2), 2)

    def _bounds(did):
        if int(did) == 1:
            return types.SimpleNamespace(
                origin=types.SimpleNamespace(x=0, y=0),
                size=types.SimpleNamespace(width=1920, height=1080))
        return types.SimpleNamespace(
            origin=types.SimpleNamespace(x=-2560, y=320),
            size=types.SimpleNamespace(width=2560, height=1440))

    q.CGDisplayBounds = _bounds
    q.CGAssociateMouseAndMouseCursorPosition = lambda *a: 0
    q.CGWarpMouseCursorPosition = lambda pt: WARPS.append(pt)
    q.CGDisplayHideCursor = lambda did: HIDE_CALLS.append(did)
    q.CGDisplayShowCursor = lambda did: SHOW_CALLS.append(did)
    for name, value in {
        "kCGHIDEventTap": 0, "kCGHeadInsertEventTap": 0,
        "kCGEventTapOptionDefault": 0, "kCGEventMaskForAllEvents": (1 << 64) - 1,
        "kCGKeyboardEventKeycode": 9, "kCGMouseButtonLeft": 0,
        "kCGScrollEventUnitPixel": 0, "kCGScrollEventUnitLine": 1,
        "kCGMouseEventDeltaX": 4, "kCGMouseEventDeltaY": 5,
        "kCGScrollWheelEventDeltaAxis1": 11, "kCGScrollWheelEventDeltaAxis2": 12,
        "kCGEventKeyDown": 10, "kCGEventKeyUp": 11, "kCGEventFlagsChanged": 12,
        "kCGEventLeftMouseDown": 1, "kCGEventLeftMouseUp": 2,
        "kCGEventLeftMouseDragged": 6, "kCGEventRightMouseDown": 3,
        "kCGEventRightMouseUp": 4, "kCGEventRightMouseDragged": 7,
        "kCGEventOtherMouseDown": 25, "kCGEventOtherMouseUp": 26,
        "kCGEventOtherMouseDragged": 27, "kCGEventMouseMoved": 5,
        "kCGEventScrollWheel": 22,
    }.items():
        setattr(q, name, value)
    return q


class MacCursorLockTests(unittest.TestCase):
    def setUp(self):
        CURSOR.update({"x": 10, "y": 20})
        HIDE_CALLS.clear()
        SHOW_CALLS.clear()
        WARPS.clear()
        cf = types.ModuleType("CoreFoundation")
        cf.kCFRunLoopDefaultMode = "kCFRunLoopDefaultMode"
        self.saved = {}
        for name, mod in (("Quartz", _make_quartz()), ("CoreFoundation", cf)):
            self.saved[name] = sys.modules.get(name)
            sys.modules[name] = mod
        for name in ("platforms.macos", "platforms", "inputqueue", "keymap"):
            sys.modules.pop(name, None)
        sys.path.insert(0, str(ROOT))
        from platforms.macos import MacBackend
        self.backend = MacBackend(
            {"hotkey": "ctrl+alt+f12", "display": {}},
            on_event=lambda ev: None, on_hotkey=lambda: None,
        )

    def tearDown(self):
        for name, mod in self.saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        for name in ("platforms.macos", "inputqueue", "keymap", "platforms"):
            sys.modules.pop(name, None)

    def test_hides_cursor_on_every_active_display(self):
        """只藏主屏不够: 鼠标在另一块屏上时指针照样可见."""
        self.backend.set_swallow(True)
        self.assertEqual(sorted(HIDE_CALLS), [1, 2])

    def test_show_cursor_restores_same_displays(self):
        """CGDisplayHideCursor 是计数式的, 恢复必须逐屏对应."""
        self.backend.set_swallow(True)
        self.backend.set_swallow(False)
        self.assertEqual(sorted(SHOW_CALLS), sorted(HIDE_CALLS))
        self.assertEqual(len(SHOW_CALLS), len(HIDE_CALLS))

    def test_hide_is_idempotent(self):
        self.backend.set_swallow(True)
        self.backend.set_swallow(True)
        self.assertEqual(len(HIDE_CALLS), 2, "重复切换不能重复计数")

    def test_no_warp_to_screen_center_when_leaving(self):
        """旧实现会把光标 warp 到屏幕中心, 用户看到指针跳到中间."""
        self.backend.set_swallow(True)
        for x, y in WARPS:
            self.assertNotEqual((x, y), (960.0, 540.0))

    def test_screen_size_follows_cursor_display(self):
        """鼠标在副屏上时, 边缘检测要用副屏尺寸."""
        CURSOR.update({"x": 10, "y": 20})        # 主屏 0..1920 / 0..1080
        self.assertEqual(self.backend.screen_size(), (1920, 1080))
        CURSOR.update({"x": -1000, "y": 500})    # 副屏 -2560..0 / 320..1760
        self.assertEqual(self.backend.screen_size(), (2560, 1440))

    def test_cursor_is_locked_while_forwarding(self):
        """转发时把光标拉回锁定位置, 彻底钉住不动."""
        self.backend.set_swallow(True)
        lock = self.backend._lock_pos
        self.assertIsNotNone(lock)
        WARPS.clear()
        CURSOR.update({"x": 900, "y": 700})        # 系统把光标推走了
        self.backend._lock_cursor()
        self.assertTrue(WARPS, "光标偏移时必须拉回")
        self.assertEqual(WARPS[-1], lock)

    def test_cursor_not_locked_after_release(self):
        """收回焦点后不再锁定, 光标才能正常移动."""
        self.backend.set_swallow(True)
        self.backend.set_swallow(False)
        WARPS.clear()
        CURSOR.update({"x": 900, "y": 700})
        self.backend._lock_cursor()
        self.assertFalse(WARPS)

    def test_stop_restores_cursor_on_all_displays(self):
        """退出时必须恢复所有屏的光标, 否则指针永久消失."""
        self.backend.set_swallow(True)
        self.backend.stop()
        self.assertEqual(sorted(SHOW_CALLS), [1, 2])


if __name__ == "__main__":
    unittest.main()
