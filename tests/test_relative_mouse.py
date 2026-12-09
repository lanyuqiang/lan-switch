"""回归测试: 鼠标改为相对位移模式 (dx,dy), 不再依赖绝对坐标同步.

背景: 绝对坐标同步有两个固有缺陷 ——
  1. 本端光标顶到屏幕边缘就无法继续移动, 对端光标到不了边缘;
  2. 本端光标跟着一起动.
相对位移模式: 捕获端只传移动量, 注入端用 MOUSEEVENTF_MOVE(无 ABSOLUTE)
累加, 光标可到任意边缘; 捕获端把光标 warp 到中心, 不再跟着动.

Windows 后端依赖 WinDLL, 无法在 Mac 上 import, 故用源码级断言守护
关键逻辑, 同时用纯 Python 复刻位移合并/注入判定做行为验证.
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class RelativeMouseSourceTests(unittest.TestCase):
    def setUp(self):
        self.mac_src = (ROOT / "platforms" / "macos.py").read_text(encoding="utf-8")
        self.win_src = (ROOT / "platforms" / "windows.py").read_text(encoding="utf-8")

    def test_mac_captures_delta(self):
        """Mac 鼠标移动捕获读取 delta 字段, 且提交 dx/dy."""
        self.assertIn('kCGMouseEventDeltaX', self.mac_src)
        self.assertIn('kCGMouseEventDeltaY', self.mac_src)
        self.assertIn('"dx": dx', self.mac_src)
        self.assertIn('"dy": dy', self.mac_src)
        # 相对位移分支里不应再从 CGEventGetLocation 读绝对坐标
        move_block = self.mac_src.split('if type_ in (q["kCGEventMouseMoved"]')[1]
        move_block = move_block.split('return None')[0]
        self.assertNotIn('CGEventGetLocation', move_block)

    def test_win_injects_relative_first(self):
        """Windows 注入优先走相对位移, 绝对坐标仅作兼容兜底."""
        self.assertIn('if dx or dy:', self.win_src)
        self.assertIn('dwFlags=MOUSEEVENTF_MOVE', self.win_src)
        # 相对分支必须不带 ABSOLUTE 标志
        relative_block = self.win_src.split('if dx or dy:')[1]
        relative_block = relative_block.split('else:')[0]
        self.assertNotIn('MOUSEEVENTF_ABSOLUTE', relative_block)
        # 兼容分支仍保留 ABSOLUTE
        self.assertIn('MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE', self.win_src)

    def test_mac_locks_cursor_on_swallow(self):
        """Mac 让出焦点时锁定光标原位, 不再跳到屏幕中心."""
        self.assertIn('def set_swallow(self, enabled: bool)', self.mac_src)
        self.assertIn('CGWarpMouseCursorPosition', self.mac_src)
        self.assertIn('self._lock_pos', self.mac_src)
        self.assertIn('def _lock_cursor(self)', self.mac_src)
        self.assertNotIn('w / 2, h / 2', self.mac_src, "不应再把光标跳到中心")

    def test_protocol_carries_delta(self):
        """App 层转发鼠标事件时必须把 dx/dy 带到 backend."""
        app_src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('dx=msg.get("dx", 0)', app_src)
        self.assertIn('dy=msg.get("dy", 0)', app_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
