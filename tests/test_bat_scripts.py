"""Windows .bat 启动脚本的字节级规范测试（回归防护）.

背景: 早期 bat 是「UTF-8 中文 + LF 换行」，cmd.exe 按系统 ANSI 代码页
(GBK) 解析后把 echo / 重定向符 / 日志路径的碎片当成命令执行，用户实测
报 "'datetime' 不是内部或外部命令"，且真正启动 Python 的那一行根本没
被执行到。此后所有 .bat 必须是 纯 ASCII + CRLF + 无 BOM + 无 chcp 65001。
"""
from __future__ import annotations

import struct
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
BATS = ["启动.bat", "诊断.bat", "setup.bat"]
GREEN_ZIP = ROOT / "局域网双机协同-Windows绿色版.zip"
CONTAINER = BUILD / "payload.bin"


def assert_bat(tc: unittest.TestCase, name: str, data: bytes) -> None:
    tc.assertFalse(data.startswith(b"\xef\xbb\xbf"), f"{name} 带 UTF-8 BOM")
    tc.assertTrue(data, f"{name} 为空")
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as exc:
        tc.fail(f"{name} 含非 ASCII 字节: {exc}")
    tc.assertNotIn("chcp 65001", text, f"{name} 不应再使用 chcp 65001")
    # 所有换行必须是 CRLF；去掉成对 CRLF 后不应残留孤立的 LF / CR
    rest = text.replace("\r\n", "")
    tc.assertNotIn("\n", rest, f"{name} 含孤立 LF 换行")
    tc.assertNotIn("\r", rest, f"{name} 含孤立 CR 换行")
    tc.assertIn("@echo off", text)
    tc.assertIn("pause", text.lower(), f"{name} 必须留屏，不能一闪而过")


def parse_container(blob: bytes) -> dict[str, bytes]:
    assert blob[:5] == b"LSWP1"
    (count,) = struct.unpack_from("<I", blob, 9)
    p = 13
    files: dict[str, bytes] = {}
    for _ in range(count):
        (nl,) = struct.unpack_from("<H", blob, p)
        p += 2
        name = blob[p:p + nl].decode("ascii")
        p += nl
        (dl,) = struct.unpack_from("<I", blob, p)
        p += 4
        files[name] = blob[p:p + dl]
        p += dl
    return files


class TestBatScripts(unittest.TestCase):
    def test_source_bats_are_ascii_crlf(self) -> None:
        for name in BATS:
            with self.subTest(bat=name):
                assert_bat(self, name, (BUILD / name).read_bytes())

    def test_launcher_runs_bundled_python_tray(self) -> None:
        text = (BUILD / "启动.bat").read_text(encoding="ascii")
        # 托盘模式: pythonw.exe(无黑框) + --tray + start(启动后窗口立即关闭)
        for frag in ("python\\pythonw.exe", "--tray", "--port 47801",
                     "start.log", "127.0.0.1:47801", 'start ""'):
            self.assertIn(frag, text)
        self.assertNotIn("--web", text, "托盘模式不应再用前台 --web 启动")

    def test_diagnose_and_setup_content(self) -> None:
        diag = (BUILD / "诊断.bat").read_text(encoding="ascii")
        self.assertIn("diagnose.txt", diag)
        self.assertIn("--version", diag)
        setup = (BUILD / "setup.bat").read_text(encoding="ascii")
        for frag in ("start.bat", "diagnose.bat", "LanSwitch.lnk", "xcopy"):
            self.assertIn(frag, setup)

    def test_green_zip_bats(self) -> None:
        if not GREEN_ZIP.exists():
            self.skipTest("绿色版 zip 尚未生成")
        with zipfile.ZipFile(GREEN_ZIP) as zf:
            self.assertIsNone(zf.testzip(), "zip 损坏")
            for name in ("启动.bat", "诊断.bat"):
                assert_bat(self, f"zip:{name}", zf.read(name))

    def test_container_bats(self) -> None:
        if not CONTAINER.exists():
            self.skipTest("payload.bin 尚未生成")
        files = parse_container(CONTAINER.read_bytes())
        for name in ("start.bat", "diagnose.bat", "setup.bat"):
            self.assertIn(name, files)
            assert_bat(self, f"container:{name}", files[name])


if __name__ == "__main__":
    unittest.main()
