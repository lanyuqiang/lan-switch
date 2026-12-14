"""平台后端抽象接口: 键鼠捕获/注入、剪贴板、显示器输入源切换."""

from __future__ import annotations

import logging
import subprocess
from typing import Callable

log = logging.getLogger("platform")

# 跨屏协同: 方向统一用「对端屏幕位于本机屏幕的哪侧」(本机视角), 与 WebUI
# 文案一致. 这样两端填相反的值(互为镜像)才描述同一个物理布局:
#   Windows 在 Mac 左边 -> Mac 端填 left, Windows 端填 right.
# 网络同步时要 mirror 后再给对端用, 不能原样透传.
SPAN_POSITIONS = ("right", "left", "top", "bottom")
_SPAN_MIRROR = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}

# 跨屏边缘穿越参数. 两端共享同一组值, 避免左右判定/冷却时间不一致.
SPAN_EDGE_PUSH = 40          # 顶到边缘后还需继续往外推的像素数
SPAN_SWITCH_COOLDOWN = 0.3   # 切换后的时间冷却(秒), 仅作辅助
SPAN_REARM_DISTANCE = 80     # 光标深入屏幕内部这么多像素后才重新武装检测
# 切换后光标落在交界边缘内侧的像素数。必须大于 SPAN_REARM_DISTANCE，
# 否则落点处于「未武装区」，用户往边缘推只会离武装区更远，闩锁永远
# 无法重新武装 —— 表现就是切到对端后再也切不回来。
SPAN_ENTRY_MARGIN = 120


def normalize_span_position(value) -> str:
    v = str(value or "right").lower().strip()
    return v if v in SPAN_POSITIONS else "right"


def mirror_span_position(value) -> str:
    """把本机视角的方向换成对端视角(左右/上下互换).

    两端配置用的是"对端在我哪侧", 同一物理布局下两端填相反值. 发送消息时
    把本机方向 mirror 后带上, 对端收到直接用即可, 不会再左右错位.
    """
    return _SPAN_MIRROR[normalize_span_position(value)]


class PlatformBackend:
    """所有平台后端需实现的接口."""

    name = "base"

    def __init__(self, config: dict, on_event: Callable[[dict], None],
                 on_hotkey: Callable[[], None]):
        self.config = config
        self.on_event = on_event       # 捕获到本地键鼠事件 -> 发给对端
        self.on_hotkey = on_hotkey     # 用户按下切换热键
        self._swallow = False          # True 时吞掉本地键鼠事件

    # --- 生命周期 ---
    def run(self) -> None:
        """运行事件循环 (阻塞), 如 CGEventTap 的 CFRunLoop."""
        raise NotImplementedError

    def stop(self) -> None:
        pass

    def set_swallow(self, enabled: bool) -> None:
        """是否吞掉本地输入 (焦点交给对端时为 True)."""
        self._swallow = enabled

    # --- 显示器输入源只读查询 ---
    def read_input_source(self, key: str = "") -> tuple[int | None, str]:
        """读取当前 VCP 0x60 (只读). 不支持时返回 (None, 原因).

        仅 Windows 内置 DDC 后端实现; 其它平台返回不可用, 调用方必须
        保持原焦点不变, 绝不能把"读不到"当成"焦点在本机".
        """
        return None, "当前平台不支持只读 DDC 查询"

    # --- 注入 (收到对端事件后调用) ---
    def inject_key(self, name: str, down: bool, mods: dict[str, bool]) -> None:
        raise NotImplementedError

    def inject_mouse(self, action: str, x: int = 0, y: int = 0,
                     button: str = "left", down: bool = True,
                     dx: int = 0, dy: int = 0) -> None:
        raise NotImplementedError

    # --- 剪贴板 ---
    def get_clipboard_text(self) -> str | None:
        raise NotImplementedError

    def set_clipboard_text(self, text: str) -> None:
        raise NotImplementedError

    def get_clipboard_files(self) -> list[str]:
        raise NotImplementedError

    def set_clipboard_files(self, paths: list[str]) -> None:
        raise NotImplementedError

    # --- 显示器 ---
    def run_display_command(self, cmd: str) -> tuple[bool, str]:
        """执行一条 DDC 命令, 返回 (是否成功, 输出/错误详情).

        绝不在键鼠钩子回调里调用: 命令可能耗时数秒, 会冻结系统输入.
        App 层统一放到后台线程执行.
        """
        if not cmd or not cmd.strip():
            return False, "未配置该方向的显示器切换命令"
        try:
            result = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=10
            )
            out = (result.stdout + result.stderr).strip()
            if result.returncode != 0:
                return False, f"命令返回 {result.returncode}：{out[:300]}"
            return True, out[:300]
        except Exception as exc:
            return False, f"命令执行失败：{exc}"

    def switch_display(self, key: str) -> tuple[bool, str]:
        """按配置键执行 DDC 命令.

        key = "command_to_peer": 显示器切到对端输入源
        key = "command_to_local": 显示器切回本机输入源 (代切模式用)
        """
        cmd = self.config.get("display", {}).get(key, "")
        ok, detail = self.run_display_command(cmd)
        if ok:
            log.info("display command ok (%s): %s", key, detail)
        else:
            log.warning("display command failed (%s): %s", key, detail)
        return ok, detail

    def switch_display_to_peer(self) -> bool:
        """兼容旧调用: 切到对端, 只返回是否成功."""
        ok, _ = self.switch_display("command_to_peer")
        return ok

    def screen_size(self) -> tuple[int, int]:
        return 1920, 1080

    # --- 跨屏协同 ---
    def warp_to_edge(self, position: str, u: float, incoming: bool = True) -> None:
        """跨屏模式: 把本机光标放到拼接边缘内侧.

        position 为"对端屏相对本机屏"的方向; u 为光标沿交界边的相对位置
        0~1. incoming=True 表示焦点刚切到本机 (光标从对端滑过来).
        平台后端按需覆盖; 默认空实现保证旧后端不受影响.
        """
        pass
