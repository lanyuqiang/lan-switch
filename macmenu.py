"""macOS 顶部菜单栏状态项（后台常驻模式的界面入口）。

用 pystray（在 macOS 上就是 NSStatusItem）+ PIL 画彩色状态点，并通过
NSStatusItem 的原生 title 显示中文状态文字。整个模块不 import tkinter，
因此不会因为 _tkinter / Tcl 缺失导致 .app 启动即退出。

主线程跑 icon.run()（NSApplication run loop），引擎、键鼠后端、网络、
剪贴板、网页配置服务全部在后台线程；关闭浏览器标签页只关界面，不停服务。
"""
from __future__ import annotations

import logging
import os
import threading
import webbrowser
from pathlib import Path

import paths
import version

log = logging.getLogger("macmenu")

# 状态 -> 彩色圆点 / 菜单栏文字
DOT_COLORS = {
    "self": (22, 163, 74, 255),     # 绿：已连接，焦点在本机
    "peer": (217, 119, 6, 255),    # 橙：已连接，焦点在对端
    "wait": (217, 119, 6, 255),    # 橙：引擎在跑但还没连上
    "off":  (130, 135, 145, 255),  # 灰：引擎未启动
    "err":  (220, 38, 38, 255),    # 红：初始化异常
}
STATUS_TITLES = {
    "self": "● 本机",
    "peer": "○ 对端",
    "wait": "… 连接中",
    "off":  "× 已停止",
    "err":  "! 异常",
}


def status_key(app) -> str:
    """把 App 的运行状态归纳成 self / peer / wait / off / err。

    纯函数，不依赖 AppKit / pystray，便于单元测试。
    """
    try:
        if getattr(app, "setup_error", None):
            return "err"
        st = app.status()
    except Exception:
        return "err"
    if st.get("engine") != "运行中" or not getattr(app, "running", False):
        return "off"
    if st.get("connection") == "已连接":
        return "self" if st.get("owner") == getattr(app, "self_name", None) else "peer"
    return "wait"


def status_title(app) -> str:
    key = status_key(app)
    # 有对端名字时直接显示「哪台机器在控制」, 避免用户分不清焦点在哪端.
    # 测试桩等没有 peer_name 的场景保持旧文案不变.
    peer = getattr(app, "peer_name", "")
    if key in ("self", "peer") and peer:
        who = getattr(app, "self_name", "") if key == "self" else peer
        if who:
            mark = "●" if key == "self" else "○"
            return f"{mark} {who} 控制中"
    return STATUS_TITLES[key]


def _dot_image(key: str):
    """18x18 彩色状态点，无字体依赖、深浅色菜单栏都清晰可见。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (18, 18), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((2, 2, 16, 16), fill=DOT_COLORS.get(key, DOT_COLORS["off"]))
    return img


class MacMenuBar:
    """顶部菜单栏图标 + 菜单；run() 阻塞主线程直到用户退出。"""

    def __init__(self, app, ui=None) -> None:
        import pystray  # 延迟导入：仅在真正需要菜单栏时才加载 AppKit
        self._pystray = pystray
        self.app = app
        self.ui = ui
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_key: str | None = None
        self._last_title: str | None = None
        self.icon = pystray.Icon(
            "lan-switch",
            _dot_image("off"),
            "局域网双机协同",
            menu=pystray.Menu(
                pystray.MenuItem(lambda item=None: f"引擎：{self._st('engine')}",
                                 None, enabled=False),
                pystray.MenuItem(lambda item=None: f"连接：{self._st('connection')}",
                                 None, enabled=False),
                pystray.MenuItem(lambda item=None: f"焦点：{self._st('owner')}",
                                 None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("打开配置界面", self._open_ui, default=True),
                pystray.MenuItem("切换到对端", self._switch),
                pystray.MenuItem("切回本机", self._switch_back),
                pystray.MenuItem("启动 / 重连", self._start),
                pystray.MenuItem("停止引擎", self._stop_engine),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("打开配置文件", self._open_config),
                pystray.MenuItem("打开日志", self._open_log),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出后台服务", self._quit),
            ),
        )

    # ---------- 内部工具 ----------
    def _st(self, key: str, default: str = "—") -> str:
        try:
            return str(self.app.status().get(key, default))
        except Exception:
            return default

    def attach_ui(self, ui) -> None:
        self.ui = ui

    def _call_main(self, fn, *args) -> None:
        """AppKit UI 更新必须回到主线程。"""
        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(fn, *args)
        except Exception:
            try:
                fn(*args)
            except Exception:
                log.debug("menu bar ui update failed", exc_info=True)

    def _refresh(self) -> None:
        key = status_key(self.app)
        # 即便 key 没变, 也要重算标题: 配置里改了机器名时要立刻生效.
        title = status_title(self.app)
        if key == self._last_key and title == self._last_title:
            return
        self._last_key = key
        self._last_title = title

        def apply() -> None:
            try:
                self.icon.icon = _dot_image(key)
                self.icon.title = f"局域网双机协同 {version.APP_VERSION} - {title}"
                # pystray 的 darwin 后端只把 title 用作 tooltip；
                # 这里再设置 NSStatusItem 的原生标题，深浅色模式自动适配。
                item = getattr(self.icon, "_status_item", None)
                if item is not None:
                    item.button().setTitle_(title)
            except Exception:
                log.debug("status item update failed", exc_info=True)

        self._call_main(apply)
        log.info("menu bar status -> %s", title)

    def _refresh_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self._refresh()
            except Exception:
                log.debug("refresh failed", exc_info=True)

    # ---------- 生命周期 ----------
    def run(self) -> None:
        self._thread = threading.Thread(target=self._refresh_loop, daemon=True)
        self._thread.start()
        self._refresh()
        self.icon.run()  # 阻塞：NSApplication run loop，直到 icon.stop()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.icon.stop()
        except Exception:
            pass

    def request_quit(self) -> None:
        """供网页「退出程序」按钮调用：结束菜单栏主循环。"""
        self._stop.set()
        self._call_main(self.icon.stop)

    # ---------- 菜单动作 ----------
    def _open_ui(self, icon=None, item=None) -> None:
        port = getattr(self.ui, "port", 47801) if self.ui else 47801
        try:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        except Exception:
            pass

    def _switch(self, icon=None, item=None) -> None:
        try:
            self.app.on_hotkey()
        except Exception:
            log.exception("switch failed")

    def _switch_back(self, icon=None, item=None) -> None:
        try:
            self.app.switch_to_local()
        except Exception:
            log.exception("switch back failed")

    def _start(self, icon=None, item=None) -> None:
        try:
            if self.ui is not None:
                self.ui.action("start")
        except Exception:
            log.exception("start failed")

    def _stop_engine(self, icon=None, item=None) -> None:
        try:
            if self.ui is not None:
                self.ui.action("stop")
        except Exception:
            log.exception("stop failed")

    def _open_config(self, icon=None, item=None) -> None:
        paths.open_in_editor(paths.config_path())

    def _open_log(self, icon=None, item=None) -> None:
        try:
            os.system(f'open -a TextEdit "{paths.log_path()}"')
        except Exception:
            pass

    def _quit(self, icon=None, item=None) -> None:
        self.request_quit()
