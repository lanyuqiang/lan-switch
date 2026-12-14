"""Windows 平台后端: 低级 Hook 捕获/注入, 剪贴板, ControlMyMonitor DDC.

安全约束 (改动本文件时务必遵守)
--------------------------------
WH_KEYBOARD_LL / WH_MOUSE_LL 的回调由系统在**输入事件派发链上同步调用**:
回调不返回, 该事件以及后续所有键鼠事件都不会送达任何程序, 表现为整个桌面
卡死. 因此 _keyboard_proc / _mouse_proc 里只允许:

    读取结构体字段 -> 构造轻量 dict -> InputForwarder.submit() -> return

严禁出现 socket / JSON 编码 / logging / subprocess / screen_size /
GetClipboard 等调用, 也不允许在队列满时阻塞等待. 真正的网络发送、热键
动作 (DDC 命令) 一律在 inputqueue 的后台线程执行.

另外, 64 位 Windows 上 HANDLE/HGLOBAL/HHOOK/指针都是 8 字节, 而 ctypes
默认 restype 是 c_int (4 字节), 不显式声明会截断指针, 导致剪贴板读写崩溃、
钩子卸载失败. 下面统一声明所有 Win32 函数签名.
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

from .base import (
    PlatformBackend, normalize_span_position,
    SPAN_EDGE_PUSH, SPAN_SWITCH_COOLDOWN, SPAN_REARM_DISTANCE, SPAN_ENTRY_MARGIN,
)
from inputqueue import HOTKEY, SPAN_CROSS, InputForwarder
from keymap import name_to_win_vk, win_vk_to_name

log = logging.getLogger("platform.win")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
HC_ACTION = 0
PM_NOREMOVE = 0x0000
WM_QUIT = 0x0012

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x020A, 0x020E

VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
VK_LWIN, VK_RWIN = 0x5B, 0x5C

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
WHEEL_DELTA = 120

CF_UNICODETEXT = 13
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002

# 所有由 SendInput 注入的事件都带这个标记; 自己的钩子看到后直接放行,
# 杜绝「注入 -> 捕获 -> 再转发 -> 对端注入」的事件回环风暴.
INJECT_MAGIC = 0x4C535731  # "LSW1"

HANDLE = ctypes.c_void_p


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_void_p),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD), ("pt", wintypes.POINT),
        ("fNC", wintypes.BOOL), ("fWide", wintypes.BOOL),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_int, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
)

# ---------- 64 位安全的 Win32 签名声明 ----------
# 不声明 restype 时 ctypes 用 c_int, 在 x64 上会把 8 字节句柄/指针截成
# 4 字节: 剪贴板 GlobalLock 访问错误地址、UnhookWindowsHookEx 卸载失败.
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, HANDLE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = HANDLE
user32.UnhookWindowsHookEx.argtypes = [HANDLE]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.CallNextHookEx.argtypes = [HANDLE, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = wintypes.LPARAM
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int       # 可为 -1 (错误) / 0 (WM_QUIT)
user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT]
user32.PeekMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = wintypes.LPARAM
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = ctypes.c_short
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
# 跨屏协同: 读光标位置判断"是否顶到拼接边缘", 写光标位置用于焦点进入时
# 把它放到边缘内侧. 只在网络线程(注入时)调用, 绝不在低级钩子回调里调用.
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, HANDLE]
user32.SetClipboardData.restype = HANDLE

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = HANDLE
kernel32.GlobalFree.argtypes = [HANDLE]
kernel32.GlobalFree.restype = HANDLE
kernel32.GlobalLock.argtypes = [HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalSize.argtypes = [HANDLE]
kernel32.GlobalSize.restype = ctypes.c_size_t


class WinBackend(PlatformBackend):
    name = "windows"

    def __init__(self, config, on_event, on_hotkey, on_span_cross=None):
        super().__init__(config, on_event, on_hotkey)
        display = config.get("display", {})
        self._span_enabled = str(display.get("mode", "builtin")).lower() == "span"
        self._span_position = normalize_span_position(display.get("span_position"))
        self._peer_name = config.get("peer_name", "mac")
        self._span_push = 0
        self._span_gate_until = 0.0
        # 与 Mac 端对称的武装闩锁: 切换后光标停在交界边缘, 必须先深入
        # 本机屏幕内部才会重新武装边缘检测.
        self._span_armed = False
        self.on_span_cross = on_span_cross
        self._hooks: list = []
        self._hook_refs: list = []
        hotkey = config.get("hotkey", "ctrl+alt+f12")
        parts = hotkey.lower().split("+")
        self._hotkey_mods = set(parts[:-1])
        self._hotkey_key = parts[-1] if parts else None
        self._running = False
        self._stopped = False
        self._tid = 0
        self._mod_state: dict[str, bool] = {}
        self._forwarder = InputForwarder(
            send=self._forward,
            on_hotkey=on_hotkey,
            maxsize=512,
            move_interval=0.016,     # 鼠标移动最多 ~60fps
            on_span_cross=on_span_cross,
        )
        self._screen = self.screen_size()
        self._screen_ts = time.monotonic()

    # ---------- 跨屏协同 ----------
    def set_swallow(self, enabled: bool) -> None:
        changed = self._swallow != enabled
        super().set_swallow(enabled)
        if changed:
            self._span_push = 0
            self._span_armed = False
            self._span_gate_until = time.monotonic() + SPAN_SWITCH_COOLDOWN

    def _span_check_exit(self, dx: int, dy: int) -> None:
        """Mac 正在控制本机时, 检测鼠标是否顶到拼接边缘并继续往 Mac 方向推.

        在 inject_mouse 里调用, 属于网络线程而非低级钩子回调, 因此可以查询
        GetCursorPos. 方向语义与 Mac 端一致, 都是「对端在我哪侧」(本机视角):
          right  -> Mac 在 Windows 右侧, 交界是 Windows 右边缘, 回 Mac 需 dx>0
          left   -> Mac 在 Windows 左侧, 交界是 Windows 左边缘, 回 Mac 需 dx<0
          top    -> Mac 在 Windows 上方, 交界是 Windows 上边缘, 回 Mac 需 dy<0
          bottom -> Mac 在 Windows 下方, 交界是 Windows 下边缘, 回 Mac 需 dy>0
        注: 同一物理布局下两端填相反值(Mac 填 left 则 Windows 填 right).
        """
        if not self._span_enabled or time.monotonic() < self._span_gate_until:
            return
        pt = POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return
        w, h = self.screen_size()
        pos = self._span_position
        if pos == "right":
            toward, at_edge, u, step = dx > 0, pt.x >= w - 2, pt.y / h, dx
            inside = pt.x < w - SPAN_REARM_DISTANCE
        elif pos == "left":
            toward, at_edge, u, step = dx < 0, pt.x <= 1, pt.y / h, -dx
            inside = pt.x > SPAN_REARM_DISTANCE
        elif pos == "top":
            toward, at_edge, u, step = dy < 0, pt.y <= 1, pt.x / w, -dy
            inside = pt.y > SPAN_REARM_DISTANCE
        else:  # bottom
            toward, at_edge, u, step = dy > 0, pt.y >= h - 2, pt.x / w, dy
            inside = pt.y < h - SPAN_REARM_DISTANCE

        # 与 Mac 端对称: 刚切到本机时光标停在交界边缘内侧, 必须先往
        # 屏幕内部移动足够距离才重新武装, 否则一推就切回去来回横跳.
        if not self._span_armed:
            if inside:
                self._span_armed = True
            else:
                self._span_push = 0
                return
        if not (toward and at_edge):
            self._span_push = 0
            return
        self._span_push += max(0, step)
        if self._span_push >= SPAN_EDGE_PUSH:
            self._span_push = 0
            self._span_armed = False
            self._span_gate_until = time.monotonic() + SPAN_SWITCH_COOLDOWN
            self.on_span_cross({"t": SPAN_CROSS, "target": self._peer_name,
                                "u": max(0.0, min(1.0, u))})

    def warp_to_edge(self, position: str, u: float, incoming: bool = True) -> None:
        """焦点切回本机时, 把光标放到靠近对端的边缘内侧."""
        if not self._span_enabled:
            return
        w, h = self.screen_size()
        margin = SPAN_ENTRY_MARGIN
        pos = normalize_span_position(position)
        # 本机视角: 对端在我右侧 -> 交界在我右边缘 -> 光标落右边缘内侧.
        if pos == "right":
            x, y = w - margin, u * h
        elif pos == "left":
            x, y = margin, u * h
        elif pos == "top":
            x, y = u * w, margin
        else:
            x, y = u * w, h - margin
        user32.SetCursorPos(int(max(0, min(x, w - 1))), int(max(0, min(y, h - 1))))

    # ---------- 生命周期 ----------
    def run(self) -> None:
        if self._stopped:
            return
        kb = HOOKPROC(self._keyboard_proc)
        ms = HOOKPROC(self._mouse_proc)
        self._hook_refs.extend([kb, ms])
        self._forwarder.start()
        h1 = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb, None, 0)
        h2 = user32.SetWindowsHookExW(WH_MOUSE_LL, ms, None, 0)
        if not h1 or not h2:
            # 只装上一个也要卸掉, 否则残留钩子会继续吞系统输入.
            if h1:
                user32.UnhookWindowsHookEx(h1)
            if h2:
                user32.UnhookWindowsHookEx(h2)
            self._forwarder.stop()
            raise ctypes.WinError(ctypes.get_last_error())
        self._hooks.extend([h1, h2])
        self._running = True
        self._tid = kernel32.GetCurrentThreadId()
        log.info("low-level hooks installed, hotkey=%s", self.config.get("hotkey"))

        msg = wintypes.MSG()
        # 强制创建线程消息队列, 保证 stop() 的 PostThreadMessageW 一定成功,
        # 否则 GetMessageW 可能永久阻塞, 钩子线程无法退出.
        user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, PM_NOREMOVE)
        while self._running:
            ret = user32.GetMessageW(ctypes.byref(msg), 0, 0, 0)
            if ret <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        log.info("hook message loop ended")

    def stop(self) -> None:
        self._stopped = True
        self._running = False
        self._swallow = False          # 立即放行, 绝不在退出途中继续吞输入
        self._forwarder.stop()
        for h in self._hooks:
            user32.UnhookWindowsHookEx(h)
        self._hooks.clear()
        if self._tid:
            try:
                user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass

    def _mods(self) -> dict[str, bool]:
        # GetKeyState 是纯内存状态查询, 不阻塞; 修饰键必须在事件发生的
        # 这一刻读取, 放到后台线程会拿到错误状态.
        return {
            "shift": user32.GetKeyState(VK_SHIFT) < 0,
            "ctrl": user32.GetKeyState(VK_CONTROL) < 0,
            "alt": user32.GetKeyState(VK_MENU) < 0,
            "cmd": user32.GetKeyState(VK_LWIN) < 0 or user32.GetKeyState(VK_RWIN) < 0,
        }

    # ---------- 钩子回调: 只做入队, 零阻塞 ----------
    def _keyboard_proc(self, nCode, wParam, lParam):
        if nCode == HC_ACTION:
            data = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if int(data.dwExtraInfo or 0) == INJECT_MAGIC:
                return user32.CallNextHookEx(None, nCode, wParam, lParam)
            vk = int(data.vkCode)
            name = win_vk_to_name(vk)
            down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN)
            mods = self._mods()

            if down and name and name == self._hotkey_key and all(
                mods.get(m) for m in self._hotkey_mods
            ):
                self._forwarder.submit({"t": HOTKEY})
                return 1

            if self._swallow and name:
                self._forwarder.submit({
                    "t": "key", "name": name, "down": down, "mods": mods,
                })
                return 1
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _mouse_proc(self, nCode, wParam, lParam):
        if nCode == HC_ACTION:
            data = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if int(data.dwExtraInfo or 0) == INJECT_MAGIC:
                return user32.CallNextHookEx(None, nCode, wParam, lParam)
            if self._swallow:
                if wParam == WM_MOUSEMOVE:
                    self._forwarder.submit({
                        "t": "mouse", "action": "move",
                        "x": int(data.pt.x), "y": int(data.pt.y),
                    })
                    return 1
                if wParam in (WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN,
                              WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP):
                    button = {
                        WM_LBUTTONDOWN: "left", WM_LBUTTONUP: "left",
                        WM_RBUTTONDOWN: "right", WM_RBUTTONUP: "right",
                        WM_MBUTTONDOWN: "middle", WM_MBUTTONUP: "middle",
                    }[wParam]
                    down = wParam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN)
                    self._forwarder.submit({
                        "t": "mouse", "action": "click", "button": button,
                        "down": down, "x": int(data.pt.x), "y": int(data.pt.y),
                    })
                    return 1
                if wParam in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
                    delta = int(data.mouseData) >> 16
                    if wParam == WM_MOUSEWHEEL:
                        self._forwarder.submit({
                            "t": "mouse", "action": "scroll", "dx": 0,
                            "dy": delta // WHEEL_DELTA,
                        })
                    else:
                        self._forwarder.submit({
                            "t": "mouse", "action": "scroll",
                            "dx": delta // WHEEL_DELTA, "dy": 0,
                        })
                    return 1
        return user32.CallNextHookEx(None, nCode, wParam, lParam)

    # ---------- 转发线程 ----------
    def _screen_dimensions(self) -> tuple[int, int]:
        # 分辨率变化很少见, 每 5 秒刷新一次; 绝不在钩子回调里查询.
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
            w, h = self._screen_dimensions()
            event = dict(event, sw=w, sh=h)
        self.on_event(event)

    # ---------- 注入 ----------
    def _send_inputs(self, inputs: list[INPUT]) -> None:
        n = len(inputs)
        arr = (INPUT * n)(*inputs)
        user32.SendInput(n, arr, ctypes.sizeof(INPUT))

    MOD_TO_VK = {
        "shift": VK_SHIFT, "rightshift": VK_SHIFT,
        "ctrl": VK_CONTROL, "rightctrl": VK_CONTROL,
        "alt": VK_MENU, "rightalt": VK_MENU,
        "cmd": VK_LWIN, "rightcmd": VK_LWIN,
    }

    def inject_key(self, name: str, down: bool, mods: dict[str, bool]) -> None:
        vk = name_to_win_vk(name)
        if vk is None:
            log.debug("unmapped key: %s", name)
            return

        # 修饰键状态机: 只在状态变化时按下/释放, 避免重复注入
        events: list[INPUT] = []
        for mod_name, mod_vk in (("shift", VK_SHIFT), ("ctrl", VK_CONTROL),
                                 ("alt", VK_MENU), ("cmd", VK_LWIN)):
            want = bool(mods.get(mod_name) or mods.get("right" + mod_name))
            current = self._mod_state.get(mod_name, False)
            if want != current:
                events.append(INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(
                    ki=KEYBDINPUT(wVk=mod_vk, wScan=0,
                                  dwFlags=0 if want else KEYEVENTF_KEYUP,
                                  time=0, dwExtraInfo=INJECT_MAGIC))))
                self._mod_state[mod_name] = want

        # 若目标键本身就是修饰键, 上面的状态同步已经处理, 不再重复按下
        if name not in self.MOD_TO_VK:
            events.append(INPUT(type=INPUT_KEYBOARD, u=_INPUTUNION(
                ki=KEYBDINPUT(wVk=vk, wScan=0,
                              dwFlags=0 if down else KEYEVENTF_KEYUP,
                              time=0, dwExtraInfo=INJECT_MAGIC))))
        if events:
            self._send_inputs(events)

    def inject_mouse(self, action: str, x: int = 0, y: int = 0,
                     button: str = "left", down: bool = True,
                     dx: int = 0, dy: int = 0) -> None:
        if action == "move":
            # 相对位移模式(默认): dx/dy 是鼠标移动量, 直接相对移动光标.
            # 光标累加移动, 能到达屏幕任意边缘, 不受对端屏幕尺寸限制.
            if dx or dy:
                inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(
                    mi=MOUSEINPUT(dx=int(dx), dy=int(dy), mouseData=0,
                                  dwFlags=MOUSEEVENTF_MOVE,
                                  time=0, dwExtraInfo=INJECT_MAGIC)))
                self._send_inputs([inp])
                # 跨屏: 光标顶到交界边缘后继续往 Mac 方向推, 就切回去.
                # 放在注入之后, 此时 GetCursorPos 才是本次移动后的位置.
                self._span_check_exit(int(dx), int(dy))
            else:
                # 兼容旧端的绝对坐标 (x,y): 按本地屏幕尺寸归一化到 65535.
                w, h = self.screen_size()
                ax = int(max(0, min(x, w - 1)) * 65535 / max(1, w - 1))
                ay = int(max(0, min(y, h - 1)) * 65535 / max(1, h - 1))
                inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(
                    mi=MOUSEINPUT(dx=ax, dy=ay, mouseData=0,
                                  dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE,
                                  time=0, dwExtraInfo=INJECT_MAGIC)))
                self._send_inputs([inp])
        elif action == "click":
            flag = {
                ("left", True): MOUSEEVENTF_LEFTDOWN, ("left", False): MOUSEEVENTF_LEFTUP,
                ("right", True): MOUSEEVENTF_RIGHTDOWN, ("right", False): MOUSEEVENTF_RIGHTUP,
                ("middle", True): MOUSEEVENTF_MIDDLEDOWN, ("middle", False): MOUSEEVENTF_MIDDLEUP,
            }.get((button, down))
            if flag:
                inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(
                    mi=MOUSEINPUT(dx=0, dy=0, mouseData=0,
                                  dwFlags=flag, time=0, dwExtraInfo=INJECT_MAGIC)))
                self._send_inputs([inp])
        elif action == "scroll":
            if dy:
                inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(
                    mi=MOUSEINPUT(dx=0, dy=0, mouseData=(dy * WHEEL_DELTA) & 0xFFFFFFFF,
                                  dwFlags=MOUSEEVENTF_WHEEL, time=0,
                                  dwExtraInfo=INJECT_MAGIC)))
                self._send_inputs([inp])
            if dx:
                inp = INPUT(type=INPUT_MOUSE, u=_INPUTUNION(
                    mi=MOUSEINPUT(dx=0, dy=0, mouseData=(dx * WHEEL_DELTA) & 0xFFFFFFFF,
                                  dwFlags=MOUSEEVENTF_HWHEEL, time=0,
                                  dwExtraInfo=INJECT_MAGIC)))
                self._send_inputs([inp])

    # ---------- 剪贴板 ----------
    def get_clipboard_text(self) -> str | None:
        try:
            if not user32.OpenClipboard(0):
                return None
            try:
                h = user32.GetClipboardData(CF_UNICODETEXT)
                if not h:
                    return None
                size = kernel32.GlobalSize(h)
                ptr = kernel32.GlobalLock(h)
                if not ptr or not size:
                    return None
                try:
                    # 先整块复制到 Python 内存再解码, 不对外部内存做无界
                    # wstring_at, 避免格式异常时越界读导致进程崩溃.
                    raw = ctypes.string_at(ptr, min(size, 1 << 20))
                finally:
                    kernel32.GlobalUnlock(h)
                return raw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0] or None
            finally:
                user32.CloseClipboard()
        except Exception:
            return None

    def set_clipboard_text(self, text: str) -> None:
        try:
            data = text.encode("utf-16-le") + b"\x00\x00"
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                kernel32.GlobalFree(h)
                return
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(h)
            if not user32.OpenClipboard(0):
                kernel32.GlobalFree(h)
                return
            ok = None
            try:
                user32.EmptyClipboard()
                ok = user32.SetClipboardData(CF_UNICODETEXT, h)
            finally:
                user32.CloseClipboard()
            # SetClipboardData 成功后句柄归系统所有, 不能再释放.
            if not ok:
                kernel32.GlobalFree(h)
        except Exception as exc:
            log.warning("set clipboard text failed: %s", exc)

    def get_clipboard_files(self) -> list[str]:
        try:
            if not user32.OpenClipboard(0):
                return []
            try:
                h = user32.GetClipboardData(CF_HDROP)
                if not h:
                    return []
                size = kernel32.GlobalSize(h)
                header_size = ctypes.sizeof(DROPFILES)
                if not size or size < header_size:
                    return []
                ptr = kernel32.GlobalLock(h)
                if not ptr:
                    return []
                try:
                    # 同样先复制到 Python 内存再解析, 全程有长度上限.
                    raw = ctypes.string_at(ptr, min(size, 1 << 20))
                finally:
                    kernel32.GlobalUnlock(h)
                drop = DROPFILES.from_buffer_copy(raw[:header_size])
                off = int(drop.pFiles)
                if not drop.fWide or off < header_size or off >= len(raw):
                    return []
                text = raw[off:].decode("utf-16-le", errors="ignore")
                result: list[str] = []
                for part in text.split("\x00"):
                    if not part:
                        if result:      # 列表以双 NUL 结尾
                            break
                        continue
                    if len(part) > 4096 or not part.strip("\ufffd"):
                        break
                    result.append(part)
                    if len(result) >= 1024:
                        break
                return result
            finally:
                user32.CloseClipboard()
        except Exception:
            return []

    def set_clipboard_files(self, paths: list[str]) -> None:
        try:
            header_size = ctypes.sizeof(DROPFILES)
            payload = b"".join(p.encode("utf-16-le") + b"\x00\x00" for p in paths) + b"\x00\x00"
            drop = DROPFILES(pFiles=header_size, pt=wintypes.POINT(0, 0), fNC=0, fWide=1)
            header = ctypes.string_at(ctypes.byref(drop), header_size)
            buf = header + payload
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(buf))
            if not h:
                return
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                kernel32.GlobalFree(h)
                return
            ctypes.memmove(ptr, buf, len(buf))
            kernel32.GlobalUnlock(h)
            if not user32.OpenClipboard(0):
                kernel32.GlobalFree(h)
                return
            ok = None
            try:
                user32.EmptyClipboard()
                ok = user32.SetClipboardData(CF_HDROP, h)
            finally:
                user32.CloseClipboard()
            if not ok:
                kernel32.GlobalFree(h)
        except Exception as exc:
            log.warning("set clipboard files failed: %s", exc)

    def switch_display(self, key: str) -> tuple[bool, str]:
        """显示器输入源切换.

        默认走内置 DDC (ddcwin, 不需要任何第三方 exe). 只有用户显式把
        display.mode 改成 "command", 或内置失败且填了外部命令时, 才回退
        到 ControlMyMonitor 命令行. 所有调用都在 App 的后台线程里.
        """
        display = self.config.get("display", {})
        if display.get("mode", "builtin") != "builtin":
            return super().switch_display(key)
        value_field = ("value_peer" if key == "command_to_peer"
                       else "value_local")
        label = "切到对端（Mac）" if key == "command_to_peer" else "切回本机（Windows）"
        value = display.get(value_field)
        fallback_cmd = display.get(key, "")
        if value is None or str(value).strip() == "":
            if fallback_cmd and str(fallback_cmd).strip():
                return super().switch_display(key)
            return False, (f"未填写「{label}的输入源值」。请点「探测显示器」"
                           "读取 VCP 60 当前值后填入，或把切换方式改为「外部命令」。")
        try:
            import ddcwin
            ok, detail = ddcwin.set_input_source(display.get("monitor", ""), value)
        except Exception as exc:
            ok, detail = False, f"内置 DDC 模块异常：{exc}"
        if ok:
            log.info("built-in DDC ok (%s): %s", key, detail)
            return True, detail
        log.warning("built-in DDC failed (%s): %s", key, detail)
        if fallback_cmd and str(fallback_cmd).strip():
            fb_ok, fb_detail = super().switch_display(key)
            if fb_ok:
                return True, fb_detail
            return False, f"内置 DDC 失败（{detail}）；外部命令也失败（{fb_detail}）"
        return False, detail

    def read_input_source(self, key: str = "") -> tuple[int | None, str]:
        """只读查询 VCP 0x60: 启动时给 Mac 判断屏幕实际在哪一端.

        只走内置 DDC, 绝不执行外部切换命令, 也不写 VCP. 读取失败返回
        (None, 原因), App 层会保持原焦点 / 本机键鼠不变.
        """
        try:
            import ddcwin
            return ddcwin.get_input_source(key)
        except Exception as exc:
            return None, f"内置 DDC 模块异常：{exc}"

    def screen_size(self) -> tuple[int, int]:
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
