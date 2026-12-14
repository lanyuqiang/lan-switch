"""局域网双机协同工具 - 主程序.

一端配 role=server (Windows 台式机), 一端 role=client (Mac 笔记本).
职责:
  1. 键鼠事件: 焦点端捕获 -> 网络 -> 对端注入
  2. 显示器切换: 当前活跃端按热键 -> DDC 切输入源 -> 同步焦点
  3. 剪贴板: 文字与文件双向同步 (带去重, 避免回环)
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from pathlib import Path

from netpeer import NetPeer
from protocol import MsgType, b64, make_message, unb64
from platforms.base import normalize_span_position, mirror_span_position
import paths
import version

log = logging.getLogger("app")

# 代切请求等待回执的上限 (秒). DDC 命令本身 timeout=10s, 留一点余量.
SWITCH_TIMEOUT = 14.0


def load_config(path: str | None = None) -> dict:
    cfg_path = Path(path) if path else paths.config_path()
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("clipboard_sync", True)
    if not cfg.get("inbox_dir"):
        cfg["inbox_dir"] = str(paths.inbox_dir())
    return cfg


def launcher_log_path() -> Path:
    """start.log 的位置: 解包根目录 (app/app.py 的上一级), 与 启动.bat 同级.

    用 pythonw.exe 启动时没有控制台, 异常只能落到这里, 否则用户看到的
    只是"闪一下就没了", 完全无从排查.
    """
    try:
        entry = Path(sys.argv[0]).resolve()
        if entry.parent.name == "app":
            return entry.parent.parent / "start.log"
        return entry.parent / "start.log"
    except Exception:
        return paths.log_path()


def popup_error(text: str, title: str = "LanSwitch") -> None:
    """无控制台时用系统弹窗把致命错误显示出来 (仅 Windows)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
    except Exception:
        pass


def notify_fatal(title: str, detail: str = "", *, blocking: bool = True) -> None:
    """致命错误: 写日志 + 弹窗, 绝不静默退出.

    blocking=False 用于后台服务: 弹窗放到独立线程, 不能因为用户没看到
    (弹窗藏在任务栏后面 / 远程桌面) 就把主线程卡死, 导致进程既退不出
    也删不掉.
    """
    try:
        log.error("fatal: %s", title)
    except Exception:
        pass
    try:
        with open(launcher_log_path(), "a", encoding="utf-8") as f:
            f.write("\n[FATAL] %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), title))
            if detail:
                f.write(detail + "\n")
    except OSError:
        pass
    if blocking:
        popup_error(title, "LanSwitch 提示")
    else:
        threading.Thread(target=popup_error, args=(title, "LanSwitch 提示"),
                         daemon=True).start()


class _Tee:
    """把输出同时写向多个流 (控制台 + start.log)."""

    def __init__(self, *streams) -> None:
        self._streams = streams

    def write(self, data):
        for stream in self._streams:
            try:
                stream.write(data)
            except Exception:
                pass
        return len(data) if isinstance(data, str) else 0

    def flush(self):
        for stream in self._streams:
            try:
                stream.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._streams[0], name)


_REDIRECTED: set[str] = set()
# 持有引用: 否则 stream 只被 sys.stdout 引用, 一旦被替换就可能提前回收.
_REDIRECT_STREAM = None


def redirect_std_streams(force: bool = False) -> None:
    """pythonw.exe 下 sys.stdout/stderr 都是 None, 先把它们接到 start.log.

    force=True (托盘常驻模式) 时即使有控制台也做 tee: 用户只要把
    start.log 发过来, 就能看到完整的启动过程和异常, 不用再猜"闪退".
    顺带补 sys.excepthook, 让最后一道未捕获异常也落盘并弹窗.
    """
    if not force and sys.stdout is not None and sys.stderr is not None:
        return
    try:
        path = launcher_log_path()
    except Exception:
        return
    key = str(path)
    if key in _REDIRECTED:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    _REDIRECTED.add(key)
    global _REDIRECT_STREAM
    _REDIRECT_STREAM = stream

    if sys.stdout is None:
        sys.stdout = stream
    elif force:
        sys.stdout = _Tee(sys.stdout, stream)
    if sys.stderr is None:
        sys.stderr = stream
    elif force:
        sys.stderr = _Tee(sys.stderr, stream)

    def _hook(exc_type, exc, tb):
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            sys.stderr.write("\n[FATAL] %s\n%s\n"
                             % (time.strftime("%Y-%m-%d %H:%M:%S"), detail))
            sys.stderr.flush()
        except Exception:
            pass
        popup_error("程序启动失败：%s: %s\n\n详情见 start.log" % (exc_type.__name__, exc))

    sys.excepthook = _hook


def probe_running_webui(port: int, span: int = 12) -> int | None:
    """探测本机是否已有实例在跑, 返回它的端口.

    反复双击 启动.bat 时, 旧实例还占着端口, 新实例要么换端口 (用户按
    提示的 47801 打不开), 要么直接退出. 这里先看看有没有活着的实例,
    有就直接打开它的配置页, 不再堆进程.
    只认 /api/state 返回 JSON 且含 engine 字段的响应, 避免误判别的程序.
    """
    for candidate in range(port, port + span):
        conn = None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", candidate, timeout=0.3)
            conn.request("GET", "/api/state")
            resp = conn.getresponse()
            body = resp.read(4096)
            if resp.status == 200 and b'"engine"' in body:
                return candidate
        except (OSError, http.client.HTTPException):
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return None


