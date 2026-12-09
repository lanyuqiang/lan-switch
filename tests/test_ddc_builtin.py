"""内置 DDC (ddcwin) 回归测试.

覆盖: Windows x64 ABI 结构体尺寸、所有 Win32 签名声明、输入源值校验、
探测只读性、WinBackend 内置优先/外部兜底、网页新控件与配置迁移、打包清单.
"""
from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ddcwin  # noqa: E402


class AbiTests(unittest.TestCase):
    def test_module_imports_safely_off_windows(self):
        # 在 macOS 上 import 不能抛异常 (WinDLL / WINFUNCTYPE 都要有兜底)
        self.assertFalse(ddcwin.available() or sys.platform == "win32")

    def test_struct_sizes_match_windows_x64_abi(self):
        # 固定宽度类型: 不受宿主平台 LP64/LLP64 差异影响
        self.assertEqual(ctypes.sizeof(ddcwin.RECT), 16)
        self.assertEqual(ctypes.sizeof(ddcwin.PHYSICAL_MONITOR), 264)
        self.assertEqual(ctypes.sizeof(ddcwin.MONITORINFOEXW), 104)
        self.assertEqual(ddcwin.VCP_INPUT_SELECT, 0x60)

    def test_every_win32_function_has_explicit_signature(self):
        src = (ROOT / "ddcwin.py").read_text(encoding="utf-8")
        for fn in ("EnumDisplayMonitors", "GetMonitorInfoW",
                   "GetNumberOfPhysicalMonitorsFromHMONITOR",
                   "GetPhysicalMonitorsFromHMONITOR",
                   "DestroyPhysicalMonitors",
                   "GetVCPFeatureAndVCPFeatureReply", "SetVCPFeature"):
            self.assertIn(f"{fn}.argtypes", src, f"{fn} 未声明 argtypes")
            self.assertIn(f"{fn}.restype", src, f"{fn} 未声明 restype")
        # 64 位句柄必须是 c_void_p, 不能被 ctypes 默认截断成 c_int
        self.assertIn("_HANDLE = ctypes.c_void_p", src)
        self.assertIn("use_last_error=True", src)
        self.assertIn("c_uint16 * _PHYSICAL_MONITOR_DESCRIPTION_SIZE", src)

    def test_utf16_fixed_buffer_decodes(self):
        buf = (ctypes.c_uint16 * 8)(68, 69, 76, 76, 0, 0, 0, 0)
        self.assertEqual(ddcwin._wstr(buf), "DELL")
        self.assertEqual(ddcwin._wstr((ctypes.c_uint16 * 4)()), "")

    def test_probe_never_writes_vcp(self):
        src = (ROOT / "ddcwin.py").read_text(encoding="utf-8")
        body = src[src.index("def probe()"):src.index("def set_input_source")]
        self.assertNotIn("SetVCPFeature", body, "探测绝不能写 VCP")
        self.assertIn("list_monitors()", body)

    def test_physical_monitors_always_destroyed(self):
        src = (ROOT / "ddcwin.py").read_text(encoding="utf-8")
        self.assertIn("finally:\n            _destroy(n, arr)", src)


class InputValidationTests(unittest.TestCase):
    def test_reject_non_numeric_value(self):
        ok, msg = ddcwin.set_input_source("", "abc")
        self.assertFalse(ok)
        self.assertIn("整数", msg)

    def test_reject_out_of_range_value(self):
        for v in (-1, 256, 999):
            with self.subTest(v=v):
                ok, msg = ddcwin.set_input_source("", v)
                self.assertFalse(ok)
                self.assertIn("0-255", msg)

    def test_missing_dll_gives_clear_error(self):
        with mock.patch.object(ddcwin, "_dxva2", None):
            ok, msg = ddcwin.set_input_source("", 17)
        self.assertFalse(ok)
        self.assertIn("内置 DDC 不可用", msg)

    def test_probe_off_windows_is_explicit(self):
        with mock.patch.object(ddcwin.sys, "platform", "darwin"):
            result = ddcwin.probe()
        self.assertFalse(result["ok"])
        self.assertIn("Windows", result["message"])

    def test_list_monitors_off_windows_is_empty(self):
        with mock.patch.object(ddcwin, "_dxva2", None):
            self.assertEqual(ddcwin.list_monitors(), [])


class BackendGuardTests(unittest.TestCase):
    def test_winbackend_prefers_builtin_and_keeps_fallback(self):
        src = (ROOT / "platforms/windows.py").read_text(encoding="utf-8")
        body = src[src.index("    def switch_display("):src.index("    def screen_size(")]
        self.assertIn("import ddcwin", body)
        self.assertIn("ddcwin.set_input_source", body)
        self.assertIn('display.get("mode", "builtin")', body)
        self.assertIn("super().switch_display(key)", body, "必须保留外部命令兜底")
        self.assertIn("value_peer", body)
        self.assertIn("value_local", body)
        self.assertNotIn("subprocess.run", body, "后端不应同步跑外部命令")

    def test_display_test_uses_builtin_when_selected(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        self.assertIn('if mode == "builtin":', src)
        self.assertIn("ddcwin.set_input_source(monitor, value_peer)", src)

    def test_app_migrates_new_display_fields(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        for token in ('display.setdefault("mode", "builtin")',
                      'display.setdefault("monitor", "")',
                      'display.setdefault("value_peer", "")',
                      'display.setdefault("value_local", "")',
                      "内置 DDC（无需外部程序）"):
            self.assertIn(token, src, token)


class WebUIGuardTests(unittest.TestCase):
    def test_new_controls_exist(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        for token in ('id="f_display_mode"', 'id="f_value_peer"',
                      'id="f_value_local"', 'id="f_monitor"',
                      "function setMonitorOptions", "window.__monitors",
                      "mode: cfg.display.mode", "value_peer: cfg.display.value_peer",
                      "d.monitors", "单屏切换：内置 DDC",
                      "跨屏协同：两台机器各显示各的屏"):
            self.assertIn(token, src, token)

    def test_probe_prefers_builtin_and_returns_monitors(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        body = src[src.index("    def probe_monitors("):src.index("    def test(")]
        self.assertIn("builtin = ddcwin.probe()", body)
        self.assertIn('"monitors": builtin.get("monitors", [])', body)
        self.assertNotIn("/SetValue", body, "探测不应执行切换命令")

    def test_state_fills_new_field_defaults(self):
        src = (ROOT / "webui.py").read_text(encoding="utf-8")
        for token in ('"mode", "builtin"', '"monitor", ""',
                      '"value_peer", ""', '"value_local", ""'):
            self.assertIn(token, src, token)

    def test_build_bundles_ddcwin(self):
        src = (ROOT / "build/build_green.py").read_text(encoding="utf-8")
        self.assertIn('"ddcwin.py"', src, "绿色版必须打包 ddcwin.py")


class ConfigTemplateTests(unittest.TestCase):
    def test_windows_template_has_builtin_fields(self):
        import json
        cfg = json.loads((ROOT / "config.windows.example.json").read_text(encoding="utf-8"))
        d = cfg["display"]
        self.assertEqual(d["mode"], "builtin")
        self.assertIn("value_peer", d)
        self.assertIn("value_local", d)
        self.assertIn("monitor", d)


if __name__ == "__main__":
    unittest.main()
