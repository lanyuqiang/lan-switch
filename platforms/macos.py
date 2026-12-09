"""macOS 平台后端: CGEventTap 捕获/注入, pbcopy 剪贴板, BetterDisplay DDC.

与 Windows 端同样的安全约束: CGEventTap 回调由系统在输入派发链上同步调用,
回调超时 macOS 会直接禁用整个 tap (表现为键鼠共享突然失效). 因此
_on_native_event 里只允许读取事件字段 -> InputForwarder.submit() -> 返回,
严禁网络发送、日志、subprocess、屏幕尺寸查询. 真正的发送在后台线程.
"""
from __future__ import annotations

import logging
import subprocess
import time

from .base import (
    PlatformBackend, normalize_span_position,
    SPAN_EDGE_PUSH, SPAN_SWITCH_COOLDOWN, SPAN_REARM_DISTANCE, SPAN_ENTRY_MARGIN,
)
from inputqueue import HOTKEY, SPAN_CROSS, InputForwarder
from keymap import mac_code_to_name, name_to_mac_code

log = logging.getLogger("platform.mac")

FLAG_SHIFT = 1 << 17
FLAG_CTRL = 1 << 18
FLAG_ALT = 1 << 19
FLAG_CMD = 1 << 20

MOD_FLAG = {
    "shift": FLAG_SHIFT,
    "ctrl": FLAG_CTRL,
    "alt": FLAG_ALT,
    "cmd": FLAG_CMD,
}

MOD_KEYCODE = {
    56: "shift", 60: "rightshift",
    59: "ctrl", 62: "rightctrl",
    58: "alt", 61: "rightalt",
    55: "cmd", 54: "rightcmd",
}

MOUSE_BUTTON = {
    "left": 0,   # kCGMouseButtonLeft
    "right": 1,  # kCGMouseButtonRight
    "middle": 2, # kCGMouseButtonCenter
}

MOUSE_DOWN_TYPE = {"left": 1, "right": 3, "middle": 25}
MOUSE_UP_TYPE = {"left": 2, "right": 4, "middle": 26}
MOUSE_DRAG_TYPE = {"left": 6, "right": 7, "middle": 27}

