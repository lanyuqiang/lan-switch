"""系统托盘: 显示状态、手动切换、打开配置、退出."""

from __future__ import annotations

import logging
import subprocess
import threading

import pystray
from PIL import Image, ImageDraw

import version

log = logging.getLogger("tray")


def _noop(icon=None, item=None):
    """只读菜单项的空回调."""
    return None


def _menu_item(text, action=None, **kwargs):
    """构造菜单项, 兼容不同版本的 pystray.

    绿色版内置的是 pystray 0.10, 它的 MenuItem 签名只有
    (text, action, checked, default, visible), 没有 enabled/radio.
    一旦把 enabled=False 传进去就会抛 TypeError, 而这句话在主线程构造
    Tray 时执行, 结果是: 配置页刚在后台起来, 进程立刻退出 ——
    用户看到的现象就是"网页打不开".

    新版 pystray 支持 enabled, 这里优先保留 (灰显不可点);
    旧版则丢掉未知参数, 退化成可点但无动作的条目.
    """
    if action is None:
        action = _noop
    try:
        return pystray.MenuItem(text, action, **kwargs)
    except TypeError:
        for key in ("enabled", "radio"):
            kwargs.pop(key, None)
        return pystray.MenuItem(text, action, **kwargs)


def _make_image(active: bool) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    color = (26, 158, 117, 255) if active else (136, 135, 128, 255)
    draw.rounded_rectangle((6, 14, 58, 50), radius=8, outline=color, width=4)
    draw.rectangle((18, 22, 46, 42), fill=color)
    draw.line((32, 6, 32, 14), fill=color, width=4)
    return img


class Tray:
    def __init__(self, app, on_quit=None, on_show=None):
        self.app = app
        self.on_quit = on_quit
        self.on_show = on_show
        self.icon = pystray.Icon(
            "lan-switch",
            _make_image(True),
            f"局域网双机协同 {version.APP_VERSION} - 启动中",
            menu=pystray.Menu(
                # 动态文本的回调必须收 1 个参数: pystray 内部的 text
                # property 会用 self._text(self) 调用它, 零参数 lambda
                # 会在托盘初始化 (_mark_ready) 时抛 TypeError.
                _menu_item(lambda item=None: f"焦点: {self.app.owner}", enabled=False),
                pystray.Menu.SEPARATOR,
                _menu_item("打开配置界面", self._show, default=True),
                _menu_item("切换到对端", self._switch),
                _menu_item("切回本机", self._switch_back),
                _menu_item("打开配置文件", self._open_config),
                _menu_item("打开日志", self._open_log),
                pystray.Menu.SEPARATOR,
                _menu_item("退出", self._quit),
            ),
        )
        self._thread: threading.Thread | None = None

    def _show(self, icon=None, item=None) -> None:
        if self.on_show:
            self.on_show()

    def _switch(self, icon=None, item=None) -> None:
        self.app.on_hotkey()

    def _switch_back(self, icon=None, item=None) -> None:
        self.app.switch_to_local()

    def _open_config(self, icon=None, item=None) -> None:
        import paths
        paths.open_in_editor(paths.config_path())

    def _open_log(self, icon=None, item=None) -> None:
        import paths, sys
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", "-a", "TextEdit", str(paths.log_path())])
            elif sys.platform == "win32":
                import os
                os.startfile(str(paths.log_path()))  # type: ignore[attr-defined]
        except Exception:
            pass

    def _quit(self, icon=None, item=None) -> None:
        self.icon.stop()
        if self.on_quit:
            self.on_quit()
        else:
            self.app.shutdown()

    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, daemon=True)
        self._thread.start()

    def update(self) -> None:
        try:
            # 直接写明哪台机器在控制, 避免用户分不清焦点在哪端.
            who = self.app.owner
            self.icon.title = f"局域网双机协同 {version.APP_VERSION} - {who} 控制中"
            self.icon.icon = _make_image(self.app.owner == self.app.self_name)
        except Exception:
            pass

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
