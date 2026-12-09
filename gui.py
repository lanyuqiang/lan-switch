"""图形界面: 状态、全部配置项、日志、使用说明.

tkinter 是 Python 标准库的一部分, 不引入额外依赖.
网络/键鼠引擎在后台线程运行, 所有界面刷新通过事件队列回到主线程.
"""

from __future__ import annotations

import json
import logging
import queue
import re
import secrets
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import paths

log = logging.getLogger("gui")

PLACEHOLDER_TOKEN = {"", "请改成两端一致的随机口令", "please-change-this-token"}
PLACEHOLDER_IP = {"", "192.168.20.50", "192.168.1.100", "对端IP"}


class GuiLogHandler(logging.Handler):
    """把日志推进 GUI 队列, 避免后台线程直接操作 tkinter 控件."""

    def __init__(self, events: queue.Queue):
        super().__init__()
        self.events = events

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.events.put(("log", record.levelname, self.format(record)))
        except Exception:
            pass


class Gui:
    def __init__(self, app, first_run: bool = False):
        self.app = app
        self.events: queue.Queue = queue.Queue()
        self.first_run = first_run
        self._recording = False
        self._hotkey_dialog = None

        self.root = tk.Tk()
        self.root.title("局域网双机协同")
        self.root.geometry("900x680")
        self.root.minsize(820, 600)
        self._set_icon()

        style = ttk.Style()
        if sys.platform == "darwin":
            style.configure("TNotebook.Tab", padding=(14, 7))

        self.vars: dict[str, tk.Variable] = {}
        self.field_widgets: dict[str, tk.Widget] = {}
        self._build_status_tab()
        self._build_config_tab()
        self._build_log_tab()
        self._build_help_tab()
        self._load_form(app.config)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(200, self._poll)

        handler = GuiLogHandler(self.events)
        handler.setFormatter(logging.Formatter("%H:%M:%S %(levelname)s %(message)s"))
        logging.getLogger().addHandler(handler)
        self._handler = handler

    # ---------- 构建 ----------
    def _set_icon(self) -> None:
        try:
            from PIL import Image, ImageTk
            icon = paths.resource_dir() / "app.ico"
            if icon.exists():
                with Image.open(icon) as raw:
                    img = raw.convert("RGBA")
                self._icon_img = ImageTk.PhotoImage(img)
                self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass

    def _build_status_tab(self) -> None:
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        tab = ttk.Frame(self.nb, padding=14)
        self.nb.add(tab, text="运行状态")

        card = ttk.LabelFrame(tab, text="当前状态", padding=16)
        card.pack(fill=tk.X)

        self.status_vars = {
            "engine": tk.StringVar(value="未启动"),
            "connection": tk.StringVar(value="未连接"),
            "owner": tk.StringVar(value="-"),
            "role": tk.StringVar(value="-"),
        }
        rows = [
            ("引擎", "engine"), ("连接", "connection"),
            ("当前焦点", "owner"), ("本机角色", "role"),
        ]
        for i, (label, key) in enumerate(rows):
            ttk.Label(card, text=label + "：", width=10).grid(row=i, column=0, sticky="w", pady=5)
            ttk.Label(card, textvariable=self.status_vars[key], font=("Helvetica", 12, "bold"),
                      foreground="#1b6f4a").grid(row=i, column=1, sticky="w", pady=5)

        self.hint_var = tk.StringVar(value="")
        ttk.Label(card, textvariable=self.hint_var, foreground="#a33", wraplength=680,
                  justify=tk.LEFT).grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(10, 0))

        actions = ttk.LabelFrame(tab, text="操作", padding=14)
        actions.pack(fill=tk.X, pady=(14, 0))
        btns = [
            ("切换到对端", self._switch_to_peer),
            ("切回本机", self._switch_to_local),
            ("启动 / 重新连接", self._start_engine),
            ("停止", self._stop_engine),
        ]
        for i, (text, cmd) in enumerate(btns):
            ttk.Button(actions, text=text, command=cmd).grid(row=0, column=i, padx=(0, 10), ipady=4)

        quick = ttk.LabelFrame(tab, text="快速入口", padding=14)
        quick.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(quick, text="打开配置文件", command=self._open_config).grid(row=0, column=0, padx=(0, 10))
        ttk.Button(quick, text="打开日志", command=self._open_log).grid(row=0, column=1, padx=(0, 10))
        ttk.Button(quick, text="打开接收目录", command=self._open_inbox).grid(row=0, column=2)

        ttk.Label(tab, text=(
            "提示：焦点在本机时，本机键鼠被接管并转发到对端；按配置的热键或点「切换到对端」即可把显示器与焦点一起交给对端。"
        ), foreground="#666", wraplength=780, justify=tk.LEFT).pack(anchor="w", pady=(16, 0))

    def _build_config_tab(self) -> None:
        tab = ttk.Frame(self.nb, padding=12)
        self.nb.add(tab, text="配置")
        canvas = tk.Canvas(tab, highlightthickness=0)
        scroll = ttk.Scrollbar(tab, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        form = ttk.Frame(canvas, padding=6)
        self._form = form
        canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))
        form.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))

        # --- 基本 ---
        f = ttk.LabelFrame(form, text="基本", padding=12)
        f.pack(fill=tk.X, pady=(0, 10))
        self._combo(f, "role", "角色", ["client", "server"], 0,
                    "client=主动连接对端；server=监听等待对端连接")
        self._entry(f, "name", "本机名称", 1)
        self._entry(f, "peer_name", "对端名称", 2)

        token_frame = ttk.Frame(f)
        token_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=3)
        ttk.Label(token_frame, text="通信口令：", width=12).pack(side=tk.LEFT)
        self.vars["token"] = tk.StringVar()
        self.token_entry = ttk.Entry(token_frame, textvariable=self.vars["token"], show="•", width=40)
        self.token_entry.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(token_frame, text="显示", width=6, command=self._toggle_token).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(token_frame, text="生成随机口令", command=self._gen_token).pack(side=tk.LEFT)
        ttk.Label(f, text="两端必须完全一致，否则无法通过认证。", foreground="#666").grid(
            row=4, column=0, columnspan=3, sticky="w")

        hotkey_frame = ttk.Frame(f)
        hotkey_frame.grid(row=5, column=0, columnspan=3, sticky="ew", pady=3)
        ttk.Label(hotkey_frame, text="切换热键：", width=12).pack(side=tk.LEFT)
        self.vars["hotkey"] = tk.StringVar()
        ttk.Entry(hotkey_frame, textvariable=self.vars["hotkey"], width=24,
                  state="readonly").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(hotkey_frame, text="录制热键", command=self._record_hotkey).pack(side=tk.LEFT)

        # --- 网络 ---
        f = ttk.LabelFrame(form, text="网络（跨网段可直接填对端 IP）", padding=12)
        f.pack(fill=tk.X, pady=(0, 10))
        self._entry(f, "network.peer_ip", "对端 IP", 0)
        self._entry(f, "network.listen_host", "监听地址", 1)
        self._entry(f, "network.port", "端口", 2)
        ttk.Label(f, text="PORT 两端必须一致，默认 47800；需在两端防火墙放行该 TCP 端口。",
                  foreground="#666").grid(row=3, column=0, columnspan=3, sticky="w")
        ttk.Button(f, text="测试连接", command=self._test_connection).grid(
            row=4, column=0, sticky="w", pady=(8, 0))

        # --- 显示器 ---
        f = ttk.LabelFrame(form, text="显示器输入源切换", padding=12)
        f.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(f, text="切换命令（把显示器切到对端）：").grid(row=0, column=0, columnspan=3, sticky="w")
        self.vars["display.command_to_peer"] = tk.StringVar()
        self._cmd_text = tk.Text(f, height=3, wrap=tk.WORD)
        self._cmd_text.grid(row=1, column=0, columnspan=3, sticky="ew", pady=4)
        ttk.Button(f, text="测试此命令", command=self._test_display).grid(row=2, column=0, sticky="w")
        ttk.Label(f, text=(
            "本版默认使用【内置 DDC】：Windows 直接调用系统自带的 dxva2.dll\n"
            "切换输入源，不需要下载 ControlMyMonitor.exe、也不用填命令。\n"
            "请在网页配置界面用「探测显示器」读出值 A / 值 B，填进两个输入源值框；\n"
            "本备用界面只提供外部命令方式（display.mode=command）的命令 A 填写，\n"
            "日常配置请用浏览器网页界面。只有切换确认成功才转移焦点。"
        ), foreground="#666", justify=tk.LEFT).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # --- 剪贴板 ---
        f = ttk.LabelFrame(form, text="剪贴板与文件", padding=12)
        f.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(f, text="文件接收目录：", width=14).grid(row=0, column=0, sticky="w", pady=3)
        self.vars["inbox_dir"] = tk.StringVar()
        ttk.Entry(f, textvariable=self.vars["inbox_dir"], width=48).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(f, text="浏览", command=self._browse_inbox).grid(row=0, column=2, padx=(8, 0), pady=3)
        self.vars["clipboard_sync"] = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="双向同步文字与文件剪贴板", variable=self.vars["clipboard_sync"]).grid(
            row=1, column=1, sticky="w", pady=4)
        ttk.Label(f, text="留空表示使用系统默认目录（Mac：~/Library/Application Support/lan-switch/inbox）",
                  foreground="#666").grid(row=2, column=1, columnspan=2, sticky="w")

        # --- 底部按钮 ---
        bottom = ttk.Frame(form, padding=(0, 6, 0, 20))
        bottom.pack(fill=tk.X)
        ttk.Button(bottom, text="保存配置", command=self._save_form).pack(side=tk.LEFT, padx=(0, 8), ipady=3)
        ttk.Button(bottom, text="保存并启动 / 重启", command=self._save_and_restart).pack(
            side=tk.LEFT, padx=(0, 8), ipady=3)
        ttk.Button(bottom, text="恢复当前值", command=self._reload_form).pack(side=tk.LEFT, ipady=3)
        ttk.Label(bottom, text="配置保存在：" + str(paths.config_path()),
                  foreground="#888", wraplength=340).pack(side=tk.RIGHT)

        self._sync_role_fields()

    def _entry(self, parent, key: str, label: str, row: int) -> None:
        ttk.Label(parent, text=label + "：", width=14).grid(row=row, column=0, sticky="w", pady=3)
        self.vars[key] = tk.StringVar()
        entry = ttk.Entry(parent, textvariable=self.vars[key], width=40)
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        self.field_widgets[key] = entry

    def _combo(self, parent, key: str, label: str, values: list[str], row: int, help_text: str = "") -> None:
        ttk.Label(parent, text=label + "：", width=14).grid(row=row, column=0, sticky="w", pady=3)
        self.vars[key] = tk.StringVar()
        cb = ttk.Combobox(parent, textvariable=self.vars[key], values=values, width=37, state="readonly")
        cb.grid(row=row, column=1, sticky="w", pady=3)
        cb.bind("<<ComboboxSelected>>", lambda e: self._sync_role_fields())
        if help_text:
            ttk.Label(parent, text=help_text, foreground="#666").grid(
                row=row, column=2, sticky="w", padx=(10, 0))

    def _build_log_tab(self) -> None:
        tab = ttk.Frame(self.nb, padding=10)
        self.nb.add(tab, text="日志")
        self.log_text = tk.Text(tab, wrap=tk.WORD, height=20)
        self.log_text.pack(fill=tk.BOTH, expand=True)
        bar = ttk.Frame(tab, padding=(0, 6))
        bar.pack(fill=tk.X)
        ttk.Button(bar, text="打开日志文件", command=self._open_log).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(bar, text="清空当前显示", command=lambda: self.log_text.delete("1.0", tk.END)).pack(side=tk.LEFT)

    def _build_help_tab(self) -> None:
        tab = ttk.Frame(self.nb, padding=18)
        self.nb.add(tab, text="使用说明")
        text = tk.Text(tab, wrap=tk.WORD, height=20)
        text.pack(fill=tk.BOTH, expand=True)
        text.insert("1.0", """【三步开始】
1. Windows 台式机：角色选 server，监听地址 0.0.0.0，端口 47800。
   Mac 笔记本：角色选 client，对端 IP 填 Windows 的 IPv4，端口同为 47800。
2. 两端口令填成完全一样的随机字符串（可点「生成随机口令」）。
3. 两端都点「保存并启动 / 重启」，状态页显示「已连接」即配对成功。

【怎么切换】
- 焦点默认在本机。按热键或点「切换到对端」：由 Windows 用【内置 DDC】
  直接写显示器 VCP 60 输入源值（Mac 端设 display.proxy_switch=true 时
  发请求让 Windows 代切），不需要任何第三方 exe。
- 只有切换确认成功后才转移焦点并接管键鼠；失败/超时本机键鼠保持正常。
- 想切回来：在 Windows 上按同样的热键，或在 Mac 上点「切回本机」。

【两个输入源值怎么取】
- 显示器 OSD 菜单开启 DDC/CI，视频线直连（DisplayLink 扩展坞不传 DDC）。
- 屏幕显示 Windows 时点网页「探测显示器 / 输入源值」→ 当前值 = 值 B；
  用显示器 OSD 按键切到 Mac，再探测一次 → 当前值 = 值 A。探测是只读的。
- Windows 网页填：值 A →「切到 Mac」，值 B →「切回 Windows」，
  切换方式保持「内置 DDC」。Mac 端勾选代切、全部留空，不装任何工具。
- 若显示器显示 Mac 时读不到值，说明不允许非活跃输入口访问 DDC，
  代切不可用，请改用显示器 OSD 按键手动切画面。

【权限与防火墙】
- macOS：系统设置 → 隐私与安全性 → 辅助功能 / 输入监控，勾选本应用，然后重启应用。
- Windows：首次运行允许防火墙访问专用网络；确认 47800 端口未被占用。
- 显示器必须在 OSD 菜单里开启 DDC/CI；经过 DisplayLink 扩展坞时 DDC 信号会被屏蔽。

【常见问题】
- 一直「未连接」：先在 Mac 终端执行 ping Windows的IP；ping 不通说明被公司网络隔离，需找 IT 放行。
- 认证失败：两端口令不一致，或口令还是占位文字。
- 键盘事件没反应：检查辅助功能权限；蓝牙键盘特殊键（Fn 等）可能无法转发。
- 文件粘贴失败：确认「文件接收目录」可写，大文件传输需要几秒。
""")
        text.configure(state="disabled")

    # ---------- 表单读写 ----------
    def _load_form(self, cfg: dict) -> None:
        def get(path: str, default=""):
            cur = cfg
            for part in path.split("."):
                if not isinstance(cur, dict):
                    return default
                cur = cur.get(part)
            return default if cur is None else cur

        for key, var in self.vars.items():
            value = get(key, "")
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set(str(value))
        self._cmd_text.delete("1.0", tk.END)
        self._cmd_text.insert("1.0", str(get("display.command_to_peer", "")))
        self._sync_role_fields()

    def _form_config(self) -> dict:
        cfg = json.loads(json.dumps(self.app.config))  # 深拷贝, 保留未知字段
        for key, var in self.vars.items():
            value = var.get()
            if key == "network.port":
                try:
                    value = int(str(value).strip())
                except ValueError:
                    value = 47800
            parts = key.split(".")
            cur = cfg
            for part in parts[:-1]:
                cur = cur.setdefault(part, {})
            cur[parts[-1]] = value
        cfg["display"] = cfg.get("display") or {}
        cfg["display"]["command_to_peer"] = self._cmd_text.get("1.0", tk.END).strip()
        return cfg

    def _save_form(self, quiet: bool = False) -> dict | None:
        cfg = self._form_config()
        if not cfg.get("token") or cfg["token"] in PLACEHOLDER_TOKEN:
            if not quiet:
                messagebox.showwarning("口令未设置", "请先设置通信口令，两端必须一致。", parent=self.root)
            return None
        try:
            target = Path(self.app.config_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            if not quiet:
                messagebox.showerror("保存失败", str(exc), parent=self.root)
            return None
        self.app.config = cfg
        if not quiet:
            self.events.put(("log", "INFO", "配置已保存: " + str(target)))
        return cfg

    def _save_and_restart(self) -> None:
        cfg = self._save_form()
        if cfg is None:
            return
        try:
            self.app.restart(cfg)
            self.events.put(("log", "INFO", "引擎已按新配置启动"))
        except Exception as exc:
            log.exception("restart failed")
            messagebox.showerror("启动失败", str(exc), parent=self.root)

    def _reload_form(self) -> None:
        self._load_form(self.app.config)

    def _sync_role_fields(self) -> None:
        # 字段全部保留在界面上，按角色禁用当前用不到的一项
        role = self.vars.get("role")
        if role is None:
            return
        is_server = role.get() == "server"
        for key, enabled in (("network.peer_ip", not is_server),
                             ("network.listen_host", is_server)):
            widget = self.field_widgets.get(key)
            if widget is not None:
                widget.configure(state="normal" if enabled else "disabled")

    # ---------- 工具动作 ----------
    def _toggle_token(self) -> None:
        show = "" if self.token_entry.cget("show") == "•" else "•"
        self.token_entry.configure(show=show)

    def _gen_token(self) -> None:
        self.vars["token"].set(secrets.token_urlsafe(18))

    def _record_hotkey(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("录制切换热键")
        dlg.geometry("360x120")
        dlg.transient(self.root)
        dlg.grab_set()
        ttk.Label(dlg, text="请按下组合键（例如 Ctrl+Alt+F12），Esc 取消：",
                  padding=12).pack(anchor="w")
        var = tk.StringVar(value="等待按键…")
        ttk.Label(dlg, textvariable=var, font=("Helvetica", 14, "bold"),
                  foreground="#1b6f4a").pack(pady=6)

        self.app.hotkey_capture = True
        backend = getattr(self.app, "backend", None)
        prev_swallow = bool(backend and backend._swallow)
        if backend is not None:
            backend.set_swallow(False)  # 录制期间不要把按键吞掉, 否则界面收不到

        def finish(result: str | None) -> None:
            self.app.hotkey_capture = False
            if backend is not None:
                backend.set_swallow(prev_swallow)
            self._hotkey_dialog = None
            dlg.destroy()
            if result:
                self.vars["hotkey"].set(result)

        def on_key(event) -> str | None:
            if event.keysym == "Escape":
                finish(None)
                return "break"
            mods = []
            if event.state & 0x1:
                mods.append("shift")
            if event.state & 0x4:
                mods.append("ctrl")
            if event.state & 0x8:
                mods.append("alt")
            if event.state & 0x80:
                mods.append("cmd")
            key = event.keysym.lower()
            if key in ("shift_l", "shift_r", "control_l", "control_r", "alt_l", "alt_r",
                       "super_l", "super_r", "option", "meta"):
                var.set("请按一个非修饰键完成组合")
                return "break"
            if key.startswith("shift+"):
                key = key.split("+")[-1].lower()
            finish("+".join(mods + [key]))
            return "break"

        dlg.bind("<KeyPress>", on_key)
        self._hotkey_dialog = dlg
        dlg.focus_set()

    def _browse_inbox(self) -> None:
        current = self.vars["inbox_dir"].get().strip()
        folder = filedialog.askdirectory(initialdir=current or str(Path.home()), parent=self.root)
        if folder:
            self.vars["inbox_dir"].set(folder)

    def _test_connection(self) -> None:
        cfg = self._form_config()
        host = cfg.get("network", {}).get("peer_ip") or cfg.get("network", {}).get("listen_host", "127.0.0.1")
        if host in ("0.0.0.0", ""):
            host = "127.0.0.1"
        port = cfg.get("network", {}).get("port", 47800)
        self.app.test_connection_async(str(host), int(port), tag="connection")

    def _test_display(self) -> None:
        cmd = self._cmd_text.get("1.0", tk.END).strip()
        if not cmd:
            messagebox.showinfo("未填写命令", "请先填写显示器切换命令。", parent=self.root)
            return
        if not messagebox.askokcancel("测试切换命令", "执行后会真的切换显示器输入源，确定继续？", parent=self.root):
            return
        self.app.test_display_async(cmd, tag="display")

    def _open_config(self) -> None:
        paths.open_in_editor(Path(self.app.config_path))

    def _open_log(self) -> None:
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", "-a", "TextEdit", str(paths.log_path())], check=False)
            elif sys.platform == "win32":
                import os
                os.startfile(str(paths.log_path()))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    def _open_inbox(self) -> None:
        folder = Path(self.app.config.get("inbox_dir") or paths.inbox_dir()).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", str(folder)], check=False)
            elif sys.platform == "win32":
                import os
                os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    # ---------- 引擎操作 ----------
    def _start_engine(self) -> None:
        cfg = self._save_form()
        if cfg is None:
            return
        try:
            if self.app.running:
                self.app.restart(cfg)
            else:
                # 同样必须后台运行，否则按钮一点就卡死界面
                self.app.start(background=True)
        except Exception as exc:
            log.exception("start failed")
            messagebox.showerror("启动失败", str(exc), parent=self.root)

    def _stop_engine(self) -> None:
        self.app.shutdown()
        self.events.put(("log", "INFO", "引擎已停止"))

    def _switch_to_peer(self) -> None:
        if not self.app.running:
            messagebox.showinfo("未启动", "请先点「启动 / 重新连接」。", parent=self.root)
            return
        self.app.on_hotkey()

    def _switch_to_local(self) -> None:
        if not self.app.running:
            messagebox.showinfo("未启动", "请先点「启动 / 重新连接」。", parent=self.root)
            return
        self.app.switch_to_local()

    # ---------- 事件循环 ----------
    def _poll(self) -> None:
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "log":
                level, message = event[1], event[2]
                self.log_text.insert(tk.END, message + "\n")
                self.log_text.see(tk.END)
            elif kind == "test_result":
                tag, ok, message = event[1], event[2], event[3]
                title = "连接测试" if tag == "connection" else "命令测试"
                (messagebox.showinfo if ok else messagebox.showerror)(title, message, parent=self.root)
        self._refresh_status()
        self.root.after(250, self._poll)

    def _refresh_status(self) -> None:
        st = self.app.status()
        self.status_vars["engine"].set(st["engine"])
        self.status_vars["connection"].set(st["connection"])
        self.status_vars["owner"].set(st["owner"])
        self.status_vars["role"].set(st["role"])
        hints = []
        if not self.app.running:
            hints.append("引擎未启动：填写配置后点「启动 / 重新连接」。")
        disp = self.app.config.get("display", {})
        if not disp.get("proxy_switch") and disp.get("mode", "builtin") == "builtin":
            if not str(disp.get("value_peer", "")).strip() or not str(disp.get("value_local", "")).strip():
                hints.append("内置 DDC 缺输入源值：请在网页「探测显示器」读取值 A / 值 B 后填入。")
        elif not disp.get("proxy_switch") and not disp.get("command_to_peer"):
            hints.append("外部命令方式未填写命令：目前需手动按显示器 OSD 键切换画面。")
        if self.app.config.get("token") in PLACEHOLDER_TOKEN:
            hints.append("口令仍是占位文字：请设置两端一致的口令。")
        self.hint_var.set("  ".join(hints))

    # ---------- 生命周期 ----------
    def _on_close(self) -> None:
        if self.app.tray is not None:
            self.root.withdraw()
            try:
                self.app.tray.icon.notify("程序已最小化到托盘，点托盘图标可退出。")
            except Exception:
                pass
        else:
            self.quit()

    def show(self) -> None:
        self.root.deiconify()
        self.root.lift()

    def quit(self) -> None:
        try:
            self.app.shutdown()
        finally:
            logging.getLogger().removeHandler(self._handler)
            try:
                self.root.destroy()
            except tk.TclError:
                pass

    def run(self) -> None:
        if getattr(self.app, "setup_error", None) is not None:
            self.nb.select(1)
        elif self.first_run:
            self.nb.select(1)
            self.events.put(("log", "INFO", "首次运行：请在「配置」页填写后点「保存并启动」。"))
        elif self.app.is_config_ready(self.app.config):
            try:
                # 必须后台运行: backend.run() 会阻塞 (CFRunLoopRun),
                # 否则 tkinter 的 mainloop() 永远执行不到, 窗口表现为启动即消失.
                self.app.start(background=True)
            except Exception as exc:
                log.exception("auto start failed")
                self.events.put(("log", "ERROR", "自动启动失败: " + str(exc)))
        else:
            self.nb.select(1)
        self.root.mainloop()