class MacBackend(PlatformBackend):
    name = "macos"

    def __init__(self, config, on_event, on_hotkey, on_span_cross=None):
        super().__init__(config, on_event, on_hotkey)
        display = config.get("display", {})
        self._span_enabled = str(display.get("mode", "builtin")).lower() == "span"
        self._span_position = normalize_span_position(display.get("span_position"))
        self._peer_name = config.get("peer_name", "windows")
        self._span_push = 0
        self._span_gate_until = 0.0
        # 边缘检测的"武装"闩锁: 切换后先解除武装, 必须等光标深入屏幕内部
        # 才会重新武装. 这样刚切到对端时, 光标停在交界边缘也不会被一次
        # 无意的回推立刻切回来(纯时间冷却挡不住停留不动的情况).
        self._span_armed = False
        # CGDisplayHideCursor/ShowCursor 在 macOS 上是计数式的, 必须成对
        # 调用, 否则反复切换会让光标永久隐藏. 用自己的标志保证幂等.
        self._cursor_hidden = False
        # 被隐藏光标的显示器列表: CGDisplayHideCursor 只对传入的 display
        # 生效, 恢复时必须对同一批 display 逐个 ShowCursor.
        self._hidden_displays: list[int] = []
        # 让出焦点时的光标锁定位置. 解耦 + 隐藏仍可能被系统绕过,
        # 所以每帧再把光标拉回这里, 保证本机指针真的"钉住"不动.
        self._lock_pos: tuple[float, float] | None = None
        self._tap = None
        self._runloop = None
        self._last_flags = 0
        hotkey = config.get("hotkey", "ctrl+alt+f12")
        parts = hotkey.lower().split("+")
        self._hotkey_mods = {p for p in parts if p in MOD_FLAG}
        self._hotkey_key = next((p for p in parts if p not in MOD_FLAG), None)
        self._q = None
        self._forwarder = InputForwarder(
            send=self._forward,
            on_hotkey=on_hotkey,
            maxsize=512,
            move_interval=0.016,     # 鼠标移动最多 ~60fps
            on_span_cross=on_span_cross,
        )
        self._screen = (1920, 1080)
        self._screen_ts = 0.0

        from Quartz import (
            CGEventTapCreate, CGEventTapEnable, CFMachPortCreateRunLoopSource,
            CFRunLoopAddSource, CFRunLoopGetCurrent, CFRunLoopRun, CFRunLoopStop,
            CGEventGetIntegerValueField, CGEventGetFlags, CGEventGetType,
            CGEventCreateKeyboardEvent, CGEventSetFlags, CGEventPost,
            CGEventCreateMouseEvent, CGEventCreateScrollWheelEvent,
            CGEventGetLocation, CGMainDisplayID, CGDisplayBounds,
            kCGHIDEventTap, kCGHeadInsertEventTap, kCGEventTapOptionDefault,
            kCGEventMaskForAllEvents, kCGKeyboardEventKeycode,
            kCGEventKeyDown, kCGEventKeyUp, kCGEventFlagsChanged,
            kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventLeftMouseDragged,
            kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventRightMouseDragged,
            kCGEventMouseMoved, kCGEventScrollWheel,
            kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged,
            kCGMouseButtonLeft, kCGScrollEventUnitPixel, kCGScrollEventUnitLine,
            kCGMouseEventDeltaX, kCGMouseEventDeltaY,
            kCGScrollWheelEventDeltaAxis1, kCGScrollWheelEventDeltaAxis2,
            CGAssociateMouseAndMouseCursorPosition, CGWarpMouseCursorPosition,
            CGDisplayHideCursor, CGDisplayShowCursor, CGEventCreate,
        )
        from CoreFoundation import kCFRunLoopDefaultMode
        self._q = dict(
            CGEventTapCreate=CGEventTapCreate, CGEventTapEnable=CGEventTapEnable,
            CFMachPortCreateRunLoopSource=CFMachPortCreateRunLoopSource,
            CFRunLoopAddSource=CFRunLoopAddSource, CFRunLoopGetCurrent=CFRunLoopGetCurrent,
            CFRunLoopRun=CFRunLoopRun, CFRunLoopStop=CFRunLoopStop,
            CGEventGetIntegerValueField=CGEventGetIntegerValueField,
            CGEventGetFlags=CGEventGetFlags, CGEventGetType=CGEventGetType,
            CGEventCreateKeyboardEvent=CGEventCreateKeyboardEvent,
            CGEventSetFlags=CGEventSetFlags, CGEventPost=CGEventPost,
            CGEventCreateMouseEvent=CGEventCreateMouseEvent,
            CGEventCreateScrollWheelEvent=CGEventCreateScrollWheelEvent,
            CGEventGetLocation=CGEventGetLocation, CGMainDisplayID=CGMainDisplayID,
            CGDisplayBounds=CGDisplayBounds, kCGHIDEventTap=kCGHIDEventTap,
            kCGHeadInsertEventTap=kCGHeadInsertEventTap,
            kCGEventTapOptionDefault=kCGEventTapOptionDefault,
            CGEventMaskForAllEvents=kCGEventMaskForAllEvents,
            kCGKeyboardEventKeycode=kCGKeyboardEventKeycode,
            kCGEventKeyDown=kCGEventKeyDown, kCGEventKeyUp=kCGEventKeyUp,
            kCGEventFlagsChanged=kCGEventFlagsChanged,
            kCGEventMouseMoved=kCGEventMouseMoved, kCGEventScrollWheel=kCGEventScrollWheel,
            # 所有鼠标事件类型必须放进 q: _on_native_event 用 q[...] 取值,
            # 漏掉任何一个都会在对应操作(如拖动)时抛 KeyError, 直接杀死
            # CGEventTap 回调 -> 整个键鼠引擎退出. 曾在 kCGEventLeftMouseDragged
            # 上真实发生过, 切勿只 import 不登记.
            kCGEventLeftMouseDown=kCGEventLeftMouseDown,
            kCGEventLeftMouseUp=kCGEventLeftMouseUp,
            kCGEventLeftMouseDragged=kCGEventLeftMouseDragged,
            kCGEventRightMouseDown=kCGEventRightMouseDown,
            kCGEventRightMouseUp=kCGEventRightMouseUp,
            kCGEventRightMouseDragged=kCGEventRightMouseDragged,
            kCGEventOtherMouseDown=kCGEventOtherMouseDown,
            kCGEventOtherMouseUp=kCGEventOtherMouseUp,
            kCGEventOtherMouseDragged=kCGEventOtherMouseDragged,
            kCGMouseButtonLeft=kCGMouseButtonLeft,
            kCGScrollEventUnitPixel=kCGScrollEventUnitPixel,
            kCGScrollEventUnitLine=kCGScrollEventUnitLine,
            kCGMouseEventDeltaX=kCGMouseEventDeltaX,
            kCGMouseEventDeltaY=kCGMouseEventDeltaY,
            # 滚动必须用具名字段. 曾硬编码 9/10, 实测这两个字段恒为 0,
            # 导致滚轮在 Windows 端完全失效. Quartz 真实字段:
            # DeltaAxis1(垂直)=11, DeltaAxis2(水平)=12.
            kCGScrollWheelEventDeltaAxis1=kCGScrollWheelEventDeltaAxis1,
            kCGScrollWheelEventDeltaAxis2=kCGScrollWheelEventDeltaAxis2,
            CGAssociateMouseAndMouseCursorPosition=CGAssociateMouseAndMouseCursorPosition,
            CGWarpMouseCursorPosition=CGWarpMouseCursorPosition,
            CGDisplayHideCursor=CGDisplayHideCursor,
            CGDisplayShowCursor=CGDisplayShowCursor,
            CGEventCreate=CGEventCreate,
            kCFRunLoopDefaultMode=kCFRunLoopDefaultMode,
        )

    # ---------- 输入接管状态 ----------
    def _active_displays(self) -> list[int]:
        """列出所有活动显示器的 ID.

        CGDisplayHideCursor 只对传入的那块 display 生效, 只藏主屏的话,
        鼠标落在另一块屏上时指针照样可见 —— 这正是"切到 Windows 后
        Mac 指针还在"的根因. 所以必须逐屏隐藏.
        """
        ids: list[int] = []
        try:
            from Quartz import CGGetActiveDisplayList
            # pyobjc 的包装: (maxDisplays, None, None) -> (err, (ids...), count)
            result = CGGetActiveDisplayList(32, None, None)
            if isinstance(result, tuple) and len(result) >= 2:
                got = result[1]
                if isinstance(got, (tuple, list)):
                    ids = [int(x) for x in got]
        except Exception:
            log.debug("CGGetActiveDisplayList failed", exc_info=True)
        if not ids:
            try:
                from AppKit import NSScreen
                for screen in NSScreen.screens():
                    num = screen.deviceDescription().get("NSScreenNumber")
                    if num is not None:
                        ids.append(int(num))
            except Exception:
                log.debug("NSScreen fallback failed", exc_info=True)
        if not ids:
            try:
                ids = [int(self._q["CGMainDisplayID"]())]
            except Exception:
                ids = []
        return ids

    def _cursor_position(self) -> tuple[float, float] | None:
        """当前光标位置 (屏幕坐标)."""
        try:
            pt = self._q["CGEventGetLocation"](self._q["CGEventCreate"](None))
            return (float(pt.x), float(pt.y))
        except Exception:
            return None

    def _hide_cursors(self) -> None:
        """隐藏所有显示器上的光标 (逐屏成对调用)."""
        if self._cursor_hidden or self._q is None:
            return
        hidden: list[int] = []
        for did in self._active_displays():
            try:
                self._q["CGDisplayHideCursor"](did)
                hidden.append(did)
            except Exception:
                log.debug("hide cursor on %s failed", did, exc_info=True)
        if hidden:
            self._hidden_displays = hidden
            self._cursor_hidden = True
            log.info("cursor hidden on displays %s", hidden)

    def _show_cursors(self) -> None:
        """恢复所有被隐藏的光标 (与隐藏时一一对应)."""
        if not self._cursor_hidden or self._q is None:
            return
        for did in (self._hidden_displays or self._active_displays()):
            try:
                self._q["CGDisplayShowCursor"](did)
            except Exception:
                log.debug("show cursor on %s failed", did, exc_info=True)
        self._hidden_displays = []
        self._cursor_hidden = False

    def _lock_cursor(self) -> None:
        """把光标拉回锁定位置.

        解耦 + 隐藏光标在部分 macOS 版本上仍会被系统绕过 (指针照常显示
        和移动). 这里再兜一层: 只要本机处于"让出焦点"状态, 就把光标
        拉回切换时的位置, 让本机指针彻底钉住不动.
        """
        if not self._swallow or self._q is None or self._lock_pos is None:
            return
        pos = self._cursor_position()
        if pos is None:
            return
        lx, ly = self._lock_pos
        if abs(pos[0] - lx) > 2 or abs(pos[1] - ly) > 2:
            try:
                self._q["CGWarpMouseCursorPosition"]((lx, ly))
            except Exception:
                log.debug("lock cursor failed", exc_info=True)

    def set_swallow(self, enabled: bool) -> None:
        """切换输入接管.

        焦点在对端时, 必须**解耦**物理鼠标与屏幕光标, 否则即使 CGEventTap
        吞掉了事件, macOS 仍会在更低层移动本机光标 —— 这就是「切到 Windows
        后 Mac 光标还在动」的根因. 解耦后物理鼠标照常产生 delta 事件供转发,
        而光标锁在原地不动. 切回本机时恢复耦合, 光标才会重新响应.

        另外把**所有屏幕**上的光标都隐藏掉, 并记住切换时的位置:
        切回来时原样恢复, 用户不会看到指针"跳到屏幕中间"。
        """
        changed = self._swallow != enabled
        super().set_swallow(enabled)
        # 每次焦点变化都清空边缘推力、解除武装并冷却, 防止刚切过去就被
        # 上一次的推力立刻切回来. 重新武装要等光标深入屏幕内部(见检测处).
        self._span_push = 0
        self._span_armed = False
        self._span_gate_until = time.monotonic() + SPAN_SWITCH_COOLDOWN
        # 跨屏边缘检测只能在 CGEventTap 回调里读缓存尺寸, 而本机持有焦点时
        # _forward() 不调用, 缓存不会刷新. 焦点切换发生在后台线程, 在这里
        # 同步一次屏幕尺寸, 保证分辨率变化后边缘位置仍然准确.
        try:
            self._screen = self.screen_size()
        except Exception:
            log.debug("refresh screen size failed", exc_info=True)
        if self._q is None:
            return
        q = self._q
        if enabled:
            # 记录离开时的光标位置: 解耦后光标停在这里, 切回本机时原样恢复.
            pos = self._cursor_position()
            if pos is not None:
                self._lock_pos = pos
            # 三重保险锁住本机光标: 解耦(物理鼠标不再驱动光标) + 隐藏
            # 所有屏上的光标 + 转发线程每帧把光标拉回锁定位置.
            try:
                q["CGAssociateMouseAndMouseCursorPosition"](False)
            except Exception:
                log.debug("disassociate mouse failed", exc_info=True)
            self._hide_cursors()
        else:
            # 恢复耦合与光标显示, 否则切回本机后光标永远不动/看不见.
            try:
                q["CGAssociateMouseAndMouseCursorPosition"](True)
            except Exception:
                log.debug("re-associate mouse failed", exc_info=True)
            self._show_cursors()
            pos = self._lock_pos
            if pos is not None:
                try:
                    q["CGWarpMouseCursorPosition"]((float(pos[0]), float(pos[1])))
                except Exception:
                    log.debug("warp back failed", exc_info=True)

    # ---------- 生命周期 ----------
    def run(self) -> None:
        q = self._q

        def callback(proxy, type_, event, refcon):
            # CGEventTap 回调由系统在输入派发链上同步调用: 这里抛出的任何
            # 异常都会冒泡到 CFRunLoopRun, 导致整个 run() 退出、键鼠引擎永久
            # 失效(表现为「切到对端后键鼠突然全部失灵」). 因此必须兜底:
            # 单个事件处理失败只放行该事件, 绝不让引擎挂掉.
            try:
                return self._on_native_event(type_, event)
            except Exception:
                log.exception("event callback failed, passing event through (type=%s)", type_)
                return event

        tap = q["CGEventTapCreate"](
            q["kCGHIDEventTap"], q["kCGHeadInsertEventTap"],
            q["kCGEventTapOptionDefault"], q["CGEventMaskForAllEvents"],
            callback, None,
        )
        if tap is None:
            raise PermissionError(
                "无法创建 CGEventTap。请在 系统设置 → 隐私与安全性 → 辅助功能 "
                "中为本程序(或运行它的终端/Python)授予权限。"
            )
        self._tap = tap
        self._forwarder.start()
        source = q["CFMachPortCreateRunLoopSource"](None, tap, 0)
        self._runloop = q["CFRunLoopGetCurrent"]()
        q["CFRunLoopAddSource"](self._runloop, source, q["kCFRunLoopDefaultMode"])
        q["CGEventTapEnable"](tap, True)
        log.info("CGEventTap running, hotkey=%s", self.config.get("hotkey"))
        q["CFRunLoopRun"]()

    def stop(self) -> None:
        self._swallow = False          # 立即放行, 退出途中不再吞输入
        # 必须恢复物理鼠标与光标的耦合: 否则程序退出后光标永远不动.
        if self._q is not None:
            try:
                self._q["CGAssociateMouseAndMouseCursorPosition"](True)
            except Exception:
                pass
            # 恢复所有被隐藏的光标: 只恢复主屏的话, 另一块屏上的指针
            # 会永久消失.
            self._show_cursors()
        self._forwarder.stop()
        if self._tap is not None:
            try:
                self._q["CGEventTapEnable"](self._tap, False)
            except Exception:
                pass
        if self._runloop is not None:
            try:
                self._q["CFRunLoopStop"](self._runloop)
            except Exception:
                pass

    # ---------- 跨屏协同: 边缘穿越检测 ----------
    def _span_check_edge(self, type_, event) -> None:
        """本机持有焦点时检测鼠标是否顶到拼接边缘并继续往外推.

        只在 CGEventTap 回调里读事件字段 + 入队, 不做任何 I/O / 网络 /
        日志. 屏幕尺寸用转发线程缓存的值, 绝不在回调里查询 Quartz.
        """
        if not self._span_enabled or time.monotonic() < self._span_gate_until:
            return
        q = self._q
        if type_ not in (q["kCGEventMouseMoved"], q["kCGEventLeftMouseDragged"],
                         q["kCGEventRightMouseDragged"], q["kCGEventOtherMouseDragged"]):
            return
        pt = q["CGEventGetLocation"](event)
        dx = int(q["CGEventGetIntegerValueField"](event, q["kCGMouseEventDeltaX"]))
        dy = int(q["CGEventGetIntegerValueField"](event, q["kCGMouseEventDeltaY"]))
        w, h = self._screen
        pos = self._span_position
        if pos == "right":
            outward, at_edge, u, step = dx > 0, pt.x >= w - 2, pt.y / h, dx
            inside = pt.x < w - SPAN_REARM_DISTANCE
        elif pos == "left":
            outward, at_edge, u, step = dx < 0, pt.x <= 1, pt.y / h, -dx
            inside = pt.x > SPAN_REARM_DISTANCE
        elif pos == "top":
            outward, at_edge, u, step = dy < 0, pt.y <= 1, pt.x / w, -dy
            inside = pt.y > SPAN_REARM_DISTANCE
        else:  # bottom
            outward, at_edge, u, step = dy > 0, pt.y >= h - 2, pt.x / w, dy
            inside = pt.y < h - SPAN_REARM_DISTANCE

        # 武装闩锁: 刚切到本机时光标停在交界边缘内侧, 此时若用户随手
        # 往外推一下就会立刻切回对端(日志里 0.16s 横跳就是这么来的).
        # 必须先往屏幕内部移动足够距离才重新武装 —— 这是"意图"判断.
        if not self._span_armed:
            if inside:
                self._span_armed = True
            else:
                self._span_push = 0
                return
        if not (outward and at_edge):
            self._span_push = 0
            return
        self._span_push += max(0, step)
        if self._span_push >= SPAN_EDGE_PUSH:
            self._span_push = 0
            self._span_armed = False
            self._span_gate_until = time.monotonic() + SPAN_SWITCH_COOLDOWN
            self._forwarder.submit({
                "t": SPAN_CROSS, "target": self._peer_name,
                "u": max(0.0, min(1.0, u)),
            })

    def warp_to_edge(self, position: str, u: float, incoming: bool = True) -> None:
        """跨屏模式: 焦点切回本机时, 把光标放到靠近对端的边缘内侧."""
        if not self._span_enabled or self._q is None:
            return
        w, h = self.screen_size()
        margin = SPAN_ENTRY_MARGIN
        pos = normalize_span_position(position)
        if pos == "right":
            x, y = w - margin, u * h
        elif pos == "left":
            x, y = margin, u * h
        elif pos == "top":
            x, y = u * w, margin
        else:
            x, y = u * w, h - margin
        self._q["CGWarpMouseCursorPosition"]((float(x), float(y)))
        # 锁定位置同步更新: 下次让出焦点时, 光标要钉在新的落点上.
        self._lock_pos = (float(x), float(y))

    # ---------- 转发线程 ----------
    def _screen_dimensions(self) -> tuple[int, int]:
        # 在转发线程里查询, 绝不在 CGEventTap 回调里调用 Quartz.
        now = time.monotonic()
        if now - self._screen_ts > 5.0:
            try:
                self._screen = self.screen_size()
            except Exception:
                pass
            self._screen_ts = now
        return self._screen

    def _forward(self, event: dict) -> None:
        if event.get("t") == "mouse" and event.get("action") == "move":
            # 本机让出焦点时, 每帧把光标钉回锁定位置 (兜底: 某些系统版本
            # 上解耦 + 隐藏仍会被绕过, 指针会照常显示和移动).
            self._lock_cursor()
            w, h = self._screen_dimensions()
            event = dict(event, sw=w, sh=h)
        self.on_event(event)

    # ---------- CGEventTap 回调: 只做入队, 零阻塞 ----------
    def _on_native_event(self, type_, event):
        """返回 event 表示放行, 返回 None 表示吞掉. 不得做任何 I/O."""
        q = self._q
        flags = int(q["CGEventGetFlags"](event))
        mods = {
            "shift": bool(flags & FLAG_SHIFT),
            "ctrl": bool(flags & FLAG_CTRL),
            "alt": bool(flags & FLAG_ALT),
            "cmd": bool(flags & FLAG_CMD),
        }

        # 热键检测 (任意时刻生效): 只置事件, DDC 命令在独立线程执行
        if type_ == q["kCGEventKeyDown"]:
            code = int(q["CGEventGetIntegerValueField"](event, q["kCGKeyboardEventKeycode"]))
            name = mac_code_to_name(code)
            if (name and name == self._hotkey_key
                    and all(mods.get(m) for m in self._hotkey_mods)):
                self._forwarder.submit({"t": HOTKEY})
                return None

        # 修饰键的按下/抬起通过 FlagsChanged 体现
        if type_ == q["kCGEventFlagsChanged"]:
            code = int(q["CGEventGetIntegerValueField"](event, q["kCGKeyboardEventKeycode"]))
            mod = MOD_KEYCODE.get(code)
            # 只有焦点在对端 (需要转发) 时才把修饰键变化送过去;
            # 原实现写成 not self._swallow, 导致对端永远收不到修饰键.
            if mod and self._swallow:
                base = mod.replace("right", "")
                changed = bool(flags & MOD_FLAG.get(base, 0)) != bool(
                    self._last_flags & MOD_FLAG.get(base, 0)
                )
                if changed:
                    self._forwarder.submit({
                        "t": "key", "name": mod,
                        "down": bool(flags & MOD_FLAG.get(base, 0)),
                        "mods": mods,
                    })
            self._last_flags = flags
            return None if self._swallow else event

        if not self._swallow and self._span_enabled:
            # 跨屏模式: 本机持有焦点时, 鼠标照常本机使用, 同时只读检测
            # 是否顶到拼接边缘. 检测不做 I/O, 事件原样放行不阻塞输入.
            self._span_check_edge(type_, event)
            return event

        if self._swallow:
            # 焦点在对端: 吞掉所有本地事件, 同时把事件异步转发过去
            if type_ in (q["kCGEventKeyDown"], q["kCGEventKeyUp"]):
                code = int(q["CGEventGetIntegerValueField"](event, q["kCGKeyboardEventKeycode"]))
                name = mac_code_to_name(code)
                if name:
                    self._forwarder.submit({
                        "t": "key", "name": name,
                        "down": type_ == q["kCGEventKeyDown"], "mods": mods,
                    })
                return None
            if type_ in (q["kCGEventMouseMoved"], q["kCGEventLeftMouseDragged"],
                         q["kCGEventRightMouseDragged"], q["kCGEventOtherMouseDragged"]):
                # 相对位移模式: 只传「移动了多少」(dx,dy), 不传绝对坐标.
                # 对端用相对注入累加, 光标能到任意边缘; 本端光标则被锁定在
                # 屏幕中心, 不会因为物理鼠标顶到边缘而无法继续移动.
                dx = int(q["CGEventGetIntegerValueField"](event, q["kCGMouseEventDeltaX"]))
                dy = int(q["CGEventGetIntegerValueField"](event, q["kCGMouseEventDeltaY"]))
                if dx or dy:
                    self._forwarder.submit({
                        "t": "mouse", "action": "move", "dx": dx, "dy": dy,
                    })
                return None
            # 鼠标按下/抬起: 用常量而非魔法数字, 与上面的拖动判断同源,
            # 避免某个类型漏登记后落到裸数字分支造成不一致.
            click_types = {
                q["kCGEventLeftMouseDown"]: ("left", True),
                q["kCGEventLeftMouseUp"]: ("left", False),
                q["kCGEventRightMouseDown"]: ("right", True),
                q["kCGEventRightMouseUp"]: ("right", False),
                q["kCGEventOtherMouseDown"]: ("middle", True),
                q["kCGEventOtherMouseUp"]: ("middle", False),
            }
            if type_ in click_types:
                button, down = click_types[type_]
                pt = q["CGEventGetLocation"](event)
                self._forwarder.submit({
                    "t": "mouse", "action": "click", "button": button,
                    "down": down, "x": int(pt.x), "y": int(pt.y),
                })
                return None
            if type_ == q["kCGEventScrollWheel"]:
                # 垂直滚轮在 DeltaAxis1, 水平在 DeltaAxis2 (实测字段 11/12).
                # 旧代码用裸 9/10, 那两个字段与滚动无关, 恒为 0 -> 滚轮失效.
                dy = int(q["CGEventGetIntegerValueField"](
                    event, q["kCGScrollWheelEventDeltaAxis1"]))
                dx = int(q["CGEventGetIntegerValueField"](
                    event, q["kCGScrollWheelEventDeltaAxis2"]))
                if dx or dy:
                    self._forwarder.submit({
                        "t": "mouse", "action": "scroll", "dx": dx, "dy": dy,
                    })
                return None
            return None

        return event

    # ---------- 注入 ----------
    def inject_key(self, name: str, down: bool, mods: dict[str, bool]) -> None:
        q = self._q
        code = name_to_mac_code(name)
        if code is None:
            log.debug("unmapped key: %s", name)
            return
        ev = q["CGEventCreateKeyboardEvent"](None, code, bool(down))
        flags = 0
        for key, flag in MOD_FLAG.items():
            if mods.get(key) or mods.get("right" + key):
                flags |= flag
        q["CGEventSetFlags"](ev, flags)
        q["CGEventPost"](q["kCGHIDEventTap"], ev)

    def inject_mouse(self, action: str, x: int = 0, y: int = 0,
                     button: str = "left", down: bool = True,
                     dx: int = 0, dy: int = 0) -> None:
        q = self._q
        if action == "move":
            w, h = self.screen_size()
            ev = q["CGEventCreateMouseEvent"](None, q["kCGEventMouseMoved"],
                                              (max(0, min(x, w)), max(0, min(y, h))),
                                              q["kCGMouseButtonLeft"])
            q["CGEventPost"](q["kCGHIDEventTap"], ev)
        elif action == "click":
            typ = MOUSE_DOWN_TYPE.get(button, 1) if down else MOUSE_UP_TYPE.get(button, 2)
            ev = q["CGEventCreateMouseEvent"](None, typ, (x, y),
                                              MOUSE_BUTTON.get(button, 0))
            q["CGEventPost"](q["kCGHIDEventTap"], ev)
        elif action == "scroll":
            # 跨端约定: dy>0=向上, dx>0=向右 (与 Windows WHEEL_DELTA 一致).
            # Quartz 的 wheel1 正值同样是向上, 故不再取反; 单位用 Line
            # 表示「格」, 旧代码用 Pixel 且取反, 导致滚 1 格只动 1 像素且反向.
            ev = q["CGEventCreateScrollWheelEvent"](
                None, q["kCGScrollEventUnitLine"], 2, dy, dx
            )
            q["CGEventPost"](q["kCGHIDEventTap"], ev)

    # ---------- 剪贴板 ----------
    def get_clipboard_text(self) -> str | None:
        try:
            return subprocess.check_output(["pbpaste"], text=True, timeout=3)
        except Exception:
            return None

    def set_clipboard_text(self, text: str) -> None:
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
        except Exception as exc:
            log.warning("pbcopy failed: %s", exc)

    def get_clipboard_files(self) -> list[str]:
        try:
            from AppKit import NSPasteboard, NSFilenamesPboardType
            pb = NSPasteboard.generalPasteboard()
            items = pb.propertyListForType_(NSFilenamesPboardType)
            return list(items) if items else []
        except Exception:
            return []

    def set_clipboard_files(self, paths: list[str]) -> None:
        try:
            from AppKit import NSPasteboard, NSFilenamesPboardType
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            pb.setPropertyList_forType_(paths, NSFilenamesPboardType)
        except Exception as exc:
            log.warning("set clipboard files failed: %s", exc)

    def screen_size(self) -> tuple[int, int]:
        """鼠标当前所在显示器的尺寸.

        Mac 上可能同时接着多块屏 (内置 + 外接). 跨屏边缘检测必须按
        "鼠标实际在哪块屏上"来算, 固定用主屏尺寸会把边缘算错 ——
        表现为鼠标明明滑到屏幕边缘却不切换, 或者在屏幕中间就误触发.
        """
        q = self._q
        try:
            pt = self._cursor_position()
            if pt is not None:
                for did in self._active_displays():
                    b = q["CGDisplayBounds"](did)
                    ox, oy = b.origin.x, b.origin.y
                    w, h = b.size.width, b.size.height
                    if w <= 0 or h <= 0:
                        continue
                    if ox <= pt[0] < ox + w and oy <= pt[1] < oy + h:
                        return int(w), int(h)
        except Exception:
            log.debug("screen size by cursor failed", exc_info=True)
        bounds = q["CGDisplayBounds"](q["CGMainDisplayID"]())
        return int(bounds.size.width), int(bounds.size.height)
