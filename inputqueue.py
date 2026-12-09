"""平台无关的输入事件转发队列.

Windows 低级全局钩子 (WH_KEYBOARD_LL / WH_MOUSE_LL) 的回调由系统在输入事件
派发链上 *同步* 调用: 回调不返回, 该事件以及后续所有键鼠事件都不会送达任何
程序. 因此回调里绝对不能做 socket 发送、JSON 序列化、写日志、subprocess
等任何可能阻塞或耗时的工作, 否则整个桌面的输入会冻结 (表现为系统卡死).

本模块把「捕获」与「转发」彻底解耦:

  * 钩子回调只调用 submit(): 一次 deque.append 或 Queue.put_nowait,
    恒为非阻塞, 不获取可能竞争的锁, 不做任何 I/O.
  * 独立的转发线程负责节流/合并鼠标移动、异步执行热键动作、以及真正
    的网络发送. 即使 sendall 阻塞, 也只影响这个后台线程.

不依赖 ctypes / Win32 API, 因此可以在任意平台上做真实单元测试.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from typing import Callable

log = logging.getLogger("inputqueue")

HOTKEY = "hotkey"
# 跨屏协同: 鼠标滑到拼接边缘, 请求切换焦点. 与热键一样走独立低延迟通道,
# 绝不能被鼠标移动节流或 sendall 阻塞拖慢, 否则用户会觉得"滑不过去".
SPAN_CROSS = "span_cross"


class InputForwarder:
    """把输入事件从系统钩子回调异步转发给对端.

    submit() 的运行时间是可预测的常量级, 是唯一允许在钩子回调里调用的
    方法. 其余逻辑全部在 daemon 转发线程中执行.
    """

    def __init__(
        self,
        send: Callable[[dict], None],
        on_hotkey: Callable[[], None] | None = None,
        maxsize: int = 512,
        move_interval: float = 0.016,
        on_span_cross: Callable[[dict], None] | None = None,
    ) -> None:
        self._send = send
        self._on_hotkey = on_hotkey
        self._on_span_cross = on_span_cross
        self._move_interval = max(0.0, move_interval)
        self._critical: queue.Queue[dict] = queue.Queue(maxsize=maxsize)
        # maxlen=1 的 deque: append 在 CPython 中是原子操作, 自动丢弃旧的
        # 移动事件, 既不需要锁, 也不会在回调里等待.
        self._moves: deque[dict] = deque(maxlen=1)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="input-forwarder", daemon=True
        )
        # 热键完全独立于转发队列: 即使 sendall 卡住, 切换动作也不能被延迟.
        # 回调里只做 Event.set(), 不创建线程、不做任何 I/O.
        self._hotkey_event = threading.Event()
        self._hotkey_thread = threading.Thread(
            target=self._hotkey_loop, name="hotkey-dispatch", daemon=True
        )
        # 跨屏边缘穿越同样独立: 它触发焦点切换, 必须绕过鼠标节流.
        self._span_event = threading.Event()
        self._span_data: dict | None = None
        self._span_thread = threading.Thread(
            target=self._span_loop, name="span-dispatch", daemon=True
        )
        self.dropped = 0
        self.errors = 0

    def start(self) -> None:
        if not self._thread.is_alive():
            self._thread.start()
        if not self._hotkey_thread.is_alive():
            self._hotkey_thread.start()
        if not self._span_thread.is_alive():
            self._span_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._hotkey_event.set()
        self._span_event.set()

    def submit(self, event: dict) -> None:
        """钩子回调调用. 必须保持极快且永不阻塞.

        热键: 只置一个 Event (DDC 命令在独立线程执行);
        鼠标移动: 只保留最新坐标;
        按键/点击/滚轮: 进有界队列, 队列满时直接丢弃本条 (绝不阻塞回调).
        """
        if event.get("t") == HOTKEY:
            self._hotkey_event.set()
            return
        if event.get("t") == SPAN_CROSS:
            # 只保留最后一次穿越意图 (单写单读, 无需加锁).
            self._span_data = event
            self._span_event.set()
            return
        if event.get("t") == "mouse" and event.get("action") == "move":
            # 绝对坐标(x,y)只需保留最新位置; 相对位移(dx,dy)必须累加,
            # 否则两次 dx=5 会被 maxlen=1 覆盖成一次 dx=5, 光标移动变慢.
            has_delta = "dx" in event or "dy" in event
            if has_delta and self._moves:
                prev = self._moves[-1]
                if "dx" in prev or "dy" in prev:
                    merged = dict(prev)
                    merged["dx"] = int(prev.get("dx", 0)) + int(event.get("dx", 0))
                    merged["dy"] = int(prev.get("dy", 0)) + int(event.get("dy", 0))
                    self._moves[-1] = merged
                    self._wake.set()
                    return
            self._moves.append(event)
        else:
            try:
                self._critical.put_nowait(event)
            except queue.Full:
                self.dropped += 1
                return
        self._wake.set()

    # ---------- 转发线程 ----------
    def _loop(self) -> None:
        last_move = time.monotonic()
        while not self._stop.is_set():
            self._wake.wait(0.05)
            self._wake.clear()
            # 1) 关键事件 (按键 / 点击 / 滚轮) 立即转发
            while True:
                try:
                    ev = self._critical.get_nowait()
                except queue.Empty:
                    break
                # 点击 / 滚轮前先把最新坐标发出去, 保证注入时光标位置正确
                if ev.get("t") == "mouse" and ev.get("action") in ("click", "scroll"):
                    self._flush_move()
                    last_move = time.monotonic()
                self._safe_send(ev)
            # 2) 鼠标移动按 ~60fps 节流, 只发最新位置
            now = time.monotonic()
            if now - last_move >= self._move_interval and self._flush_move():
                last_move = now

    def _flush_move(self) -> bool:
        try:
            ev = self._moves.popleft()
        except IndexError:
            return False
        self._safe_send(ev)
        return True

    def _hotkey_loop(self) -> None:
        """热键专用线程: 与转发线程隔离, 不受 sendall 阻塞影响."""
        while not self._stop.is_set():
            self._hotkey_event.wait(0.2)
            if self._hotkey_event.is_set():
                self._hotkey_event.clear()
                if not self._stop.is_set():
                    self._safe_hotkey()

    def _safe_send(self, event: dict) -> None:
        try:
            self._send(event)
        except Exception as exc:
            # 转发线程的异常绝不能让循环退出; 日志限频, 避免故障风暴刷屏.
            self.errors += 1
            if self.errors == 1 or self.errors % 100 == 0:
                log.warning("input forward failed (%d times): %s", self.errors, exc)

    def _span_loop(self) -> None:
        while not self._stop.is_set():
            self._span_event.wait(0.2)
            if not self._span_event.is_set():
                continue
            self._span_event.clear()
            data = self._span_data
            self._span_data = None
            if data is not None and not self._stop.is_set():
                self._safe_span(data)

    def _safe_span(self, data: dict) -> None:
        if self._on_span_cross is None:
            return
        try:
            self._on_span_cross(data)
        except Exception:
            log.exception("span cross action failed")

    def _safe_hotkey(self) -> None:
        if self._on_hotkey is None:
            return
        try:
            self._on_hotkey()
        except Exception:
            log.exception("hotkey action failed")
