"""路径解析: 兼容源码运行与 PyInstaller 打包后的 .app / exe.

配置、收件箱、日志都放在用户数据目录, 不写进应用包内部.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "lan-switch"


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def resource_dir() -> Path:
    """只读资源目录 (随应用一起打包的模板等)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    """可写用户数据目录."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path.home() / ".config"
    path = base / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return data_dir() / "config.json"


def inbox_dir() -> Path:
    path = data_dir() / "inbox"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return data_dir() / "lan-switch.log"


def template_name() -> str:
    return "config.mac.example.json" if sys.platform == "darwin" else "config.windows.example.json"


def ensure_config() -> tuple[Path, bool]:
    """确保配置文件存在. 返回 (路径, 是否为首次创建)."""
    target = config_path()
    if target.exists():
        return target, False
    template = resource_dir() / template_name()
    if template.exists():
        import json
        try:
            data = json.loads(template.read_text(encoding="utf-8"))
            # inbox_dir 留空 -> 运行时使用用户数据目录的绝对路径
            data["inbox_dir"] = ""
            target.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            target.write_bytes(template.read_bytes())
    else:
        # 兜底模板, 保证应用始终能启动
        target.write_text(
            "{\n"
            '  "role": "client",\n'
            '  "name": "mac",\n'
            '  "peer_name": "windows",\n'
            '  "token": "please-change-this-token",\n'
            '  "hotkey": "ctrl+alt+f12",\n'
            '  "network": {"peer_ip": "192.168.1.100", "port": 47800},\n'
            '  "inbox_dir": "",\n'
            '  "clipboard_sync": true,\n'
            '  "display": {"mode": "builtin", "monitor": "", '
            '"value_peer": "", "value_local": "", '
            '"command_to_peer": "", "command_to_local": "", '
            '"proxy_switch": true, "span_position": "right"}\n'
            "}\n",
            encoding="utf-8",
        )
    return target, True


def open_in_editor(path: Path) -> None:
    """用系统默认程序打开配置文件."""
    try:
        if sys.platform == "darwin":
            os.system(f'open -a TextEdit "{path}"')
        elif sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
    except Exception:
        pass