class App:
    def __init__(self, config: dict, config_path: Path | None = None,
                 tray_enabled: bool = True):
        self.config = config
        self.config_path = Path(config_path) if config_path else paths.config_path()
        self.gui = None
        self.running = False
        self.hotkey_capture = False
        self.setup_error = None
        self.tray = None
        # 后台常驻模式由菜单栏接管状态显示, 不再创建第二个 pystray 图标
        self.tray_enabled = tray_enabled
        self._apply_config(config)

    def _apply_config(self, config: dict) -> None:
        self.config = config
        self.role = config["role"]              # server / client
        self.self_name = config["name"]         # mac / windows
        self.peer_name = config["peer_name"]
        self.owner = self.self_name              # 当前拥有焦点的一端
        self.net: NetPeer | None = None
        self.backend = None
        self._clip_stop = threading.Event()
        self._last_clip_sig: str | None = None
        self._last_remote_sig: str | None = None
        self._incoming: dict[str, dict] = {}
        self._inbox = Path(config.get("inbox_dir") or paths.inbox_dir()).expanduser().resolve()
        self._inbox.mkdir(parents=True, exist_ok=True)
        # 输入接管授权门: 默认 False. 只有「已连接 + 用户主动按热键切换」
        # 才允许本端吞掉并转发本地键鼠. 启动 / 断线 / 停止时一律放行,
        # 保证本机键鼠永远可用 (低级钩子误吞输入会导致整个桌面卡死).
        self._input_capture = False
        # 显示器切换模式: True 表示本机不执行 DDC 命令, 改由对端代切.
        # Mac 端设 True 就完全不用安装 BetterDisplay / m1ddc.
        display = config.setdefault("display", {})
        if "proxy_switch" in display:
            self.proxy_switch = bool(display["proxy_switch"])
        else:
            # 旧配置升级: 用户已有的 config.json 不会被重建, 缺字段时
            # Mac 端默认代切、Windows 端默认自己执行, 避免又去跑
            # betterdisplaycli 而报 command not found.
            self.proxy_switch = (sys.platform == "darwin")
        # 旧配置升级: 默认使用内置 DDC, 不再依赖 ControlMyMonitor.exe.
        # mode=command 时仍走原来的外部命令 (用户手动在网页里切换).
        display.setdefault("mode", "builtin")
        display.setdefault("monitor", "")
        display.setdefault("value_peer", "")
        display.setdefault("value_local", "")
        # 跨屏协同: 对端屏幕相对本机屏幕的位置 (right/left/top/bottom).
        # 与 DDC 配置完全独立, 只有 mode=span 时才生效.
        display.setdefault("span_position", "right")
        self.span_mode = str(display.get("mode", "builtin")).lower() == "span"
        self.span_position = normalize_span_position(display.get("span_position"))
        # 未完成的代切请求 (rid -> focus). 收到回执前绝不转移焦点/吞键鼠.
        self._switch_pending: dict | None = None
        self._switch_lock = threading.Lock()
        # 启动/重连时的显示器输入源查询 (rid + 时间). 拿到明确回执前
        # 一律保持"焦点在本机"的安全默认值, 绝不吞本机键鼠.
        self._focus_probe: dict | None = None
        self._notice = {"text": "", "ok": True, "ts": 0.0}

    # ---------- GUI 支持 ----------
    def attach_gui(self, gui) -> None:
        self.gui = gui

    def notify(self, event: tuple) -> None:
        if self.gui is not None:
            self.gui.events.put(event)

    def set_notice(self, text: str, ok: bool = True) -> None:
        """把最近一次切换结果显示在网页/状态区 (不弹窗、不阻塞)."""
        self._notice = {"text": text, "ok": bool(ok), "ts": time.time()}
        if ok:
            log.info("switch notice: %s", text)
        else:
            log.warning("switch notice: %s", text)
        self.notify(("notice", bool(ok), text))

    @staticmethod
    def is_config_ready(cfg: dict) -> bool:
        token = str(cfg.get("token", "")).strip()
        if not token or token in ("请改成两端一致的随机口令", "please-change-this-token"):
            return False
        if cfg.get("role") == "client":
            ip = str(cfg.get("network", {}).get("peer_ip", "")).strip()
            if not ip or ip in ("192.168.20.50", "192.168.1.100", "对端IP"):
                return False
        try:
            return int(cfg.get("network", {}).get("port", 0)) > 0
        except (TypeError, ValueError):
            return False

    def status(self) -> dict:
        connected = self.net is not None and self.net.is_connected()
        if connected:
            conn = "已连接"
        elif self.running and self.role == "server":
            conn = "监听中，等待对端连接"
        elif self.running:
            conn = "未连接，正在重试"
        else:
            conn = "未启动"
        if self.span_mode:
            pos = {"right": "右侧", "left": "左侧", "top": "上方", "bottom": "下方"}.get(
                self.span_position, self.span_position)
            sw = f"跨屏协同（对端屏幕在本机{pos}，不切显示器输入源）"
        elif self.proxy_switch:
            sw = "由对端代切显示器（本机无需 DDC 工具）"
        elif self.config.get("display", {}).get("mode", "builtin") == "builtin":
            sw = "内置 DDC（无需外部程序）"
        else:
            sw = "外部命令 ControlMyMonitor"
        return {
            "engine": "运行中" if self.running else "未启动",
            "connection": conn,
            "owner": self.owner,
            "role": "server（监听）" if self.role == "server" else "client（主动连接）",
            "capture": "已接管并转发本机键鼠" if (
                self._input_capture and self.owner != self.self_name
            ) else "本机键鼠正常（未接管）",
            "switch_mode": sw,
            "notice": self._notice.get("text", ""),
            "notice_ok": self._notice.get("ok", True),
        }

    def test_connection_async(self, host: str, port: int, tag: str = "connection") -> None:
        def work() -> None:
            try:
                with socket.create_connection((host, port), timeout=3):
                    self.notify(("test_result", tag, True, f"可以连接到 {host}:{port}"))
            except OSError as exc:
                self.notify(("test_result", tag, False, f"无法连接 {host}:{port}：{exc}"))
        threading.Thread(target=work, daemon=True).start()

    def test_display_async(self, cmd: str, tag: str = "display") -> None:
        def work() -> None:
            try:
                result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
                out = (result.stdout + result.stderr).strip()
                if result.returncode == 0:
                    self.notify(("test_result", tag, True, "命令执行成功。" + out[:500]))
                else:
                    self.notify(("test_result", tag, False,
                                 f"命令返回 {result.returncode}：{out[:500]}"))
            except Exception as exc:
                self.notify(("test_result", tag, False, f"命令执行失败：{exc}"))
        threading.Thread(target=work, daemon=True).start()

    # ---------- 初始化 ----------
    def setup(self) -> None:
        self.net = NetPeer(
            token=self.config["token"],
            on_message=self.on_message,
            on_connected=self.on_connected,
            on_disconnected=self.on_disconnected,
        )
        self.net.set_server_mode(self.role == "server")

        if sys.platform == "darwin":
            from platforms.macos import MacBackend
            self.backend = MacBackend(
                self.config, self.on_local_input, self.on_hotkey,
                on_span_cross=self.on_span_cross,
            )
        elif sys.platform == "win32":
            from platforms.windows import WinBackend
            self.backend = WinBackend(
                self.config, self.on_local_input, self.on_hotkey,
                on_span_cross=self.on_span_cross,
            )
        else:
            raise RuntimeError(f"unsupported platform: {sys.platform}")
        self.setup_error = None

    def start(self, background: bool = False) -> None:
        if self.running:
            return
        if self.net is None or self.backend is None:
            raise RuntimeError("引擎未初始化，请检查依赖与权限后重试")
        if not self.is_config_ready(self.config):
            raise RuntimeError("配置尚未填写完整：需要有效口令，客户端还需对端 IP")
        net_cfg = self.config["network"]
        if self.role == "server":
            self.net.start_server(net_cfg.get("listen_host", "0.0.0.0"), net_cfg["port"])
        else:
            self.net.start_client(net_cfg["peer_ip"], net_cfg["port"])
        self.net.heartbeat()
        threading.Thread(target=self._clipboard_loop, daemon=True).start()
        if self.tray_enabled:
            try:
                from tray import Tray
                if self.tray is None:
                    self.tray = Tray(self, on_quit=self._tray_quit, on_show=self._tray_show)
                    self.tray.start()
                self.tray.update()
            except Exception as exc:
                log.warning("tray unavailable: %s", exc)
        self.running = True
        # 让后端 swallow 状态与 App 的焦点 / 授权状态严格一致, 避免
        # 「App 不转发但后端仍吞输入」造成键鼠事件凭空消失.
        self._set_owner(self.owner)
        log.info("app started: role=%s, name=%s, peer=%s", self.role, self.self_name, self.peer_name)
        if background:
            threading.Thread(target=self._backend_guard, daemon=True).start()
        else:
            self.backend.run()

    def _backend_guard(self) -> None:
        try:
            self.backend.run()
        except Exception as exc:
            log.exception("input backend stopped unexpectedly")
            self.notify(("log", "ERROR", f"键鼠引擎异常：{exc}"))

    def restart(self, config: dict) -> None:
        self.shutdown()
        self._apply_config(config)
        self.setup()
        self.start(background=True)

    def shutdown(self) -> None:
        self.running = False
        self._input_capture = False
        self._clip_stop.set()
        with self._switch_lock:
            self._switch_pending = None
        if self.backend:
            try:
                # 先放行, 再卸载钩子: 退出途中绝不继续吞系统输入.
                self.backend.set_swallow(False)
            except Exception:
                pass
        if self.net:
            self.net.stop()
        if self.backend:
            try:
                self.backend.stop()
            except Exception:
                log.exception("backend stop failed")
        self.notify(("status",))

    def _tray_quit(self) -> None:
        if self.gui is not None:
            self.gui.root.after(0, self.gui.quit)
        else:
            self.shutdown()

    def _tray_show(self) -> None:
        if self.gui is not None:
            self.gui.root.after(0, self.gui.show)

    # ---------- 网络回调 ----------
    def on_connected(self) -> None:
        log.info("peer connected, syncing state")
        # 连接建立不改变焦点, 也不启用输入接管; 重算一次确保放行本机键鼠.
        self._set_owner(self.owner)
        self.notify(("status",))
        if self.role == "client":
            self.net.send(make_message(
                MsgType.STATE,
                owner=self.self_name,
                clipboard=self._clip_signature(),
            ))
            self._query_display_focus()

    def _query_display_focus(self) -> None:
        """客户端连接后只读查询显示器真实输入源 (不改变任何状态).

        仅在 Windows 代切 + 内置 DDC 模式下有意义: Windows 端能读到
        VCP 0x60, 回执里告诉 Mac 当前屏幕究竟显示哪一端. 跨屏/外部命令
        模式无可靠只读接口, 直接跳过, 保持"焦点在本机"的安全默认值.
        """
        display = self.config.get("display", {})
        if self.span_mode or not self.proxy_switch:
            return
        if display.get("mode", "builtin") != "builtin":
            return
        if self.net is None or not self.net.is_connected():
            return
        rid = uuid.uuid4().hex
        self._focus_probe = {"rid": rid, "ts": time.time()}
        self.net.send(make_message(MsgType.FOCUS_QUERY, rid=rid))

    def _handle_focus_query(self, msg: dict) -> None:
        """服务端 (Windows) 只读 DDC, 把当前输入源对应的端点回给客户端.

        DDC 读取放到后台线程, 不阻塞网络接收; 读不到 / 值不在配置里 /
        两个值相同 -- 一律回 ok=False, 调用端保持原状.
        """
        rid = str(msg.get("rid", ""))
        display = self.config.get("display", {})

        def work() -> None:
            ok = False
            focus = ""
            value = None
            detail = ""
            try:
                if self.span_mode or display.get("mode", "builtin") != "builtin":
                    detail = "当前模式不提供只读输入源查询"
                elif self.backend is None:
                    detail = "平台后端未初始化"
                else:
                    peer_raw = display.get("value_peer", "")
                    local_raw = display.get("value_local", "")
                    peer_val = int(peer_raw)
                    local_val = int(local_raw)
                    if peer_val == local_val:
                        detail = "切到 Mac / 切回 Windows 的输入源值相同，无法判断"
                    else:
                        value, detail = self.backend.read_input_source(
                            str(display.get("monitor", "") or ""))
                        if value is None:
                            detail = f"读取显示器输入源失败：{detail}"
                        elif value == peer_val:
                            ok, focus = True, self.peer_name
                        elif value == local_val:
                            ok, focus = True, self.self_name
                        else:
                            detail = (f"当前输入源值 {value} 与配置的 "
                                      f"{peer_val}/{local_val} 都不匹配")
            except (TypeError, ValueError):
                detail = "输入源值配置不是有效数字"
            except Exception as exc:
                detail = f"查询输入源异常：{exc}"
            if ok and self.running and self.net is not None and self.net.is_connected():
                # DDC 只读确认了屏幕实际在哪端, 两端都应据此对齐焦点:
                # 屏幕在 Mac -> Windows 转发键鼠; 屏幕在 Windows -> 放行.
                self._apply_switch(focus, as_initiator=True)
            if self.net is not None:
                self.net.send(make_message(
                    MsgType.FOCUS_REPLY, rid=rid, ok=ok,
                    focus=focus, value=value, detail=detail))

        threading.Thread(target=work, name="focus-query", daemon=True).start()

    def _handle_focus_reply(self, msg: dict) -> None:
        """客户端收到只读回执: 明确匹配才同步焦点, 失败保持本机.

        这是启动阶段唯一允许"非用户主动切换"改变 owner 的路径. 它只反映
        显示器已经在哪一端, 不写 VCP; 且不启用跨屏/外部命令模式.
        """
        probe = self._focus_probe
        if probe is None or str(msg.get("rid", "")) != probe.get("rid"):
            return                      # 迟到的旧回执 / 重复回执
        self._focus_probe = None
        if time.time() - float(probe.get("ts", 0)) > 15:
            return
        focus = str(msg.get("focus", ""))
        if not bool(msg.get("ok")) or focus not in (self.self_name, self.peer_name):
            log.info("display focus probe failed: %s", msg.get("detail", ""))
            self.set_notice("未能读取显示器实际输入源，焦点保持在本机。", False)
            return
        if self.span_mode or not self.proxy_switch:
            return
        # 用 as_initiator=True 同步输入接管: 若屏幕确实在 Windows,
        # Mac 应把键鼠转发出去; 若在本机则完全放行.
        self._apply_switch(focus, as_initiator=True)
        self.set_notice(f"已按显示器输入源同步焦点：{focus}。")

    def on_disconnected(self) -> None:
        log.warning("peer disconnected, releasing input capture")
        self._input_capture = False   # 断线立即放行本机键鼠
        self._focus_probe = None      # 断线后旧查询回执一律作废
        with self._switch_lock:
            self._switch_pending = None  # 未完成的代切请求作废
        self._set_owner(self.self_name)
        self.notify(("status",))

    def on_message(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == MsgType.SWITCH:
            # 对端已成功执行 DDC 切换, 本端只需同步焦点.
            self._apply_switch(str(msg.get("focus", self.peer_name)), as_initiator=False)
        elif kind == MsgType.SPAN_FOCUS:
            self._handle_span_focus(msg)
        elif kind in (MsgType.SWITCH_REQUEST, MsgType.DISPLAY):
            self._handle_switch_request(msg)
        elif kind == MsgType.SWITCH_RESULT:
            self._handle_switch_result(msg)
        elif kind == MsgType.FOCUS_QUERY:
            self._handle_focus_query(msg)
        elif kind == MsgType.FOCUS_REPLY:
            self._handle_focus_reply(msg)
        elif kind == MsgType.STATE and self.role == "server":
            # 客户端连接时宣告的初始焦点只用于同步剪贴板签名, 不改变
            # 服务端焦点: 否则服务端被「抢焦点」后既无法主动切换, 又会
            # 误判自己为控制端去吞本地键鼠. 焦点只由 SWITCH / DISPLAY 转移.
            self._last_remote_sig = msg.get("clipboard")
        elif kind == MsgType.KEY:
            if self.owner == self.self_name:
                self.backend.inject_key(msg["name"], msg["down"], msg.get("mods", {}))
        elif kind == MsgType.MOUSE:
            if self.owner == self.self_name:
                self.backend.inject_mouse(
                    msg["action"], x=msg.get("x", 0), y=msg.get("y", 0),
                    button=msg.get("button", "left"), down=msg.get("down", True),
                    dx=msg.get("dx", 0), dy=msg.get("dy", 0),
                )
        elif kind == MsgType.CLIP_TEXT:
            text = msg.get("text", "")
            sig = "text:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
            self._last_remote_sig = sig
            self.backend.set_clipboard_text(text)
            log.info("clipboard text received (%d chars)", len(text))
        elif kind == MsgType.CLIP_FILES:
            self._handle_file_meta(msg)
        elif kind == MsgType.FILE_CHUNK:
            self._handle_file_chunk(msg)
        else:
            log.debug("unhandled message: %s", kind)

    # ---------- 本地输入 ----------
    def on_local_input(self, event: dict) -> None:
        # 与 _set_owner 的授权条件保持一致: 只有真正允许接管时才转发,
        # 避免后端吞了输入但这里又丢弃, 造成键鼠事件凭空消失.
        if (self.hotkey_capture or not self.running or self.net is None
                or not self.net.is_connected()
                or not self._input_capture
                or self.owner == self.self_name):
            return
        self.net.send(event)

    def on_hotkey(self) -> None:
        """热键双向切换: 焦点在本机则切到对端, 在对端则切回本机.

        这是 KVM 的通用交互 —— 同一个热键来回切. 旧版只允许「切到对端」,
        焦点在对端时直接拒绝并提示点网页按钮, 导致接管到 Windows 后 Mac
        键盘按热键无法切回(用户实测问题).
        """
        if self.hotkey_capture:
            return
        target = self.self_name if self.owner == self.peer_name else self.peer_name
        self.request_switch(target)

    def switch_to_local(self) -> None:
        """把显示器与键鼠焦点切回本机."""
        if self.owner == self.self_name:
            self.set_notice("焦点已在本机，无需切换。", False)
            return
        self.request_switch(self.self_name)

    # ---------- 跨屏协同: 鼠标滑边缘切换焦点, 不动 DDC ----------
    def on_span_cross(self, data: dict) -> None:
        """平台后端检测到鼠标滑到拼接边缘, 请求转移焦点.

        由 InputForwarder 的独立线程调用, 不在钩子/事件回调里, 可以发网络消息.
        """
        if not self.span_mode:
            return
        if (self.hotkey_capture or not self.running or self.net is None
                or not self.net.is_connected()):
            return
        target = str(data.get("target", ""))
        if target not in (self.self_name, self.peer_name) or target == self.owner:
            return
        try:
            u = float(data.get("u", 0.5))
        except (TypeError, ValueError):
            u = 0.5
        self._span_focus(target, u)

    def _span_focus(self, focus: str, u: float) -> None:
        """跨屏模式切换焦点: 两端屏幕始终各自显示, 不执行任何 DDC 命令."""
        if self.net is None or not self.net.is_connected():
            self.set_notice("未连接对端，跨屏切换已取消；本机键鼠保持正常。", False)
            return
        clamped = max(0.0, min(1.0, u))
        self._apply_switch(focus, as_initiator=True)
        self.net.send(make_message(
            MsgType.SPAN_FOCUS, focus=focus,
            # 带上对端视角的方向: 两端都填"对端在我哪侧", 同一布局互为镜像.
            position=mirror_span_position(self.span_position), u=clamped,
        ))
        self.set_notice(f"跨屏切换，焦点 -> {focus}。")

    def _handle_span_focus(self, msg: dict) -> None:
        """收到对端转移焦点: 同步状态, 并把光标放到拼接边缘内侧."""
        focus = str(msg.get("focus", self.self_name))
        if focus not in (self.self_name, self.peer_name):
            return
        # 以对端告知的布局为准: 两端配置写不一致时也不会左右错位.
        self.span_position = normalize_span_position(
            msg.get("position", self.span_position))
        try:
            u = float(msg.get("u", 0.5))
        except (TypeError, ValueError):
            u = 0.5
        self._apply_switch(focus, as_initiator=True)
        if focus == self.self_name and self.backend is not None:
            try:
                self.backend.warp_to_edge(self.span_position, u, incoming=True)
            except Exception:
                log.debug("warp to edge failed", exc_info=True)
        self.set_notice(f"跨屏切换，焦点 -> {focus}。")

    # ---------- 显示器切换: 请求-确认, 失败绝不转移焦点 ----------
    def request_switch(self, focus: str) -> None:
        """发起一次切换; focus 为切换后焦点应属于的机器名.

        DDC 命令成功 (本机执行成功 / 收到对端成功回执) 之前, 绝不改变
        owner, 绝不吞本机键鼠 —— 否则屏幕没切走而键鼠已被接管, 用户会
        以为系统卡死. 这是上一版最危险的行为缺陷.
        """
        if self.net is None or not self.net.is_connected():
            self.set_notice("未连接对端，切换已取消；本机键鼠保持正常。", False)
            return
        if self.span_mode:
            # 跨屏模式不切显示器输入源: 两端屏幕始终各自显示, 切换只是
            # 转移键鼠焦点, 无需 DDC 确认回执, 也不该被 _switch_pending 挡住.
            self._span_focus(focus, 0.5)
            return
        with self._switch_lock:
            if self._switch_pending is not None:
                self.set_notice("上一次切换还在等待结果，请稍候。", False)
                return
        if self.proxy_switch:
            self._send_switch_request(focus)
        else:
            self._run_local_switch(focus)

    def _display_key(self, focus: str) -> str:
        """目标焦点决定用哪条 DDC 命令 (从执行方视角)."""
        return "command_to_local" if focus == self.self_name else "command_to_peer"

    def _exec_display(self, key: str) -> tuple[bool, str]:
        """执行 DDC 命令并返回 (ok, detail). 只允许在后台线程调用."""
        backend = self.backend
        if backend is None:
            return False, "平台后端未初始化"
        fn = getattr(backend, "switch_display", None)
        if callable(fn):
            try:
                ok, detail = fn(key)
                return bool(ok), str(detail)
            except Exception as exc:
                return False, f"命令执行异常：{exc}"
        # 兼容只实现旧接口 switch_display_to_peer() 的后端
        try:
            ok = backend.switch_display_to_peer()
            return bool(ok), "" if ok else "显示器切换命令执行失败"
        except Exception as exc:
            return False, f"命令执行异常：{exc}"

    def _run_local_switch(self, focus: str) -> None:
        """本机执行 DDC 命令 (server 端默认, 自己是活跃显示端时有效)."""

        def work() -> None:
            ok, detail = self._exec_display(self._display_key(focus))
            if not ok:
                self.set_notice(
                    f"显示器切换失败（{detail}）；焦点与本机键鼠保持原状。", False)
                return
            self._apply_switch(focus, as_initiator=True)
            if self.net is not None:
                self.net.send(make_message(MsgType.SWITCH, focus=focus))
            self.set_notice(f"显示器已切换，焦点 -> {focus}。")

        threading.Thread(target=work, name="ddc-switch", daemon=True).start()

    def _send_switch_request(self, focus: str) -> None:
        """本机不装 DDC 工具, 请对端代切 (Mac 端默认)."""
        rid = uuid.uuid4().hex[:12]
        with self._switch_lock:
            self._switch_pending = {"rid": rid, "focus": focus, "ts": time.time()}
        self.net.send(make_message(MsgType.SWITCH_REQUEST, rid=rid, focus=focus))
        self.set_notice(f"已请求对端代切显示器（目标 {focus}），等待结果…")
        timer = threading.Timer(SWITCH_TIMEOUT, self._switch_timeout, args=(rid,))
        timer.daemon = True
        timer.start()

    def _switch_timeout(self, rid: str) -> None:
        with self._switch_lock:
            pending = self._switch_pending
            if pending is None or pending.get("rid") != rid:
                return
            self._switch_pending = None
        self.set_notice("对端代切显示器超时（未收到结果）；焦点与本机键鼠保持原状。", False)

    def _handle_switch_request(self, msg: dict) -> None:
        """对端请求代切: 本机执行 DDC 并回执, 成功才同步焦点."""
        rid = str(msg.get("rid", ""))
        focus = str(msg.get("focus", self.self_name))

        def work() -> None:
            ok, detail = self._exec_display(self._display_key(focus))
            if ok:
                # 先本地同步焦点再回执: 避免对端已开始转发键鼠而本机还在丢弃.
                self._apply_switch(focus, as_initiator=False)
            if self.net is not None:
                self.net.send(make_message(
                    MsgType.SWITCH_RESULT, rid=rid, ok=ok,
                    focus=focus, detail=detail[:300],
                ))
            # set_notice 必须是最后一步: 它是「本次切换处理完毕」的信号.
            if ok:
                self.set_notice(f"已按对端请求代切显示器，焦点 -> {focus}。")
            else:
                self.set_notice(
                    f"代切显示器失败（{detail}）；焦点与本机键鼠保持原状。", False)

        # 网络接收线程绝不能被 DDC 命令阻塞, 否则键鼠事件全部积压.
        threading.Thread(target=work, name="ddc-proxy", daemon=True).start()

    def _handle_switch_result(self, msg: dict) -> None:
        rid = str(msg.get("rid", ""))
        with self._switch_lock:
            pending = self._switch_pending
            if pending is None or pending.get("rid") != rid:
                return  # 已超时或重复回执
            self._switch_pending = None
            focus = str(msg.get("focus", pending["focus"]))
        if msg.get("ok"):
            self._apply_switch(focus, as_initiator=True)
            self.set_notice(f"显示器已切换，焦点 -> {focus}。")
        else:
            detail = str(msg.get("detail", ""))
            self.set_notice(
                f"对端代切显示器失败（{detail}）；焦点与本机键鼠保持原状。", False)

    def _apply_switch(self, focus: str, as_initiator: bool) -> None:
        """仅在 DDC 已确认成功后调用: 同步焦点并调整输入接管授权."""
        if as_initiator:
            # 发起方切换后若成为非焦点端, 才需要吞掉并转发本机键鼠.
            self._input_capture = (focus != self.self_name)
        elif focus == self.self_name:
            self._input_capture = False
        self._set_owner(focus)
        self.notify(("status",))

    def _set_owner(self, owner: str) -> None:
        changed = self.owner != owner
        self.owner = owner
        # 吞输入必须同时满足: 焦点在对端 + 引擎运行中 + 已连接 +
        # 用户主动触发过切换. 任何一个不满足都放行本机键鼠.
        enabled = (
            owner != self.self_name
            and self.running
            and self._input_capture
            and self.net is not None
            and self.net.is_connected()
        )
        if self.backend is not None:
            self.backend.set_swallow(enabled)
        if changed:
            log.info("focus owner -> %s", owner)
            if self.tray:
                self.tray.update()
            self.notify(("status",))

    # ---------- 剪贴板 ----------
    def _clip_signature(self) -> str | None:
        text = self.backend.get_clipboard_text()
        if text:
            return "text:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
        files = self.backend.get_clipboard_files()
        if files:
            sig = "|".join(f"{os.path.basename(f)}:{os.path.getsize(f) if os.path.exists(f) else 0}"
                           for f in files)
            return "files:" + hashlib.sha256(sig.encode("utf-8")).hexdigest()
        return None

    def _clipboard_loop(self) -> None:
        while not self._clip_stop.is_set():
            self._clip_stop.wait(0.6)
            if self._clip_stop.is_set():
                break
            if not self.config.get("clipboard_sync", True):
                continue
            # 只有焦点在本机时才采集剪贴板, 避免把对端刚写入的内容回传
            if self.owner != self.self_name:
                continue
            sig = self._clip_signature()
            if sig is None or sig == self._last_clip_sig or sig == self._last_remote_sig:
                continue
            self._last_clip_sig = sig
            if sig.startswith("text:"):
                text = self.backend.get_clipboard_text() or ""
                self.net.send(make_message(MsgType.CLIP_TEXT, text=text))
                log.info("clipboard text sent (%d chars)", len(text))
            else:
                paths = self.backend.get_clipboard_files()
                if paths:
                    self._send_files(paths)

    def _send_files(self, paths: list[str]) -> None:
        transfer_id = uuid.uuid4().hex
        files = []
        for p in paths:
            if not os.path.isfile(p):
                continue
            files.append({"name": os.path.basename(p), "size": os.path.getsize(p)})
        if not files:
            return
        self.net.send(make_message(MsgType.CLIP_FILES, transfer_id=transfer_id, files=files))
        chunk_size = 256 * 1024
        for file_info in files:
            src = next(p for p in paths if os.path.basename(p) == file_info["name"])
            with open(src, "rb") as f:
                index = 0
                while True:
                    data = f.read(chunk_size)
                    if not data:
                        break
                    self.net.send(make_message(
                        MsgType.FILE_CHUNK, transfer_id=transfer_id,
                        name=file_info["name"], index=index, data=b64(data),
                    ))
                    index += 1
        log.info("sent %d files via transfer %s", len(files), transfer_id[:8])

    def _handle_file_meta(self, msg: dict) -> None:
        self._incoming[msg["transfer_id"]] = {
            "files": msg["files"], "chunks": {},
        }

    def _handle_file_chunk(self, msg: dict) -> None:
        tid = msg["transfer_id"]
        state = self._incoming.get(tid)
        if state is None:
            return
        state["chunks"][(msg["name"], msg["index"])] = unb64(msg["data"])
        total = next((f["size"] for f in state["files"] if f["name"] == msg["name"]), 0)
        received = sum(len(v) for (n, _), v in state["chunks"].items() if n == msg["name"])
        if received < total:
            return
        # 该文件的所有分片已到齐, 写入 inbox
        written: list[str] = []
        for file_info in state["files"]:
            name = file_info["name"]
            data = b"".join(v for (n, _), v in sorted(
                state["chunks"].items(), key=lambda kv: kv[0][1]
            ) if n == name)
            if not data:
                continue
            dest = self._inbox / name
            counter = 1
            while dest.exists():
                stem, ext = os.path.splitext(name)
                dest = self._inbox / f"{stem}_{counter}{ext}"
                counter += 1
            dest.write_bytes(data)
            written.append(str(dest))
        self._incoming.pop(tid, None)
        self.backend.set_clipboard_files(written)
        self._last_remote_sig = self._clip_signature()
        log.info("received %d files into %s", len(written), self._inbox)


def main() -> None:
    # pythonw.exe 没有控制台 (sys.stdout/stderr 为 None). 先把它们接到
    # start.log, 再设置 excepthook, 保证任何启动失败都有据可查.
    redirect_std_streams()
    parser = argparse.ArgumentParser(description="局域网双机键鼠与剪贴板协同工具")
    parser.add_argument("-c", "--config", default=None, help="配置文件路径 (默认用户数据目录)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--web", action="store_true",
                        help="使用网页版界面（标准库实现，不依赖 tkinter/Tcl）")
    parser.add_argument("--daemon", action="store_true",
                        help="后台常驻：菜单栏状态 + 本地网页配置界面，关闭界面不退出")
    parser.add_argument("--tray", action="store_true",
                        help="Windows 托盘常驻：右下角图标 + 本地网页配置界面，无黑框")
    parser.add_argument("--gui", action="store_true",
                        help="使用旧版 tkinter 窗口界面（需系统 Tcl/Tk）")
    parser.add_argument("--no-browser", action="store_true",
                        help="后台常驻启动时不自动打开浏览器")
    parser.add_argument("--port", type=int, default=47801,
                        help="网页界面端口，默认 47801")
    args = parser.parse_args()

    # Mac 端默认就是「后台常驻 + 顶部菜单栏」: 双击 .app 不再依赖 tkinter,
    # 也不会因为配置界面关闭而退出. 旧窗口界面用 --gui 显式启用.
    if sys.platform == "darwin" and not (args.gui or args.web):
        args.daemon = True

    if args.tray:
        # 托盘模式通常由 pythonw.exe 启动 (没有控制台). 即便有控制台,
        # 也把输出镜像一份到 start.log, 用户出问题时直接回传这个文件.
        redirect_std_streams(force=True)

    log_file = paths.log_path()
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    try:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    # 版本号写进日志: pythonw 下 start.log 第一行就能确认是不是最新包.
    log.info("LanSwitch %s starting (python: %s)", version.VERSION_STRING,
             sys.executable)

    cfg_path, created = paths.ensure_config()
    target = Path(args.config).expanduser().resolve() if args.config else cfg_path
    if args.config and not target.exists():
        raise SystemExit(f"配置文件不存在: {target}")
    cfg = load_config(str(target))

    if args.daemon:
        # 后台常驻: 引擎/网络/键鼠/剪贴板/网页服务都在后台线程,
        # 主线程只跑顶部菜单栏状态项. 关闭浏览器标签页不影响运行.
        from webui import WebUI
        from macmenu import MacMenuBar
        running = probe_running_webui(args.port)
        if running:
            log.info("已有实例在 %s 运行, 直接打开它的配置页", running)
            webbrowser.open(f"http://127.0.0.1:{running}/")
            return
        try:
            app = App(cfg, target, tray_enabled=False)
            bar = MacMenuBar(app, None)
            ui = WebUI(app, first_run=created, port=args.port,
                       on_quit=bar.request_quit)
        except Exception:
            notify_fatal("配置页服务启动失败", traceback.format_exc())
            return
        bar.attach_ui(ui)
        app.attach_gui(ui)
        # 先让配置页可用, 再初始化引擎: 引擎 (CGEventTap / 低级钩子) 报错
        # 或被系统拦截时, 用户仍能打开页面看到原因.
        ui.start_serving(open_browser=not args.no_browser)
        try:
            app.setup()
        except Exception as exc:
            app.setup_error = exc
            log.exception("engine setup failed")
        if not created and app.setup_error is None and app.is_config_ready(cfg):
            try:
                app.start(background=True)
            except Exception as exc:
                app.setup_error = exc
                log.exception("engine start failed")
        try:
            bar.run()
        finally:
            bar.stop()
            ui.stop()
        return

    if args.tray:
        # Windows 托盘常驻: 引擎/网络/键鼠/剪贴板 + WebUI 都在后台线程,
        # 主线程跑右下角托盘图标 (pystray). 无控制台窗口, 关闭网页不退出.
        from webui import WebUI
        running = probe_running_webui(args.port)
        if running:
            log.info("已有实例在 %s 运行, 直接打开它的配置页", running)
            webbrowser.open(f"http://127.0.0.1:{running}/")
            return
        try:
            app = App(cfg, target, tray_enabled=False)
            ui = WebUI(app, first_run=created, port=args.port)
        except Exception:
            notify_fatal("配置页服务启动失败", traceback.format_exc())
            return
        app.attach_gui(ui)
        # 关键顺序: 先起 HTTP 服务, 再初始化引擎和托盘.
        # 之前托盘构造抛异常会连带把刚起来的配置页一起带走, 用户看到
        # 的就是"网页打不开".
        ui.start_serving(open_browser=not args.no_browser)
        try:
            app.setup()
        except Exception as exc:
            app.setup_error = exc
            log.exception("engine setup failed")
        if not created and app.setup_error is None and app.is_config_ready(cfg):
            try:
                app.start(background=True)
            except Exception as exc:
                app.setup_error = exc
                log.exception("engine start failed")

        tray = None

        def _quit() -> None:
            """网页「退出程序」和托盘菜单共用的唯一出口.

            之前这里只调了 ui.stop(), 但 ui.stop() 关不掉 pystray 的消息
            循环 —— 网页点了退出, 进程却还活着占着文件夹, 用户只能去任务
            管理器强杀. 必须显式让托盘退出, 主线程才会往下走.
            """
            if tray is not None:
                try:
                    tray.icon.stop()
                except Exception:
                    log.debug("tray stop on quit failed", exc_info=True)
            ui._stop.set()

        # WebUI 在构造时还没有 tray, 这里补上回调: 网页退出 -> _quit.
        ui.on_quit = _quit
        try:
            from tray import Tray
            tray = Tray(app, on_quit=_quit, on_show=lambda: ui.open_browser())
            tray.icon.run()          # 主线程跑 Windows 消息循环, 阻塞
        except Exception:
            # 托盘不可用不应该是致命的: 降级成无托盘的后台服务,
            # 配置页照常可用, 并在页面上提供"退出程序".
            log.exception("tray icon failed; keep headless service alive")
            notify_fatal(
                "系统托盘图标创建失败，程序已改为后台常驻。\n"
                f"配置页仍可访问：http://127.0.0.1:{ui.port}/\n"
                "如需退出，请使用配置页上的「退出程序」按钮。\n\n"
                + traceback.format_exc()[-700:],
                blocking=False,
            )
            ui.wait_stopped()
        finally:
            if tray is not None:
                tray.stop()
            ui.stop()
        return

    if args.web:
        # 网页界面: 不 import tkinter, 所有启动错误都显示在页面上而不是闪退
        from webui import WebUI
        app = App(cfg, target)
        ui = WebUI(app, first_run=created, port=args.port)
        app.attach_gui(ui)
        try:
            app.setup()
        except Exception as exc:
            app.setup_error = exc
            log.exception("engine setup failed")
        if not created and app.setup_error is None and app.is_config_ready(cfg):
            try:
                app.start(background=True)
            except Exception as exc:
                app.setup_error = exc
                log.exception("engine start failed")
        ui.run()
        return

    from gui import Gui
    app = App(cfg, target)
    gui = Gui(app, first_run=created)
    app.attach_gui(gui)
    try:
        app.setup()
    except Exception as exc:
        app.setup_error = exc
        log.exception("engine setup failed")
        gui.events.put(("log", "ERROR", f"引擎初始化失败：{exc}"))
    gui.run()


if __name__ == "__main__":
    main()
